"""Links legados: escopo unitário, 7 dias e QR da feature 002 intacto (US6)."""
from datetime import date, timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import card_links
from accounts.factories import make_church, make_member
from accounts.models import CardAccessLink, MemberRelative


@override_settings(FRONTEND_URL='https://app.exemplo')
class CardLinkLegacyTests(TestCase):
    def setUp(self):
        self.church = make_church(
            'Igreja Legado',
            card_valid_until=date(2027, 12, 31),
        )
        self.member = make_member(
            self.church,
            name='Maria Legado',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
        )
        self.minor = make_member(
            self.church,
            name='Ana Legado',
            birth_date=date(2012, 9, 3),
        )
        self.guardian = MemberRelative.objects.create(
            member=self.minor,
            name=self.member.name,
            kinship=MemberRelative.Kinship.PAI,
            birth_date=self.member.birth_date,
            phone=self.member.phone,
            is_guardian=True,
        )
        self.client = APIClient()

    def _legacy(self, member, token='legacy-token', ttl_days=7):
        return CardAccessLink.objects.create(
            church=self.church,
            anchor_member=member,
            link_type=CardAccessLink.LinkType.LEGACY,
            recipient_phone=None,
            token_hash=card_links.hash_token(token),
            state=CardAccessLink.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=ttl_days),
            max_attempts=3 if card_links.member_is_minor(member) else 5,
        )

    def _exchange(self, token):
        return self.client.post(
            reverse('public-card-link-exchange'),
            {'token': token},
            format='json',
        )

    def _confirm(self, birth_date):
        return self.client.post(
            reverse('public-card-link-confirm'),
            {'birth_date': birth_date},
            format='json',
        )

    def test_legacy_has_seven_day_ttl_and_expires_generically(self):
        link = self._legacy(self.member)
        self.assertGreaterEqual(
            (link.expires_at - timezone.now()).total_seconds(),
            6.9 * 86400,
        )
        link.expires_at = timezone.now() - timedelta(seconds=1)
        link.save(update_fields=['expires_at'])

        response = self._exchange('legacy-token')

        self.assertEqual(response.status_code, 404)
        link.refresh_from_db()
        self.assertEqual(link.state, CardAccessLink.State.EXPIRED)

    def test_legacy_scope_is_single_member(self):
        self._legacy(self.member)
        self._exchange('legacy-token')
        response = self._confirm(self.member.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['cards']), 1)
        self.assertEqual(
            response.json()['cards'][0]['member']['name'],
            self.member.name,
        )

    def test_legacy_minor_accepts_only_the_minor_dob(self):
        self._legacy(self.minor, token='legacy-minor')
        self._exchange('legacy-minor')

        wrong = self._confirm(self.guardian.birth_date.isoformat())
        self.assertEqual(wrong.status_code, 400)

        response = self._confirm(self.minor.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['cards']), 1)

    def test_public_qr_validation_remains_unchanged(self):
        self.member.qr_hash = 'QRLEGADO'
        self.member.save(update_fields=['qr_hash'])
        self._legacy(self.member)

        response = self.client.get(
            reverse('public-qr-validation', args=['QRLEGADO']),
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['valid'])
        self.assertEqual(
            response.json()['subject']['display_name'],
            'Maria L.',
        )
