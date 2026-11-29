"""Paridade central de permissões locais (research.md D2).

Um vínculo ADMIN_TECNICO satisfaz checagens locais que exigem PASTOR.
A herança de Pastor de Sede permanece exclusiva de PASTOR.
"""
from django.test import RequestFactory, TestCase

from accounts.factories import make_church, make_congregation, make_user_with_membership
from accounts.models import ChurchMembership
from accounts.permissions import IsChurchRole


class IsChurchRoleParityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Teste')
        self.congregation = make_congregation(self.sede)
        self.factory = RequestFactory()

    def _can(self, user, *roles):
        request = self.factory.get('/api/teste/')
        request.user = user
        return IsChurchRole(*roles)().has_permission(request, None)

    def test_admin_tecnico_satisfies_local_pastor_checks(self):
        tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )

        self.assertTrue(self._can(tecnico, 'PASTOR'))
        self.assertTrue(self._can(tecnico, 'PASTOR', 'SECRETARIA'))
        self.assertTrue(self._can(tecnico, 'SECRETARIA', 'PASTOR', 'PROFESSOR_EBD'))

    def test_admin_tecnico_does_not_gain_other_roles(self):
        tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )

        self.assertFalse(self._can(tecnico, 'SECRETARIA'))
        self.assertFalse(self._can(tecnico, 'TESOUREIRO'))
        self.assertFalse(self._can(tecnico, 'INTERCESSAO'))

    def test_admin_tecnico_in_sede_operates_daughters_with_local_parity(self):
        tecnico = make_user_with_membership(
            'tecnico-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        tecnico.church = self.congregation
        tecnico.save(update_fields=['church'])

        self.assertEqual(
            tecnico.get_role_for(self.congregation),
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.assertTrue(self._can(tecnico, 'PASTOR'))

    def test_pastor_behavior_is_unchanged(self):
        pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )

        self.assertTrue(self._can(pastor, 'PASTOR'))
        self.assertFalse(self._can(pastor, 'TESOUREIRO'))

    def test_secretaria_does_not_satisfy_pastor_checks(self):
        secretaria = make_user_with_membership(
            'secretaria@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.SECRETARIA,
        )

        self.assertFalse(self._can(secretaria, 'PASTOR'))
        self.assertTrue(self._can(secretaria, 'SECRETARIA'))
