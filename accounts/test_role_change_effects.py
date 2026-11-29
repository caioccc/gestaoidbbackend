"""Efeitos da mudança de papel: FR-016, FR-017 e vínculo multi-igreja."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership


class RoleChangeEffectsTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Efeitos')
        self.congregation = make_congregation(self.sede)
        self.other_congregation = make_congregation(
            self.sede, name='Outra Congregação',
        )
        self.pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        self.user = make_user_with_membership(
            'usuario@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.MEMBRO,
        )

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _list_url(self, church=None):
        return reverse('church-users', args=[(church or self.congregation).id])

    def _membership(self, user, church=None):
        return ChurchMembership.objects.get(
            user=user, church=church or self.congregation,
        )

    def test_new_role_applies_on_the_next_request(self):
        membership = self._membership(self.user)
        user_client = self._client(self.user)

        before = user_client.get(self._list_url())
        self.assertEqual(before.status_code, 403)

        response = self._client(self.pastor).patch(
            reverse('church-user-detail', args=[self.congregation.id, membership.id]),
            {'role': 'ADMIN_TECNICO'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)

        after = user_client.get(self._list_url())
        self.assertEqual(after.status_code, 200)

    def test_revoked_role_leaves_no_residual_privilege(self):
        membership = self._membership(self.user)
        membership.role = ChurchMembership.Role.ADMIN_TECNICO
        membership.save(update_fields=['role'])
        user_client = self._client(self.user)
        self.assertEqual(user_client.get(self._list_url()).status_code, 200)

        self._client(self.pastor).patch(
            reverse('church-user-detail', args=[self.congregation.id, membership.id]),
            {'role': 'MEMBRO'},
            format='json',
        )

        self.assertEqual(user_client.get(self._list_url()).status_code, 403)

    def test_invalid_role_returns_400(self):
        membership = self._membership(self.user)
        response = self._client(self.pastor).patch(
            reverse('church-user-detail', args=[self.congregation.id, membership.id]),
            {'role': 'SUPER_ADMIN'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('detail', response.data)

    def test_role_in_one_church_does_not_apply_to_another(self):
        user_client = self._client(self.user)
        membership = self._membership(self.user)
        membership.role = ChurchMembership.Role.ADMIN_TECNICO
        membership.save(update_fields=['role'])

        own_church = user_client.get(self._list_url())
        other_church = user_client.get(self._list_url(self.other_congregation))

        self.assertEqual(own_church.status_code, 200)
        self.assertEqual(other_church.status_code, 403)
