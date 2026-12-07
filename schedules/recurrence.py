"""Geração de escalas recorrentes (F4).

Cria atividades e escalas (rascunho) a partir de um padrão semanal simples,
de forma idempotente: datas que já possuem uma atividade com o mesmo título
no departamento são ignoradas.
"""
from __future__ import annotations

from datetime import datetime, time as dtime, timedelta

from django.db import transaction
from django.utils import timezone

from .models import Schedule, ScheduleActivity


def weekday_label(index):
    return ['segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo'][index]


def _as_time(value):
    if isinstance(value, dtime):
        return value
    hours, _, minutes = str(value).partition(':')
    return dtime(int(hours), int(minutes or 0))


def generate_recurring_schedules(
    department,
    *,
    title,
    start_date,
    end_date,
    weekdays,
    start_time,
    duration_minutes=0,
    location='',
    actor=None,
    dry_run=False,
):
    """Gera atividades + escalas nas datas do intervalo que caem nos dias dados.

    ``weekdays`` usa o padrão do Python (segunda=0 ... domingo=6). Retorna um
    relatório com as datas criadas/planejadas e quantas já existiam.
    """
    if not title:
        raise ValueError('Informe um título para a recorrência.')
    valid_weekdays = sorted({int(item) for item in weekdays})
    if any(day < 0 or day > 6 for day in valid_weekdays):
        raise ValueError('Dias da semana devem estar entre 0 (segunda) e 6 (domingo).')
    if not valid_weekdays:
        raise ValueError('Informe ao menos um dia da semana.')
    if end_date < start_date:
        raise ValueError('A data final não pode ser anterior à inicial.')
    start_value = _as_time(start_time)
    duration = max(int(duration_minutes or 0), 0)
    tz = timezone.get_current_timezone()

    planned = []
    existing = 0
    current = start_date
    while current <= end_date:
        if current.weekday() in valid_weekdays:
            already = ScheduleActivity.objects.filter(
                department=department,
                title=title,
                start_at__date=current,
            ).exists()
            if already:
                existing += 1
            else:
                planned.append(current)
                if not dry_run:
                    start_at = timezone.make_aware(
                        datetime.combine(current, start_value), tz,
                    )
                    end_at = (
                        start_at + timedelta(minutes=duration)
                        if duration
                        else None
                    )
                    with transaction.atomic():
                        activity = ScheduleActivity.objects.create(
                            department=department,
                            title=title,
                            start_at=start_at,
                            end_at=end_at,
                            location=location,
                        )
                        Schedule.objects.create(
                            church=department.church,
                            department=department,
                            activity=activity,
                            period_start=current,
                            period_end=current,
                            status=Schedule.Status.DRAFT,
                            created_by=actor,
                        )
        current += timedelta(days=1)

    return {
        'title': title,
        'weekdays': [weekday_label(day) for day in valid_weekdays],
        'created': len(planned),
        'existing': existing,
        'dates': [day.isoformat() for day in planned],
        'dry_run': dry_run,
    }
