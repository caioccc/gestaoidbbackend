"""Testes dos backfills de is_guardian e dos links legados."""
import hashlib
from datetime import date, timedelta
from importlib import import_module

from django.apps import apps
from django.test import TestCase
from django.utils import timezone

from accounts.factories import make_church, make_member
from accounts.models import CardAccessLink, Member, MemberRelative


class CardLinkMigrationTests(TestCase):
    def setUp(self):
        self.church = make_church()
        self.minor = make_member(
            self.church,
            name='Menor Teste',
            birth_date=date(2012, 9, 3),
        )
        self.adult = make_member(
            self.church,
            name='Adulto Teste',
            birth_date=date(1985, 4, 12),
        )

    def test_is_guardian_backfill_marks_pai_mae_of_minors_only(self):
        minor_parent = MemberRelative.objects.create(
            member=self.minor,
            name='Pai do Menor',
            kinship=MemberRelative.Kinship.PAI,
            phone='11999990000',
            birth_date=date(1980, 1, 1),
        )
        adult_parent = MemberRelative.objects.create(
            member=self.adult,
            name='Mãe do Adulto',
            kinship=MemberRelative.Kinship.MAE,
            phone='11988880000',
            birth_date=date(1955, 1, 1),
        )

        module = import_module(
            'accounts.migrations.0059_backfill_is_guardian'
        )
        module.backfill(apps, None)

        minor_parent.refresh_from_db()
        adult_parent.refresh_from_db()
        self.assertTrue(minor_parent.is_guardian)
        self.assertFalse(adult_parent.is_guardian)

    def test_legacy_received_without_snapshot_returns_to_sent(self):
        member = make_member(
            self.church,
            name='Status Legado',
            birth_date=date(1985, 4, 12),
        )
        Member.objects.filter(pk=member.pk).update(
            card_digital_sent=False,
            card_digital_received=True,
            card_digital_ever_sent=True,
            card_digital_needs_resend=True,
            card_digital_changed_fields=['legacy'],
            card_digital_needs_resend_at=timezone.now(),
        )
        module = import_module(
            'accounts.migrations.0066_reclassify_legacy_received_status'
        )
        module.reclassify_legacy_deliveries(apps, None)
        member.refresh_from_db()

        self.assertTrue(member.card_digital_sent)
        self.assertFalse(member.card_digital_received)
        self.assertTrue(member.card_digital_ever_sent)
        self.assertFalse(member.card_digital_needs_resend)
        self.assertEqual(member.card_digital_changed_fields, [])

    def test_legacy_links_backfill_creates_one_per_public_hash(self):
        legacy_adult = make_member(
            self.church,
            name='Adulto Legado',
            birth_date=date(1985, 4, 12),
            public_hash='legacy-adult',
        )
        legacy_minor = make_member(
            self.church,
            name='Menor Legado',
            birth_date=date(2012, 9, 3),
            public_hash='legacy-minor',
        )
        make_member(
            self.church,
            name='Sem Hash',
            birth_date=date(1985, 4, 12),
        )
        # O save do Member gera public_hash para todo cadastro. Para isolar
        # o backfill, só os dois membros-alvo mantêm hash público.
        Member.objects.exclude(
            pk__in=[legacy_adult.pk, legacy_minor.pk],
        ).update(public_hash=None)

        module = import_module(
            'accounts.migrations.0060_backfill_legacy_card_links'
        )
        module.backfill(apps, None)

        links = CardAccessLink.objects.filter(
            link_type=CardAccessLink.LinkType.LEGACY,
        )
        self.assertEqual(links.count(), 2)
        adult_link = links.get(anchor_member=legacy_adult)
        minor_link = links.get(anchor_member=legacy_minor)
        self.assertEqual(
            adult_link.token_hash,
            hashlib.sha256(b'legacy-adult').hexdigest(),
        )
        self.assertEqual(
            minor_link.token_hash,
            hashlib.sha256(b'legacy-minor').hexdigest(),
        )
        self.assertIsNone(adult_link.recipient_phone)
        self.assertEqual(adult_link.max_attempts, 5)
        self.assertEqual(minor_link.max_attempts, 3)
        self.assertGreater(adult_link.expires_at, timezone.now())

        module.backfill(apps, None)
        self.assertEqual(
            CardAccessLink.objects.filter(
                link_type=CardAccessLink.LinkType.LEGACY,
            ).count(),
            2,
        )
