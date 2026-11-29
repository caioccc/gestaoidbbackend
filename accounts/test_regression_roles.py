"""Regressão da matriz de papéis existentes (US4)."""
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from accounts.permissions import IsChurchRole


class ExistingRolesRegressionTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Regressão')
        self.congregation = make_congregation(self.sede)
        self.users = {
            role: make_user_with_membership(
                f'{role.lower()}@exemplo.invalid',
                self.congregation,
                role,
            )
            for role in (
                ChurchMembership.Role.SECRETARIA,
                ChurchMembership.Role.TESOUREIRO,
                ChurchMembership.Role.INTERCESSAO,
                ChurchMembership.Role.LOUVOR,
                ChurchMembership.Role.MUSICO,
                ChurchMembership.Role.PROFESSOR_EBD,
                ChurchMembership.Role.MEMBRO,
                ChurchMembership.Role.PASTOR,
            )
        }
        self.admin = make_user(
            'admin-regressao@exemplo.invalid',
            church=self.congregation,
            is_staff=True,
        )
        self.factory = RequestFactory()

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _can(self, user, *roles):
        request = self.factory.get('/')
        request.user = user
        return IsChurchRole(*roles)().has_permission(request, None)

    def test_secretaria_keeps_read_only_user_management(self):
        secretaria = self.users[ChurchMembership.Role.SECRETARIA]
        response = self._client(secretaria).get(
            reverse('church-users', args=[self.congregation.id]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            self._can(secretaria, 'PASTOR'),
            'Secretaria não pode gerenciar usuários.',
        )

    def test_tesoureiro_keeps_member_access_without_user_management(self):
        tesoureiro = self.users[ChurchMembership.Role.TESOUREIRO]

        self.assertTrue(self._can(tesoureiro, 'PASTOR', 'SECRETARIA', 'TESOUREIRO'))
        self.assertFalse(self._can(tesoureiro, 'PASTOR'))

    def test_intercessao_keeps_prayer_visitation_access(self):
        intercessao = self.users[ChurchMembership.Role.INTERCESSAO]

        self.assertTrue(
            self._can(intercessao, 'INTERCESSAO', 'PASTOR', 'SECRETARIA')
        )
        self.assertFalse(self._can(intercessao, 'PASTOR'))

    def test_louvor_keeps_music_management(self):
        louvor = self.users[ChurchMembership.Role.LOUVOR]

        self.assertTrue(self._can(louvor, 'LOUVOR', 'PASTOR', 'SECRETARIA'))
        self.assertFalse(self._can(louvor, 'PASTOR'))

    def test_musico_keeps_regular_music_access(self):
        musico = self.users[ChurchMembership.Role.MUSICO]

        self.assertTrue(self._can(musico, 'MUSICO'))
        self.assertFalse(self._can(musico, 'PASTOR'))
        self.assertFalse(
            self._can(musico, 'LOUVOR', 'PASTOR', 'SECRETARIA')
        )

    def test_professor_ebd_keeps_class_access(self):
        professor = self.users[ChurchMembership.Role.PROFESSOR_EBD]

        self.assertTrue(
            self._can(professor, 'SECRETARIA', 'PASTOR', 'PROFESSOR_EBD')
        )
        self.assertFalse(self._can(professor, 'PASTOR'))

    def test_membro_keeps_own_scope(self):
        membro = self.users[ChurchMembership.Role.MEMBRO]

        self.assertTrue(
            self._can(membro, 'PASTOR', 'SECRETARIA', 'MEMBRO')
        )
        self.assertFalse(self._can(membro, 'PASTOR'))

    def test_pastor_and_admin_keep_full_local_management(self):
        pastor = self.users[ChurchMembership.Role.PASTOR]

        self.assertTrue(self._can(pastor, 'PASTOR'))
        self.assertTrue(self._can(self.admin, 'PASTOR'))
        self.assertEqual(
            self._client(pastor).get(
                reverse('church-users', args=[self.congregation.id]),
            ).status_code,
            200,
        )

    def test_existing_roles_gain_no_new_capabilities(self):
        for role in ChurchMembership.Role.values:
            if role in ('PASTOR', 'ADMIN_TECNICO'):
                continue
            with self.subTest(role=role):
                user = self.users.get(role)
                if user is None:
                    continue
                self.assertFalse(
                    self._can(user, 'PASTOR'),
                    f'{role} não deve ganhar poderes de Pastor.',
                )
