"""Testes de retenção e relatório operacional de links."""
from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.factories import make_church, make_member
from accounts.models import AuditEvent, CardAccessLink, MemberRelative


def make_retention_link(
    church,
    member,
    *,
    token_hash,
    state=CardAccessLink.State.ACTIVE,
    recipient_phone='5511999990000',
    expires_at=None,
    revoked_at=None,
):
    return CardAccessLink.objects.create(
        church=church,
        anchor_member=member,
        link_type=CardAccessLink.LinkType.ADULT,
        recipient_phone=recipient_phone,
        token_hash=token_hash,
        state=state,
        expires_at=expires_at or timezone.now() + timedelta(days=7),
        max_attempts=5,
        revoked_at=revoked_at,
    )


class CardLinkRetentionTests(TestCase):
    def setUp(self):
        self.church = make_church()
        self.member = make_member(self.church)
        self.now = timezone.now()

    def test_purge_card_links_removes_only_old_terminal_links(self):
        old_revoked = make_retention_link(
            self.church,
            self.member,
            token_hash='a' * 64,
            state=CardAccessLink.State.REVOKED,
            revoked_at=self.now - timedelta(days=100),
        )
        old_expired = make_retention_link(
            self.church,
            self.member,
            token_hash='b' * 64,
            state=CardAccessLink.State.EXPIRED,
            recipient_phone='5511988880000',
            expires_at=self.now - timedelta(days=100),
        )
        recent_revoked = make_retention_link(
            self.church,
            self.member,
            token_hash='c' * 64,
            state=CardAccessLink.State.REVOKED,
            recipient_phone='5511977770000',
            revoked_at=self.now - timedelta(days=10),
        )
        active_old = make_retention_link(
            self.church,
            self.member,
            token_hash='d' * 64,
            state=CardAccessLink.State.ACTIVE,
            recipient_phone='5511966660000',
            expires_at=self.now - timedelta(days=100),
        )
        audit = AuditEvent.objects.create(
            action=AuditEvent.Action.CARD_LINK_CREATED,
            result=AuditEvent.Result.SUCCESS,
            entity_type=AuditEvent.EntityType.CARD_LINK,
            entity_id=old_revoked.id,
            church=self.church,
        )

        call_command('purge_card_links', '--days', '90', '--dry-run')
        self.assertEqual(CardAccessLink.objects.count(), 4)

        call_command('purge_card_links', '--days', '90')

        self.assertFalse(
            CardAccessLink.objects.filter(pk=old_revoked.pk).exists()
        )
        self.assertFalse(
            CardAccessLink.objects.filter(pk=old_expired.pk).exists()
        )
        self.assertTrue(
            CardAccessLink.objects.filter(pk=recent_revoked.pk).exists()
        )
        self.assertTrue(
            CardAccessLink.objects.filter(pk=active_old.pk).exists()
        )
        self.assertTrue(AuditEvent.objects.filter(pk=audit.pk).exists())

    def test_report_minors_without_guardian(self):
        no_guardian = make_member(
            self.church,
            name='Menor Sem Responsavel',
            birth_date=date(2012, 1, 1),
        )
        with_guardian = make_member(
            self.church,
            name='Menor Com Responsavel',
            birth_date=date(2012, 2, 2),
        )
        MemberRelative.objects.create(
            member=with_guardian,
            name='Pai do Menor',
            kinship=MemberRelative.Kinship.PAI,
            phone='11999990000',
            birth_date=date(1980, 1, 1),
            is_guardian=True,
        )
        make_member(
            self.church,
            name='Adulto Teste',
            birth_date=date(1985, 1, 1),
        )

        output = StringIO()
        call_command(
            'report_minors_without_guardian',
            '--church-id',
            str(self.church.id),
            stdout=output,
        )

        text = output.getvalue()
        self.assertIn('Menor Sem Responsavel', text)
        self.assertNotIn('Menor Com Responsavel', text)
        self.assertNotIn('Adulto Teste', text)
