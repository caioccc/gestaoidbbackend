"""Sincronização derivada dos dados do membro vinculado (US3)."""
import importlib
from datetime import date

from django.apps import apps as django_apps
from django.test import TestCase

from accounts import card_delivery
from accounts.models import MemberRelative
from accounts.test_relative_links_fixtures import RelativeLinkTestMixin


class RelativeSyncTests(RelativeLinkTestMixin, TestCase):
    def _linked_spouse(self):
        spouse = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )
        response = self.patch_relatives([{
            'name': spouse.name,
            'kinship': 'CONJUGE',
            'linked_member': spouse.id,
        }])
        self.assertEqual(response.status_code, 200)
        return spouse

    def test_member_phone_change_syncs_linked_relative(self):
        spouse = self._linked_spouse()
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=spouse,
        )

        spouse.phone = '(83) 95555-9999'
        spouse.save(update_fields=['phone'])

        relative.refresh_from_db()
        self.assertEqual(relative.phone, '(83) 95555-9999')

    def test_member_name_and_birth_date_change_syncs_linked_relative(self):
        spouse = self._linked_spouse()
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=spouse,
        )

        spouse.name = 'João Renomeado Fictício'
        spouse.birth_date = date(1987, 12, 31)
        spouse.save(update_fields=['name', 'birth_date'])

        relative.refresh_from_db()
        self.assertEqual(relative.name, 'João Renomeado Fictício')
        self.assertEqual(relative.birth_date, date(1987, 12, 31))

    def test_member_change_without_linked_relative_is_a_no_op(self):
        spouse = self._linked_spouse()
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=spouse,
        )

        spouse.phone = '(83) 95555-9999'
        spouse.save(update_fields=['phone'])

        relative.refresh_from_db()
        self.assertEqual(relative.phone, '(83) 95555-9999')
        self.assertEqual(
            MemberRelative.objects.filter(linked_member=spouse).count(),
            1,
        )

    def test_derived_sync_does_not_mark_the_other_member_for_resend(self):
        spouse = self._linked_spouse()
        card_delivery.mark_delivery(self.member, received=True)
        self.member.refresh_from_db()
        before = {
            'needs_resend': self.member.card_digital_needs_resend,
            'changed_fields': list(self.member.card_digital_changed_fields or []),
            'sent': self.member.card_digital_sent,
            'received': self.member.card_digital_received,
        }

        spouse.phone = '(83) 95555-9999'
        spouse.save(update_fields=['phone'])

        self.member.refresh_from_db()
        self.assertEqual(self.member.card_digital_needs_resend, before['needs_resend'])
        self.assertEqual(
            list(self.member.card_digital_changed_fields or []),
            before['changed_fields'],
        )
        self.assertEqual(self.member.card_digital_sent, before['sent'])
        self.assertEqual(self.member.card_digital_received, before['received'])

    def test_editing_the_linked_member_alerts_only_its_own_card(self):
        spouse = self._linked_spouse()
        card_delivery.mark_delivery(self.member, received=True)
        card_delivery.mark_delivery(spouse, received=True)
        self.member.refresh_from_db()
        spouse.refresh_from_db()
        self.assertFalse(self.member.card_digital_needs_resend)
        self.assertFalse(spouse.card_digital_needs_resend)

        spouse.name = 'João Renomeado Fictício'
        spouse.save(update_fields=['name'])

        self.member.refresh_from_db()
        spouse.refresh_from_db()
        self.assertFalse(self.member.card_digital_needs_resend)
        self.assertTrue(spouse.card_digital_needs_resend)
        self.assertIn('member.name', spouse.card_digital_changed_fields)

    def test_data_migration_backfills_existing_linked_relative(self):
        spouse = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )
        relative = MemberRelative.objects.create(
            member=self.member,
            name='Nome Antigo',
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=date(1900, 1, 1),
            phone='(83) 00000-0000',
            linked_member=spouse,
        )

        migration = importlib.import_module(
            'accounts.migrations.0068_sync_linked_relative_data'
        )
        migration.sync_linked_relative_data(django_apps, None)

        relative.refresh_from_db()
        self.assertEqual(relative.name, spouse.name)
        self.assertEqual(relative.birth_date, spouse.birth_date)
        self.assertEqual(relative.phone, spouse.phone)
