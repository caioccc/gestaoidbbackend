"""Regra de "atividade já aconteceu" no fuso da igreja.

A decisão de 2026-12-30 bloqueia novos registros (confirmação, desfazer,
ausência e ciência) em atividades que já terminaram. O cálculo usa
America/Sao_Paulo e considera o horário de término (ou de início, quando não
há término); atividade sem horários só termina no dia seguinte.
"""
from zoneinfo import ZoneInfo

from django.utils import timezone

SAO_PAULO = ZoneInfo('America/Sao_Paulo')


def local_now():
    """Agora no fuso da igreja (ponto único para testes controlarem o relógio)."""
    return timezone.now().astimezone(SAO_PAULO)


def activity_has_occurred(activity, now=None):
    """True quando a atividade já terminou/aconteceu no fuso da igreja."""
    if activity is None:
        return False
    current = now or local_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=SAO_PAULO)
    else:
        current = current.astimezone(SAO_PAULO)
    occurrence = activity.occurrence_date
    if occurrence < current.date():
        return True
    if occurrence > current.date():
        return False
    reference = activity.end_time or activity.start_time
    if reference is None:
        return False
    return current.time() >= reference
