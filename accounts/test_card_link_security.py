"""Segurança dos endpoints públicos: respostas genéricas e headers (US4)."""
import hashlib
from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import card_links
from accounts.factories import make_church, make_member
from accounts.models import CardAccessLink

PUBLIC_HEADERS = {
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Robots-Tag': 'noindex, nofollow, noarchive, nosnippet',
}


@override_settings(FRONTEND_URL='https://app.exemplo')
class CardLinkSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.church = make_church(
            'Igreja Segurança',
            card_valid_until=date(2027, 12, 31),
        )
        self.member = make_member(
            self.church,
            name='Maria Segurança',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
        )
        self.client = APIClient()

    def _link(self, token, state=CardAccessLink.State.ACTIVE, expires_in_days=7):
        return CardAccessLink.objects.create(
            church=self.church,
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='5583999990001',
            token_hash=card_links.hash_token(token),
            state=state,
            expires_at=timezone.now() + timedelta(days=expires_in_days),
            max_attempts=5,
        )

    def _exchange(self, token):
        return self.client.post(
            reverse('public-card-link-exchange'),
            {'token': token},
            format='json',
        )

    def test_all_terminal_states_share_the_same_generic_response(self):
        states = [
            CardAccessLink.State.EXPIRED,
            CardAccessLink.State.BLOCKED,
            CardAccessLink.State.REVOKED,
            CardAccessLink.State.CONSUMED,
        ]
        responses = [self._exchange('inexistente')]
        for index, state in enumerate(states):
            token = f'token-{state}-{index}'
            link = self._link(token, state=state)
            if state == CardAccessLink.State.EXPIRED:
                link.expires_at = timezone.now() - timedelta(seconds=1)
                link.save(update_fields=['expires_at'])
            responses.append(self._exchange(token))

        for response in responses:
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {'detail': 'Link inválido.'})
            for header, value in PUBLIC_HEADERS.items():
                self.assertEqual(response[header], value)

    def test_exchange_does_not_consume_active_link(self):
        link = self._link('active-token')

        first = self._exchange('active-token')
        second = self._exchange('active-token')

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        link.refresh_from_db()
        self.assertEqual(link.state, CardAccessLink.State.ACTIVE)
        self.assertIsNone(link.consumed_at)

    def test_terminal_link_does_not_expose_member_or_token(self):
        token = 'blocked-secret-token'
        self._link(token, state=CardAccessLink.State.BLOCKED)

        response = self._exchange(token)
        body = response.content.decode()

        self.assertNotIn(token, body)
        self.assertNotIn(self.member.name, body)
        self.assertNotIn('Igreja Segurança', body)
        self.assertNotIn('Maria', body)

    def test_rate_limit_is_generic_and_keeps_headers(self):
        for _ in range(30):
            self._exchange('inexistente')

        response = self._exchange('inexistente')

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json(), {'detail': 'Link inválido.'})
        for header, value in PUBLIC_HEADERS.items():
            self.assertEqual(response[header], value)

