"""Contratos de API do vínculo de parentes no cadastro staff (US3)."""
from datetime import date
from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.factories import make_church, make_user_with_membership
from accounts.models import ChurchMembership, Member, MemberRelative
from accounts.test_relative_links_fixtures import RelativeLinkTestMixin


class RelativeLinkApiTests(RelativeLinkTestMixin, TestCase):
    def _spouse(self, suffix=''):
        return self.make_member(
            f'João Fictício{suffix}',
            birth_date=date(1988, 2, 1),
            phone=f'(83) 90000-0002{suffix}',
        )

    def test_create_member_with_linked_relative_derives_member_data(self):
        spouse = self._spouse()

        response = self.post_member(
            'Nova Pessoa Fictícia',
            relatives=[{
                'name': 'Nome Digitado Errado',
                'kinship': 'CONJUGE',
                'birth_date': '1900-01-01',
                'phone': '(83) 00000-0000',
                'linked_member': spouse.id,
            }],
        )

        self.assertEqual(response.status_code, 201)
        created = Member.objects.get(name='Nova Pessoa Fictícia')
        relative = MemberRelative.objects.get(
            member=created, linked_member=spouse,
        )
        self.assertEqual(relative.name, spouse.name)
        self.assertEqual(relative.birth_date, spouse.birth_date)
        self.assertEqual(relative.phone, spouse.phone)
        counterpart = MemberRelative.objects.get(
            member=spouse, linked_member=created,
        )
        self.assertEqual(counterpart.kinship, 'CONJUGE')
        self.assertEqual(counterpart.name, created.name)

    def test_manual_relative_infers_link_and_creates_reciprocal(self):
        sibling = self.make_member(
            'Irmã Fictícia',
            birth_date=date(1992, 8, 8),
            phone='(83) 90000-0004',
        )

        response = self.patch_relatives([{
            'name': sibling.name,
            'kinship': 'IRMAO',
            'birth_date': '1992-08-08',
            'phone': sibling.phone,
        }])

        self.assertEqual(response.status_code, 200)
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=sibling,
        )
        self.assertEqual(relative.kinship, 'IRMAO')
        counterpart = MemberRelative.objects.get(
            member=sibling, linked_member=self.member,
        )
        self.assertEqual(counterpart.kinship, 'IRMAO')

    def test_changing_the_linked_member_cleans_the_old_side(self):
        first = self._spouse(' Um')
        second = self._spouse(' Dois')

        response = self.patch_relatives([{
            'name': first.name,
            'kinship': 'CONJUGE',
            'linked_member': first.id,
        }])
        self.assertEqual(response.status_code, 200)
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=first,
        )

        response = self.patch_relatives([{
            'id': relative.id,
            'name': second.name,
            'kinship': 'CONJUGE',
            'linked_member': second.id,
        }])

        self.assertEqual(response.status_code, 200)
        relative.refresh_from_db()
        self.assertEqual(relative.linked_member_id, second.id)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=first, linked_member=self.member,
            ).exists()
        )
        self.assertTrue(
            MemberRelative.objects.filter(
                member=second, linked_member=self.member,
            ).exists()
        )

    def test_clearing_the_link_removes_the_reciprocal_relation(self):
        spouse = self._spouse()

        self.patch_relatives([{
            'name': spouse.name,
            'kinship': 'CONJUGE',
            'linked_member': spouse.id,
        }])
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=spouse,
        )

        response = self.patch_relatives([{
            'id': relative.id,
            'name': spouse.name,
            'kinship': 'CONJUGE',
            'linked_member': None,
        }])

        self.assertEqual(response.status_code, 200)
        relative.refresh_from_db()
        self.assertIsNone(relative.linked_member_id)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=spouse, linked_member=self.member,
            ).exists()
        )

    def test_response_exposes_the_existing_reciprocal_kinship(self):
        child = self.make_member(
            'Pedro Fictício',
            birth_date=date(2012, 3, 4),
            phone='(83) 90000-0003',
        )
        self.assertEqual(
            self.patch_relatives([{
                'name': child.name,
                'kinship': 'FILHO',
                'linked_member': child.id,
                'reciprocal_kinship': 'MAE',
            }]).status_code,
            200,
        )

        response = self.client.get(f'/api/accounts/members/{self.member.id}/')

        self.assertEqual(response.status_code, 200)
        relative = next(
            item for item in response.json()['relatives']
            if item['linked_member'] == child.id
        )
        self.assertEqual(relative['linked_reciprocal_kinship'], 'MAE')

    def test_creation_is_atomic_when_the_reciprocal_fails(self):
        spouse = self._spouse()
        member_name = 'Pessoa Atômica Fictícia'

        with mock.patch(
            'accounts.services.sync_reciprocal_relative',
            side_effect=RuntimeError('falha simulada'),
            create=True,
        ):
            with self.assertRaises(RuntimeError):
                self.post_member(
                    member_name,
                    relatives=[{
                        'name': spouse.name,
                        'kinship': 'CONJUGE',
                        'linked_member': spouse.id,
                    }],
                )

        self.assertFalse(Member.objects.filter(name=member_name).exists())
        self.assertFalse(
            MemberRelative.objects.filter(
                member=spouse, linked_member__name=member_name,
            ).exists()
        )

    def test_update_is_atomic_when_the_reciprocal_fails(self):
        first = self._spouse(' Um')
        second = self._spouse(' Dois')
        self.patch_relatives([{
            'name': first.name,
            'kinship': 'CONJUGE',
            'linked_member': first.id,
        }])
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=first,
        )

        with mock.patch(
            'accounts.services.sync_reciprocal_relative',
            side_effect=RuntimeError('falha simulada'),
            create=True,
        ):
            with self.assertRaises(RuntimeError):
                self.patch_relatives([{
                    'id': relative.id,
                    'name': second.name,
                    'kinship': 'CONJUGE',
                    'linked_member': second.id,
                }])

        relative.refresh_from_db()
        self.assertEqual(relative.linked_member_id, first.id)
        self.assertFalse(
            MemberRelative.objects.filter(
                member=second, linked_member=self.member,
            ).exists()
        )

    def test_relative_write_requires_authentication(self):
        response = APIClient().patch(
            f'/api/accounts/members/{self.member.id}/',
            {'relatives': []},
            format='json',
        )

        self.assertIn(response.status_code, (401, 403))

    def test_staff_from_another_church_cannot_write_relative_links(self):
        other_church = make_church('Outra Igreja Fictícia de Parentes')
        other_staff = make_user_with_membership(
            'secretaria.outra.parentes@exemplo.invalid',
            other_church,
            ChurchMembership.Role.SECRETARIA,
        )
        client = APIClient()
        client.force_authenticate(user=other_staff)

        response = client.patch(
            f'/api/accounts/members/{self.member.id}/',
            {'relatives': []},
            format='json',
        )

        self.assertIn(response.status_code, (403, 404))
