"""Matriz de gestão de usuários (contracts/accounts-rbac.md §1–§4)."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    add_membership,
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import ChurchMembership


class UserManagementMatrixTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Matriz')
        self.congregation = make_congregation(self.sede)
        self.other_congregation = make_congregation(
            self.sede, name='Congregação Irmã',
        )
        self.pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        self.sede_pastor = make_user_with_membership(
            'pastor-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.PASTOR,
        )
        self.sede_pastor.church = self.congregation
        self.sede_pastor.save(update_fields=['church'])
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.secretaria = make_user_with_membership(
            'secretaria@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.SECRETARIA,
        )
        self.membro = make_user_with_membership(
            'membro@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.MEMBRO,
        )
        self.admin = make_user(
            'admin@exemplo.invalid', church=self.congregation, is_staff=True,
        )

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _list_url(self, church=None):
        return reverse('church-users', args=[(church or self.congregation).id])

    def _detail_url(self, membership, church=None):
        return reverse(
            'church-user-detail',
            args=[(church or self.congregation).id, membership.id],
        )

    def _create_payload(self, role='SECRETARIA', email='novo@exemplo.invalid'):
        return {
            'email': email,
            'name': 'Novo Usuário',
            'role': role,
            'password': 'S3nh@forte',
            'password2': 'S3nh@forte',
        }

    def test_list_is_available_to_managers_and_secretaria(self):
        for actor in (
            self.pastor, self.sede_pastor, self.tecnico,
            self.secretaria, self.admin,
        ):
            with self.subTest(actor=actor.email):
                response = self._client(actor).get(self._list_url())
                self.assertEqual(response.status_code, 200)

    def test_list_is_denied_to_regular_member(self):
        response = self._client(self.membro).get(self._list_url())
        self.assertEqual(response.status_code, 403)

    def test_pastor_creates_any_role(self):
        client = self._client(self.pastor)
        for role in ('SECRETARIA', 'PASTOR', 'ADMIN_TECNICO'):
            with self.subTest(role=role):
                response = client.post(
                    self._list_url(),
                    self._create_payload(
                        role=role, email=f'{role.lower()}@exemplo.invalid',
                    ),
                    format='json',
                )
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.data['role'], role)

    def test_admin_creates_any_role(self):
        response = self._client(self.admin).post(
            self._list_url(),
            self._create_payload('PASTOR', 'pastor-novo@exemplo.invalid'),
            format='json',
        )
        self.assertEqual(response.status_code, 201)

    def test_admin_tecnico_creates_common_role(self):
        response = self._client(self.tecnico).post(
            self._list_url(),
            self._create_payload('TESOUREIRO', 'tesoureiro@exemplo.invalid'),
            format='json',
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['role'], 'TESOUREIRO')

    def test_secretaria_and_member_cannot_create(self):
        for actor in (self.secretaria, self.membro):
            with self.subTest(actor=actor.email):
                response = self._client(actor).post(
                    self._list_url(), self._create_payload(), format='json',
                )
                self.assertEqual(response.status_code, 403)

    def test_pastor_and_tecnico_can_change_common_role(self):
        target = make_user_with_membership(
            'alvo@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.MEMBRO,
        )
        membership = ChurchMembership.objects.get(
            user=target, church=self.congregation,
        )
        for actor in (self.pastor, self.tecnico):
            with self.subTest(actor=actor.email):
                response = self._client(actor).patch(
                    self._detail_url(membership),
                    {'role': 'TESOUREIRO'},
                    format='json',
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data['role'], 'TESOUREIRO')

    def test_secretaria_cannot_change_role(self):
        membership = ChurchMembership.objects.get(
            user=self.membro, church=self.congregation,
        )
        response = self._client(self.secretaria).patch(
            self._detail_url(membership), {'role': 'TESOUREIRO'}, format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_pastor_and_tecnico_can_remove_common_membership(self):
        for actor in (self.pastor, self.tecnico):
            with self.subTest(actor=actor.email):
                target = make_user_with_membership(
                    f'alvo-{actor.email}',
                    self.congregation,
                    ChurchMembership.Role.MUSICO,
                )
                membership = ChurchMembership.objects.get(
                    user=target, church=self.congregation,
                )
                response = self._client(actor).delete(
                    self._detail_url(membership),
                )
                self.assertEqual(response.status_code, 204)

    def test_secretaria_cannot_remove(self):
        membership = ChurchMembership.objects.get(
            user=self.membro, church=self.congregation,
        )
        response = self._client(self.secretaria).delete(
            self._detail_url(membership),
        )
        self.assertEqual(response.status_code, 403)

    def test_sede_pastor_operates_congregation(self):
        response = self._client(self.sede_pastor).post(
            self._list_url(),
            self._create_payload('SECRETARIA', 'sede-novo@exemplo.invalid'),
            format='json',
        )
        self.assertEqual(response.status_code, 201)

    def test_admin_tecnico_cannot_assign_protected_roles(self):
        client = self._client(self.tecnico)
        for role in ('PASTOR', 'ADMIN_TECNICO'):
            with self.subTest(role=role):
                response = client.post(
                    self._list_url(),
                    self._create_payload(
                        role=role, email=f'negado-{role.lower()}@exemplo.invalid',
                    ),
                    format='json',
                )
                self.assertEqual(response.status_code, 403)

    def test_admin_tecnico_cannot_change_role_to_protected(self):
        membership = ChurchMembership.objects.get(
            user=self.membro, church=self.congregation,
        )
        response = self._client(self.tecnico).patch(
            self._detail_url(membership), {'role': 'ADMIN_TECNICO'}, format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_foreign_membership_returns_not_found(self):
        foreign = make_user_with_membership(
            'irma@exemplo.invalid',
            self.other_congregation,
            ChurchMembership.Role.MEMBRO,
        )
        membership = ChurchMembership.objects.get(
            user=foreign, church=self.other_congregation,
        )
        response = self._client(self.pastor).patch(
            self._detail_url(membership), {'role': 'SECRETARIA'}, format='json',
        )
        self.assertEqual(response.status_code, 404)
