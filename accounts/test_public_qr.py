"""Testes da validação pública mínima de carteirinha por QR.

Cobrem o contrato fechado, a regra de nome parcial, o 404 genérico, os
headers de não indexação, a ausência de PII e o log estruturado sem
código/token. Nenhum dado real de fiel é usado.
"""
import json
from datetime import date

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import AuditEvent, Church, Member
from accounts.services import format_public_display_name, normalize_qr_code
from core.logging import JsonLogFormatter, RedactingFormatter

ALLOWED_TOP_LEVEL_KEYS = {'valid', 'subject'}
ALLOWED_SUBJECT_KEYS = {
    'display_name',
    'status',
    'church_name',
    'card_number',
    'valid_until',
}
FORBIDDEN_KEYS = {
    'kind',
    'code',
    'context',
    'checked_at',
    'qr_url',
    'name',
    'photo',
    'church_city',
    'church_state',
    'status_display',
    'role_title',
    'profession',
    'cpf',
    'street',
    'number',
    'complement',
    'neighborhood',
    'city',
    'state',
    'phone',
    'birth_date',
    'baptism_date',
    'marriage_date',
    'marital_status',
    'ministry_areas',
    'public_hash',
    'qr_hash',
    'form_completion_hash',
    'notes',
}
ROBOTS_HEADERS = {
    'X-Robots-Tag': 'noindex, nofollow, noarchive, nosnippet',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
}


def _walk_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_keys(child)


class PublicQrValidationContractTests(TestCase):
    def setUp(self):
        self.church = Church.objects.create(
            name='Igreja Exemplo',
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
            is_approved=True,
            card_valid_until=date(2026, 12, 31),
        )
        self.member = Member.objects.create(
            church=self.church,
            name='Maria da Silva',
            cpf='12345678901',
            phone='(83) 99999-1111',
            card_number='00123',
            status=Member.Status.ACTIVE,
        )
        self.client = APIClient()
        self.url = reverse(
            'public-qr-validation', args=[self.member.qr_hash],
        )

    def assert_public_qr_contract(self, payload):
        self.assertEqual(set(payload), ALLOWED_TOP_LEVEL_KEYS)
        self.assertIsInstance(payload['valid'], bool)
        self.assertTrue(payload['valid'])
        subject = payload['subject']
        self.assertEqual(set(subject), ALLOWED_SUBJECT_KEYS)
        self.assertIsInstance(subject['display_name'], str)
        self.assertEqual(subject['status'], Member.Status.ACTIVE)
        self.assertIsInstance(subject['church_name'], str)
        self.assertIsInstance(subject['card_number'], str)
        self.assertIn(
            subject['valid_until'],
            (None, date(2026, 12, 31).strftime('%d/%m/%Y')),
        )

    def assert_no_pii(self, payload):
        leaked_keys = set(_walk_keys(payload)) & FORBIDDEN_KEYS
        self.assertEqual(leaked_keys, set())
        serialized = json.dumps(payload, ensure_ascii=False)
        forbidden_values = {
            self.member.name,
            self.member.cpf,
            self.member.phone,
            self.member.qr_hash,
            self.member.public_hash,
        }
        for value in forbidden_values:
            if value:
                self.assertNotIn(value, serialized)

    def test_contract_returns_only_allowed_fields(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assert_public_qr_contract(response.json())
        self.assert_no_pii(response.json())

    def test_contract_formats_partial_name_status_card_and_validity(self):
        response = self.client.get(self.url)

        subject = response.json()['subject']
        self.assertEqual(subject['display_name'], 'Maria S.')
        self.assertEqual(subject['status'], 'ACTIVE')
        self.assertEqual(subject['church_name'], 'Igreja Exemplo')
        self.assertEqual(subject['card_number'], '00123')
        self.assertEqual(subject['valid_until'], '31/12/2026')

    def test_empty_card_number_and_null_valid_until(self):
        self.church.card_valid_until = None
        self.church.save(update_fields=['card_valid_until'])
        self.member.card_number = ''
        self.member.save(update_fields=['card_number'])

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        subject = response.json()['subject']
        self.assertEqual(subject['card_number'], '')
        self.assertIsNone(subject['valid_until'])

    def test_partial_name_matrix(self):
        cases = {
            'Maria da Silva': 'Maria S.',
            'Maria de Fátima Souza': 'Maria S.',
            'João Silva Neto': 'João S.',
            'João Neto': 'João N.',
            'Ana': 'Ana',
            "José D'Ávila": 'José D.',
            'Jean-Luc Picard': 'Jean-Luc P.',
            'Ângela Ávila': 'Ângela Á.',
            '  Maria   da  Silva  ': 'Maria S.',
            'Pedro de': 'Pedro',
            'de da dos': '',
            '': '',
            None: '',
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(format_public_display_name(name), expected)

    def test_partial_name_never_returns_full_name(self):
        for name in ('Maria da Silva', 'João Silva Neto', 'Ana Paula Souza'):
            with self.subTest(name=name):
                self.assertNotEqual(format_public_display_name(name), name)

    def test_404_is_identical_for_unknown_inactive_member_and_church(self):
        code = self.member.qr_hash

        unknown = self.client.get(
            reverse('public-qr-validation', args=['XXXXXXXX']),
        )
        self.assertEqual(unknown.status_code, 404)

        self.member.status = Member.Status.INACTIVE
        self.member.save(update_fields=['status'])
        inactive_member = self.client.get(
            reverse('public-qr-validation', args=[code]),
        )

        self.member.status = Member.Status.ACTIVE
        self.member.save(update_fields=['status'])
        self.church.status = 'REJECTED'
        self.church.save(update_fields=['status'])
        rejected_church = self.client.get(
            reverse('public-qr-validation', args=[code]),
        )

        expected_body = {'detail': 'QR code inválido.'}
        for response in (unknown, inactive_member, rejected_church):
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), expected_body)
            for header, value in ROBOTS_HEADERS.items():
                self.assertEqual(response[header], value)

    def test_normalizes_code_case_spaces_and_url(self):
        code = self.member.qr_hash
        lowered = code.lower()

        lower_response = self.client.get(
            reverse('public-qr-validation', args=[lowered]),
        )
        spaced_response = self.client.get(
            f'/api/accounts/public/qr/%20{lowered}%20/validate/',
        )

        self.assertEqual(lower_response.status_code, 200)
        self.assertEqual(spaced_response.status_code, 200)
        self.assertEqual(normalize_qr_code(lowered), code)
        self.assertEqual(
            normalize_qr_code(f'https://exemplo.test/validar/{lowered}'),
            code,
        )
        self.assertEqual(
            normalize_qr_code(f'  https://exemplo.test/validar/{lowered}/?x=1  '),
            code,
        )

    def test_protection_headers_on_success_and_404(self):
        success = self.client.get(self.url)
        missing = self.client.get(
            reverse('public-qr-validation', args=['XXXXXXXX']),
        )

        for response in (success, missing):
            for header, value in ROBOTS_HEADERS.items():
                self.assertEqual(response[header], value)

    def test_does_not_expose_photo_or_pii(self):
        response = self.client.get(self.url)

        serialized = json.dumps(response.json(), ensure_ascii=False)
        self.assertNotIn('photo', serialized)
        self.assert_no_pii(response.json())

    def test_does_not_log_name_cpf_phone_code_or_token(self):
        with self.assertLogs('accounts.viewsets', level='INFO') as captured:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        combined = '\n'.join(captured.output)
        self.assertIn('public_qr_validation', combined)
        for value in (
            self.member.name,
            self.member.cpf,
            self.member.phone,
            self.member.qr_hash,
            self.member.public_hash,
        ):
            self.assertNotIn(value, combined)

    def test_structured_log_has_trace_fields_and_event(self):
        with self.assertLogs('accounts.viewsets', level='INFO') as captured:
            response = self.client.get(
                self.url, HTTP_TRACEPARENT=(
                    '00-4bf92f3577b34da6a3ce929d0e0e4736-'
                    '00f067aa0ba902b7-01'
                ),
            )

        record = next(
            item for item in captured.records
            if item.getMessage().startswith('public_qr_validation')
        )
        log_payload = json.loads(JsonLogFormatter().format(record))
        for field in (
            'timestamp', 'level', 'logger', 'message',
            'request_id', 'trace_id', 'span_id',
        ):
            self.assertIn(field, log_payload)
            self.assertTrue(log_payload[field])

        trace_id, span_id = response['traceparent'].split('-')[1:3]
        self.assertEqual(log_payload['request_id'], response['X-Request-ID'])
        self.assertEqual(log_payload['trace_id'], trace_id)
        self.assertEqual(log_payload['span_id'], span_id)

        event = json.loads(record.getMessage().split(' ', 1)[1])
        self.assertEqual(event['event'], 'public_qr_validation')
        self.assertEqual(event['result'], 'valid')
        self.assertGreaterEqual(event['duration_ms'], 0)

    def test_structured_log_marks_invalid_result_without_code(self):
        with self.assertLogs('accounts.viewsets', level='INFO') as captured:
            self.client.get(
                reverse('public-qr-validation', args=['XXXXXXXX']),
            )

        record = next(
            item for item in captured.records
            if item.getMessage().startswith('public_qr_validation')
        )
        event = json.loads(record.getMessage().split(' ', 1)[1])
        self.assertEqual(event['result'], 'invalid')
        self.assertNotIn('XXXXXXXX', record.getMessage())

    def test_request_log_redacts_qr_code_from_path(self):
        with self.assertLogs('django.request', level='WARNING') as captured:
            self.client.get(
                reverse('public-qr-validation', args=['XXXXXXXX']),
            )

        records = [
            record for record in captured.records
            if 'XXXXXXXX' in record.getMessage()
        ]
        self.assertTrue(records)
        for record in records:
            self.assertNotIn('XXXXXXXX', JsonLogFormatter().format(record))
            self.assertNotIn(
                'XXXXXXXX',
                RedactingFormatter('%(message)s').format(record),
            )

    def test_public_validation_does_not_create_audit_event(self):
        self.client.get(self.url)

        self.assertEqual(AuditEvent.objects.count(), 0)

    def test_preexisting_qr_hash_keeps_working_without_regeneration(self):
        member = Member.objects.create(
            church=self.church,
            name='Pedro de Souza',
            qr_hash='8ZQ662B5',
            status=Member.Status.ACTIVE,
        )

        response = self.client.get(
            reverse('public-qr-validation', args=['8ZQ662B5']),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['subject']['display_name'], 'Pedro S.')
        member.refresh_from_db()
        self.assertEqual(member.qr_hash, '8ZQ662B5')
