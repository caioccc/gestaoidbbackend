"""Testes do serviço de token e estado do link de carteirinha."""
import hashlib
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts import card_links
from accounts.factories import make_church, make_member
from accounts.models import AuditEvent, CardAccessLink, CardViewSession


class CardLinkServiceTests(TestCase):
    def setUp(self):
        self.church = make_church()
        self.member = make_member(self.church)

    def test_generate_token_is_random_and_long(self):
        first = card_links.generate_token()
        second = card_links.generate_token()

        self.assertGreaterEqual(len(first), 40)
        self.assertNotEqual(first, second)

    def test_hash_token_is_sha256_hex(self):
        self.assertEqual(
            card_links.hash_token('abc'),
            hashlib.sha256(b'abc').hexdigest(),
        )

    def test_create_link_revokes_previous_for_phone(self):
        first, _ = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
            max_attempts=5,
        )
        second, token = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
            max_attempts=5,
        )

        first.refresh_from_db()
        self.assertEqual(first.state, CardAccessLink.State.REVOKED)
        self.assertIsNotNone(first.revoked_at)
        self.assertEqual(second.state, CardAccessLink.State.ACTIVE)
        self.assertEqual(second.recipient_phone, '5511999990000')
        self.assertEqual(second.token_hash, card_links.hash_token(token))
        self.assertGreater(
            second.expires_at,
            timezone.now() + timedelta(days=6),
        )

    def test_get_link_by_token(self):
        link, token = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
        )

        self.assertEqual(card_links.get_link_by_token(token).id, link.id)
        self.assertIsNone(card_links.get_link_by_token('inexistente'))

    def test_mark_sent_is_idempotent(self):
        link, _ = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
        )

        first = card_links.mark_sent(link)
        second = card_links.mark_sent(first)

        self.assertEqual(first.sent_at, second.sent_at)

    def test_revoke_link_revokes_session(self):
        link, _ = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
        )
        session = CardViewSession.objects.create(
            link=link,
            token_hash='c' * 64,
            state=CardViewSession.State.ACTIVE,
            expires_at=timezone.now() + timedelta(hours=24),
        )

        card_links.revoke_link(link, reason='ADMIN')
        link.refresh_from_db()
        session.refresh_from_db()

        self.assertEqual(link.state, CardAccessLink.State.REVOKED)
        self.assertEqual(link.revoke_reason, 'ADMIN')
        self.assertEqual(session.state, CardViewSession.State.REVOKED)

    def test_expire_link_if_needed(self):
        link, _ = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
        )
        link.expires_at = timezone.now() - timedelta(minutes=1)
        link.save(update_fields=['expires_at'])

        self.assertTrue(card_links.expire_link_if_needed(link))
        link.refresh_from_db()
        self.assertEqual(link.state, CardAccessLink.State.EXPIRED)
        self.assertFalse(card_links.expire_link_if_needed(link))

    def test_create_link_normalizes_phone(self):
        link, _ = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='(11) 99999-0000',
        )

        self.assertEqual(link.recipient_phone, '5511999990000')

    def test_legacy_link_allows_null_phone(self):
        link, _ = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.LEGACY,
            recipient_phone='',
            max_attempts=3,
        )

        self.assertEqual(link.link_type, CardAccessLink.LinkType.LEGACY)
        self.assertIsNone(link.recipient_phone)
        self.assertEqual(link.max_attempts, 3)

    def test_non_legacy_requires_phone(self):
        with self.assertRaises(ValueError):
            card_links.create_access_link(
                anchor_member=self.member,
                link_type=CardAccessLink.LinkType.ADULT,
                recipient_phone='',
            )

    def test_mask_phone(self):
        self.assertEqual(card_links.mask_phone('5511999990000'), '***0000')
        self.assertEqual(card_links.mask_phone(''), '***')

    def test_record_card_link_event_without_token(self):
        link, token = card_links.create_access_link(
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='11999990000',
        )

        event = card_links.record_card_link_event(
            link,
            AuditEvent.Action.CARD_LINK_CREATED,
        )

        self.assertIsNotNone(event)
        self.assertEqual(event.entity_type, AuditEvent.EntityType.CARD_LINK)
        self.assertEqual(event.entity_id, link.id)
        self.assertEqual(
            event.metadata.get('recipient_phone_masked'),
            '***0000',
        )
        self.assertNotIn('token', event.metadata)
        self.assertNotIn(token, str(event.metadata))

    def test_log_card_link_event_without_token(self):
        with self.assertLogs('accounts.card_links', level='INFO') as captured:
            card_links.log_card_link_event('exchange', 'success', 12.3)

        output = captured.output[0]
        self.assertIn('card_link_exchange', output)
        self.assertNotIn('token', output)
