"""Relatórios e exportações da Central de Escalas (F4)."""
import csv
import io
from collections import OrderedDict

from .models import ScheduleAllocation


CONFIRMATION_FIELDS = (
    ('confirmed', ScheduleAllocation.ConfirmationStatus.CONFIRMED),
    ('declined', ScheduleAllocation.ConfirmationStatus.DECLINED),
    ('confirmation_pending', ScheduleAllocation.ConfirmationStatus.PENDING),
)

ATTENDANCE_FIELDS = (
    ('present', ScheduleAllocation.AttendanceStatus.PRESENT),
    ('absent', ScheduleAllocation.AttendanceStatus.ABSENT),
    ('excused', ScheduleAllocation.AttendanceStatus.EXCUSED),
    ('attendance_pending', ScheduleAllocation.AttendanceStatus.PENDING),
)

CSV_HEADER = [
    'Colaborador',
    'Função',
    'Total',
    'Confirmados',
    'Recusados',
    'Confirmação pendente',
    'Presentes',
    'Ausentes',
    'Justificados',
    'Presença pendente',
]


def _month_range(month):
    if not month or len(month) != 7 or month[4] != '-':
        return None
    try:
        year, month_num = int(month[:4]), int(month[5:])
    except (TypeError, ValueError):
        return None
    if not 1 <= month_num <= 12:
        return None
    return year, month_num


def attendance_rows(department, month=None):
    """Agrega presença/confirmação por colaborador do departamento."""
    allocations = ScheduleAllocation.objects.filter(
        schedule__department=department,
        superseded_by__isnull=True,
    ).select_related('department_member__member', 'schedule')
    bounds = _month_range(month)
    if bounds:
        year, month_num = bounds
        allocations = allocations.filter(
            schedule__period_start__year=year,
            schedule__period_start__month=month_num,
        )
    grouped = OrderedDict()
    for allocation in allocations:
        dm = allocation.department_member
        row = grouped.get(dm.id)
        if row is None:
            row = {
                'department_member_id': dm.id,
                'member_name': dm.member.name if dm.member_id else '',
                'level': dm.get_level_display(),
                'total': 0,
            }
            for key, _ in CONFIRMATION_FIELDS + ATTENDANCE_FIELDS:
                row[key] = 0
            grouped[dm.id] = row
        row['total'] += 1
        for key, value in CONFIRMATION_FIELDS:
            if allocation.confirmation_status == value:
                row[key] += 1
        for key, value in ATTENDANCE_FIELDS:
            if allocation.attendance_status == value:
                row[key] += 1
    return sorted(grouped.values(), key=lambda item: item['member_name'].lower())


def summary_totals(rows):
    total = {
        'allocations': 0,
        'confirmed': 0,
        'declined': 0,
        'confirmation_pending': 0,
        'present': 0,
        'absent': 0,
        'excused': 0,
        'attendance_pending': 0,
    }
    for row in rows:
        total['allocations'] += row['total']
        for key in total:
            if key == 'allocations':
                continue
            total[key] += row[key]
    return total


def report_as_dict(department, month=None):
    rows = attendance_rows(department, month)
    return {
        'department': department.id,
        'department_name': department.name,
        'month': month or '',
        'rows': rows,
        'totals': summary_totals(rows),
    }


def render_csv(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_HEADER)
    for row in rows:
        writer.writerow([
            row['member_name'],
            row['level'],
            row['total'],
            row['confirmed'],
            row['declined'],
            row['confirmation_pending'],
            row['present'],
            row['absent'],
            row['excused'],
            row['attendance_pending'],
        ])
    return buffer.getvalue()


def render_pdf(department, month, rows):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    title = f'Relatório de presença — {department.name}'
    if month:
        title += f' — {month}'
    story = [Paragraph(title, styles['Title']), Spacer(1, 8)]
    story.append(Paragraph(
        'Total de alocações: {total} · Confirmados: {c} · '
        'Presentes: {p} · Ausentes: {a}'.format(
            total=sum(row['total'] for row in rows),
            c=sum(row['confirmed'] for row in rows),
            p=sum(row['present'] for row in rows),
            a=sum(row['absent'] for row in rows),
        ),
        styles['Normal'],
    ))
    story.append(Spacer(1, 8))
    data = [[
        'Colaborador', 'Função', 'Total', 'Conf.', 'Recus.', 'Pend.',
        'Pres.', 'Aus.', 'Just.',
    ]]
    for row in rows:
        data.append([
            row['member_name'],
            row['level'],
            row['total'],
            row['confirmed'],
            row['declined'],
            row['confirmation_pending'],
            row['present'],
            row['absent'],
            row['excused'],
        ])
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1f2937')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
        ('ALIGN', (2, 1), (-1, -1), 'CENTER'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f1f5f9')]),
    ]))
    story.append(table)
    doc.build(story)
    return buffer.getvalue()
