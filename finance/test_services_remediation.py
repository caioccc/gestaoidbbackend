"""Cobertura de serviços financeiros (remediação do piso de 80%)."""
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from accounts.factories import make_church, make_congregation

from .models import (
    CalendarEvent,
    DepartmentCategory,
    FinancialEntry,
    FinancialExit,
    MonthlyClosing,
    TitheRecord,
    Tither,
)
from . import services


class FinanceServiceFixture(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Financeira Serviços')
        self.congregation = make_congregation(self.sede)
        self.year = 2026
        self.month = 6

    def _entry(self, category, amount, day=5, church=None):
        return FinancialEntry.objects.create(
            church=church or self.congregation,
            date=date(self.year, self.month, day),
            service_description='Culto de Teste',
            category=category,
            amount=Decimal(amount),
        )

    def _exit(self, description, amount, day=10, church=None,
              category=DepartmentCategory.ESPECIAL):
        return FinancialExit.objects.create(
            church=church or self.congregation,
            date=date(self.year, self.month, day),
            description=description,
            category=category,
            amount=Decimal(amount),
        )

    def _tither(self, name='Dizimista Teste'):
        return Tither.objects.create(church=self.congregation, name=name)

    def _tithe(self, tither, amount, month=6, year=2026):
        return TitheRecord.objects.create(
            tither=tither, year=year, month=month, amount=Decimal(amount),
        )

    def _monthly_event(self, **extra):
        defaults = {
            'church': self.congregation,
            'title': 'Evento',
            'repeat_monthly': True,
        }
        defaults.update(extra)
        return CalendarEvent.objects.create(**defaults)


class CalendarServiceTests(FinanceServiceFixture):
    def test_monthly_event_by_day(self):
        event = self._monthly_event(day=10)

        self.assertTrue(
            services.calendar_event_occurs_on(event, date(2026, 6, 10))
        )
        self.assertFalse(
            services.calendar_event_occurs_on(event, date(2026, 6, 11))
        )

    def test_monthly_event_by_weekday_ordinal(self):
        first_sunday = self._monthly_event(
            repeat_monthly_weekday=6, repeat_monthly_ordinal=1,
        )
        last_sunday = self._monthly_event(
            title='Último domingo',
            repeat_monthly_weekday=6, repeat_monthly_ordinal=-1,
        )

        self.assertTrue(
            services.calendar_event_occurs_on(first_sunday, date(2026, 6, 7))
        )
        self.assertFalse(
            services.calendar_event_occurs_on(first_sunday, date(2026, 6, 14))
        )
        self.assertTrue(
            services.calendar_event_occurs_on(last_sunday, date(2026, 6, 28))
        )

    def test_weekly_event_honors_interval_and_anchor(self):
        event = self._monthly_event(
            repeat_monthly=False,
            repeat_weekly=True,
            weekdays=[0],
            repeat_interval=2,
            date=date(2026, 6, 1),
        )

        self.assertTrue(
            services.calendar_event_occurs_on(event, date(2026, 6, 1))
        )
        self.assertFalse(
            services.calendar_event_occurs_on(event, date(2026, 6, 8))
        )
        self.assertTrue(
            services.calendar_event_occurs_on(event, date(2026, 6, 15))
        )

    def test_end_date_blocks_occurrences(self):
        event = self._monthly_event(
            day=10, repeat_end_date=date(2026, 6, 9),
        )

        self.assertFalse(
            services.calendar_event_occurs_on(event, date(2026, 6, 10))
        )

    def test_one_off_event_and_display_labels(self):
        event = self._monthly_event(
            repeat_monthly=False, date=date(2026, 6, 20),
        )

        self.assertTrue(
            services.calendar_event_occurs_on(event, date(2026, 6, 20))
        )
        self.assertEqual(
            services.calendar_event_recurrence_display(event), 'Pontual',
        )

    def test_recurrence_display_variants(self):
        monthly = self._monthly_event(day=1)
        weekly = self._monthly_event(
            title='Semanal', repeat_monthly=False, repeat_weekly=True,
        )
        fortnightly = self._monthly_event(
            title='Quinzenal', repeat_monthly=False, repeat_weekly=True,
            repeat_interval=2,
        )

        self.assertEqual(
            services.calendar_event_recurrence_display(monthly), 'Mensal',
        )
        self.assertEqual(
            services.calendar_event_recurrence_display(weekly), 'Semanal',
        )
        self.assertEqual(
            services.calendar_event_recurrence_display(fortnightly),
            'Quinzenal',
        )

    def test_anchor_date_prefers_explicit_date(self):
        event = self._monthly_event(
            day=10, month=6, date=date(2026, 7, 1),
        )

        self.assertEqual(
            services.calendar_event_anchor_date(event), date(2026, 7, 1),
        )

    def test_anchor_date_from_month_and_day(self):
        event = self._monthly_event(day=10, month=6)

        anchor = services.calendar_event_anchor_date(event)

        self.assertIsNotNone(anchor)
        self.assertEqual((anchor.month, anchor.day), (6, 10))

    def test_anchor_date_invalid_returns_none(self):
        event = self._monthly_event(day=30, month=2)

        self.assertIsNone(services.calendar_event_anchor_date(event))

    def test_table_rows_expand_occurrences(self):
        self._monthly_event(title='Culto Mensal', day=10)

        rows = services.build_calendar_event_table_rows(
            CalendarEvent.objects.filter(church=self.congregation),
            date(2026, 6, 1),
            date(2026, 6, 30),
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['occurrence_date'], date(2026, 6, 10))
        self.assertEqual(rows[0]['recurrence_display'], 'Mensal')

    def test_table_window_without_show_all(self):
        start, end = services.calendar_table_window(2026, 6, False)

        self.assertEqual(start, date(2026, 6, 1))
        self.assertEqual(end, date(2026, 6, 30))

    def test_table_window_with_open_ended_recurrence(self):
        event = self._monthly_event(
            repeat_monthly=False,
            repeat_weekly=True,
            weekdays=[0],
            date=date(2026, 6, 1),
        )

        start, end = services.calendar_table_window(
            2026, 6, True, events=[event],
        )

        self.assertEqual(start, date(2026, 6, 1))
        self.assertGreater(end, date(2026, 12, 31))

    def test_seed_default_calendar_events_is_idempotent(self):
        created = services.seed_default_calendar_events(self.congregation)
        again = services.seed_default_calendar_events(self.congregation)

        self.assertGreater(created, 0)
        self.assertEqual(again, 0)


class RemittanceAndBalanceTests(FinanceServiceFixture):
    def test_reconcile_tithers_reconciled(self):
        tither = self._tither()
        self._tithe(tither, '100.00')
        self._entry(DepartmentCategory.DIZIMO, '100.00')

        result = services.reconcile_tithers(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(result['status'], 'CONCILIADO')
        self.assertTrue(result['is_reconciled'])
        self.assertEqual(result['difference'], Decimal('0.00'))

    def test_reconcile_tithers_divergent(self):
        tither = self._tither()
        self._tithe(tither, '90.00')
        self._entry(DepartmentCategory.DIZIMO, '100.00')

        result = services.reconcile_tithers(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(result['status'], 'DIVERGENTE')
        self.assertFalse(result['is_reconciled'])

    def test_calc_regional_remittance_from_database(self):
        self._entry(DepartmentCategory.DIZIMO, '1000.00')
        self._entry(DepartmentCategory.MULHERES, '200.00')

        result = services.calc_regional_remittance(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(result['dizimos']['total_dizimos'], Decimal('1000.00'))
        self.assertEqual(result['dizimos']['regiao'], Decimal('110.00'))
        self.assertEqual(
            result['ofertas_departamentos'][DepartmentCategory.MULHERES]['remessa'],
            Decimal('20.00'),
        )

    def test_calc_regional_remittance_from_precomputed_totals(self):
        result = services.calc_regional_remittance(
            self.congregation, self.year, self.month,
            category_totals={DepartmentCategory.DIZIMO: Decimal('50.00')},
        )

        self.assertEqual(result['dizimos']['total_dizimos'], Decimal('50.00'))
        self.assertEqual(
            result['dizimos']['total_remessa_dizimos'], Decimal('7.50'),
        )

    def test_build_monthly_balance_from_database(self):
        self._entry(DepartmentCategory.DIZIMO, '300.00')
        self._exit('Energia', '100.00')

        balance = services.build_monthly_balance(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(balance['total_entries'], Decimal('300.00'))
        self.assertEqual(balance['total_exits'], Decimal('100.00'))
        self.assertEqual(balance['balance'], Decimal('200.00'))

    def test_build_monthly_balance_from_totals(self):
        balance = services.build_monthly_balance(
            self.congregation, self.year, self.month,
            totals={'total_entries': '10.00', 'total_exits': '4.00'},
        )

        self.assertEqual(balance['balance'], Decimal('6.00'))

    def test_dashboard_summary_series(self):
        self._entry(DepartmentCategory.DIZIMO, '500.00')
        self._exit('Água', '125.00')

        summary = services.dashboard_summary(self.congregation, self.year)

        self.assertEqual(summary['total_entries'], Decimal('500.00'))
        self.assertEqual(summary['total_exits'], Decimal('125.00'))
        self.assertEqual(summary['balance'], Decimal('375.00'))
        self.assertEqual(len(summary['series']), 12)
        june = summary['series'][5]
        self.assertEqual(june['month'], 6)
        self.assertEqual(june['entries'], Decimal('500.00'))
        self.assertEqual(june['monthly_balance'], Decimal('375.00'))

    def test_monthly_closing_accumulates_previous_balance(self):
        FinancialEntry.objects.create(
            church=self.congregation,
            date=date(self.year, 5, 5),
            service_description='Culto de Maio',
            category=DepartmentCategory.DIZIMO,
            amount=Decimal('1000.00'),
        )
        first, created = services.get_or_create_monthly_closing(
            self.congregation, self.year, 5,
        )
        self.assertTrue(created)
        first.is_closed = True
        first.save(update_fields=['is_closed'])

        second, _ = services.get_or_create_monthly_closing(
            self.congregation, self.year, 6,
        )

        self.assertEqual(second.previous_balance, first.final_balance)

    def test_month_data_counts(self):
        self._entry(DepartmentCategory.DIZIMO, '10.00')
        self._exit('Material', '5.00')
        self._tithe(self._tither(), '10.00')

        counts = services.month_data_counts(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(counts['entries'], 1)
        self.assertEqual(counts['exits'], 1)
        self.assertEqual(counts['tithe_records'], 1)


class DreAndValidationTests(FinanceServiceFixture):
    def test_classify_expense_nature(self):
        cases = {
            'Prebenda pastoral': 'PREBENDA',
            'Energia elétrica': 'FIXA_VARIAVEL',
            'Zeladoria': 'FIXA_DEFINIDA',
            'Compra de equipamento': 'OUTRAS',
        }

        for description, expected in cases.items():
            with self.subTest(description=description):
                self.assertEqual(
                    services.classify_expense_nature(description), expected,
                )

    def test_build_dre_summary_from_database(self):
        self._entry(DepartmentCategory.DIZIMO, '400.00')
        self._exit('Prebenda pastoral', '40.00')
        self._exit('Energia', '60.00')

        dre = services.build_dre_summary(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(dre['total_revenue'], '400.00')
        self.assertEqual(dre['total_expenses'], '100.00')
        self.assertEqual(dre['net_result'], '300.00')
        self.assertEqual(dre['revenue_by_category'][0]['category'], 'DIZIMO')

    def test_build_dre_summary_from_preview_rows(self):
        dre = services.build_dre_summary(
            self.congregation, self.year, self.month,
            entries_rows=[
                {'category': 'DIZIMO', 'amount': Decimal('100.00')},
                {'category': 'OFERTA', 'amount': Decimal('50.00')},
            ],
            exits_rows=[
                {'description': 'Prebenda pastoral', 'amount': Decimal('10.00')},
            ],
        )

        self.assertEqual(dre['total_revenue'], '150.00')
        self.assertEqual(dre['total_expenses'], '10.00')

    def test_audit_tither_repeat(self):
        tither_a = self._tither('Ana')
        tither_b = self._tither('Bia')
        tither_c = self._tither('Carla')
        self._tithe(tither_a, '10.00', month=5)
        self._tithe(tither_b, '10.00', month=5)
        self._tithe(tither_a, '10.00', month=6)
        self._tithe(tither_c, '10.00', month=6)

        audit = services.audit_tither_repeat(
            self.congregation, self.year, 6,
        )

        self.assertEqual(audit['base_count'], 2)
        self.assertEqual(audit['current_count'], 2)
        self.assertEqual(audit['repeated_count'], 1)
        self.assertEqual(audit['repeat_percent'], '50.00')
        self.assertFalse(audit['ok'])
        self.assertEqual([m['name'] for m in audit['missing_members']], ['Bia'])

    def test_audit_tither_repeat_without_base(self):
        audit = services.audit_tither_repeat(
            self.congregation, self.year, 1,
        )

        self.assertIsNone(audit['repeat_percent'])
        self.assertFalse(audit['ok'])

    def test_prebenda_check(self):
        self._entry(DepartmentCategory.DIZIMO, '1000.00')
        self._exit('Prebenda pastoral', '100.00', category=DepartmentCategory.ESPECIAL)

        check = services.prebenda_check(
            self.congregation, self.year, self.month,
        )

        self.assertEqual(check['expected'], '100.00')
        self.assertEqual(check['recorded'], '100.00')
        self.assertTrue(check['ok'])

    def test_validation_checks_for_sede_and_congregation(self):
        self._entry(DepartmentCategory.DIZIMO, '1000.00')
        self._exit('Prebenda pastoral', '100.00')

        sede_checks = services.build_validation_checks(
            self.sede, self.year, self.month,
        )
        congregation_checks = services.build_validation_checks(
            self.congregation, self.year, self.month,
        )

        self.assertIn('prebenda', sede_checks)
        self.assertNotIn('prebenda', congregation_checks)
        self.assertNotIn(
            'PREBENDA',
            [item['nature'] for item in congregation_checks['nature_summary']],
        )


class SpreadsheetGenerationTests(FinanceServiceFixture):
    def setUp(self):
        super().setUp()
        self._entry(DepartmentCategory.DIZIMO, '1000.00')
        self._entry(DepartmentCategory.OFERTA, '250.00', day=6)
        self._exit('Prebenda pastoral', '100.00')
        self._exit('Energia', '80.00', day=11)

    def _upload(self, name, content):
        return SimpleUploadedFile(name, content)

    def test_generate_and_parse_caixa(self):
        content = services.generate_filled_caixa(
            self.congregation, self.year, self.month,
        )
        parsed = services.parse_caixa_sheet(
            self._upload('caixa.xls', content),
        )

        self.assertTrue(content.startswith(b'\xd0\xcf\x11\xe0'))
        self.assertIn('sections', parsed)
        self.assertIn('total', parsed)

    def test_generate_and_parse_regional_report(self):
        content = services.generate_filled_regional_report(
            self.congregation, self.year, self.month,
        )
        parsed = services.parse_regional_report_sheet(
            self._upload('relatorio.xls', content),
        )

        self.assertTrue(content.startswith(b'\xd0\xcf\x11\xe0'))
        self.assertIn('movement', parsed)
        self.assertIn('remittance', parsed)

    def test_generate_national_report(self):
        content = services.generate_filled_national_report(
            self.congregation, self.year, self.month,
        )

        self.assertTrue(content.startswith(b'PK'))

    def test_generate_entries_and_parse_roundtrip(self):
        content = services.generate_filled_entries(
            self.congregation, self.year, self.month,
        )
        rows, errors = services.parse_entries_sheet(
            self._upload('entradas.xlsx', content),
            self.year, self.month,
        )

        self.assertEqual(errors, [])
        self.assertTrue(rows)

    def test_generate_exits_and_parse_roundtrip(self):
        content = services.generate_filled_exits(
            self.congregation, self.year, self.month,
        )
        rows, errors = services.parse_exits_sheet(
            self._upload('saidas.xlsx', content),
            self.year, self.month,
        )

        self.assertEqual(errors, [])
        self.assertTrue(rows)

    def test_inspect_spreadsheet_of_generated_entries(self):
        content = services.generate_filled_entries(
            self.congregation, self.year, self.month,
        )

        inspection = services.inspect_spreadsheet(
            self._upload('entradas.xlsx', content), 'entries',
        )

        self.assertIn('headers', inspection)
        self.assertIn('expected', inspection)

    def test_generate_closings_export_period_and_annual(self):
        period = services.generate_closings_export(
            self.congregation, self.year, 'period', month=self.month,
        )
        annual = services.generate_closings_export(
            self.congregation, self.year, 'annual',
        )

        self.assertTrue(period.startswith(b'PK'))
        self.assertTrue(annual.startswith(b'PK'))
        with self.assertRaises(ValueError):
            services.generate_closings_export(
                self.congregation, self.year, 'period',
            )

    def test_import_spreadsheets_dry_run_and_commit(self):
        entries_file = self._upload(
            'entradas.xlsx',
            services.generate_filled_entries(
                self.congregation, self.year, self.month,
            ),
        )
        exits_file = self._upload(
            'saidas.xlsx',
            services.generate_filled_exits(
                self.congregation, self.year, self.month,
            ),
        )

        dry = services.import_spreadsheets(
            self.congregation,
            {'entries': entries_file, 'exits': exits_file},
            year=self.year, month=self.month, dry_run=True,
        )
        self.assertTrue(dry['dry_run'])
        self.assertGreaterEqual(dry['entries_imported'], 1)

        entries_file.seek(0)
        exits_file.seek(0)
        committed = services.import_spreadsheets(
            self.congregation,
            {'entries': entries_file, 'exits': exits_file},
            year=self.year, month=self.month,
        )

        self.assertFalse(committed['dry_run'])
        self.assertGreaterEqual(committed['entries_imported'], 1)
        self.assertGreaterEqual(committed['exits_imported'], 1)

    def test_import_spreadsheets_rejects_invalid_competence(self):
        with self.assertRaises(ValueError):
            services.import_spreadsheets(
                self.congregation, {}, year=2026, month=13,
            )

    def test_to_decimal_variants(self):
        self.assertIsNone(services._to_decimal(None))
        self.assertEqual(services._to_decimal(1), Decimal('1'))
        self.assertEqual(services._to_decimal(1.5), Decimal('1.5'))
        self.assertEqual(
            services._to_decimal('R$ 1.234,56'), Decimal('1234.56'),
        )
        self.assertIsNone(services._to_decimal('invalido'))
        self.assertEqual(services._num(None, Decimal('9.00')), Decimal('9.00'))
