"""Sinais do módulo de escalas.

Quando um evento do calendário é removido, as atividades materializadas não
podem ser apagadas: elas guardam a escala e as participações. O FK
`Activity.calendar_event` usa `SET_NULL`, mas a constraint do modelo exige
`calendar_event` para `source=CALENDAR`; por isso convertemos a atividade em
avulsa antes da remoção, preservando título, horário e histórico.
"""
from django.db.models.signals import pre_delete
from django.dispatch import receiver

from finance.models import CalendarEvent

from scheduling.models import Activity


@receiver(pre_delete, sender=CalendarEvent)
def preserve_calendar_activity_snapshot(sender, instance, **kwargs):
    """Mantém a fotografia da atividade quando o evento de origem some."""
    Activity.objects.filter(calendar_event=instance).update(
        calendar_event=None,
        source=Activity.Source.AVULSA,
    )
