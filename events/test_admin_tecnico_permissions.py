"""Paridade de eventos/check-in do Administrador(a) Técnico(a)."""
from django.test import RequestFactory, TestCase

from accounts.factories import (
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from accounts.permissions import IsChurchRole
from events.viewsets import CHECKIN_ROLES


class AdminTecnicoCheckinParityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Eventos')
        self.congregation = make_congregation(self.sede)
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.factory = RequestFactory()

    def test_checkin_roles_include_admin_tecnico(self):
        self.assertIn('ADMIN_TECNICO', CHECKIN_ROLES)

    def test_checkin_roles_include_lider(self):
        self.assertIn('LIDER', CHECKIN_ROLES)

    def test_admin_tecnico_passes_checkin_permission(self):
        request = self.factory.get('/api/events/events/')
        request.user = self.tecnico

        permission = IsChurchRole(*CHECKIN_ROLES)()

        self.assertTrue(permission.has_permission(request, None))

    def test_lider_passes_checkin_permission(self):
        lider = make_user_with_membership(
            'lider@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.LIDER,
        )
        request = self.factory.get('/api/events/events/')
        request.user = lider

        permission = IsChurchRole(*CHECKIN_ROLES)()

        self.assertTrue(permission.has_permission(request, None))
