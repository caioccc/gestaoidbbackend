"""Regras de negócio e relatórios do CFO."""

from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO

from django.db.models import Avg, Count, Q
from django.template.loader import render_to_string
from django.utils import timezone

from .models import (
    AvaliacaoCFO,
    CFOAttendance,
    CFOCertificate,
    CFOEnrollment,
    CFOLesson,
    CFOMaterial,
    CFONotice,
    NotaCFO,
    PoloCFO,
    TurmaCFO,
    TurmaDisciplinaCFO,
)

_MONTH_PT = [
    '', 'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho',
    'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
]


def _turma_scope(qs, turma_ids):
    if turma_ids is None:
        return qs
    lookup = 'pk__in' if qs.model is TurmaCFO else 'turma_id__in'
    return qs.filter(**{lookup: turma_ids})


def _filter_turmas_by_year(qs, year):
    if year is None:
        return qs
    return qs.filter(
        Q(start_date__year=year)
        | Q(end_date__year=year)
        | Q(start_date__isnull=True, created_at__year=year)
    ).distinct()


def dashboard_stats(church, turma_ids=None, year=None):
    turmas = _filter_turmas_by_year(
        _turma_scope(TurmaCFO.objects.filter(church=church), turma_ids), year
    )
    enrollments = CFOEnrollment.objects.filter(church=church)
    if turma_ids is not None:
        enrollments = enrollments.filter(turma_id__in=turma_ids)
    if year is not None:
        enrollments = enrollments.filter(turma__in=turmas)
    lessons = CFOLesson.objects.filter(church=church)
    if turma_ids is not None:
        lessons = lessons.filter(turma_id__in=turma_ids)
    if year is not None:
        lessons = lessons.filter(turma__in=turmas)
    materials = CFOMaterial.objects.filter(church=church)
    notices = CFONotice.objects.filter(church=church)
    certificates = CFOCertificate.objects.filter(
        church=church, status=CFOCertificate.Status.EMITIDO
    )
    if year is not None:
        materials = materials.filter(created_at__year=year)
        notices = notices.filter(published_at__year=year)
        certificates = certificates.filter(issued_at__year=year)
    today = timezone.localdate()
    return {
        'turmas': turmas.count(),
        'turmas_abertas': turmas.filter(
            status__in=[
                TurmaCFO.Status.ABERTA,
                TurmaCFO.Status.EM_ANDAMENTO,
            ]
        ).count(),
        'polos': PoloCFO.objects.filter(church=church, is_active=True).count(),
        'alunos': enrollments.filter(
            status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO]
        ).count(),
        'matriculas_pendentes': enrollments.filter(
            status=CFOEnrollment.Status.PENDENTE
        ).count(),
        'aulas': lessons.count(),
        'proximas_aulas': lessons.filter(
            date__gte=today, is_cancelled=False
        ).count(),
        'materiais': materials.count(),
        'avisos': notices.filter(
            Q(expires_at__isnull=True) | Q(expires_at__gte=timezone.now())
        ).count(),
        'certificados': certificates.count(),
    }


def _consecutive_absences(enrollment, lessons):
    """Maior sequência atual de faltas (não justificadas) nas últimas aulas."""
    records = {
        item.lesson_id: item.status
        for item in CFOAttendance.objects.filter(enrollment=enrollment)
    }
    streak = 0
    best = 0
    for lesson in lessons:
        status = records.get(lesson.id)
        if status == CFOAttendance.Status.FALTA:
            streak += 1
            best = max(best, streak)
        elif status is not None:
            streak = 0
    return best


def evasion_alerts(church, turma_ids=None, year=None):
    turmas = _filter_turmas_by_year(
        _turma_scope(
            TurmaCFO.objects.filter(church=church).select_related('curso', 'polo'),
            turma_ids,
        ),
        year,
    )
    alerts = []
    for turma in turmas:
        lessons = list(
            CFOLesson.objects.filter(turma=turma, is_cancelled=False).order_by(
                '-date', '-start_time', '-id'
            )[:5]
        )
        if not lessons:
            continue
        enrollments = turma.enrollments.filter(
            status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO]
        ).select_related('member')
        for enrollment in enrollments:
            total = turma.lessons.filter(is_cancelled=False).count()
            present = enrollment.attendances.filter(
                status__in=[
                    CFOAttendance.Status.PRESENTE,
                    CFOAttendance.Status.ATRASO,
                    CFOAttendance.Status.FALTA_JUSTIFICADA,
                ]
            ).count()
            percent = round((present / total) * 100, 1) if total else 0
            streak = _consecutive_absences(enrollment, lessons)
            reasons = []
            if streak >= 2:
                reasons.append(f'{streak} faltas consecutivas')
            if total and percent < turma.min_attendance_percent:
                reasons.append(f'frequência {percent}% abaixo de {turma.min_attendance_percent}%')
            if reasons:
                alerts.append({
                    'enrollment_id': enrollment.id,
                    'student_name': enrollment.full_name,
                    'turma_id': turma.id,
                    'turma_name': turma.name,
                    'polo_name': turma.polo.name,
                    'attendance_percent': percent,
                    'consecutive_absences': streak,
                    'reasons': reasons,
                    'status': enrollment.status,
                })
    alerts.sort(key=lambda item: (-item['consecutive_absences'], item['attendance_percent']))
    return alerts


def _default_period(turma):
    today = timezone.localdate()
    start = turma.start_date or today
    end = turma.end_date or today
    return start, end


def certificate_report(church, turma_ids=None, turma=None, year=None):
    qs = CFOCertificate.objects.filter(
        church=church, status=CFOCertificate.Status.EMITIDO
    )
    if year is not None:
        qs = qs.filter(issued_at__year=year)
    if turma is not None:
        qs = qs.filter(enrollment__turma=turma)
    elif turma_ids is not None:
        qs = qs.filter(enrollment__turma_id__in=turma_ids)
    return {
        'total': qs.count(),
        'avg_attendance': round(
            qs.aggregate(value=Avg('attendance_percent'))['value'] or 0, 1
        ),
        'by_course': list(
            qs.values('course_name').annotate(total=Count('id')).order_by('-total')
        ),
        'items': list(
            qs.values(
                'id', 'student_name', 'course_name', 'polo_name',
                'completion_date', 'attendance_percent', 'validation_code',
            ).order_by('-issued_at')
        ),
    }


def student_report(enrollment):
    lessons = list(
        CFOLesson.objects.filter(
            turma_id=enrollment.turma_id, is_cancelled=False
        ).order_by('-date', '-start_time', '-id')
    )
    lesson_ids = [lesson.id for lesson in lessons]
    records = {
        item.lesson_id: item
        for item in CFOAttendance.objects.filter(
            enrollment=enrollment, lesson_id__in=lesson_ids
        )
    }
    counts = {
        CFOAttendance.Status.PRESENTE: 0,
        CFOAttendance.Status.ATRASO: 0,
        CFOAttendance.Status.FALTA_JUSTIFICADA: 0,
        CFOAttendance.Status.FALTA: 0,
    }
    unrecorded = 0
    rows = []
    for lesson in lessons:
        record = records.get(lesson.id)
        if record is None:
            unrecorded += 1
            status_value = None
            status_display = ''
            justification = ''
        else:
            counts[record.status] = counts.get(record.status, 0) + 1
            status_value = record.status
            status_display = record.get_status_display()
            justification = record.justification
        rows.append({
            'id': lesson.id,
            'date': lesson.date,
            'title': lesson.title,
            'topic': lesson.topic,
            'start_time': lesson.start_time,
            'end_time': lesson.end_time,
            'status': status_value,
            'status_display': status_display,
            'justification': justification,
        })

    total_lessons = len(lessons)
    attended = (
        counts[CFOAttendance.Status.PRESENTE]
        + counts[CFOAttendance.Status.ATRASO]
        + counts[CFOAttendance.Status.FALTA_JUSTIFICADA]
    )
    attendance_percent = (
        round((attended / total_lessons) * 100, 1) if total_lessons else 0
    )
    min_attendance = enrollment.turma.min_attendance_percent
    return {
        'summary': {
            'total_lessons': total_lessons,
            'presence_count': counts[CFOAttendance.Status.PRESENTE],
            'late_count': counts[CFOAttendance.Status.ATRASO],
            'justified_count': counts[CFOAttendance.Status.FALTA_JUSTIFICADA],
            'absence_count': counts[CFOAttendance.Status.FALTA],
            'unrecorded_count': unrecorded,
            'attended_count': attended,
            'attendance_percent': attendance_percent,
            'min_attendance_percent': min_attendance,
            'is_below_minimum': bool(
                total_lessons and attendance_percent < min_attendance
            ),
            'consecutive_absences': _consecutive_absences(enrollment, lessons[:5]),
            'is_eligible_for_certificate': enrollment.is_eligible_for_certificate,
        },
        'lessons': rows,
    }


def _round_score(value):
    return Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


_DISCIPLINE_STATUS_LABELS = {
    'APROVADO': 'Aprovado',
    'REPROVADO': 'Reprovado',
    'EM_ANDAMENTO': 'Em andamento',
    'SEM_NOTA': 'Sem nota',
}

BATCH_REPORT_MODES = ('academic', 'disciplines')


def _compute_average(assessments, grades, offering):
    graded = [
        (assessment, grades[assessment.id])
        for assessment in assessments
        if assessment.id in grades
    ]
    if not graded:
        return None
    if offering.calculation_method == TurmaDisciplinaCFO.CalculationMethod.MEDIA_PONDERADA:
        total_weight = sum(assessment.weight for assessment, _ in graded)
        if total_weight <= 0:
            return None
        total = sum(value * assessment.weight for assessment, value in graded)
        return _round_score(total / total_weight)
    total = sum(value for _, value in graded)
    return _round_score(total / len(graded))


def _discipline_summary(offering, all_items, visible_items, grades):
    average = _compute_average(visible_items, grades, offering)
    all_graded = bool(all_items) and all(item.id in grades for item in all_items)
    if average is None:
        status_value = 'EM_ANDAMENTO' if all_items else 'SEM_NOTA'
    elif all_graded:
        status_value = (
            'APROVADO'
            if average >= offering.passing_grade
            else 'REPROVADO'
        )
    else:
        status_value = 'EM_ANDAMENTO'
    return average, status_value, all_graded


def discipline_average(offering, enrollment, published_only=False):
    """Média da disciplina considerando apenas avaliações com nota lançada."""
    assessments = offering.avaliacoes.all()
    if published_only:
        assessments = assessments.filter(is_published=True)
    assessments = list(assessments.order_by('date', 'id'))
    if not assessments:
        return None
    grades = {
        item.avaliacao_id: item.value
        for item in NotaCFO.objects.filter(
            enrollment=enrollment, avaliacao__in=assessments
        )
    }
    return _compute_average(assessments, grades, offering)


def _professor_display(professor):
    if professor is None:
        return ''
    if professor.member_id and professor.member:
        return professor.member.name
    if professor.user_id and professor.user:
        return getattr(professor.user, 'name', '') or professor.user.email
    return ''


def student_bulletin(enrollment, published_only=False):
    """Boletim, médias por disciplina e CRA de uma matrícula."""
    offerings = list(
        enrollment.turma.disciplinas_ofertadas.filter(is_active=True)
        .select_related(
            'disciplina', 'professor', 'professor__member', 'professor__user'
        )
        .order_by('disciplina__name')
    )
    all_assessments = list(
        AvaliacaoCFO.objects.filter(turma_disciplina__in=offerings)
        .order_by('date', 'id')
    )
    assessments_by_offering = {}
    for assessment in all_assessments:
        assessments_by_offering.setdefault(assessment.turma_disciplina_id, []).append(
            assessment
        )
    grades = {
        item.avaliacao_id: item.value
        for item in NotaCFO.objects.filter(enrollment=enrollment)
    }

    disciplines = []
    weighted_total = Decimal('0')
    total_weight = Decimal('0')
    disciplines_with_grades = 0
    pending_disciplines = 0
    for offering in offerings:
        all_items = assessments_by_offering.get(offering.id, [])
        visible_items = [
            item for item in all_items if item.is_published or not published_only
        ]
        average, status_value, all_graded = _discipline_summary(
            offering, all_items, visible_items, grades
        )
        status_labels = _DISCIPLINE_STATUS_LABELS
        if average is None:
            pending_disciplines += 1
        else:
            disciplines_with_grades += 1
            workload = offering.disciplina.workload_hours or 1
            weighted_total += average * Decimal(workload)
            total_weight += Decimal(workload)
        disciplines.append({
            'offering_id': offering.id,
            'disciplina_id': offering.disciplina_id,
            'disciplina_name': offering.disciplina.name,
            'professor_name': _professor_display(offering.professor),
            'workload_hours': offering.disciplina.workload_hours,
            'calculation_method': offering.calculation_method,
            'calculation_method_display': offering.get_calculation_method_display(),
            'passing_grade': offering.passing_grade,
            'average': average,
            'status': status_value,
            'status_display': status_labels[status_value],
            'has_pending_assessments': not all_graded,
            'assessments_count': len(all_items),
            'graded_count': sum(1 for item in all_items if item.id in grades),
            'assessments': [
                {
                    'id': assessment.id,
                    'title': assessment.title,
                    'type': assessment.type,
                    'type_display': assessment.get_type_display(),
                    'date': assessment.date,
                    'weight': assessment.weight,
                    'value': grades.get(assessment.id),
                    'is_published': assessment.is_published,
                    'has_grade': assessment.id in grades,
                }
                for assessment in visible_items
            ],
        })

    cra = _round_score(weighted_total / total_weight) if total_weight else None
    return {
        'summary': {
            'cra': cra,
            'total_disciplines': len(offerings),
            'disciplines_with_grades': disciplines_with_grades,
            'pending_disciplines': pending_disciplines,
        },
        'disciplines': disciplines,
    }


def build_cfo_report_pdf(church, *, turma=None, turma_ids=None, report_type='geral', year=None):
    from xhtml2pdf import pisa  # noqa: PLC0415

    turmas = _filter_turmas_by_year(
        _turma_scope(
            TurmaCFO.objects.filter(church=church).select_related('curso', 'polo'),
            turma_ids,
        ),
        year,
    )
    if turma is not None:
        turmas = turmas.filter(pk=turma.pk)
    rows = []
    for item in turmas:
        total_lessons = item.lessons.filter(is_cancelled=False).count()
        enrollments = item.enrollments.filter(
            status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO]
        )
        percents = []
        for enrollment in enrollments:
            if total_lessons:
                present = enrollment.attendances.filter(
                    status__in=[
                        CFOAttendance.Status.PRESENTE,
                        CFOAttendance.Status.ATRASO,
                        CFOAttendance.Status.FALTA_JUSTIFICADA,
                    ]
                ).count()
                percents.append((present / total_lessons) * 100)
        rows.append({
            'name': item.name,
            'polo': item.polo.name,
            'curso': item.curso.name,
            'status': item.get_status_display(),
            'students': enrollments.count(),
            'lessons': total_lessons,
            'attendance': round(sum(percents) / len(percents), 1) if percents else 0,
            'certificates': item.enrollments.filter(
                certificates__status=CFOCertificate.Status.EMITIDO
            ).count(),
        })
    today = timezone.localdate()
    context = {
        'church': church,
        'rows': rows,
        'report_type': report_type,
        'generated_date': f'{today.day} de {_MONTH_PT[today.month]} de {today.year}',
        'turma': turma,
    }
    html = render_to_string('cfo/cfo_report.html', context)
    output = BytesIO()
    status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if status.err:
        raise RuntimeError('Erro ao gerar o PDF do relatório do CFO.')
    return output.getvalue()


def build_cfo_student_report_pdf(church, enrollment):
    from xhtml2pdf import pisa  # noqa: PLC0415

    report = student_report(enrollment)
    today = timezone.localdate()
    context = {
        'church': church,
        'enrollment': enrollment,
        'summary': report['summary'],
        'lessons': report['lessons'],
        'certificates': enrollment.certificates.order_by('-issued_at'),
        'generated_date': f'{today.day} de {_MONTH_PT[today.month]} de {today.year}',
    }
    html = render_to_string('cfo/cfo_student_report.html', context)
    output = BytesIO()
    status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if status.err:
        raise RuntimeError('Erro ao gerar o PDF do relatório do aluno.')
    return output.getvalue()


def _format_cpf(value):
    raw = (value or '').strip()
    digits = ''.join(ch for ch in raw if ch.isdigit())
    if len(digits) == 11:
        return f'{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}'
    return raw or '—'


def _format_score(value):
    if value is None:
        return '—'
    return str(value).replace('.', ',')


def _batch_disciplines_by_enrollment(enrollments_list):
    turma_ids = {item.turma_id for item in enrollments_list}
    offerings = list(
        TurmaDisciplinaCFO.objects.filter(
            turma_id__in=turma_ids, is_active=True
        )
        .select_related('disciplina')
        .order_by('disciplina__name')
    )
    offerings_by_turma = {}
    for offering in offerings:
        offerings_by_turma.setdefault(offering.turma_id, []).append(offering)
    assessments_by_offering = {}
    for assessment in AvaliacaoCFO.objects.filter(
        turma_disciplina_id__in=[offering.id for offering in offerings]
    ).order_by('date', 'id'):
        assessments_by_offering.setdefault(
            assessment.turma_disciplina_id, []
        ).append(assessment)
    grades_by_enrollment = {}
    for enrollment_id, avaliacao_id, value in NotaCFO.objects.filter(
        enrollment_id__in=[item.id for item in enrollments_list]
    ).values_list('enrollment_id', 'avaliacao_id', 'value'):
        grades_by_enrollment.setdefault(enrollment_id, {})[
            avaliacao_id
        ] = value

    result = {}
    for enrollment in enrollments_list:
        grades = grades_by_enrollment.get(enrollment.id, {})
        disciplines = []
        weighted_total = Decimal('0')
        total_weight = Decimal('0')
        for offering in offerings_by_turma.get(enrollment.turma_id, []):
            all_items = assessments_by_offering.get(offering.id, [])
            average, status_value, _ = _discipline_summary(
                offering, all_items, all_items, grades
            )
            if average is not None:
                workload = offering.disciplina.workload_hours or 1
                weighted_total += average * Decimal(workload)
                total_weight += Decimal(workload)
            disciplines.append({
                'disciplina_name': offering.disciplina.name,
                'workload_hours': offering.disciplina.workload_hours,
                'average': average,
                'average_display': _format_score(average),
                'status': status_value,
                'status_display': _DISCIPLINE_STATUS_LABELS[status_value],
            })
        cra = _round_score(weighted_total / total_weight) if total_weight else None
        result[enrollment.id] = {
            'disciplines': disciplines,
            'cra_display': _format_score(cra),
        }
    return result


def _batch_attendance_summaries(enrollments_list):
    turma_ids = {item.turma_id for item in enrollments_list}
    lesson_ids_by_turma = {}
    all_lesson_ids = []
    for lesson_id, turma_id in (
        CFOLesson.objects.filter(turma_id__in=turma_ids, is_cancelled=False)
        .order_by('date', 'start_time', 'id')
        .values_list('id', 'turma_id')
    ):
        lesson_ids_by_turma.setdefault(turma_id, []).append(lesson_id)
        all_lesson_ids.append(lesson_id)
    records = {}
    if all_lesson_ids:
        for enrollment_id, lesson_id, status_value in CFOAttendance.objects.filter(
            enrollment_id__in=[item.id for item in enrollments_list],
            lesson_id__in=all_lesson_ids,
        ).values_list('enrollment_id', 'lesson_id', 'status'):
            records.setdefault(enrollment_id, {})[lesson_id] = status_value

    summaries = {}
    for enrollment in enrollments_list:
        lesson_ids = lesson_ids_by_turma.get(enrollment.turma_id, [])
        enrollment_records = records.get(enrollment.id, {})
        counts = {
            CFOAttendance.Status.PRESENTE: 0,
            CFOAttendance.Status.ATRASO: 0,
            CFOAttendance.Status.FALTA_JUSTIFICADA: 0,
            CFOAttendance.Status.FALTA: 0,
        }
        unrecorded = 0
        for lesson_id in lesson_ids:
            status_value = enrollment_records.get(lesson_id)
            if status_value is None:
                unrecorded += 1
            else:
                counts[status_value] = counts.get(status_value, 0) + 1
        total_lessons = len(lesson_ids)
        attended = (
            counts[CFOAttendance.Status.PRESENTE]
            + counts[CFOAttendance.Status.ATRASO]
            + counts[CFOAttendance.Status.FALTA_JUSTIFICADA]
        )
        attendance_percent = (
            round((attended / total_lessons) * 100, 1) if total_lessons else 0
        )
        min_attendance = enrollment.turma.min_attendance_percent
        summaries[enrollment.id] = {
            'total_lessons': total_lessons,
            'presence_count': counts[CFOAttendance.Status.PRESENTE],
            'late_count': counts[CFOAttendance.Status.ATRASO],
            'justified_count': counts[CFOAttendance.Status.FALTA_JUSTIFICADA],
            'absence_count': counts[CFOAttendance.Status.FALTA],
            'unrecorded_count': unrecorded,
            'attendance_percent': attendance_percent,
            'min_attendance_percent': min_attendance,
            'is_below_minimum': bool(
                total_lessons and attendance_percent < min_attendance
            ),
        }
    return summaries


def build_students_batch_report_items(enrollments, *, mode='academic'):
    if mode not in BATCH_REPORT_MODES:
        raise ValueError('Modo de relatório inválido.')
    enrollments_list = sorted(
        list(enrollments),
        key=lambda item: ((item.full_name or '').strip(), item.id),
    )
    batch_disciplines = _batch_disciplines_by_enrollment(enrollments_list)
    attendance_by_id = (
        _batch_attendance_summaries(enrollments_list)
        if mode == 'academic'
        else {}
    )
    students = []
    for enrollment in enrollments_list:
        info = batch_disciplines[enrollment.id]
        student = {
            'enrollment_id': enrollment.id,
            'full_name': enrollment.full_name,
            'cpf': _format_cpf(enrollment.cpf),
            'turma_name': enrollment.turma.name,
            'curso_name': enrollment.turma.curso.name,
            'polo_name': enrollment.turma.polo.name,
            'status_display': enrollment.get_status_display(),
            'enrolled_at': enrollment.enrolled_at,
            'disciplines': info['disciplines'],
            'cra_display': info['cra_display'],
        }
        if mode == 'academic':
            student['attendance_summary'] = attendance_by_id[enrollment.id]
        students.append(student)
    return students


def build_cfo_students_batch_report_pdf(church, enrollments, *, mode='academic'):
    from xhtml2pdf import pisa  # noqa: PLC0415

    students = build_students_batch_report_items(enrollments, mode=mode)
    today = timezone.localdate()
    context = {
        'church': church,
        'mode': mode,
        'total': len(students),
        'students': students,
        'generated_date': f'{today.day} de {_MONTH_PT[today.month]} de {today.year}',
    }
    html = render_to_string('cfo/cfo_students_batch_report.html', context)
    output = BytesIO()
    status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if status.err:
        raise RuntimeError('Erro ao gerar o PDF do relatório de alunos.')
    return output.getvalue()


def seed_default_courses(church):
    """Garante os cursos padrão do CFO para uma igreja."""
    from .models import CursoCFO

    defaults = [
        ('Curso Básico de Obreiros', CursoCFO.Level.BASICO, 12),
        ('Educação Cristã', CursoCFO.Level.EDUCACAO_CRISTA, 24),
        ('Ministério Cristão', CursoCFO.Level.MINISTERIO_CRISTAO, 36),
        ('Graduação Livre em Teologia', CursoCFO.Level.GRADUACAO_LIVRE, 48),
    ]
    created = []
    for name, level, months in defaults:
        course, was_created = CursoCFO.objects.get_or_create(
            church=church,
            name=name,
            defaults={'level': level, 'duration_months': months},
        )
        if was_created:
            created.append(course)
    return created
