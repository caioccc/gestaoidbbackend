"""Remoção e reconciliação do vínculo recíproco (US4)."""
from datetime import date
from unittest import mock

from django.test import TestCase

from accounts.models import MemberRelative
from accounts.test_relative_links_fixtures import RelativeLinkTestMixin


class RelativeRemovalTests(RelativeLinkTestMixin, TestCase):
    def _link_spouse(self):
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

    def test_removing_a_linked_relative_removes_any_relation_pointing_to_the_member(self):
        spouse = self._link_spouse()
        counterpart = MemberRelative.objects.get(
            member=spouse, linked_member=self.member,
        )
        # Relação manual extra no mesmo membro vinculado, apontando para A.
        MemberRelative.objects.create(
            member=spouse,
            name=self.member.name,
            kinship=MemberRelative.Kinship.OUTRO,
            birth_date=self.member.birth_date,
            phone=self.member.phone,
            linked_member=self.member,
        )

        response = self.patch_relatives([])

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=spouse, linked_member=self.member,
            ).exists()
        )
        self.assertFalse(
            MemberRelative.objects.filter(pk=counterpart.pk).exists()
        )

    def test_removing_the_counterpart_removes_the_relation_on_the_other_side(self):
        spouse = self._link_spouse()
        counterpart = MemberRelative.objects.get(
            member=spouse, linked_member=self.member,
        )

        response = self.patch_relatives([], member=spouse)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=self.member, linked_member=spouse,
            ).exists()
        )
        self.assertFalse(
            MemberRelative.objects.filter(pk=counterpart.pk).exists()
        )

    def test_removing_an_unlinked_relative_does_not_touch_other_members(self):
        spouse = self._link_spouse()
        manual = MemberRelative.objects.create(
            member=self.member,
            name='Parente Manual Fictício',
            kinship=MemberRelative.Kinship.OUTRO,
        )
        counterpart = MemberRelative.objects.get(
            member=spouse, linked_member=self.member,
        )

        response = self.patch_relatives([
            {
                'id': MemberRelative.objects.get(
                    member=self.member, linked_member=spouse,
                ).id,
                'name': spouse.name,
                'kinship': 'CONJUGE',
                'linked_member': spouse.id,
            },
        ])

        self.assertEqual(response.status_code, 200)
        self.assertFalse(MemberRelative.objects.filter(pk=manual.pk).exists())
        self.assertTrue(MemberRelative.objects.filter(pk=counterpart.pk).exists())

    def test_deleting_the_member_keeps_the_other_side_queryable(self):
        spouse = self._link_spouse()
        member_id = self.member.id

        self.member.delete()

        self.assertFalse(
            MemberRelative.objects.filter(
                member=spouse, linked_member_id=member_id,
            ).exists()
        )
        self.assertTrue(
            MemberRelative.objects.filter(member=spouse).exists()
        )

    def test_removal_is_atomic_when_the_reciprocal_cleanup_fails(self):
        spouse = self._link_spouse()
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=spouse,
        )
        counterpart = MemberRelative.objects.get(
            member=spouse, linked_member=self.member,
        )

        with mock.patch(
            'accounts.services.remove_reciprocal_relations',
            side_effect=RuntimeError('falha simulada'),
            create=True,
        ):
            with self.assertRaises(RuntimeError):
                self.patch_relatives([])

        self.assertTrue(MemberRelative.objects.filter(pk=relative.pk).exists())
        self.assertTrue(MemberRelative.objects.filter(pk=counterpart.pk).exists())
