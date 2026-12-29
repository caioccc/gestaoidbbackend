from datetime import timedelta, time
from decimal import Decimal
from io import BytesIO
import unicodedata

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from accounts.models import Church, ChurchMembership
from core.storage import raw_storage

from cfo.models import (
    AvaliacaoCFO,
    CFOAttendance,
    CFOCertificate,
    CFOCertificateTemplate,
    CFOEnrollment,
    CFOLesson,
    CFOMaterial,
    CFOMembership,
    CFONotice,
    CursoCFO,
    DisciplinaCFO,
    NotaCFO,
    PoloCFO,
    TurmaCFO,
    TurmaDisciplinaCFO,
)
from cfo.serializers import build_certificate_from_enrollment


DEMO_PREFIX = '[DEMO CFO]'
COURSE_DEFINITIONS = (
    (
        'Fundamentos Bíblicos',
        CursoCFO.Level.BASICO,
        'Formação bíblica introdutória e interpretação das Escrituras.',
        12,
        180,
        (
            ('Panorama do Antigo Testamento', 24),
            ('Panorama do Novo Testamento', 24),
            ('Hermeneutica Bíblica', 36),
            ('Teologia Sistemática', 48),
            ('Ética e Vida Cristã', 24),
        ),
    ),
    (
        'Educação Cristã',
        CursoCFO.Level.EDUCACAO_CRISTA,
        'Princípios de ensino, discipulado e formação cristã.',
        10,
        150,
        (
            ('Didática Cristã', 30),
            ('História da Educação Cristã', 30),
            ('Discipulado e Formação', 30),
        ),
    ),
    (
        'Ministério e Liderança',
        CursoCFO.Level.MINISTERIO_CRISTAO,
        'Práticas de liderança, cuidado pastoral e serviço comunitário.',
        10,
        160,
        (
            ('Liderança Servidora', 32),
            ('Aconselhamento Pastoral', 32),
            ('Gestão Ministerial', 32),
        ),
    ),
)
ENROLLMENT_COUNT = 40
LESSON_COUNT = 8
OFFERING_COUNT = 5
ASSESSMENTS_PER_OFFERING = 2
MATERIAL_COUNT = 4
CERTIFICATE_COUNT = 4


def _demo_lesson_dates(today):
    # Quinta-feira, seguindo os dias configurados para a turma.
    days_since_thursday = (today.weekday() - 3) % 7
    latest = today - timedelta(days=days_since_thursday)
    if latest >= today:
        latest -= timedelta(days=7)
    return [
        latest - timedelta(weeks=LESSON_COUNT - index - 1)
        for index in range(LESSON_COUNT)
    ]


def _pdf_content(title, body):
    def ascii_text(value):
        return unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode()

    buffer = BytesIO()
    document = canvas.Canvas(buffer, pagesize=A4)
    _, height = A4
    document.setTitle(ascii_text(title))
    document.setFont('Helvetica-Bold', 17)
    document.drawString(54, height - 72, ascii_text(title)[:90])
    document.setFont('Helvetica', 11)
    lines = [
        ascii_text('Material demonstrativo para visualizacao local do CFO.'),
        ascii_text(body),
    ]
    y = height - 112
    for line in lines:
        document.drawString(54, y, line[:110])
        y -= 22
    document.save()
    return buffer.getvalue()


class Command(BaseCommand):
    help = (
        'Semeia um polo CFO demonstrativo, com cursos, uma turma de 40 alunos, '
        'disciplinas/ofertas, chamadas, notas, materiais, avisos e certificados. '
        'Permitido somente em SQLite/DEBUG com armazenamento local.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--church-id',
            type=int,
            required=True,
            help='ID da igreja ativa que receberá os dados demonstrativos.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Valida o destino e mostra o volume planejado sem gravar dados.',
        )

    def handle(self, *args, **options):
        if (
            connection.vendor != 'sqlite'
            or not settings.DEBUG
            or not isinstance(raw_storage, FileSystemStorage)
        ):
            raise CommandError(
                'Seed bloqueado: use SQLite local, DEBUG=True e '
                'USE_LOCAL_MEDIA_STORAGE=1.'
            )

        church = Church.objects.filter(
            pk=options['church_id'],
            status='ACTIVE',
        ).first()
        if church is None:
            raise CommandError(
                f'Igreja ativa com ID {options["church_id"]} não encontrada.'
            )

        if options['dry_run']:
            self._ensure_staff_candidates(church, dry_run=True)
            self.stdout.write(
                f'Prévia: igreja ID {church.pk}; 1 polo, 3 cursos, 1 turma com '
                f'{ENROLLMENT_COUNT} matrículas, {OFFERING_COUNT} ofertas, '
                f'{LESSON_COUNT} chamadas, {OFFERING_COUNT * ASSESSMENTS_PER_OFFERING} '
                f'avaliações, {MATERIAL_COUNT} materiais e {CERTIFICATE_COUNT} certificados.'
            )
            return

        with transaction.atomic():
            staff = self._ensure_staff_candidates(church)
            polo, courses, turma, disciplines = self._seed_academic(church, staff)
            for membership in [
                staff['director'],
                staff['leader'],
                *staff['professors'],
            ]:
                membership.scope_polos.add(polo)
                membership.scope_turmas.add(turma)

            professors = staff['professors']
            enrollments = self._seed_enrollments(
                church, turma, staff['director'].user,
            )
            lessons = self._seed_lessons(
                church, turma, staff['professors'][0], staff['director'].user,
            )
            offerings = self._seed_offerings(
                church, turma, disciplines[courses[0].id], professors,
                staff['director'].user,
            )
            self._seed_attendance(
                lessons, enrollments, staff['director'].user,
            )
            self._seed_assessments(
                church, offerings, enrollments, staff['director'].user,
            )
            self._seed_materials(church, courses, turma, lessons, staff['director'].user)
            self._seed_notices(
                church, polo, turma, staff['director'].user,
            )
            template = self._seed_certificate_template(church)
            certificates_created = self._seed_certificates(
                enrollments[:CERTIFICATE_COUNT],
                template,
                staff['director'].user,
            )
            certificates_total = CFOCertificate.objects.filter(
                church=church,
                enrollment__in=enrollments[:CERTIFICATE_COUNT],
                template=template,
                status=CFOCertificate.Status.EMITIDO,
            ).count()

        self.stdout.write(self.style.SUCCESS(
            f'CFO demonstrativo instalado na igreja ID {church.pk}: '
            f'1 polo, {len(courses)} cursos, 1 turma com {len(enrollments)} matrículas, '
            f'{len(offerings)} ofertas, {len(lessons)} aulas/chamadas, '
            f'{len(offerings) * ASSESSMENTS_PER_OFFERING} avaliações, '
            f'{MATERIAL_COUNT} materiais, 4 avisos e {certificates_total} certificados '
            f'({certificates_created} novos).'
        ))

    def _ensure_staff_candidates(self, church, dry_run=False):
        User = get_user_model()
        used_user_ids = set()

        def candidate_ids(role, church_roles):
            ids = list(
                CFOMembership.objects.filter(
                    church=church,
                    role=role,
                    is_active=True,
                    user__isnull=False,
                ).order_by('id').values_list('user_id', flat=True)
            )
            ids.extend(
                ChurchMembership.objects.filter(
                    church=church,
                    role__in=church_roles,
                ).order_by('user_id').values_list('user_id', flat=True)
            )
            ids.extend(
                User.objects.filter(
                    Q(church=church) | Q(church_memberships__church=church),
                    is_active=True,
                ).order_by('id').distinct().values_list('id', flat=True)
            )
            return list(dict.fromkeys(ids))

        def ensure(role, church_roles):
            for user_id in candidate_ids(role, church_roles):
                if user_id in used_user_ids:
                    continue
                user = User.objects.filter(pk=user_id, is_active=True).first()
                if user is None:
                    continue
                membership = CFOMembership.objects.filter(
                    church=church, user=user, role=role,
                ).first()
                if membership is not None and not membership.is_active:
                    continue
                if membership is None and not dry_run:
                    membership = CFOMembership.objects.create(
                        church=church,
                        user=user,
                        role=role,
                        is_active=True,
                    )
                used_user_ids.add(user_id)
                return membership or user
            raise CommandError(
                f'Não há usuário ativo disponível para a equipe CFO ({role}).'
            )

        director = ensure(
            CFOMembership.Role.DIRETOR_CFO,
            [
                ChurchMembership.Role.PASTOR,
                ChurchMembership.Role.ADMIN_TECNICO,
                ChurchMembership.Role.SECRETARIA,
            ],
        )
        leader = ensure(
            CFOMembership.Role.LIDER_CFO,
            [
                ChurchMembership.Role.PASTOR,
                ChurchMembership.Role.ADMIN_TECNICO,
                ChurchMembership.Role.SECRETARIA,
            ],
        )
        professors = [
            ensure(
                CFOMembership.Role.PROFESSOR_CFO,
                [
                    ChurchMembership.Role.PROFESSOR_CFO,
                    ChurchMembership.Role.SECRETARIA,
                    ChurchMembership.Role.PASTOR,
                    ChurchMembership.Role.ADMIN_TECNICO,
                ],
            )
            for _ in range(2)
        ]
        if dry_run:
            return {'director': director, 'leader': leader, 'professors': professors}
        return {'director': director, 'leader': leader, 'professors': professors}

    def _seed_academic(self, church, staff):
        today = timezone.localdate()
        lesson_dates = _demo_lesson_dates(today)
        polo, _ = PoloCFO.objects.update_or_create(
            church=church,
            name=f'{DEMO_PREFIX} Polo Local',
            defaults={
                'city': church.city,
                'state': church.state,
                'phone': '',
                'notes': 'Polo sintético para demonstração local do módulo CFO.',
                'is_active': True,
            },
        )
        courses = []
        disciplines_by_course = {}
        for course_name, level, description, months, workload, subjects in COURSE_DEFINITIONS:
            course, _ = CursoCFO.objects.update_or_create(
                church=church,
                name=f'{DEMO_PREFIX} {course_name}',
                defaults={
                    'level': level,
                    'description': description,
                    'duration_months': months,
                    'workload_hours': workload,
                    'is_active': True,
                },
            )
            courses.append(course)
            disciplines = []
            for subject, hours in subjects:
                discipline, _ = DisciplinaCFO.objects.update_or_create(
                    curso=course,
                    name=f'{DEMO_PREFIX} {subject}',
                    defaults={
                        'church': church,
                        'description': f'Disciplina demonstrativa: {subject}.',
                        'workload_hours': hours,
                        'is_active': True,
                    },
                )
                disciplines.append(discipline)
            disciplines_by_course[course.id] = disciplines

        turma, _ = TurmaCFO.objects.update_or_create(
            church=church,
            polo=polo,
            curso=courses[0],
            name=f'{DEMO_PREFIX} Turma 2026-2027',
            defaults={
                'start_date': lesson_dates[0] - timedelta(days=14),
                'end_date': today + timedelta(days=180),
                'weekdays': [3],
                'start_time': time(19, 0),
                'end_time': time(21, 0),
                'min_attendance_percent': 75,
                'status': TurmaCFO.Status.EM_ANDAMENTO,
                'notes': 'Turma demonstrativa com 40 alunos de teste.',
                'created_by': staff['director'].user,
            },
        )
        return polo, courses, turma, disciplines_by_course

    def _seed_enrollments(self, church, turma, approved_by):
        enrollments = []
        existing = list(
            CFOEnrollment.objects.filter(
                church=church,
                turma=turma,
                notes__startswith=f'{DEMO_PREFIX} Matrícula',
            ).order_by('id')
        )
        for index in range(ENROLLMENT_COUNT):
            status = (
                CFOEnrollment.Status.CONCLUIDO
                if index < CERTIFICATE_COUNT
                else CFOEnrollment.Status.DEFERIDO
            )
            enrollment = (
                existing[index]
                if index < len(existing)
                else CFOEnrollment(church=church, turma=turma)
            )
            enrollment.member = None
            enrollment.status = status
            enrollment.full_name = f'{DEMO_PREFIX} Aluno {index + 1:02d}'
            enrollment.phone = ''
            enrollment.email = ''
            enrollment.enrolled_at = turma.start_date
            enrollment.approved_at = timezone.now()
            enrollment.approved_by = approved_by
            enrollment.notes = (
                f'{DEMO_PREFIX} Matrícula {index + 1:02d} para demonstração local.'
            )
            enrollment.save()
            enrollments.append(enrollment)
        return enrollments

    def _seed_lessons(self, church, turma, teacher, created_by):
        today = timezone.localdate()
        lesson_dates = _demo_lesson_dates(today)
        seeded_lessons = list(
            CFOLesson.objects.filter(
                church=church,
                turma=turma,
                title__startswith=f'{DEMO_PREFIX} Aula ',
            ).order_by('id')
        )
        for index, lesson in enumerate(seeded_lessons):
            lesson.date = today + timedelta(days=500 + index)
            lesson.start_time = time(0, index)
        if seeded_lessons:
            CFOLesson.objects.bulk_update(seeded_lessons, ['date', 'start_time'])

        lessons = []
        for index, lesson_date in enumerate(lesson_dates, start=1):
            title = f'{DEMO_PREFIX} Aula {index:02d}'
            lesson, _ = CFOLesson.objects.update_or_create(
                church=church,
                turma=turma,
                title=title,
                defaults={
                    'topic': f'Encontro demonstrativo {index:02d}',
                    'description': 'Aula sintética para demonstração de chamada e conteúdo.',
                    'date': lesson_date,
                    'start_time': time(19, 0),
                    'end_time': time(21, 0),
                    'teacher': teacher,
                    'is_cancelled': False,
                    'created_by': created_by,
                },
            )
            lessons.append(lesson)
        return lessons

    def _seed_offerings(self, church, turma, disciplines, professors, created_by):
        offerings = []
        for index, discipline in enumerate(disciplines):
            offering, _ = TurmaDisciplinaCFO.objects.update_or_create(
                turma=turma,
                disciplina=discipline,
                defaults={
                    'church': church,
                    'professor': professors[index % len(professors)],
                    'calculation_method': (
                        TurmaDisciplinaCFO.CalculationMethod.MEDIA_PONDERADA
                        if index % 2
                        else TurmaDisciplinaCFO.CalculationMethod.MEDIA_SIMPLES
                    ),
                    'passing_grade': Decimal('7.00'),
                    'is_active': True,
                    'created_by': created_by,
                },
            )
            offerings.append(offering)
        return offerings

    def _seed_attendance(self, lessons, enrollments, recorded_by):
        for lesson_index, lesson in enumerate(lessons):
            for student_index, enrollment in enumerate(enrollments):
                if student_index < CERTIFICATE_COUNT:
                    status = (
                        CFOAttendance.Status.ATRASO
                        if lesson_index == student_index
                        else CFOAttendance.Status.PRESENTE
                    )
                elif student_index >= 32 and lesson_index in (0, 2, 4, 6):
                    status = CFOAttendance.Status.FALTA
                elif (student_index + lesson_index) % 13 == 0:
                    status = CFOAttendance.Status.FALTA_JUSTIFICADA
                elif (student_index * 3 + lesson_index) % 9 == 0:
                    status = CFOAttendance.Status.FALTA
                elif (student_index + lesson_index) % 7 == 0:
                    status = CFOAttendance.Status.ATRASO
                else:
                    status = CFOAttendance.Status.PRESENTE

                CFOAttendance.objects.update_or_create(
                    lesson=lesson,
                    enrollment=enrollment,
                    defaults={
                        'status': status,
                        'justification': (
                            'Ausência comunicada para fins demonstrativos.'
                            if status == CFOAttendance.Status.FALTA_JUSTIFICADA
                            else ''
                        ),
                        'recorded_by': recorded_by,
                    },
                )

    def _seed_assessments(self, church, offerings, enrollments, created_by):
        now = timezone.now()
        for offering_index, offering in enumerate(offerings):
            for assessment_index in range(ASSESSMENTS_PER_OFFERING):
                title = (
                    f'{DEMO_PREFIX} '
                    f'{"Prova" if assessment_index == 0 else "Trabalho"} '
                    f'{offering_index + 1:02d}'
                )
                assessment, _ = AvaliacaoCFO.objects.update_or_create(
                    turma_disciplina=offering,
                    title=title,
                    defaults={
                        'church': church,
                        'type': (
                            AvaliacaoCFO.Type.PROVA
                            if assessment_index == 0
                            else AvaliacaoCFO.Type.TRABALHO
                        ),
                        'date': timezone.localdate() - timedelta(days=14 * (assessment_index + 1)),
                        'weight': Decimal('0.60') if assessment_index == 0 else Decimal('0.40'),
                        'is_published': True,
                        'published_at': now - timedelta(days=7 * assessment_index),
                        'created_by': created_by,
                    },
                )
                for student_index, enrollment in enumerate(enrollments):
                    score = Decimal(
                        50 + ((student_index * 7 + offering_index * 11 + assessment_index * 5) % 51)
                    ) / Decimal('10')
                    NotaCFO.objects.update_or_create(
                        avaliacao=assessment,
                        enrollment=enrollment,
                        defaults={
                            'church': church,
                            'value': score,
                            'recorded_by': created_by,
                        },
                    )

    def _seed_materials(self, church, courses, turma, lessons, created_by):
        titles = (
            ('Apostila de Fundamentos', 'Resumo das unidades iniciais do curso.'),
            ('Guia de Hermeneutica', 'Roteiro demonstrativo para leitura e interpretação.'),
            ('Caderno de Atividades', 'Exercícios sintéticos para a turma demonstrativa.'),
            ('Plano de Aula', 'Plano de aula e referências de estudo para o CFO.'),
        )
        for index, (title, description) in enumerate(titles, start=1):
            full_title = f'{DEMO_PREFIX} {title}'
            material = CFOMaterial.objects.filter(
                church=church, title=full_title,
            ).first()
            if material is None:
                material = CFOMaterial(church=church, title=full_title)
            material.curso = courses[0]
            material.turma = turma
            material.lesson = lessons[(index - 1) % len(lessons)]
            material.description = description
            material.is_published = True
            material.created_by = created_by
            if not material.pk:
                material.save()
            if not material.file or not raw_storage.exists(material.file.name):
                content = _pdf_content(full_title, description)
                material.file.save(
                    f'demo-cfo-material-{index:02d}.pdf',
                    ContentFile(content),
                    save=False,
                )
                material.file_size = len(content)
                material.mime_type = 'application/pdf'
            material.save()

    def _seed_notices(self, church, polo, turma, author):
        now = timezone.now()
        notices = (
            (
                'Boas-vindas à turma',
                'A turma demonstrativa do CFO está disponível no ambiente local.',
                CFONotice.Audience.GERAL,
                CFONotice.Priority.IMPORTANTE,
                None,
                None,
            ),
            (
                'Encontro no polo',
                'Encontro e orientações gerais para os alunos deste polo.',
                CFONotice.Audience.POLO,
                CFONotice.Priority.NORMAL,
                polo,
                None,
            ),
            (
                'Atividade da turma',
                'A atividade demonstrativa está publicada na área da turma.',
                CFONotice.Audience.TURMA,
                CFONotice.Priority.URGENTE,
                None,
                turma,
            ),
            (
                'Reunião da equipe',
                'Reunião de planejamento para a equipe demonstrativa do CFO.',
                CFONotice.Audience.EQUIPE,
                CFONotice.Priority.NORMAL,
                None,
                None,
            ),
        )
        for index, (title, body, audience, priority, target_polo, target_turma) in enumerate(
            notices,
        ):
            CFONotice.objects.update_or_create(
                church=church,
                title=f'{DEMO_PREFIX} {title}',
                defaults={
                    'author': author,
                    'body': body,
                    'audience': audience,
                    'priority': priority,
                    'polo': target_polo,
                    'turma': target_turma,
                    'is_pinned': index == 2,
                    'published_at': now - timedelta(days=index),
                    'expires_at': now + timedelta(days=60),
                },
            )

    def _seed_certificate_template(self, church):
        template, _ = CFOCertificateTemplate.objects.update_or_create(
            church=church,
            name=f'{DEMO_PREFIX} Certificado Paisagem',
            defaults={
                'orientation': CFOCertificateTemplate.Orientation.LANDSCAPE,
                'fields_layout': {},
                'default_verse': 'Texto demonstrativo de conclusão do CFO.',
                'is_active': True,
            },
        )
        return template

    def _seed_certificates(self, enrollments, template, issued_by):
        created_count = 0
        for enrollment in enrollments:
            existing = enrollment.certificates.filter(
                template=template,
                status=CFOCertificate.Status.EMITIDO,
            ).first()
            if existing is not None:
                course = enrollment.turma.curso
                existing.student_name = enrollment.full_name
                existing.member = None
                existing.cpf = ''
                existing.course_name = course.name
                existing.polo_name = enrollment.turma.polo.name
                existing.workload_hours = course.workload_hours
                existing.attendance_percent = enrollment.attendance_percent
                existing.director_name = (
                    issued_by.name if issued_by else 'Direção demonstrativa do CFO'
                )
                existing.completion_date = timezone.localdate()
                existing.issued_by = issued_by
                existing.save(update_fields=[
                    'student_name',
                    'member',
                    'cpf',
                    'course_name',
                    'polo_name',
                    'workload_hours',
                    'attendance_percent',
                    'director_name',
                    'completion_date',
                    'issued_by',
                ])
                continue
            build_certificate_from_enrollment(
                enrollment,
                template=template,
                director_name=(
                    enrollment.approved_by.name
                    if enrollment.approved_by_id
                    else 'Direção demonstrativa do CFO'
                ),
                completion_date=timezone.localdate(),
                issued_by=issued_by,
            )
            created_count += 1
        return created_count
