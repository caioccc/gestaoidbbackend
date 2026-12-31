"""Sincronização idempotente do calendário da igreja com as atividades.

O calendário é a fonte principal da programação (FR-001/FR-004). Apenas
eventos de agenda geral (`audience=GENERAL`) e categorias de programação são
materializados; contas e prazos financeiros ficam fora. A chave natural é
`(calendar_event, occurrence_date)`, então repetir a sincronização nunca
duplica ocorrências.

A sincronização atualiza somente os campos que vêm do calendário. Escolhas
locais — "não precisa de escala", local, descrição local e cancelamento — são
preservadas. Quando o evento é removido, o snapshot da atividade permanece;
`signals.py` converte a atividade órfã em avulsa antes que o FK seja anulado.
"""
from calendar import monthrange
from datetime import date, datetime, timedelta

from finance.models import CalendarEvent
from finance.services import calendar_event_occurs_on

from scheduling.models import Activity

# Categorias de programação do calendário. `bill` e `deadline` são finanças e
# ficam fora do módulo de escalas; a audiência FINANCE também é excluída.
PROGRAMMING_CATEGORIES = frozenset({
    CalendarEvent.Category.CULTO,
    CalendarEvent.Category.EVENT,
    CalendarEvent.Category.MEETING,
    CalendarEvent.Category.ENSAIO,
})

PROGRAMMING_AUDIENCE = CalendarEvent.Audience.GENERAL

# Campos espelhados do calendário a cada sincronização. Os demais campos são
# escolhas locais do módulo de escalas e não podem ser sobrescritos.
SYNCED_FIELDS = (
    'title',
    'category',
    'start_time',
    'end_time',
    'description',
)


def month_start_from_value(value):
    """Normaliza `YYYY-MM`, `date` ou `datetime` para o primeiro dia do mês."""
    if isinstance(value, datetime):
        return value.date().replace(day=1)
    if isinstance(value, date):
        return value.replace(day=1)
    if not isinstance(value, str):
        raise ValueError('Use um mês no formato AAAA-MM.')
    try:
        year_text, month_text = value.split('-', 1)
        year, month = int(year_text), int(month_text)
        if month < 1 or month > 12 or year < 1900:
            raise ValueError
        return date(year, month, 1)
    except (TypeError, ValueError) as exc:
        raise ValueError('Use um mês no formato AAAA-MM.') from exc


def month_range(month_start):
    """Primeiro e último dia do mês."""
    if isinstance(month_start, str):
        month_start = month_start_from_value(month_start)
    if isinstance(month_start, datetime):
        month_start = month_start.date()
    first = month_start.replace(day=1)
    last = date(
        first.year, first.month, monthrange(first.year, first.month)[1],
    )
    return first, last


def programming_events(church):
    """Eventos do calendário que podem gerar atividades da escala."""
    return CalendarEvent.objects.filter(
        church=church,
        audience=PROGRAMMING_AUDIENCE,
        category__in=PROGRAMMING_CATEGORIES,
    )


def sync_month(church, month_start):
    """Materializa as ocorrências do mês de forma idempotente.

    Retorna `{'created': n, 'updated': n, 'month': date}`. O campo `updated`
    conta as ocorrências já existentes que foram revisitadas; a chave única
    garante que nenhuma seja duplicada.
    """
    first, last = month_range(month_start)
    events = list(programming_events(church))
    created = 0
    updated = 0
    day = first
    while day <= last:
        for event in events:
            if not calendar_event_occurs_on(event, day):
                continue
            defaults = {
                'church': church,
                'source': Activity.Source.CALENDAR,
                **{
                    field: getattr(event, field)
                    for field in SYNCED_FIELDS
                },
            }
            _, was_created = Activity.objects.update_or_create(
                calendar_event=event,
                occurrence_date=day,
                defaults=defaults,
            )
            if was_created:
                created += 1
            else:
                updated += 1
        day += timedelta(days=1)
    return {'created': created, 'updated': updated, 'month': first}
