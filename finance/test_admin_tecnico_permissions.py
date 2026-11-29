"""Paridade financeira do Administrador(a) Técnico(a)."""
from django.test import TestCase

from accounts.factories import (
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from finance.viewsets import (
    _can_manage_finance,
    _can_manage_general,
    _default_audience_for,
)


class AdminTecnicoFinanceParityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Financeira')
        self.congregation = make_congregation(self.sede)
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        self.secretaria = make_user_with_membership(
            'secretaria@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.SECRETARIA,
        )

    def test_admin_tecnico_matches_pastor_in_finance(self):
        for can_manage in (_can_manage_finance, _can_manage_general):
            with self.subTest(helper=can_manage.__name__):
                self.assertTrue(can_manage(self.tecnico))
                self.assertTrue(can_manage(self.pastor))

    def test_admin_tecnico_chooses_event_audience_like_pastor(self):
        self.assertEqual(_default_audience_for(self.tecnico), '')
        self.assertEqual(_default_audience_for(self.pastor), '')

    def test_secretaria_keeps_current_restrictions(self):
        self.assertFalse(_can_manage_finance(self.secretaria))
        self.assertTrue(_can_manage_general(self.secretaria))
