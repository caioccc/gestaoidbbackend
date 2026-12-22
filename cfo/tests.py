"""Testes de fumaça do módulo CFO."""

from datetime import date, time
from decimal import Decimal
from io import StringIO

from django.core.management.base import CommandError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.factories import (
    add_membership,
    make_church,
    make_member,
    make_user,
)
from accounts.models import ChurchMembership

from .models import (
    AvaliacaoCFO,
    CFOAttendance,
    CFOCertificate,
    CFOCertificateTemplate,
    CFOEnrollment,
    CFOEnrollmentDocument,
    CFOEnrollmentLink,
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


class CFOTestCase(TestCase):
    def setUp(self):
        self.church = make_church('Sede CFO')
        self.secretaria = make_user(
            'secretaria-cfo@example.invalid', church=self.church,
        )
        add_membership(
            self.secretaria, self.church, ChurchMembership.Role.SECRETARIA
        )
        self.student_user = make_user('aluno-cfo@example.invalid', church=self.church)
        self.student_member = make_member(self.church, 'Aluno Teste')
        self.student_member.user = self.student_user
        self.student_member.save(update_fields=['user'])
        self.client = APIClient()

    def auth(self, user):
        self.client.force_authenticate(user=user)

    def make_turma(self):
        polo = PoloCFO.objects.create(church=self.church, name='Polo Central')
        curso = CursoCFO.objects.create(
            church=self.church, name='Curso Básico', workload_hours=90
        )
        turma = TurmaCFO.objects.create(
            church=self.church,
            polo=polo,
            curso=curso,
            name='Turma 2026',
            start_date=date(2026, 2, 1),
            end_date=date(2026, 12, 1),
            weekdays=[1, 3],
            start_time=time(19, 0),
            end_time=time(21, 0),
            status=TurmaCFO.Status.EM_ANDAMENTO,
        )
        enrollment = CFOEnrollment.objects.create(
            church=self.church,
            turma=turma,
            member=self.student_member,
            full_name=self.student_member.name,
            status=CFOEnrollment.Status.DEFERIDO,
        )
        CFOMembership.objects.create(
            church=self.church,
            user=self.student_user,
            member=self.student_member,
            role=CFOMembership.Role.ALUNO_CFO,
        )
        return polo, curso, turma, enrollment


class CFOAccessTests(CFOTestCase):
    def test_secretaria_has_full_access(self):
        self.auth(self.secretaria)
        response = self.client.get('/api/cfo/dashboard/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['stats'])
        self.assertIn(CFOMembership.Role.DIRETOR_CFO, response.data['roles'])

    def test_student_can_access_dashboard_but_not_create_turma(self):
        self.make_turma()
        self.auth(self.student_user)
        self.assertEqual(self.client.get('/api/cfo/dashboard/').status_code, 200)
        response = self.client.post(
            '/api/cfo/turmas/',
            {'polo': 1, 'curso': 1, 'name': 'Nova', 'weekdays': []},
            format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_student_only_sees_own_enrollment(self):
        _, _, _, enrollment = self.make_turma()
        other = make_member(self.church, 'Outro Aluno')
        CFOEnrollment.objects.create(
            church=self.church,
            turma=enrollment.turma,
            member=other,
            full_name=other.name,
        )
        self.auth(self.student_user)
        response = self.client.get('/api/cfo/matriculas/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], enrollment.id)


class CFOEnrollmentDocumentUploadTests(CFOTestCase):
    def test_create_enrollment_with_document_marks_checklist(self):
        _, _, turma, _ = self.make_turma()
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/matriculas/',
            {
                'turma': turma.id,
                'full_name': 'Aluno com Anexo',
                'phone': '(11) 99999-0000',
                'documents': '{"rg": false}',
                'document_rg': SimpleUploadedFile(
                    'rg.pdf', b'%PDF-1.4 teste', content_type='application/pdf'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        enrollment = CFOEnrollment.objects.get(pk=response.data['id'])
        attachment = enrollment.attachments.get(
            doc_type=CFOEnrollmentDocument.DocType.RG
        )
        self.assertEqual(attachment.original_name, 'rg.pdf')
        self.assertTrue(enrollment.documents['rg'])

    def test_update_enrollment_replaces_document(self):
        _, _, turma, enrollment = self.make_turma()
        CFOEnrollmentDocument.objects.create(
            church=self.church,
            enrollment=enrollment,
            doc_type=CFOEnrollmentDocument.DocType.RG,
            file=SimpleUploadedFile(
                'antigo.pdf', b'%PDF-1.4 antigo', content_type='application/pdf'
            ),
            original_name='antigo.pdf',
            mime_type='application/pdf',
            size=14,
        )
        self.auth(self.secretaria)
        response = self.client.patch(
            f'/api/cfo/matriculas/{enrollment.id}/',
            {
                'document_rg': SimpleUploadedFile(
                    'novo.pdf', b'%PDF-1.4 novo', content_type='application/pdf'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 200, response.data)
        attachment = enrollment.attachments.get(
            doc_type=CFOEnrollmentDocument.DocType.RG
        )
        self.assertEqual(attachment.original_name, 'novo.pdf')
        self.assertEqual(
            enrollment.attachments.filter(
                doc_type=CFOEnrollmentDocument.DocType.RG
            ).count(),
            1,
        )

    def test_create_enrollment_rejects_invalid_document(self):
        _, _, turma, _ = self.make_turma()
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/matriculas/',
            {
                'turma': turma.id,
                'full_name': 'Arquivo Inválido',
                'phone': '(11) 99999-0001',
                'document_rg': SimpleUploadedFile(
                    'rg.txt', b'conteudo', content_type='text/plain'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('document_rg', response.data)


class CFOFilterTests(CFOTestCase):
    def test_enrollment_year_filter(self):
        _, _, turma, enrollment = self.make_turma()
        old = CFOEnrollment.objects.create(
            church=self.church,
            turma=turma,
            full_name='Aluno 2025',
            enrolled_at=date(2025, 5, 10),
        )
        self.auth(self.secretaria)
        response = self.client.get('/api/cfo/matriculas/?year=2025')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], old.id)
        response = self.client.get('/api/cfo/matriculas/?year=2026')
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], enrollment.id)

    def test_lesson_month_year_filter(self):
        _, _, turma, _ = self.make_turma()
        CFOLesson.objects.create(
            church=self.church, turma=turma, title='Fevereiro',
            date=date(2026, 2, 3),
        )
        CFOLesson.objects.create(
            church=self.church, turma=turma, title='Março',
            date=date(2026, 3, 3),
        )
        self.auth(self.secretaria)
        response = self.client.get('/api/cfo/aulas/?year=2026&month=2')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['title'], 'Fevereiro')

    def test_lesson_ordering(self):
        _, _, turma, _ = self.make_turma()
        CFOLesson.objects.create(
            church=self.church, turma=turma, title='Aula A',
            date=date(2026, 2, 3),
        )
        CFOLesson.objects.create(
            church=self.church, turma=turma, title='Aula B',
            date=date(2026, 2, 4),
        )
        self.auth(self.secretaria)
        response = self.client.get('/api/cfo/aulas/?ordering=title_asc')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item['title'] for item in response.data['results']],
            ['Aula A', 'Aula B'],
        )
        response = self.client.get('/api/cfo/aulas/?ordering=date_asc')
        self.assertEqual(
            [item['title'] for item in response.data['results']],
            ['Aula A', 'Aula B'],
        )

    def test_dashboard_year_filter(self):
        self.make_turma()
        self.auth(self.secretaria)
        response = self.client.get('/api/cfo/dashboard/?year=2026')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['year'], 2026)
        self.assertEqual(response.data['stats']['turmas'], 1)
        response = self.client.get('/api/cfo/dashboard/?year=2025')
        self.assertEqual(response.data['stats']['turmas'], 0)

    def test_invalid_cpf_is_rejected(self):
        _, _, turma, _ = self.make_turma()
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/matriculas/',
            {'turma': turma.id, 'full_name': 'CPF Inválido', 'cpf': '111.111.111-11'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('cpf', response.data)


class CFOAcademicTests(CFOTestCase):
    def test_secretaria_creates_academic_structure(self):
        self.auth(self.secretaria)
        polo = self.client.post(
            '/api/cfo/polos/', {'name': 'Polo Norte'}, format='json'
        )
        self.assertEqual(polo.status_code, 201, polo.data)
        curso = self.client.post(
            '/api/cfo/cursos/',
            {'name': 'Educação Cristã', 'level': 'EDUCACAO_CRISTA'},
            format='json',
        )
        self.assertEqual(curso.status_code, 201, curso.data)
        turma = self.client.post(
            '/api/cfo/turmas/',
            {
                'polo': polo.data['id'],
                'curso': curso.data['id'],
                'name': 'Turma A',
                'weekdays': [1, 3],
                'min_attendance_percent': 75,
            },
            format='json',
        )
        self.assertEqual(turma.status_code, 201, turma.data)
        self.assertEqual(turma.data['schedule_label'], 'Ter / Qui')

    def test_invalid_weekday_is_rejected(self):
        self.auth(self.secretaria)
        polo, curso, _, _ = self.make_turma()
        response = self.client.post(
            '/api/cfo/turmas/',
            {
                'polo': polo.id,
                'curso': curso.id,
                'name': 'Turma inválida',
                'weekdays': [9],
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)


class CFOAttendanceTests(CFOTestCase):
    def test_attendance_roster_lists_approved_students(self):
        _, _, turma, enrollment = self.make_turma()
        self.auth(self.secretaria)
        response = self.client.get(f'/api/cfo/aulas/roster/?turma={turma.id}')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data['records']), 1)
        self.assertEqual(response.data['records'][0]['enrollment'], enrollment.id)
        self.assertEqual(response.data['records'][0]['status'], 'PRESENTE')

    def test_attendance_bulk_upsert(self):
        _, _, turma, enrollment = self.make_turma()
        lesson = CFOLesson.objects.create(
            church=self.church,
            turma=turma,
            title='Aula 1',
            date=date(2026, 2, 3),
        )
        self.auth(self.secretaria)
        response = self.client.post(
            f'/api/cfo/aulas/{lesson.id}/attendance/',
            {'records': [{'enrollment': enrollment.id, 'status': 'ATRASO'}]},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['saved'], 1)
        record = CFOAttendance.objects.get(lesson=lesson, enrollment=enrollment)
        self.assertEqual(record.status, CFOAttendance.Status.ATRASO)

        response = self.client.post(
            f'/api/cfo/aulas/{lesson.id}/attendance/',
            {'records': [{'enrollment': enrollment.id, 'status': 'PRESENTE'}]},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            CFOAttendance.objects.filter(lesson=lesson, enrollment=enrollment).count(),
            1,
        )


class CFOAssessmentTestCase(CFOTestCase):
    def create_disciplina(self, curso, name='Bíblia I', workload_hours=60):
        return DisciplinaCFO.objects.create(
            church=self.church,
            curso=curso,
            name=name,
            workload_hours=workload_hours,
        )

    def create_professor(self, email, scope_turma=None):
        user = make_user(email, church=self.church)
        membership = CFOMembership.objects.create(
            church=self.church,
            user=user,
            role=CFOMembership.Role.PROFESSOR_CFO,
        )
        if scope_turma is not None:
            membership.scope_turmas.add(scope_turma)
        return user, membership

    def create_offering(
        self, turma, disciplina, professor=None,
        calculation_method=TurmaDisciplinaCFO.CalculationMethod.MEDIA_SIMPLES,
        passing_grade='6.00',
    ):
        return TurmaDisciplinaCFO.objects.create(
            church=self.church,
            turma=turma,
            disciplina=disciplina,
            professor=professor,
            calculation_method=calculation_method,
            passing_grade=Decimal(passing_grade),
        )

    def create_assessment(
        self, offering, title='Prova 1', weight='1.00', published=False,
        assessment_type=AvaliacaoCFO.Type.PROVA,
    ):
        return AvaliacaoCFO.objects.create(
            church=self.church,
            turma_disciplina=offering,
            title=title,
            type=assessment_type,
            date=date(2026, 3, 10),
            weight=Decimal(weight),
            is_published=published,
        )

    def create_grade(self, assessment, enrollment, value):
        return NotaCFO.objects.create(
            church=self.church,
            avaliacao=assessment,
            enrollment=enrollment,
            value=Decimal(value),
        )


class CFOAssessmentSetupTests(CFOAssessmentTestCase):
    def test_sync_command_dry_run_does_not_report_repairable_membership_as_missing(self):
        member = make_member(self.church, 'Professor Vinculado')
        user = make_user('professor-vinculado@example.invalid', church=self.church)
        member.user = user
        member.save(update_fields=['user'])
        CFOMembership.objects.create(
            church=self.church,
            member=member,
            role=CFOMembership.Role.PROFESSOR_CFO,
        )
        output = StringIO()

        call_command('sync_cfo_membership_users', dry_run=True, stdout=output)

        self.assertIn(
            'Seriam corrigidos: 1. Pendentes sem usuário (equipe): 0.',
            output.getvalue(),
        )

    def test_manager_creates_discipline_and_offering(self):
        _, curso, turma, _ = self.make_turma()
        teacher, membership = self.create_professor('professor-setup@example.invalid')
        self.auth(self.secretaria)
        disciplina = self.client.post(
            '/api/cfo/disciplinas/',
            {
                'curso': curso.id,
                'name': 'Hermenêutica',
                'workload_hours': 45,
            },
            format='json',
        )
        self.assertEqual(disciplina.status_code, 201, disciplina.data)
        response = self.client.post(
            '/api/cfo/ofertas/',
            {
                'turma': turma.id,
                'disciplina': disciplina.data['id'],
                'professor': membership.id,
                'calculation_method': 'MEDIA_PONDERADA',
                'passing_grade': '7.00',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['disciplina_name'], 'Hermenêutica')
        self.assertEqual(response.data['professor_name'], teacher.name)
        self.assertEqual(response.data['assessment_count'], 0)

    def test_linking_member_user_updates_existing_cfo_professor_for_offering(self):
        _, curso, turma, _ = self.make_turma()
        disciplina = self.create_disciplina(curso)
        member = make_member(self.church, 'Professor Vinculado')
        membership = CFOMembership.objects.create(
            church=self.church,
            member=member,
            role=CFOMembership.Role.PROFESSOR_CFO,
        )
        user = make_user('professor-vinculado@example.invalid', church=self.church)
        member.user = user
        member.save(update_fields=['user'])
        self.auth(self.secretaria)

        response = self.client.post(
            '/api/cfo/ofertas/',
            {
                'turma': turma.id,
                'disciplina': disciplina.id,
                'professor': membership.id,
                'calculation_method': 'MEDIA_SIMPLES',
                'passing_grade': 6,
                'is_active': True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        membership.refresh_from_db()
        self.assertEqual(membership.user_id, user.id)

    def test_offering_rejects_discipline_from_other_course(self):
        _, curso, turma, _ = self.make_turma()
        other_curso = CursoCFO.objects.create(church=self.church, name='Outro Curso')
        disciplina = self.create_disciplina(other_curso, 'História')
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/ofertas/',
            {'turma': turma.id, 'disciplina': disciplina.id},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('disciplina', response.data)

    def test_duplicate_discipline_name_same_course_rejected(self):
        _, curso, _, _ = self.make_turma()
        self.create_disciplina(curso, 'Doutrina')
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/disciplinas/',
            {'curso': curso.id, 'name': 'doutrina'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.data)

    def test_professor_cannot_create_offering(self):
        _, curso, turma, _ = self.make_turma()
        teacher, _ = self.create_professor('professor-criacao@example.invalid')
        disciplina = self.create_disciplina(curso)
        self.auth(teacher)
        response = self.client.post(
            '/api/cfo/ofertas/',
            {'turma': turma.id, 'disciplina': disciplina.id},
            format='json',
        )
        self.assertEqual(response.status_code, 403)


class CFOAssessmentCalculationTests(CFOAssessmentTestCase):
    def test_simple_average_ignores_assessments_without_grades(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        first = self.create_assessment(offering, 'Prova 1')
        self.create_assessment(offering, 'Prova 2')
        self.create_grade(first, enrollment, '8.00')
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        item = response.data['disciplines'][0]
        self.assertEqual(float(item['average']), 8.0)
        self.assertTrue(item['has_pending_assessments'])
        self.assertEqual(item['graded_count'], 1)

    def test_weighted_average_uses_weights_of_graded_assessments(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(
            turma,
            disciplina,
            calculation_method=TurmaDisciplinaCFO.CalculationMethod.MEDIA_PONDERADA,
        )
        first = self.create_assessment(offering, 'Prova', weight='2.00')
        second = self.create_assessment(offering, 'Trabalho', weight='1.00')
        self.create_grade(first, enrollment, '6.00')
        self.create_grade(second, enrollment, '9.00')
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(float(response.data['disciplines'][0]['average']), 7.0)

    def test_explicit_zero_is_not_treated_as_missing(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        first = self.create_assessment(offering, 'Prova 1')
        second = self.create_assessment(offering, 'Prova 2')
        self.create_grade(first, enrollment, '0.00')
        self.create_grade(second, enrollment, '8.00')
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(float(response.data['disciplines'][0]['average']), 4.0)

    def test_cra_is_weighted_by_discipline_workload(self):
        _, curso, turma, enrollment = self.make_turma()
        first_disciplina = self.create_disciplina(curso, 'Bíblia', 60)
        second_disciplina = self.create_disciplina(curso, 'Missões', 30)
        first_offering = self.create_offering(turma, first_disciplina)
        second_offering = self.create_offering(turma, second_disciplina)
        first_assessment = self.create_assessment(first_offering, 'Prova Bíblia')
        second_assessment = self.create_assessment(second_offering, 'Prova Missões')
        self.create_grade(first_assessment, enrollment, '8.00')
        self.create_grade(second_assessment, enrollment, '6.00')
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(float(response.data['summary']['cra']), 7.33)
        self.assertEqual(response.data['summary']['disciplines_with_grades'], 2)
        self.assertEqual(response.data['summary']['pending_disciplines'], 0)


class CFOGradeEntryTests(CFOAssessmentTestCase):
    def test_grade_roster_and_bulk_upsert(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        assessment = self.create_assessment(offering)
        self.auth(self.secretaria)
        response = self.client.get(f'/api/cfo/avaliacoes/{assessment.id}/notas/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data['records']), 1)
        self.assertIsNone(response.data['records'][0]['value'])

        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/notas/',
            {'records': [{'enrollment': enrollment.id, 'value': '0'}]},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['saved'], 1)
        nota = NotaCFO.objects.get(avaliacao=assessment, enrollment=enrollment)
        self.assertEqual(nota.value, Decimal('0.00'))

        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/notas/',
            {'records': [{'enrollment': enrollment.id, 'value': '9.50'}]},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            NotaCFO.objects.filter(
                avaliacao=assessment, enrollment=enrollment
            ).count(),
            1,
        )
        nota.refresh_from_db()
        self.assertEqual(nota.value, Decimal('9.50'))

        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/notas/',
            {'records': [{'enrollment': enrollment.id, 'value': ''}]},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(
            NotaCFO.objects.filter(
                avaliacao=assessment, enrollment=enrollment
            ).exists()
        )

    def test_invalid_grade_is_rejected(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        assessment = self.create_assessment(offering)
        self.auth(self.secretaria)
        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/notas/',
            {'records': [{'enrollment': enrollment.id, 'value': '10.01'}]},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(NotaCFO.objects.filter(avaliacao=assessment).exists())

    def test_professor_can_grade_own_offering_only(self):
        _, curso, turma, enrollment = self.make_turma()
        teacher, membership = self.create_professor(
            'professor-notas@example.invalid'
        )
        other_teacher, _ = self.create_professor(
            'professor-outro@example.invalid'
        )
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina, professor=membership)
        assessment = self.create_assessment(offering)
        self.auth(teacher)
        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/notas/',
            {'records': [{'enrollment': enrollment.id, 'value': '8'}]},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.auth(other_teacher)
        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/notas/',
            {'records': [{'enrollment': enrollment.id, 'value': '7'}]},
            format='json',
        )
        self.assertIn(response.status_code, (403, 404))

    def test_professor_can_configure_own_offering(self):
        _, curso, turma, _ = self.make_turma()
        teacher, membership = self.create_professor(
            'professor-config@example.invalid'
        )
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina, professor=membership)
        self.auth(teacher)
        response = self.client.post(
            f'/api/cfo/ofertas/{offering.id}/config/',
            {'calculation_method': 'MEDIA_PONDERADA', 'passing_grade': '7.50'},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        offering.refresh_from_db()
        self.assertEqual(
            offering.calculation_method,
            TurmaDisciplinaCFO.CalculationMethod.MEDIA_PONDERADA,
        )
        self.assertEqual(offering.passing_grade, Decimal('7.50'))


class CFOAssessmentPublicationTests(CFOAssessmentTestCase):
    def test_publish_and_unpublish_toggle_timestamp(self):
        _, curso, turma, _ = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        assessment = self.create_assessment(offering)
        self.auth(self.secretaria)
        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/publish/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        assessment.refresh_from_db()
        self.assertTrue(assessment.is_published)
        self.assertIsNotNone(assessment.published_at)
        response = self.client.post(
            f'/api/cfo/avaliacoes/{assessment.id}/unpublish/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        assessment.refresh_from_db()
        self.assertFalse(assessment.is_published)
        self.assertIsNone(assessment.published_at)

    def test_student_bulletin_only_uses_published_assessments(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        published = self.create_assessment(offering, 'Publicada', published=True)
        hidden = self.create_assessment(offering, 'Oculta')
        self.create_grade(published, enrollment, '8.00')
        self.create_grade(hidden, enrollment, '2.00')
        self.auth(self.student_user)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        item = response.data['disciplines'][0]
        self.assertEqual(float(item['average']), 8.0)
        self.assertEqual(len(item['assessments']), 1)
        self.assertEqual(item['assessments'][0]['title'], 'Publicada')

        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        item = response.data['disciplines'][0]
        self.assertEqual(float(item['average']), 5.0)
        self.assertEqual(len(item['assessments']), 2)


class CFOBulletinTests(CFOAssessmentTestCase):
    def test_pending_discipline_has_no_average_and_is_ignored_in_cra(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        self.create_assessment(offering)
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data['summary']['cra'])
        self.assertEqual(response.data['summary']['pending_disciplines'], 1)
        self.assertEqual(response.data['disciplines'][0]['status'], 'EM_ANDAMENTO')

    def test_approved_and_failed_status_use_passing_grade(self):
        _, curso, turma, enrollment = self.make_turma()
        approved_disciplina = self.create_disciplina(curso, 'Aprovada', 60)
        failed_disciplina = self.create_disciplina(curso, 'Reprovada', 60)
        approved_offering = self.create_offering(turma, approved_disciplina)
        failed_offering = self.create_offering(
            turma, failed_disciplina, passing_grade='7.00'
        )
        approved_assessment = self.create_assessment(
            approved_offering, 'Prova Aprovada'
        )
        failed_assessment = self.create_assessment(
            failed_offering, 'Prova Reprovada'
        )
        self.create_grade(approved_assessment, enrollment, '6.00')
        self.create_grade(failed_assessment, enrollment, '6.50')
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)
        statuses = {
            item['disciplina_name']: item['status']
            for item in response.data['disciplines']
        }
        self.assertEqual(statuses['Aprovada'], 'APROVADO')
        self.assertEqual(statuses['Reprovada'], 'REPROVADO')

    def test_student_cannot_view_another_students_bulletin(self):
        _, curso, turma, _ = self.make_turma()
        other = make_member(self.church, 'Aluno Sem Acesso')
        other_enrollment = CFOEnrollment.objects.create(
            church=self.church,
            turma=turma,
            member=other,
            full_name=other.name,
            status=CFOEnrollment.Status.DEFERIDO,
        )
        self.auth(self.student_user)
        response = self.client.get(
            f'/api/cfo/matriculas/{other_enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 404)

    def test_assigned_professor_can_view_bulletin_even_without_turma_scope(self):
        _, curso, turma, enrollment = self.make_turma()
        teacher, membership = self.create_professor(
            'professor-boletim@example.invalid'
        )
        disciplina = self.create_disciplina(curso)
        self.create_offering(turma, disciplina, professor=membership)
        self.auth(teacher)
        response = self.client.get(
            f'/api/cfo/matriculas/{enrollment.id}/boletim/'
        )
        self.assertEqual(response.status_code, 200, response.data)


class CFOAssessmentIntegrityTests(CFOAssessmentTestCase):
    def test_cannot_delete_assessment_with_grades(self):
        _, curso, turma, enrollment = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        assessment = self.create_assessment(offering)
        self.create_grade(assessment, enrollment, '8.00')
        self.auth(self.secretaria)
        response = self.client.delete(
            f'/api/cfo/avaliacoes/{assessment.id}/'
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(AvaliacaoCFO.objects.filter(pk=assessment.pk).exists())

    def test_cannot_delete_offering_with_assessments(self):
        _, curso, turma, _ = self.make_turma()
        disciplina = self.create_disciplina(curso)
        offering = self.create_offering(turma, disciplina)
        self.create_assessment(offering)
        self.auth(self.secretaria)
        response = self.client.delete(f'/api/cfo/ofertas/{offering.id}/')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(
            TurmaDisciplinaCFO.objects.filter(pk=offering.pk).exists()
        )


class CFOStudentReportTests(CFOTestCase):
    def test_student_report_summarizes_attendance_and_certificates(self):
        _, _, turma, enrollment = self.make_turma()
        lessons = [
            CFOLesson.objects.create(
                church=self.church, turma=turma, title=f'Aula {index}',
                date=date(2026, 2, index),
            )
            for index in range(1, 6)
        ]
        CFOLesson.objects.create(
            church=self.church, turma=turma, title='Cancelada',
            date=date(2026, 2, 6), is_cancelled=True,
        )
        CFOAttendance.objects.create(
            lesson=lessons[0], enrollment=enrollment,
            status=CFOAttendance.Status.PRESENTE,
        )
        CFOAttendance.objects.create(
            lesson=lessons[1], enrollment=enrollment,
            status=CFOAttendance.Status.ATRASO,
        )
        CFOAttendance.objects.create(
            lesson=lessons[3], enrollment=enrollment,
            status=CFOAttendance.Status.FALTA,
        )
        CFOCertificate.objects.create(
            church=self.church,
            enrollment=enrollment,
            student_name=enrollment.full_name,
            course_name=turma.curso.name,
            completion_date=date(2026, 12, 1),
        )
        self.auth(self.secretaria)
        response = self.client.get(f'/api/cfo/relatorios/alunos/{enrollment.id}/')
        self.assertEqual(response.status_code, 200, response.data)
        summary = response.data['report']['summary']
        self.assertEqual(summary['total_lessons'], 5)
        self.assertEqual(summary['presence_count'], 1)
        self.assertEqual(summary['late_count'], 1)
        self.assertEqual(summary['absence_count'], 1)
        self.assertEqual(summary['unrecorded_count'], 2)
        self.assertEqual(summary['attendance_percent'], 40.0)
        self.assertTrue(summary['is_below_minimum'])
        self.assertEqual(len(response.data['report']['lessons']), 5)
        self.assertEqual(len(response.data['certificates']), 1)

    def test_student_report_requires_staff_scope(self):
        _, _, turma, enrollment = self.make_turma()
        teacher = make_user('professor-cfo@example.invalid', church=self.church)
        membership = CFOMembership.objects.create(
            church=self.church,
            user=teacher,
            role=CFOMembership.Role.PROFESSOR_CFO,
        )
        self.auth(teacher)
        response = self.client.get(f'/api/cfo/relatorios/alunos/{enrollment.id}/')
        self.assertEqual(response.status_code, 403)
        membership.scope_turmas.add(turma)
        response = self.client.get(f'/api/cfo/relatorios/alunos/{enrollment.id}/')
        self.assertEqual(response.status_code, 200, response.data)

    def test_student_report_pdf(self):
        _, _, _, enrollment = self.make_turma()
        self.auth(self.secretaria)
        response = self.client.get(
            f'/api/cfo/relatorios/alunos/{enrollment.id}/pdf/'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')


class CFOMembershipValidationTests(CFOTestCase):
    def test_staff_membership_requires_linked_user_account(self):
        member = make_member(self.church, 'Professor Sem Conta')
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/equipe/',
            {
                'member': member.id,
                'role': CFOMembership.Role.PROFESSOR_CFO,
                'scope_polos': [],
                'scope_turmas': [],
                'is_active': True,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('member', response.data)

    def test_staff_membership_autofills_user_from_member(self):
        member = make_member(self.church, 'Professora Com Conta')
        user = make_user('professora-cfo@example.invalid', church=self.church)
        member.user = user
        member.save(update_fields=['user'])
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/equipe/',
            {
                'member': member.id,
                'role': CFOMembership.Role.PROFESSOR_CFO,
                'scope_polos': [],
                'scope_turmas': [],
                'is_active': True,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        membership = CFOMembership.objects.get(pk=response.data['id'])
        self.assertEqual(membership.user_id, user.id)
        self.assertEqual(membership.member_id, member.id)


class CFOMaterialTests(CFOTestCase):
    def test_only_pdf_is_accepted(self):
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/materiais/',
            {
                'title': 'Apostila',
                'file': SimpleUploadedFile(
                    'apostila.txt', b'conteudo', content_type='text/plain'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)

    def test_pdf_material_is_created(self):
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/materiais/',
            {
                'title': 'Apostila',
                'file': SimpleUploadedFile(
                    'apostila.pdf', b'%PDF-1.4 teste', content_type='application/pdf'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['file_url'])


class CFOCertificateTests(CFOTestCase):
    def test_issue_and_validate_certificate(self):
        _, _, _, enrollment = self.make_turma()
        self.auth(self.secretaria)
        response = self.client.post(
            '/api/cfo/certificados/',
            {
                'enrollment': enrollment.id,
                'director_name': 'Pr. Exemplo',
                'completion_date': '2026-12-01',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        code = response.data['validation_code']
        certificate = CFOCertificate.objects.get(validation_code=code)
        self.assertEqual(certificate.student_name, enrollment.full_name)

        self.client.force_authenticate(user=None)
        public = self.client.get(f'/api/cfo/certificados/validar/{code}/')
        self.assertEqual(public.status_code, 200)
        self.assertEqual(public.data['student_name'], enrollment.full_name)
        self.assertTrue(public.data['is_valid'])

    def test_duplicate_certificate_is_blocked(self):
        _, _, _, enrollment = self.make_turma()
        self.auth(self.secretaria)
        payload = {'enrollment': enrollment.id}
        self.assertEqual(
            self.client.post('/api/cfo/certificados/', payload, format='json').status_code,
            201,
        )
        response = self.client.post('/api/cfo/certificados/', payload, format='json')
        self.assertEqual(response.status_code, 400)

class CFOPublicEnrollmentTests(CFOTestCase):
    def setUp(self):
        super().setUp()
        _, _, self.turma, _ = self.make_turma()
        self.turma.status = TurmaCFO.Status.ABERTA
        self.turma.save(update_fields=['status'])
        self.link = CFOEnrollmentLink.for_church(self.church)
        self.url = f'/api/cfo/public/requerimento/{self.link.token}/'

    def test_link_endpoint_is_fixed_and_staff_only(self):
        self.auth(self.secretaria)
        first = self.client.get('/api/cfo/matriculas/public-link/')
        second = self.client.get('/api/cfo/matriculas/public-link/')
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(first.data['token'], second.data['token'])
        self.assertEqual(
            first.data['url'], f'/cfo/requerimento/{self.link.token}'
        )

        self.auth(self.student_user)
        blocked = self.client.get('/api/cfo/matriculas/public-link/')
        self.assertEqual(blocked.status_code, 403)

    def test_public_metadata_lists_only_open_turmas(self):
        closed = TurmaCFO.objects.create(
            church=self.church,
            polo=self.turma.polo,
            curso=self.turma.curso,
            name='Turma fechada',
            status=TurmaCFO.Status.EM_ANDAMENTO,
        )
        self.client.force_authenticate(user=None)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.data)
        ids = [item['id'] for item in response.data['turmas']]
        self.assertIn(self.turma.id, ids)
        self.assertNotIn(closed.id, ids)
        self.assertIn('rg', response.data['documents'])
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_public_enrollment_without_documents(self):
        response = self.client.post(
            self.url,
            {
                'turma': self.turma.id,
                'full_name': 'Candidato Público',
                'phone': '(11) 99999-9999',
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        enrollment = CFOEnrollment.objects.get(pk=response.data['id'])
        self.assertEqual(enrollment.status, CFOEnrollment.Status.PENDENTE)
        self.assertIsNone(enrollment.member)
        self.assertEqual(enrollment.church_id, self.church.id)
        self.assertEqual(enrollment.documents, {})
        self.assertFalse(enrollment.attachments.exists())

    def test_public_enrollment_allows_duplicate_submissions(self):
        payload = {
            'turma': self.turma.id,
            'full_name': 'Candidato Duplicado',
            'phone': '(11) 98888-7777',
        }
        first = self.client.post(self.url, payload, format='multipart')
        second = self.client.post(self.url, payload, format='multipart')
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(
            CFOEnrollment.objects.filter(
                church=self.church, full_name='Candidato Duplicado'
            ).count(),
            2,
        )

    def test_public_enrollment_with_document(self):
        response = self.client.post(
            self.url,
            {
                'turma': self.turma.id,
                'full_name': 'Candidato com Documento',
                'phone': '(11) 98888-8888',
                'document_rg': SimpleUploadedFile(
                    'rg.pdf', b'%PDF-1.4 teste', content_type='application/pdf'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        enrollment = CFOEnrollment.objects.get(pk=response.data['id'])
        attachment = enrollment.attachments.get(doc_type=CFOEnrollmentDocument.DocType.RG)
        self.assertEqual(attachment.original_name, 'rg.pdf')
        self.assertEqual(attachment.mime_type, 'application/pdf')
        self.assertTrue(enrollment.documents['rg'])

    def test_public_enrollment_accepts_all_candidate_fields(self):
        response = self.client.post(
            self.url,
            {
                'turma': self.turma.id,
                'full_name': 'Candidato Completo',
                'phone': '(11) 98888-1111',
                'cpf': '529.982.247-25',
                'rg': '12.345.678-9',
                'birth_date': '1990-01-02',
                'marital_status': 'casado',
                'education_level': 'superior',
                'profession': 'Professor',
                'email': 'candidato@example.invalid',
                'father_name': 'Pai do Candidato',
                'mother_name': 'Mãe do Candidato',
                'born_in_city': 'São Paulo',
                'born_in_state': 'SP',
                'cep': '01001-000',
                'street': 'Praça da Sé',
                'number': '1',
                'neighborhood': 'Sé',
                'city': 'São Paulo',
                'state': 'SP',
                'conversion_date': '2010-03-04',
                'baptism_date': '2010-04-05',
                'holy_spirit_baptism': 'true',
                'previous_cfo': 'true',
                'previous_cfo_course': 'CFO Básico',
                'church_roles': 'Diácono',
                'ministry': 'Ensino',
                'testimony': 'Testemunho do candidato',
                'notes': 'Observações do candidato',
                'document_rg': SimpleUploadedFile(
                    'rg.pdf', b'%PDF-1.4 completo', content_type='application/pdf'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        enrollment = CFOEnrollment.objects.get(pk=response.data['id'])
        self.assertEqual(enrollment.rg, '12.345.678-9')
        self.assertEqual(enrollment.birth_date, date(1990, 1, 2))
        self.assertEqual(enrollment.father_name, 'Pai do Candidato')
        self.assertEqual(enrollment.mother_name, 'Mãe do Candidato')
        self.assertEqual(enrollment.born_in_city, 'São Paulo')
        self.assertEqual(enrollment.born_in_state, 'SP')
        self.assertEqual(enrollment.cep, '01001-000')
        self.assertEqual(enrollment.street, 'Praça da Sé')
        self.assertEqual(enrollment.conversion_date, date(2010, 3, 4))
        self.assertEqual(enrollment.baptism_date, date(2010, 4, 5))
        self.assertTrue(enrollment.holy_spirit_baptism)
        self.assertTrue(enrollment.previous_cfo)
        self.assertEqual(enrollment.previous_cfo_course, 'CFO Básico')
        self.assertTrue(enrollment.documents['rg'])
        self.assertTrue(enrollment.attachments.exists())

    def test_public_enrollment_requires_phone(self):
        response = self.client.post(
            self.url,
            {'turma': self.turma.id, 'full_name': 'Sem Telefone'},
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('phone', response.data)

    def test_public_enrollment_rejects_closed_or_foreign_turma(self):
        self.turma.status = TurmaCFO.Status.EM_ANDAMENTO
        self.turma.save(update_fields=['status'])
        response = self.client.post(
            self.url,
            {
                'turma': self.turma.id,
                'full_name': 'Turma Fechada',
                'phone': '(11) 97777-7777',
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('turma', response.data)

        other_church = make_church('Outra CFO')
        polo = PoloCFO.objects.create(church=other_church, name='Polo Externo')
        curso = CursoCFO.objects.create(church=other_church, name='Curso Externo')
        foreign = TurmaCFO.objects.create(
            church=other_church,
            polo=polo,
            curso=curso,
            name='Turma Externa',
            status=TurmaCFO.Status.ABERTA,
        )
        response = self.client.post(
            self.url,
            {
                'turma': foreign.id,
                'full_name': 'Turma Externa',
                'phone': '(11) 96666-6666',
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('turma', response.data)

    def test_public_enrollment_rejects_invalid_document(self):
        response = self.client.post(
            self.url,
            {
                'turma': self.turma.id,
                'full_name': 'Arquivo Inválido',
                'phone': '(11) 95555-5555',
                'document_rg': SimpleUploadedFile(
                    'rg.txt', b'conteudo', content_type='text/plain'
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('document_rg', response.data)

    def test_public_enrollment_rejects_oversized_document(self):
        response = self.client.post(
            self.url,
            {
                'turma': self.turma.id,
                'full_name': 'Arquivo Grande',
                'phone': '(11) 94444-4444',
                'document_rg': SimpleUploadedFile(
                    'rg.pdf',
                    b'x' * (10 * 1024 * 1024 + 1),
                    content_type='application/pdf',
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('document_rg', response.data)

    def test_attachment_download_is_staff_only(self):
        enrollment = CFOEnrollment.objects.create(
            church=self.church,
            turma=self.turma,
            full_name='Candidato Download',
            phone='(11) 93333-3333',
        )
        attachment = CFOEnrollmentDocument.objects.create(
            church=self.church,
            enrollment=enrollment,
            doc_type=CFOEnrollmentDocument.DocType.RG,
            file=SimpleUploadedFile(
                'rg.pdf', b'%PDF-1.4 teste', content_type='application/pdf'
            ),
            original_name='rg.pdf',
            mime_type='application/pdf',
            size=14,
        )
        url = (
            f'/api/cfo/matriculas/{enrollment.id}/attachments/'
            f'{attachment.id}/download/'
        )
        self.auth(self.secretaria)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])

        self.auth(self.student_user)
        blocked = self.client.get(url)
        self.assertIn(blocked.status_code, (403, 404))


class CFOSeedDemoCommandTests(CFOTestCase):
    def setUp(self):
        super().setUp()
        self.seed_users = [
            make_user(
                'pastor-seed@example.invalid',
                church=self.church,
                name='Pastor Seed',
            ),
            make_user(
                'professor-seed-1@example.invalid',
                church=self.church,
                name='Professor Seed 1',
            ),
            make_user(
                'professor-seed-2@example.invalid',
                church=self.church,
                name='Professor Seed 2',
            ),
        ]
        add_membership(
            self.seed_users[0], self.church, ChurchMembership.Role.PASTOR,
        )
        for user in self.seed_users[1:]:
            add_membership(
                user, self.church, ChurchMembership.Role.PROFESSOR_CFO,
            )
        self.addCleanup(self._delete_seed_materials)

    def _delete_seed_materials(self):
        for material in CFOMaterial.objects.filter(
            church=self.church,
            title__startswith='[DEMO CFO]',
        ):
            if material.file:
                material.file.delete(save=False)

    @override_settings(DEBUG=True)
    def test_seed_creates_complete_demo_and_is_idempotent(self):
        call_command(
            'seed_cfo_demo',
            church_id=self.church.pk,
            stdout=StringIO(),
        )
        polo = PoloCFO.objects.get(
            church=self.church,
            name='[DEMO CFO] Polo Local',
        )
        turma = TurmaCFO.objects.get(
            church=self.church,
            name='[DEMO CFO] Turma 2026-2027',
        )

        self.assertEqual(
            CursoCFO.objects.filter(
                church=self.church,
                name__startswith='[DEMO CFO]',
            ).count(),
            3,
        )
        self.assertEqual(
            DisciplinaCFO.objects.filter(
                church=self.church,
                name__startswith='[DEMO CFO]',
            ).count(),
            11,
        )
        self.assertEqual(
            CFOEnrollment.objects.filter(church=self.church, turma=turma).count(),
            40,
        )
        demo_enrollments = list(
            CFOEnrollment.objects.filter(church=self.church, turma=turma)
        )
        self.assertTrue(all(enrollment.member_id is None for enrollment in demo_enrollments))
        self.assertTrue(
            all(not enrollment.phone and not enrollment.email for enrollment in demo_enrollments)
        )
        self.assertTrue(
            all(enrollment.full_name.startswith('[DEMO CFO]') for enrollment in demo_enrollments)
        )
        self.assertEqual(
            TurmaDisciplinaCFO.objects.filter(turma=turma).count(),
            5,
        )
        self.assertEqual(
            CFOLesson.objects.filter(church=self.church, turma=turma).count(),
            8,
        )
        self.assertEqual(
            CFOAttendance.objects.filter(lesson__turma=turma).count(),
            8 * 40,
        )
        self.assertEqual(
            AvaliacaoCFO.objects.filter(church=self.church).count(),
            5 * 2,
        )
        self.assertEqual(
            NotaCFO.objects.filter(avaliacao__church=self.church).count(),
            5 * 2 * 40,
        )
        self.assertEqual(
            CFOMaterial.objects.filter(church=self.church).count(),
            4,
        )
        self.assertEqual(
            CFONotice.objects.filter(church=self.church).count(),
            4,
        )
        self.assertEqual(
            CFOCertificateTemplate.objects.filter(church=self.church).count(),
            1,
        )
        self.assertEqual(
            CFOCertificate.objects.filter(
                church=self.church,
                enrollment__turma=turma,
            ).count(),
            4,
        )
        self.assertTrue(
            all(
                certificate.student_name.startswith('[DEMO CFO]')
                and certificate.member_id is None
                and not certificate.cpf
                for certificate in CFOCertificate.objects.filter(
                    church=self.church,
                    enrollment__turma=turma,
                )
            )
        )
        self.assertEqual(
            CFOMembership.objects.filter(
                church=self.church,
                role__in=[
                    CFOMembership.Role.DIRETOR_CFO,
                    CFOMembership.Role.LIDER_CFO,
                    CFOMembership.Role.PROFESSOR_CFO,
                ],
            ).count(),
            4,
        )
        self.assertEqual(
            CFOMembership.objects.filter(
                church=self.church,
                role__in=[
                    CFOMembership.Role.DIRETOR_CFO,
                    CFOMembership.Role.LIDER_CFO,
                    CFOMembership.Role.PROFESSOR_CFO,
                ],
                scope_turmas=turma,
            ).count(),
            4,
        )
        self.assertTrue(
            all(
                material.file
                and material.file.storage.exists(material.file.name)
                for material in CFOMaterial.objects.filter(church=self.church)
            )
        )
        self.assertEqual(polo.turmas.filter(pk=turma.pk).count(), 1)

        call_command(
            'seed_cfo_demo',
            church_id=self.church.pk,
            stdout=StringIO(),
        )
        self.assertEqual(
            CFOEnrollment.objects.filter(church=self.church, turma=turma).count(),
            40,
        )
        self.assertEqual(
            CFOLesson.objects.filter(church=self.church, turma=turma).count(),
            8,
        )
        self.assertEqual(
            CFOAttendance.objects.filter(lesson__turma=turma).count(),
            8 * 40,
        )
        self.assertEqual(
            CFOCertificate.objects.filter(
                church=self.church,
                enrollment__turma=turma,
            ).count(),
            4,
        )
        self.assertEqual(
            CFOMaterial.objects.filter(church=self.church).count(),
            4,
        )

    @override_settings(DEBUG=False)
    def test_seed_refuses_non_debug_environment(self):
        with self.assertRaises(CommandError):
            call_command(
                'seed_cfo_demo',
                church_id=self.church.pk,
                stdout=StringIO(),
            )
        self.assertFalse(
            PoloCFO.objects.filter(
                church=self.church,
                name='[DEMO CFO] Polo Local',
            ).exists()
        )
