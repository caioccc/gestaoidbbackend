"""Contratos de reciprocidade do vínculo de parentes (US3)."""
from datetime import date

from django.test import TestCase

from accounts.models import Member, MemberRelative
from accounts.test_relative_links_fixtures import RelativeLinkTestMixin


class RelativeReciprocityTests(RelativeLinkTestMixin, TestCase):
    def _link(self, member, linked, kinship, reciprocal=None):
        relative = {
            'name': linked.name,
            'kinship': kinship,
            'linked_member': linked.id,
        }
        if reciprocal is not None:
            relative['reciprocal_kinship'] = reciprocal
        return self.patch_relatives([relative], member=member)

    def _counterpart(self, member, linked):
        return MemberRelative.objects.filter(
            member=linked,
            linked_member=member,
        )

    def test_spouse_link_creates_reciprocal_spouse_with_member_data(self):
        spouse = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )

        response = self._link(self.member, spouse, 'CONJUGE')

        self.assertEqual(response.status_code, 200)
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=spouse,
        )
        self.assertEqual(relative.kinship, 'CONJUGE')
        counterpart = self._counterpart(self.member, spouse).get()
        self.assertEqual(counterpart.kinship, 'CONJUGE')
        self.assertEqual(counterpart.name, self.member.name)
        self.assertEqual(counterpart.birth_date, self.member.birth_date)
        self.assertEqual(counterpart.phone, self.member.phone)

    def test_unambiguous_kinships_use_the_reciprocal_map(self):
        cases = [
            ('CONJUGE', 'CONJUGE'),
            ('IRMAO', 'IRMAO'),
            ('AVO', 'NETO'),
            ('NETO', 'AVO'),
            ('PAI', 'FILHO'),
            ('MAE', 'FILHO'),
            ('OUTRO', 'OUTRO'),
        ]
        for index, (kinship, expected) in enumerate(cases):
            with self.subTest(kinship=kinship):
                member = self.make_member(
                    f'Titular {index}',
                    birth_date=date(1990, 1, 1),
                    phone=f'(83) 90000-1{index:03d}',
                )
                linked = self.make_member(
                    f'Vinculado {index}',
                    birth_date=date(1985, 1, 1),
                    phone=f'(83) 90000-2{index:03d}',
                )

                response = self._link(member, linked, kinship)

                self.assertEqual(response.status_code, 200)
                counterpart = self._counterpart(member, linked).get()
                self.assertEqual(counterpart.kinship, expected)

    def test_child_link_requires_explicit_parent_role(self):
        child = self.make_member(
            'Pedro Fictício',
            birth_date=date(2012, 3, 4),
            phone='(83) 90000-0003',
        )

        response = self._link(self.member, child, 'FILHO')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=self.member, linked_member=child,
            ).exists()
        )
        self.assertFalse(self._counterpart(self.member, child).exists())

    def test_child_link_with_explicit_mother_creates_reciprocal_mother(self):
        child = self.make_member(
            'Pedro Fictício',
            birth_date=date(2012, 3, 4),
            phone='(83) 90000-0003',
        )

        response = self._link(self.member, child, 'FILHO', reciprocal='MAE')

        self.assertEqual(response.status_code, 200)
        counterpart = self._counterpart(self.member, child).get()
        self.assertEqual(counterpart.kinship, 'MAE')

    def test_child_link_with_explicit_father_creates_reciprocal_father(self):
        child = self.make_member(
            'Pedro Fictício',
            birth_date=date(2012, 3, 4),
            phone='(83) 90000-0003',
        )

        response = self._link(self.member, child, 'FILHO', reciprocal='PAI')

        self.assertEqual(response.status_code, 200)
        counterpart = self._counterpart(self.member, child).get()
        self.assertEqual(counterpart.kinship, 'PAI')

    def test_reciprocal_field_is_ignored_for_unambiguous_kinship(self):
        sibling = self.make_member(
            'Irmã Fictícia',
            birth_date=date(1992, 8, 8),
            phone='(83) 90000-0004',
        )

        response = self._link(self.member, sibling, 'IRMAO', reciprocal='PAI')

        self.assertEqual(response.status_code, 200)
        counterpart = self._counterpart(self.member, sibling).get()
        self.assertEqual(counterpart.kinship, 'IRMAO')

    def test_repeated_link_does_not_duplicate_the_counterpart(self):
        spouse = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )

        self.assertEqual(self._link(self.member, spouse, 'CONJUGE').status_code, 200)
        self.assertEqual(self._link(self.member, spouse, 'CONJUGE').status_code, 200)

        self.assertEqual(self._counterpart(self.member, spouse).count(), 1)

    def test_linked_member_must_be_in_the_same_church(self):
        from accounts.factories import make_church

        other_church = make_church('Outra Igreja Fictícia')
        outsider = self.make_member(
            'Pessoa de Outra Igreja',
            birth_date=date(1980, 1, 1),
            phone='(83) 90000-0005',
        )
        outsider.church = other_church
        outsider.save(update_fields=['church'])

        response = self._link(self.member, outsider, 'CONJUGE')

        self.assertEqual(response.status_code, 400)

    def test_linked_member_cannot_be_the_own_member(self):
        response = self.patch_relatives(
            [{
                'name': self.member.name,
                'kinship': 'OUTRO',
                'linked_member': self.member.id,
            }],
            member=self.member,
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=self.member, linked_member=self.member,
            ).exists()
        )

    def test_linked_member_cannot_be_the_sentinel(self):
        sentinel = Member.get_church_sentinel(self.church, create=True)
        self.assertIsNotNone(sentinel)

        response = self._link(self.member, sentinel, 'OUTRO')

        self.assertEqual(response.status_code, 400)
