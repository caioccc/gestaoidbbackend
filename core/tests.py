"""Testes de correlação de requisições e logging estruturado (research.md D6)."""
import json
import logging
import re

from django.test import TestCase

from core.logging import JsonLogFormatter, redact_sensitive_data

TRACEPARENT_RE = re.compile(
    r'^00-(?P<trace_id>[0-9a-f]{32})-(?P<span_id>[0-9a-f]{16})-[0-9a-f]{2}$'
)


class RequestCorrelationMiddlewareTests(TestCase):
    def test_generates_request_id_and_traceparent(self):
        response = self.client.get('/healthz/')

        self.assertRegex(response['X-Request-ID'], r'^[0-9a-f]{32}$')
        match = TRACEPARENT_RE.match(response['traceparent'])
        self.assertIsNotNone(match)

    def test_echoes_request_id_from_client(self):
        response = self.client.get(
            '/healthz/', HTTP_X_REQUEST_ID='cliente-12345678',
        )

        self.assertEqual(response['X-Request-ID'], 'cliente-12345678')

    def test_invalid_request_id_is_replaced(self):
        response = self.client.get(
            '/healthz/', HTTP_X_REQUEST_ID='id com espaços e acentos á',
        )

        self.assertRegex(response['X-Request-ID'], r'^[0-9a-f]{32}$')

    def test_reuses_trace_id_and_generates_server_span(self):
        client_trace_id = '4bf92f3577b34da6a3ce929d0e0e4736'
        client_span_id = '00f067aa0ba902b7'
        response = self.client.get(
            '/healthz/',
            HTTP_TRACEPARENT=f'00-{client_trace_id}-{client_span_id}-01',
        )

        match = TRACEPARENT_RE.match(response['traceparent'])
        self.assertIsNotNone(match)
        self.assertEqual(match.group('trace_id'), client_trace_id)
        self.assertNotEqual(match.group('span_id'), client_span_id)

    def test_invalid_traceparent_is_replaced(self):
        response = self.client.get(
            '/healthz/', HTTP_TRACEPARENT='invalido',
        )

        self.assertIsNotNone(TRACEPARENT_RE.match(response['traceparent']))

    def test_cors_preflight_allows_correlation_headers(self):
        response = self.client.options(
            '/api/accounts/login/',
            HTTP_ORIGIN='http://localhost:3000',
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type,x-request-id,traceparent',
        )

        allowed = response['access-control-allow-headers'].lower()
        self.assertIn('x-request-id', allowed)
        self.assertIn('traceparent', allowed)


class StructuredLoggingTests(TestCase):
    def _record(self, message):
        record = logging.LogRecord(
            name='core.teste',
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg=message,
            args=(),
            exc_info=None,
        )
        record.request_id = 'req-1'
        record.trace_id = 'trace-1'
        record.span_id = 'span-1'
        return record

    def test_json_formatter_outputs_correlation_fields(self):
        payload = json.loads(
            JsonLogFormatter().format(self._record('mensagem de teste'))
        )

        self.assertEqual(payload['level'], 'INFO')
        self.assertEqual(payload['logger'], 'core.teste')
        self.assertEqual(payload['message'], 'mensagem de teste')
        self.assertEqual(payload['request_id'], 'req-1')
        self.assertEqual(payload['trace_id'], 'trace-1')
        self.assertEqual(payload['span_id'], 'span-1')

    def test_redacts_sensitive_values(self):
        message = (
            'email=maria@exemplo.invalid password=segredo123 '
            'token=abc123 cpf=123.456.789-00'
        )
        redacted = redact_sensitive_data(message)

        self.assertNotIn('maria@exemplo.invalid', redacted)
        self.assertNotIn('segredo123', redacted)
        self.assertNotIn('abc123', redacted)
        self.assertNotIn('123.456.789-00', redacted)

    def test_json_formatter_applies_redaction(self):
        payload = json.loads(
            JsonLogFormatter().format(
                self._record('contato: maria@exemplo.invalid')
            )
        )

        self.assertNotIn('maria@exemplo.invalid', payload['message'])
