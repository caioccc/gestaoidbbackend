"""Cobertura dos endpoints financeiros (remediação do piso de 80%)."""
from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import ChurchMembership

from .models import (
    CalendarEvent,
    DepartmentCategory,
    FinancialEntry,
    FinancialExit,
    MonthlyClosing,
    TitheRecord,
    Tither,
)


class FinanceViewSetFixture(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Endpoints')
        self.congregation = make_congregation(self.sede)
        self.tesoureiro = make_user_with_membership(
            'tesoureiro@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.TESOUREIRO,
        )
        self.tesoureiro_sede = make_user_with_membership(
            'tesoureiro-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.TESOUREIRO,
        )
        self.admin = make_user(
            'admin-financeiro@exemplo.invalid',
            church=self.congregation,
            is_staff=True,
        )
        self.year = 2026
        self.month = 6
        self.entry = FinancialEntry.objects.create(
            church=self.congregation,
            date=date(self.year, self.month, 5),
            service_description='Culto de Teste',
            category=DepartmentCategory.DIZIMO,
            amount=Decimal('1000.00'),
        )
        self.exit = FinancialExit.objects.create(
            church=self.congregation,
            date=date(self.year, self.month, 10),
            description='Prebenda pastoral',
            category=DepartmentCategory.ESPECIAL,
            amount=Decimal('100.00'),
        )
        self.tither = Tither.objects.create(
            church=self.congregation, name='Dizimista Teste',
        )
        TitheRecord.objects.create(
            tither=self.tither, year=self.year, month=self.month,
            amount=Decimal('1000.00'),
        )

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _query(self):
        return {'year': self.year, 'month': self.month}


class LedgerViewSetTests(FinanceViewSetFixture):
    def test_entries_crud_and_filters(self):
        client = self._client(self.tesoureiro)

        listing = client.get(
            reverse('entry-list'),
            {'start_date': '2026-06-01', 'end_date': '2026-06-30'},
        )
        created = client.post(
            reverse('entry-list'),
            {
                'date': '2026-06-15',
                'service_description': 'Culto Extra',
                'category': DepartmentCategory.OFERTA,
                'amount': '250.00',
            },
            format='json',
        )
        detail = client.get(reverse('entry-detail', args=[created.data['id']]))
        updated = client.patch(
            reverse('entry-detail', args=[created.data['id']]),
            {'amount': '300.00'},
            format='json',
        )
        removed = client.delete(
            reverse('entry-detail', args=[created.data['id']]),
        )

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(removed.status_code, 204)

    def test_entry_rejects_non_positive_amount(self):
        response = self._client(self.tesoureiro).post(
            reverse('entry-list'),
            {
                'date': '2026-06-15',
                'service_description': 'Inválido',
                'category': DepartmentCategory.OFERTA,
                'amount': '0.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_exits_crud(self):
        client = self._client(self.tesoureiro)

        listing = client.get(reverse('exit-list'))
        created = client.post(
            reverse('exit-list'),
            {
                'date': '2026-06-20',
                'description': 'Material de limpeza',
                'category': DepartmentCategory.ESPECIAL,
                'amount': '45.00',
            },
            format='json',
        )
        updated = client.patch(
            reverse('exit-detail', args=[created.data['id']]),
            {'amount': '50.00'},
            format='json',
        )
        removed = client.delete(
            reverse('exit-detail', args=[created.data['id']]),
        )

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(removed.status_code, 204)

    def test_tither_crud_and_tithe_records(self):
        client = self._client(self.tesoureiro)

        listing = client.get(reverse('tither-list'))
        created = client.post(
            reverse('tither-list'),
            {'name': 'Novo Dizimista', 'is_anonymous': False},
            format='json',
        )
        months = [None] * 12
        months[5] = '150.00'
        records = client.patch(
            reverse('tither-tithe-records', args=[created.data['id']]),
            {'year': self.year, 'months': months},
            format='json',
        )
        invalid = client.patch(
            reverse('tither-tithe-records', args=[created.data['id']]),
            {'year': self.year, 'months': ['1.00']},
            format='json',
        )
        removed = client.delete(
            reverse('tither-detail', args=[created.data['id']]),
        )

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(records.status_code, 200)
        self.assertEqual(records.data['months'][5], '150.00')
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(removed.status_code, 204)

    def test_dashboard_and_dre(self):
        client = self._client(self.tesoureiro)

        summary = client.get(reverse('dashboard-summary'), {'year': self.year})
        dre = client.get(reverse('dre-summary'), self._query())

        self.assertEqual(summary.status_code, 200)
        self.assertEqual(
            Decimal(summary.data['total_entries']), Decimal('1000.00'),
        )
        self.assertEqual(dre.status_code, 200)
        self.assertEqual(dre.data['total_revenue'], '1000.00')

    def test_reconciliation_matrix_and_repeat_audit(self):
        client = self._client(self.tesoureiro)

        reconciliation = client.get(
            reverse('tithers-reconciliation'), self._query(),
        )
        matrix = client.get(reverse('tithers-matrix'), {'year': self.year})
        repeat = client.get(
            reverse('tither-repeat-audit'), self._query(),
        )

        self.assertEqual(reconciliation.status_code, 200)
        self.assertEqual(reconciliation.data['status'], 'CONCILIADO')
        self.assertEqual(matrix.status_code, 200)
        self.assertEqual(matrix.data['grand_total'], '1000.00')
        self.assertEqual(repeat.status_code, 200)

    def test_invalid_month_is_rejected(self):
        client = self._client(self.tesoureiro)

        for url_name in (
            'tithers-reconciliation',
            'tither-repeat-audit',
            'monthly-validation',
            'reports-regional',
        ):
            with self.subTest(url_name=url_name):
                response = client.get(
                    reverse(url_name), {'year': self.year, 'month': 13},
                )
                self.assertEqual(response.status_code, 400)


class ClosingsAndReportsTests(FinanceViewSetFixture):
    def test_monthly_closings_list_and_toggle(self):
        client = self._client(self.tesoureiro)

        listing = client.get(reverse('monthly-closings'), {'year': self.year})
        toggle_url = (
            reverse('monthly-closings')
            + f'?year={self.year}&month={self.month}'
        )
        closed = client.post(toggle_url, {'closed': True}, format='json')
        reopened = client.post(toggle_url, {'closed': False}, format='json')
        invalid = client.post(toggle_url, {'closed': 'sim'}, format='json')

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.data['months']), 12)
        self.assertTrue(closed.data['is_closed'])
        self.assertFalse(reopened.data['is_closed'])
        self.assertEqual(invalid.status_code, 400)

    def test_monthly_validation_flow(self):
        client = self._client(self.tesoureiro)

        validation_url = (
            reverse('monthly-validation')
            + f'?year={self.year}&month={self.month}'
        )
        before = client.get(validation_url)
        rejected = client.post(
            validation_url,
            {'action': 'reject', 'note': 'Falta comprovante'},
            format='json',
        )
        not_closed = client.post(
            validation_url, {'action': 'approve'}, format='json',
        )
        MonthlyClosing.objects.filter(
            church=self.congregation, year=self.year, month=self.month,
        ).update(is_closed=True)
        approved = client.post(
            validation_url, {'action': 'approve'}, format='json',
        )
        invalid = client.post(
            validation_url, {'action': 'outra'}, format='json',
        )

        self.assertEqual(before.status_code, 200)
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(
            rejected.data['rejected_by_treasury'], self.tesoureiro.id,
        )
        self.assertEqual(not_closed.status_code, 400)
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(invalid.status_code, 400)

    def test_regional_report_only_for_sede(self):
        congregation = self._client(self.tesoureiro).get(
            reverse('reports-regional'), self._query(),
        )
        sede = self._client(self.tesoureiro_sede).get(
            reverse('reports-regional'), self._query(),
        )

        self.assertEqual(congregation.status_code, 400)
        self.assertEqual(sede.status_code, 200)
        self.assertIn('remittance', sede.data)

    def test_regional_pdf_and_spreadsheets(self):
        client = self._client(self.tesoureiro_sede)

        pdf = client.get(reverse('reports-regional-pdf'), self._query())
        xls = client.get(reverse('reports-regional-xls'), self._query())
        national = client.get(reverse('reports-national-xlsx'), self._query())
        caixa = client.get(reverse('reports-caixa-download'), self._query())

        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertEqual(xls.status_code, 200)
        self.assertEqual(national.status_code, 200)
        self.assertEqual(caixa.status_code, 200)

    def test_local_exports(self):
        client = self._client(self.tesoureiro)

        for url_name in (
            'export-entries',
            'export-exits',
        ):
            with self.subTest(url_name=url_name):
                response = client.get(reverse(url_name), self._query())
                self.assertEqual(response.status_code, 200)
        annual = client.get(
            reverse('export-closings'), {'year': self.year, 'mode': 'annual'},
        )
        period = client.get(
            reverse('export-closings'),
            {'year': self.year, 'month': self.month, 'mode': 'period'},
        )

        self.assertEqual(annual.status_code, 200)
        self.assertEqual(period.status_code, 200)

    def test_categories_and_template_download(self):
        client = self._client(self.tesoureiro)

        categories = client.get(reverse('categories'))
        template = client.get(
            reverse('template-download', args=['entries']),
        )
        unknown = client.get(
            reverse('template-download', args=['desconhecido']),
        )

        self.assertEqual(categories.status_code, 200)
        self.assertEqual(template.status_code, 200)
        self.assertEqual(unknown.status_code, 404)


class CalendarEventEndpointTests(FinanceViewSetFixture):
    def _event_payload(self):
        return {
            'title': 'Culto Especial',
            'category': CalendarEvent.Category.CULTO,
            'audience': CalendarEvent.Audience.GENERAL,
            'date': '2026-06-15',
        }

    def test_calendar_event_crud_and_table(self):
        client = self._client(self.tesoureiro)

        created = client.post(
            reverse('calendar-event-list'), self._event_payload(), format='json',
        )
        listing = client.get(reverse('calendar-event-list'))
        table = client.get(
            reverse('calendar-event-table'), self._query(),
        )
        updated = client.patch(
            reverse('calendar-event-detail', args=[created.data['id']]),
            {'title': 'Culto Alterado'},
            format='json',
        )
        removed = client.delete(
            reverse('calendar-event-detail', args=[created.data['id']]),
        )

        self.assertEqual(created.status_code, 201)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(table.status_code, 200)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(removed.status_code, 204)


class AdminFinanceEndpointsTests(FinanceViewSetFixture):
    def test_admin_church_endpoints(self):
        client = self._client(self.admin)
        church_id = self.congregation.id

        dashboard = client.get(
            reverse('admin-church-dashboard', args=[church_id]),
            {'year': self.year},
        )
        dre = client.get(
            reverse('admin-church-dre-summary', args=[church_id]),
            self._query(),
        )
        closings = client.get(
            reverse('admin-church-monthly-closings', args=[church_id]),
            {'year': self.year},
        )
        validation = client.get(
            reverse('admin-church-monthly-validation', args=[church_id]),
            self._query(),
        )
        entries = client.get(
            reverse('admin-church-entries-list', args=[church_id]),
        )
        export_entries = client.get(
            reverse('admin-church-export-entries', args=[church_id]),
            self._query(),
        )
        national = client.get(
            reverse('admin-church-reports-national-xlsx', args=[church_id]),
            self._query(),
        )
        caixa = client.get(
            reverse('admin-church-reports-caixa-download', args=[church_id]),
            self._query(),
        )

        for response in (
            dashboard, dre, closings, validation, entries,
            export_entries, national, caixa,
        ):
            self.assertEqual(response.status_code, 200)

    def test_admin_regional_report_for_sede(self):
        client = self._client(self.admin)

        report = client.get(
            reverse('admin-church-reports-regional', args=[self.sede.id]),
            self._query(),
        )
        pdf = client.get(
            reverse('admin-church-reports-regional-pdf', args=[self.sede.id]),
            self._query(),
        )

        self.assertEqual(report.status_code, 200)
        self.assertEqual(pdf.status_code, 200)
