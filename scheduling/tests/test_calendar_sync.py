"""Testes da sincronização idempotente do calendário (US1 / T035)."""
from datetime import date, time

from django.test import TestCase

from finance.models import CalendarEvent

from scheduling.models import Activity
from scheduling.services.alerts import build_overview
from scheduling.services.calendar import sync_month
from scheduling.tests.factories import make_scheduling_church

MONTH_START = date(2026, 12, 1)


def make_calendar_event(
    church,
    *,
    title='Culto Fictício',
    category=CalendarEvent.Category.CULTO,
    audience=CalendarEvent.Audience.GENERAL,
    event_date=date(2026, 12, 6),
    **extra,
):
    """Evento de calendário fictício, com defaults seguros para o teste."""
    defaults = {
        'church': church,
        'title': title,
        'category': category,
        'audience': audience,
        'date': event_date,
        'start_time': time(18, 30),
        'end_time': time(20, 30),
    }
    defaults.update(extra)
    return CalendarEvent.objects.create(**defaults)


class CalendarSyncTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Calendário Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Calendário')

    def _titles(self):
        return set(
            Activity.objects.filter(church=self.church).values_list(
                'title', flat=True,
            ),
        )

    def test_only_general_programming_categories_are_materialized(self):
        make_calendar_event(
            self.church, title='Culto Fictício',
            category=CalendarEvent.Category.CULTO,
        )
        make_calendar_event(
            self.church, title='Ensaio Fictício',
            category=CalendarEvent.Category.ENSAIO,
            event_date=date(2026, 12, 9),
        )
        make_calendar_event(
            self.church, title='Reunião Fictícia',
            category=CalendarEvent.Category.MEETING,
            event_date=date(2026, 12, 10),
        )
        make_calendar_event(
            self.church, title='Evento Fictício',
            category=CalendarEvent.Category.EVENT,
            event_date=date(2026, 12, 11),
        )
        make_calendar_event(
            self.church, title='Conta Fictícia',
            category=CalendarEvent.Category.BILL,
            event_date=date(2026, 12, 12),
        )
        make_calendar_event(
            self.church, title='Prazo Fictício',
            category=CalendarEvent.Category.DEADLINE,
            event_date=date(2026, 12, 13),
        )
        make_calendar_event(
            self.church, title='Culto Financeiro Fictício',
            category=CalendarEvent.Category.CULTO,
            audience=CalendarEvent.Audience.FINANCE,
            event_date=date(2026, 12, 14),
        )
        make_calendar_event(
            self.other_church, title='Culto de Outra Igreja',
            event_date=date(2026, 12, 15),
        )

        sync_month(self.church, MONTH_START)

        self.assertEqual(
            self._titles(),
            {'Culto Fictício', 'Ensaio Fictício', 'Reunião Fictícia', 'Evento Fictício'},
        )
        self.assertFalse(
            Activity.objects.filter(title='Culto de Outra Igreja').exists(),
        )

    def test_sync_is_idempotent_and_updates_calendar_fields(self):
        event = make_calendar_event(self.church, title='Culto Fictício')

        first = sync_month(self.church, MONTH_START)
        activity_id = Activity.objects.get(
            calendar_event=event, occurrence_date=date(2026, 12, 6),
        ).id

        event.title = 'Culto Fictício Atualizado'
        event.start_time = time(19, 0)
        event.end_time = time(21, 0)
        event.description = 'Descrição fictícia atualizada'
        event.save()

        second = sync_month(self.church, MONTH_START)
        activity = Activity.objects.get(pk=activity_id)

        self.assertEqual(first['created'], 1)
        self.assertEqual(second['created'], 0)
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(activity.title, 'Culto Fictício Atualizado')
        self.assertEqual(activity.start_time, time(19, 0))
        self.assertEqual(activity.end_time, time(21, 0))
        self.assertEqual(activity.description, 'Descrição fictícia atualizada')

    def test_calendar_activity_defaults_to_not_requiring_scale(self):
        make_calendar_event(self.church, title='Aviso Fictício')

        sync_month(self.church, MONTH_START)

        activity = Activity.objects.get(church=self.church)
        self.assertFalse(activity.requires_scale)
        overview = build_overview(self.church, MONTH_START, sync=False)
        row = overview['activities'][0]
        self.assertEqual(row['status'], 'NO_SCALE')
        self.assertEqual(row['attention'], [])

    def test_sync_preserves_local_choices(self):
        event = make_calendar_event(self.church)
        sync_month(self.church, MONTH_START)
        activity = Activity.objects.get(calendar_event=event)
        activity.requires_scale = False
        activity.location = 'Sala Fictícia'
        activity.status = Activity.Status.CANCELLED
        activity.save()

        event.title = 'Culto Fictício Renomeado'
        event.save()
        sync_month(self.church, MONTH_START)
        activity.refresh_from_db()

        self.assertEqual(activity.title, 'Culto Fictício Renomeado')
        self.assertFalse(activity.requires_scale)
        self.assertEqual(activity.location, 'Sala Fictícia')
        self.assertEqual(activity.status, Activity.Status.CANCELLED)

    def test_recurring_events_are_expanded_inside_the_month(self):
        make_calendar_event(
            self.church,
            title='Culto Semanal Fictício',
            repeat_weekly=True,
            weekdays=[6],  # domingo
            repeat_interval=1,
            date=date(2026, 12, 6),
            repeat_end_date=date(2026, 12, 27),
        )

        sync_month(self.church, MONTH_START)
        sync_month(self.church, MONTH_START)

        occurrences = list(
            Activity.objects.filter(church=self.church)
            .order_by('occurrence_date')
            .values_list('occurrence_date', flat=True),
        )
        self.assertEqual(
            occurrences,
            [
                date(2026, 12, 6),
                date(2026, 12, 13),
                date(2026, 12, 20),
                date(2026, 12, 27),
            ],
        )

    def test_events_outside_the_month_are_ignored(self):
        make_calendar_event(
            self.church, title='Culto de Novembro',
            event_date=date(2026, 11, 29),
        )
        make_calendar_event(
            self.church, title='Culto de Janeiro',
            event_date=date(2027, 1, 3),
        )

        sync_month(self.church, MONTH_START)

        self.assertEqual(Activity.objects.filter(church=self.church).count(), 0)

    def test_deleted_event_preserves_the_activity_snapshot(self):
        event = make_calendar_event(
            self.church, title='Conferência Fictícia',
            category=CalendarEvent.Category.EVENT,
            event_date=date(2026, 12, 19),
        )
        sync_month(self.church, MONTH_START)
        activity = Activity.objects.get(calendar_event=event)
        snapshot = (
            activity.title, activity.occurrence_date,
            activity.start_time, activity.end_time,
        )

        event.delete()

        activity.refresh_from_db()
        self.assertIsNone(activity.calendar_event_id)
        self.assertEqual(activity.source, Activity.Source.AVULSA)
        self.assertEqual(
            (activity.title, activity.occurrence_date,
             activity.start_time, activity.end_time),
            snapshot,
        )

    def test_avulsa_with_same_title_is_kept_apart_from_the_calendar_event(self):
        make_calendar_event(self.church, title='Culto Fictício')
        Activity.objects.create(
            church=self.church,
            occurrence_date=date(2026, 12, 6),
            source=Activity.Source.AVULSA,
            title='Culto Fictício',
            start_time=time(18, 30),
        )

        sync_month(self.church, MONTH_START)

        self.assertEqual(
            Activity.objects.filter(
                church=self.church, title='Culto Fictício',
            ).count(),
            2,
        )
        self.assertTrue(
            Activity.objects.filter(
                church=self.church,
                source=Activity.Source.CALENDAR,
                calendar_event__isnull=False,
            ).exists(),
        )
