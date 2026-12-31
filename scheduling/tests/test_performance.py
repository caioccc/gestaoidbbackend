"""Testes de performance da visão mensal e do PDF (US1 / T057)."""
from datetime import date, time
from time import perf_counter

from django.db import connection
from django.test import TestCase, tag
from django.test.utils import CaptureQueriesContext

from scheduling.models import (
    ActivityPosition,
    Participation,
    Scale,
    ScaleSection,
)
from scheduling.services.alerts import build_overview
from scheduling.services.exports import build_export, build_pdf
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_function,
    make_scheduling_church,
)

MONTH_START = date(2026, 12, 1)
ACTIVITY_COUNT = 60
DEPARTMENT_COUNT = 8


@tag('performance')
class MonthPerformanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.church = make_scheduling_church('Igreja Performance Fictícia')
        departments = [
            make_department(cls.church, name=f'Departamento Fictício {index}')
            for index in range(DEPARTMENT_COUNT)
        ]
        functions = [
            make_function(department, name=f'Função Fictícia {index}')
            for index, department in enumerate(departments)
        ]
        for index in range(ACTIVITY_COUNT):
            activity = make_activity(
                cls.church,
                occurrence_date=date(2026, 12, (index % 28) + 1),
                title=f'Atividade Fictícia {index}',
                start_time=time(18, 30),
            )
            scale = Scale.objects.create(activity=activity, version=1)
            for offset in range(2):
                department = departments[(index + offset) % DEPARTMENT_COUNT]
                function = functions[(index + offset) % DEPARTMENT_COUNT]
                section = ScaleSection.objects.create(
                    scale=scale, department=department,
                )
                position = ActivityPosition.objects.create(
                    activity=activity,
                    department=department,
                    function=function,
                    required_count=1,
                )
                Participation.objects.create(
                    scale=scale,
                    scale_section=section,
                    position=position,
                    collaborator=make_collaborator(
                        department,
                        member=None,
                        manual_name=(
                            f'Pessoa Fictícia {index}-{offset}'
                        ),
                    ),
                    status=Participation.Status.CONFIRMED,
                )

    @staticmethod
    def _p95(values):
        ordered = sorted(values)
        index = max(0, int(round(0.95 * (len(ordered) - 1))))
        return ordered[index]

    def test_overview_p95_is_under_500ms(self):
        durations = []
        for _ in range(10):
            started = perf_counter()
            data = build_overview(
                self.church, MONTH_START, sync=False,
            )
            durations.append(perf_counter() - started)

        self.assertEqual(len(data['activities']), ACTIVITY_COUNT)
        self.assertLess(self._p95(durations), 0.5)

    def test_overview_query_count_is_bounded(self):
        with CaptureQueriesContext(connection) as queries:
            build_overview(self.church, MONTH_START, sync=False)

        self.assertLessEqual(len(queries), 12)

    def test_pdf_is_generated_in_under_five_seconds(self):
        started = perf_counter()
        export = build_export(self.church, MONTH_START)
        pdf_bytes = build_pdf(export)
        elapsed = perf_counter() - started

        self.assertTrue(pdf_bytes.startswith(b'%PDF'))
        self.assertLess(elapsed, 5.0)
