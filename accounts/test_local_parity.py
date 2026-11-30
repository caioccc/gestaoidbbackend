"""Paridade local do Admin Técnico nos módulos de contas."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from accounts.permissions import (
    MEMBER_OPS_ROLES,
    can_edit_member_card_delivery,
    can_edit_member_coordinates,
    can_view_all_members,
)


class AdminTecnicoMemberParityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Paridade')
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

    def test_member_ops_roles_include_admin_tecnico(self):
        self.assertIn(ChurchMembership.Role.ADMIN_TECNICO, MEMBER_OPS_ROLES)

    def test_member_helpers_match_pastor(self):
        for user in (self.tecnico, self.pastor):
            with self.subTest(user=user.email):
                self.assertTrue(
                    can_edit_member_coordinates(user, self.congregation)
                )
                self.assertTrue(
                    can_edit_member_card_delivery(user, self.congregation)
                )
                self.assertTrue(can_view_all_members(user, self.congregation))

    def test_members_directory_is_available(self):
        client = APIClient()
        client.force_authenticate(user=self.tecnico)

        response = client.get(
            reverse('church-members-list', args=[self.congregation.id])
        )

        self.assertEqual(response.status_code, 200)

    def test_member_of_another_church_has_no_parity(self):
        membro = make_user_with_membership(
            'membro@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.MEMBRO,
        )

        self.assertFalse(can_edit_member_coordinates(membro, self.congregation))
        self.assertFalse(can_edit_member_card_delivery(membro, self.congregation))
        self.assertFalse(can_view_all_members(membro, self.congregation))
