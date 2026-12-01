"""Testes de redação e log estruturado do link de carteirinha."""
from django.test import TestCase

from accounts import card_links
from core.logging import redact_sensitive_data


class CardLinkLoggingTests(TestCase):
    def test_redacts_cartao_token_in_path(self):
        self.assertEqual(
            redact_sensitive_data('/cartao/abc123XYZ'),
            '/cartao/***',
        )

    def test_redacts_token_in_message(self):
        self.assertEqual(
            redact_sensitive_data('token=abc123'),
            'token=***',
        )

    def test_log_event_has_no_token(self):
        with self.assertLogs('accounts.card_links', level='INFO') as captured:
            card_links.log_card_link_event('exchange', 'success', 12.3)

        output = captured.output[0]
        self.assertIn('card_link_exchange', output)
        self.assertNotIn('token', output)
