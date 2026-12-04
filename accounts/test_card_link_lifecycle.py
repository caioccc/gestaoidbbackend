"""Alertas, legado e invalidação automática do link (US4–US6)."""
from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import card_links, services
from accounts.factories import make_church, make_member, make_user_with_membership
from accounts.models import (
    AuditEvent,
    CardAccessLink,
    CardViewSession,
    ChurchMembership,
    MemberRelative,
)


@override_settings(FRONTEND_URL='https://app.exemplo')
class CardLinkLifecycleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.church = make_church(
            'Igreja Ciclo',
            card_valid_until=date(2027, 12, 31),
        )
        self.staff = make_user_with_membership(
            'secretaria.ciclo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.treasurer = make_user_with_membership(
            'tesoureiro.ciclo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.TESOUREIRO,
        )
        self.adult = make_member(
            self.church,
            name='Maria Ciclo',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
        )
        self.minor = make_member(
            self.church,
            name='Ana Ciclo',
            birth_date=date(2012, 9, 3),
            phone='(83) 97777-0003',
        )
        self.guardian = MemberRelative.objects.create(
            member=self.minor,
            name=self.adult.name,
            kinship=MemberRelative.Kinship.PAI,
            birth_date=self.adult.birth_date,
            phone=self.adult.phone,
            is_guardian=True,
        )
        self.client = APIClient()

    def _create_link(self, member=None, link_type=CardAccessLink.LinkType.ADULT, **kwargs):
        member = member or self.adult
        payload = card_links.create_staff_link(
            member=member,
            link_type=link_type,
            recipient_phone=kwargs.pop('recipient_phone', member.phone),
            created_by=self.staff,
            **kwargs,
        )
        return payload, payload['url'].rsplit('/', 1)[-1]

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

    def _blocked_link(self, member=None, phone='5583999990001'):
        member = member or self.adult
        return CardAccessLink.objects.create(
            church=self.church,
            anchor_member=member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=phone,
            token_hash=f'blocked-{CardAccessLink.objects.count()}',
            state=CardAccessLink.State.BLOCKED,
            expires_at=timezone.now() + timedelta(days=7),
            blocked_at=timezone.now(),
        )

    def test_blocked_link_alert_is_visible_only_for_authorized_roles(self):
        blocked = self._blocked_link()

        alerts = services.compute_church_alerts(self.church)
        card_alerts = [a for a in alerts if a['type'] == 'card_link_blocked']
        self.assertEqual(len(card_alerts), 1)
        self.assertEqual(card_alerts[0]['link_id'], blocked.id)
        self.assertEqual(card_alerts[0]['recipient_phone_masked'], '***0001')
        self.assertNotIn('5583999990001', str(card_alerts[0]))

        secretary = APIClient()
        secretary.force_authenticate(user=self.staff)
        data = secretary.get(reverse('alerts')).json()['alerts']
        self.assertTrue(any(a['type'] == 'card_link_blocked' for a in data))

        treasurer = APIClient()
        treasurer.force_authenticate(user=self.treasurer)
        data = treasurer.get(reverse('alerts')).json()['alerts']
        self.assertFalse(any(a['type'] == 'card_link_blocked' for a in data))

    def test_blocked_link_alert_is_visible_to_admin_tecnico(self):
        self._blocked_link()
        admin = make_user_with_membership(
            'admin.tecnico@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        client = APIClient()
        client.force_authenticate(user=admin)

        data = client.get(reverse('alerts')).json()['alerts']

        self.assertTrue(any(a['type'] == 'card_link_blocked' for a in data))

    def test_new_link_for_same_phone_clears_blocked_alert(self):
        blocked = self._blocked_link()
        card_links.create_access_link(
            anchor_member=self.adult,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=blocked.recipient_phone,
            max_attempts=5,
        )

        alerts = services.compute_church_alerts(self.church)

        self.assertFalse(any(a['type'] == 'card_link_blocked' for a in alerts))

    def test_legacy_link_shows_only_the_member_and_accepts_member_dob(self):
        legacy = CardAccessLink.objects.create(
            church=self.church,
            anchor_member=self.adult,
            link_type=CardAccessLink.LinkType.LEGACY,
            recipient_phone=None,
            token_hash=card_links.hash_token('legacy-token'),
            state=CardAccessLink.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
            max_attempts=5,
        )

        self.assertEqual(self._exchange('legacy-token').status_code, 200)
        response = self._confirm(self.adult.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['cards']), 1)
        self.assertEqual(response.json()['cards'][0]['member']['name'], self.adult.name)
        legacy.refresh_from_db()
        self.assertEqual(legacy.state, CardAccessLink.State.CONFIRMED)

    def test_legacy_minor_accepts_only_minor_dob_and_keeps_one_card(self):
        legacy = CardAccessLink.objects.create(
            church=self.church,
            anchor_member=self.minor,
            link_type=CardAccessLink.LinkType.LEGACY,
            recipient_phone=None,
            token_hash=card_links.hash_token('legacy-minor-token'),
            state=CardAccessLink.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
            max_attempts=3,
        )

        self.assertEqual(self._exchange('legacy-minor-token').status_code, 200)
        self.assertEqual(
            self._confirm(self.adult.birth_date.isoformat()).status_code,
            400,
        )
        response = self._confirm(self.minor.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['cards']), 1)
        self.assertEqual(response.json()['cards'][0]['member']['name'], self.minor.name)
        legacy.refresh_from_db()
        self.assertEqual(legacy.state, CardAccessLink.State.CONFIRMED)

    def test_inactive_member_revokes_link_on_exchange(self):
        payload, token = self._create_link()
        self.adult.status = 'INACTIVE'
        self.adult.save(update_fields=['status'])

        response = self._exchange(token)

        self.assertEqual(response.status_code, 404)
        link = CardAccessLink.objects.get(pk=payload['id'])
        self.assertEqual(link.state, CardAccessLink.State.REVOKED)
        self.assertTrue(
            AuditEvent.objects.filter(action=AuditEvent.Action.CARD_LINK_REVOKED).exists()
        )

    def test_inactive_church_revokes_link_on_exchange(self):
        payload, token = self._create_link()
        self.church.status = 'INACTIVE'
        self.church.save(update_fields=['status'])

        response = self._exchange(token)

        self.assertEqual(response.status_code, 404)
        link = CardAccessLink.objects.get(pk=payload['id'])
        self.assertEqual(link.state, CardAccessLink.State.REVOKED)

    def test_expired_card_revokes_link_on_exchange(self):
        payload, token = self._create_link()
        self.church.card_valid_until = timezone.localdate() - timedelta(days=1)
        self.church.save(update_fields=['card_valid_until'])

        response = self._exchange(token)

        self.assertEqual(response.status_code, 404)
        link = CardAccessLink.objects.get(pk=payload['id'])
        self.assertEqual(link.state, CardAccessLink.State.REVOKED)

    def test_new_link_starts_new_cycle_but_keeps_delivery_history(self):
        _, token = self._create_link()
        self.assertEqual(self._exchange(token).status_code, 200)
        self.assertEqual(
            self._confirm(self.adult.birth_date.isoformat()).status_code,
            200,
        )
        self.adult.refresh_from_db()
        self.assertTrue(self.adult.card_digital_sent)
        self.assertTrue(self.adult.card_digital_received)
        self.assertTrue(self.adult.card_digital_ever_sent)

        card_links.create_staff_link(
            member=self.adult,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=self.adult.phone,
            created_by=self.staff,
        )
        self.adult.refresh_from_db()
        self.assertFalse(self.adult.card_digital_sent)
        self.assertFalse(self.adult.card_digital_received)
        self.assertTrue(self.adult.card_digital_ever_sent)
        self.assertFalse(self.adult.card_digital_needs_resend)

        newest = CardAccessLink.objects.filter(
            anchor_member=self.adult,
            state=CardAccessLink.State.ACTIVE,
        ).latest('created_at')
        card_links.revoke_link(newest, reason='ADMIN')
        self.adult.refresh_from_db()
        self.assertFalse(self.adult.card_digital_received)
        self.assertTrue(self.adult.card_digital_ever_sent)

    def test_unconfirmed_expired_link_keeps_digital_pending(self):
        _, token = self._create_link()
        link = CardAccessLink.objects.get(
            token_hash=card_links.hash_token(token),
        )
        link.expires_at = timezone.now() - timedelta(minutes=1)
        link.save(update_fields=['expires_at'])

        response = self._exchange(token)

        self.assertEqual(response.status_code, 404)
        self.adult.refresh_from_db()
        self.assertFalse(self.adult.card_digital_received)

    def test_new_link_revokes_previous_session(self):
        first, _ = self._create_link()
        link = CardAccessLink.objects.get(pk=first['id'])
        CardViewSession.objects.create(
            link=link,
            token_hash=card_links.hash_token('old-session'),
            state=CardViewSession.State.ACTIVE,
            expires_at=timezone.now() + timedelta(hours=24),
        )

        self._create_link()

        link.refresh_from_db()
        session = CardViewSession.objects.get(link=link)
        self.assertEqual(link.state, CardAccessLink.State.REVOKED)
        self.assertEqual(session.state, CardViewSession.State.REVOKED)

    def test_session_24h_is_not_truncated_by_link_ttl(self):
        payload, token = self._create_link()
        link = CardAccessLink.objects.get(pk=payload['id'])
        link.expires_at = timezone.now() + timedelta(minutes=1)
        link.save(update_fields=['expires_at'])

        self._exchange(token)
        response = self._confirm(self.adult.birth_date.isoformat())

        self.assertEqual(response.status_code, 200)
        session = CardViewSession.objects.get(link=link)
        self.assertGreater(
            session.expires_at,
            timezone.now() + timedelta(hours=23),
        )

    def test_session_revalidates_scope_and_revokes_inactive_anchor(self):
        payload, token = self._create_link()
        self._exchange(token)
        self.assertEqual(
            self._confirm(self.adult.birth_date.isoformat()).status_code,
            200,
        )
        self.adult.status = 'INACTIVE'
        self.adult.save(update_fields=['status'])

        response = self.client.get(reverse('public-card-link-session'))

        self.assertEqual(response.status_code, 404)
        link = CardAccessLink.objects.get(pk=payload['id'])
        session = CardViewSession.objects.get(link=link)
        self.assertEqual(link.state, CardAccessLink.State.REVOKED)
        self.assertEqual(session.state, CardViewSession.State.REVOKED)

    def test_exchange_confirm_and_close_audit_without_token(self):
        payload, token = self._create_link()
        self._exchange(token)
        self._confirm(self.adult.birth_date.isoformat())
        self.client.post(reverse('public-card-link-close'), format='json')

        for action in (
            AuditEvent.Action.CARD_LINK_ACCESSED,
            AuditEvent.Action.CARD_LINK_CONFIRMED,
            AuditEvent.Action.CARD_LINK_EXPIRED,
        ):
            self.assertTrue(AuditEvent.objects.filter(action=action).exists())
        for event in AuditEvent.objects.all():
            self.assertNotIn(token, str(event.metadata))

    def test_member_list_exposes_blocked_flag_and_clears_after_new_link(self):
        blocked = self._blocked_link()
        client = APIClient()
        client.force_authenticate(user=self.staff)

        rows = client.get(reverse('member-self-list')).json()
        row = next(r for r in rows if r['id'] == self.adult.id)
        self.assertTrue(row['card_link_blocked'])

        card_links.create_access_link(
            anchor_member=self.adult,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=blocked.recipient_phone,
        )
        rows = client.get(reverse('member-self-list')).json()
        row = next(r for r in rows if r['id'] == self.adult.id)
        self.assertFalse(row['card_link_blocked'])

    def test_member_serializer_reports_blocked_link_and_new_link_clears_it(self):
        from accounts.serializers import MemberSerializer

        blocked = self._blocked_link()
        self.adult.refresh_from_db()

        data = MemberSerializer(self.adult).data
        self.assertTrue(data['card_link_blocked'])

        card_links.create_access_link(
            anchor_member=self.adult,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=blocked.recipient_phone,
        )
        self.adult.refresh_from_db()

        data = MemberSerializer(self.adult).data
        self.assertFalse(data['card_link_blocked'])
