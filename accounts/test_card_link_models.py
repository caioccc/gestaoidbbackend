"""Testes de modelo/constraint da entrega segura da carteirinha."""
from datetime import date, timedelta

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.factories import make_church, make_member
from accounts.models import (
    AuditEvent,
    CardAccessLink,
    CardViewSession,
    MemberRelative,
)


def make_link(
    church,
    member,
    *,
    recipient_phone='5511999990000',
    state=CardAccessLink.State.ACTIVE,
    token_hash='a' * 64,
    link_type=CardAccessLink.LinkType.ADULT,
    expires_at=None,
    max_attempts=5,
):
    return CardAccessLink.objects.create(
        church=church,
        anchor_member=member,
        link_type=link_type,
        recipient_phone=recipient_phone,
        token_hash=token_hash,
        state=state,
        expires_at=expires_at or timezone.now() + timedelta(days=7),
        max_attempts=max_attempts,
    )


class CardLinkModelTests(TestCase):
    def setUp(self):
        self.church = make_church()
        self.member = make_member(self.church)

    def test_member_relative_is_guardian_defaults_to_false(self):
        relative = MemberRelative.objects.create(
            member=self.member,
            name='Pai Teste',
            kinship=MemberRelative.Kinship.PAI,
            phone='11988880000',
            birth_date=date(1980, 1, 1),
        )

        self.assertFalse(relative.is_guardian)

    def test_member_relative_str_is_inside_the_model(self):
        relative = MemberRelative.objects.create(
            member=self.member,
            name='Mãe Teste',
            kinship=MemberRelative.Kinship.MAE,
        )

        self.assertIn('Mãe Teste', str(relative))
        self.assertIn('Mãe', str(relative))

    def test_token_hash_is_unique(self):
        make_link(self.church, self.member, token_hash='a' * 64)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_link(
                    self.church,
                    self.member,
                    recipient_phone='5511988880000',
                    token_hash='a' * 64,
                )

    def test_only_one_active_link_per_phone(self):
        make_link(self.church, self.member, token_hash='a' * 64)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_link(self.church, self.member, token_hash='b' * 64)

    def test_confirmed_link_also_blocks_a_new_active_link(self):
        make_link(
            self.church,
            self.member,
            state=CardAccessLink.State.CONFIRMED,
            token_hash='a' * 64,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_link(self.church, self.member, token_hash='b' * 64)

    def test_terminal_link_does_not_block_a_new_active_link(self):
        make_link(
            self.church,
            self.member,
            state=CardAccessLink.State.REVOKED,
            token_hash='a' * 64,
        )

        link = make_link(self.church, self.member, token_hash='b' * 64)

        self.assertEqual(link.state, CardAccessLink.State.ACTIVE)

    def test_legacy_link_without_phone_does_not_conflict(self):
        first = make_link(
            self.church,
            self.member,
            recipient_phone=None,
            link_type=CardAccessLink.LinkType.LEGACY,
            token_hash='a' * 64,
        )
        second = make_link(
            self.church,
            self.member,
            recipient_phone=None,
            link_type=CardAccessLink.LinkType.LEGACY,
            token_hash='b' * 64,
        )

        self.assertIsNone(first.recipient_phone)
        self.assertIsNone(second.recipient_phone)

    def test_one_session_per_link(self):
        link = make_link(self.church, self.member)
        CardViewSession.objects.create(
            link=link,
            token_hash='c' * 64,
            state=CardViewSession.State.ACTIVE,
            expires_at=timezone.now() + timedelta(hours=24),
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CardViewSession.objects.create(
                    link=link,
                    token_hash='d' * 64,
                    state=CardViewSession.State.ACTIVE,
                    expires_at=timezone.now() + timedelta(hours=24),
                )

    def test_include_family_defaults_to_false(self):
        link = make_link(self.church, self.member)

        self.assertFalse(link.include_family)
        self.assertIs(
            CardAccessLink._meta.get_field('include_family').default,
            False,
        )

    def test_include_family_can_be_enabled(self):
        link = CardAccessLink.objects.create(
            church=self.church,
            anchor_member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone='5511999990000',
            token_hash='e' * 64,
            state=CardAccessLink.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
            max_attempts=3,
            include_family=True,
        )

        self.assertTrue(link.include_family)

    def test_audit_event_has_card_link_choices(self):
        self.assertIn(
            'CARD_LINK_CREATED',
            AuditEvent.Action.values,
        )
        self.assertIn(
            'CARD_LINK_BLOCKED',
            AuditEvent.Action.values,
        )
        self.assertIn(
            'CARD_LINK',
            AuditEvent.EntityType.values,
        )
