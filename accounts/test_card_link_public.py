"""Contratos públicos de troca, confirmação e sessão do link (US2/US4)."""
import hashlib
import json
from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import card_links
from accounts.factories import make_church, make_member, make_user_with_membership
from accounts.models import AuditEvent, CardAccessLink, CardViewSession, ChurchMembership, MemberRelative

PUBLIC_HEADERS = {
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Robots-Tag': 'noindex, nofollow, noarchive, nosnippet',
}


def _first_name(name):
    return (name or '').split(' ', 1)[0]


@override_settings(FRONTEND_URL='https://app.exemplo')
class CardLinkPublicTests(TestCase):
    def setUp(self):
        cache.clear()
        self.church = make_church(
            'Igreja Pública',
            card_valid_until=date(2027, 12, 31),
            card_primary_color='#0f766e',
            card_secondary_color='#0ea5e9',
            card_front_phrase='Membro em Comunhão',
            card_back_phrase='Verso da carteirinha',
        )
        self.staff = make_user_with_membership(
            'secretaria.publica@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.adult = make_member(
            self.church,
            name='Maria Clara de Souza',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
            cpf='11122233344',
            street='Rua das Acácias',
            number='45',
            neighborhood='Jardim Teste',
            city='Campina Grande',
            state='PB',
        )
        self.spouse = make_member(
            self.church,
            name='João da Silva',
            birth_date=date(1983, 7, 9),
            phone='(83) 98888-0002',
        )
        self.minor = make_member(
            self.church,
            name='Ana Beatriz de Souza',
            birth_date=date(2012, 9, 3),
            phone='(83) 97777-0003',
        )
        MemberRelative.objects.create(
            member=self.adult,
            name=self.spouse.name,
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=self.spouse.birth_date,
            phone=self.spouse.phone,
        )
        MemberRelative.objects.create(
            member=self.adult,
            name=self.minor.name,
            kinship=MemberRelative.Kinship.FILHO,
            birth_date=self.minor.birth_date,
            phone=self.minor.phone,
        )
        self.guardian_relative = MemberRelative.objects.create(
            member=self.minor,
            name=self.adult.name,
            kinship=MemberRelative.Kinship.PAI,
            birth_date=self.adult.birth_date,
            phone=self.adult.phone,
            is_guardian=True,
        )
        self.client = APIClient()

    def _create_adult_link(self, phone=None, include_family=False):
        return card_links.create_staff_link(
            member=self.adult,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=phone or self.adult.phone,
            created_by=self.staff,
            include_family=include_family,
        )

    def _create_minor_direct_link(self):
        return card_links.create_staff_link(
            member=self.minor,
            link_type=CardAccessLink.LinkType.MINOR_DIRECT,
            created_by=self.staff,
        )

    def _create_guardian_link(self):
        return card_links.create_staff_link(
            member=self.minor,
            link_type=CardAccessLink.LinkType.GUARDIAN,
            guardian_relative=self.guardian_relative,
            created_by=self.staff,
        )

    def _exchange(self, token, client=None):
        client = client or self.client
        return client.post(
            reverse('public-card-link-exchange'),
            {'token': token},
            format='json',
        )

    def _confirm(self, birth_date, client=None):
        client = client or self.client
        return client.post(
            reverse('public-card-link-confirm'),
            {'birth_date': birth_date},
            format='json',
        )

    def _session(self, client=None):
        client = client or self.client
        return client.get(reverse('public-card-link-session'))

    def _token_from(self, payload):
        return payload['url'].rsplit('/', 1)[-1]

    def assertPublicHeaders(self, response):
        for header, value in PUBLIC_HEADERS.items():
            self.assertEqual(response[header], value)

    def test_exchange_sets_pre_confirmation_cookie_without_pii(self):
        token = self._token_from(self._create_adult_link())

        response = self._exchange(token)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'CONFIRMATION_REQUIRED')
        self.assertEqual(set(response.json()), {'state', 'expires_at'})
        self.assertPublicHeaders(response)
        cookie = response.cookies['idb_card_link']
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'], 'Lax')
        self.assertNotIn('Maria', json.dumps(response.json()))
        self.assertNotIn(token, json.dumps(response.json()))

    def test_exchange_unknown_or_terminal_token_is_generic(self):
        response = self._exchange('token-que-nao-existe')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {'detail': 'Link inválido.'})
        self.assertPublicHeaders(response)

    def test_confirm_wrong_date_increments_attempts_then_blocks(self):
        token = self._token_from(self._create_minor_direct_link())
        self.assertEqual(self._exchange(token).status_code, 200)

        for expected_attempt in (1, 2):
            response = self._confirm('2000-01-01')
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                response.json(),
                {'detail': 'Os dados não conferem. Tente de novo.'},
            )
            link = CardAccessLink.objects.get(anchor_member=self.minor)
            self.assertEqual(link.attempts, expected_attempt)
            self.assertEqual(link.state, CardAccessLink.State.ACTIVE)

        blocked = self._confirm('2000-01-01')
        self.assertEqual(blocked.status_code, 400)
        link = CardAccessLink.objects.get(anchor_member=self.minor)
        self.assertEqual(link.state, CardAccessLink.State.BLOCKED)
        self.assertIsNotNone(link.blocked_at)
        self.assertTrue(
            AuditEvent.objects.filter(action=AuditEvent.Action.CARD_LINK_BLOCKED).exists()
        )
        # A próxima tentativa é genérica.
        self.assertEqual(self._confirm('2012-09-03').status_code, 404)

    def test_adult_confirmation_only_accepts_titular_dob(self):
        self.church.cnpj = '26.179.257/0001-46'
        self.church.save(update_fields=['cnpj'])
        token = self._token_from(self._create_adult_link())
        self._exchange(token)

        wrong = self._confirm(self.spouse.birth_date.isoformat())
        self.assertEqual(wrong.status_code, 400)
        self.assertNotIn('João', wrong.json()['detail'])

        right = self._confirm(self.adult.birth_date.isoformat())
        self.assertEqual(right.status_code, 200)
        self.assertPublicHeaders(right)
        self.assertIn('idb_card_session', right.cookies)
        self.assertEqual(right.cookies['idb_card_link'].value, '')
        self.assertNotIn('public_hash', json.dumps(right.json()))
        self.assertNotIn('email', json.dumps(right.json()))
        self.assertNotIn('notes', json.dumps(right.json()))
        self.assertNotIn(token, json.dumps(right.json()))
        cards = right.json()['cards']
        self.assertEqual(
            right.json()['church']['cnpj'],
            '26.179.257/0001-46',
        )
        self.assertEqual([card['label'] for card in cards], ['TITULAR'])
        self.assertEqual(cards[0]['member']['name'], self.adult.name)
        self.assertEqual(cards[0]['member']['cpf'], '11122233344')
        self.assertIn('qr_hash', cards[0]['member'])

    def test_adult_family_link_returns_spouse_and_minor(self):
        token = self._token_from(self._create_adult_link(include_family=True))
        self._exchange(token)

        response = self._confirm(self.spouse.birth_date.isoformat())
        self.assertEqual(response.status_code, 200)
        cards = response.json()['cards']
        self.assertEqual(
            [card['label'] for card in cards],
            ['TITULAR', 'CONJUGE', 'DEPENDENTE'],
        )
        self.assertEqual(
            [card['member']['name'] for card in cards],
            [self.adult.name, self.spouse.name, self.minor.name],
        )
        for member in (self.adult, self.spouse, self.minor):
            member.refresh_from_db()
            self.assertTrue(member.card_digital_sent)
            self.assertTrue(member.card_digital_received)

    def test_adult_family_link_also_accepts_the_titular_dob(self):
        token = self._token_from(self._create_adult_link(include_family=True))
        self._exchange(token)

        response = self._confirm(self.adult.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [card['label'] for card in response.json()['cards']],
            ['TITULAR', 'CONJUGE', 'DEPENDENTE'],
        )

    def test_confirmed_link_cannot_be_exchanged_in_another_browser(self):
        token = self._token_from(self._create_adult_link())
        self._exchange(token)
        self.assertEqual(self._confirm(self.adult.birth_date.isoformat()).status_code, 200)

        other = APIClient()
        response = self._exchange(token, client=other)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {'detail': 'Link inválido.'})

    def test_guardian_link_confirms_with_the_minor_dob(self):
        second = MemberRelative.objects.create(
            member=self.minor,
            name='Joana Souza',
            kinship=MemberRelative.Kinship.MAE,
            birth_date=date(1980, 2, 2),
            phone=self.adult.phone,
            is_guardian=True,
        )
        token = self._token_from(self._create_guardian_link())
        self._exchange(token)

        wrong = self._confirm(second.birth_date.isoformat())
        self.assertEqual(wrong.status_code, 400)

        response = self._confirm(self.minor.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        self.assertIn('idb_card_session', response.cookies)
        self.assertEqual(
            [card['label'] for card in response.json()['cards']],
            ['TITULAR'],
        )

    def test_session_reopens_same_browser_and_rejects_another_browser(self):
        token = self._token_from(self._create_adult_link())
        self._exchange(token)
        self._confirm(self.adult.birth_date.isoformat())

        session = self._session()
        self.assertEqual(session.status_code, 200)
        self.assertPublicHeaders(session)
        self.assertEqual(session.json()['cards'][0]['member']['name'], self.adult.name)
        self.assertIn('expires_at', session.json()['session'])

        other = APIClient()
        self.assertEqual(self._session(client=other).status_code, 404)

    def test_close_consumes_link_and_clears_session(self):
        token = self._token_from(self._create_adult_link())
        self._exchange(token)
        self._confirm(self.adult.birth_date.isoformat())

        response = self.client.post(reverse('public-card-link-close'), format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'ok': True})
        link = CardAccessLink.objects.get(anchor_member=self.adult)
        self.assertEqual(link.state, CardAccessLink.State.CONSUMED)
        session = CardViewSession.objects.get(link=link)
        self.assertEqual(session.state, 'EXPIRED')
        self.assertEqual(response.cookies['idb_card_session'].value, '')
        self.assertEqual(self._session().status_code, 404)

    def test_expired_link_is_materialized_on_exchange(self):
        payload = self._create_adult_link()
        token = self._token_from(payload)
        link = CardAccessLink.objects.get(pk=payload['id'])
        link.expires_at = timezone.now() - timedelta(seconds=1)
        link.save(update_fields=['expires_at'])

        response = self._exchange(token)

        self.assertEqual(response.status_code, 404)
        link.refresh_from_db()
        self.assertEqual(link.state, CardAccessLink.State.EXPIRED)
        self.assertTrue(
            AuditEvent.objects.filter(action=AuditEvent.Action.CARD_LINK_EXPIRED).exists()
        )

    def test_expired_session_is_materialized_and_denied(self):
        token = self._token_from(self._create_adult_link())
        self._exchange(token)
        self._confirm(self.adult.birth_date.isoformat())
        link = CardAccessLink.objects.get(anchor_member=self.adult)
        session = CardViewSession.objects.get(link=link)
        session.expires_at = timezone.now() - timedelta(seconds=1)
        session.save(update_fields=['expires_at'])

        response = self._session()

        self.assertEqual(response.status_code, 404)
        session.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(session.state, 'EXPIRED')
        self.assertEqual(link.state, CardAccessLink.State.CONSUMED)

    def test_origins_are_validated_on_post(self):
        token = self._token_from(self._create_adult_link())

        response = self.client.post(
            reverse('public-card-link-exchange'),
            {'token': token},
            format='json',
            HTTP_ORIGIN='https://malicioso.example',
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {'detail': 'Link inválido.'})
