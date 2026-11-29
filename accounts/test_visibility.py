"""Visibilidade estrita de igrejas para o Admin Técnico (FR-003/FR-004)."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    add_membership,
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from accounts.permissions import accessible_churches, can_manage_church


class AdminTecnicoVisibilityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Visibilidade')
        self.congregation = make_congregation(self.sede)
        self.sibling = make_congregation(self.sede, name='Congregação Irmã')
        self.unrelated = make_church('Igreja Sem Relação')
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def test_accessible_churches_are_only_local_memberships(self):
        churches = set(accessible_churches(self.tecnico))

        self.assertEqual(churches, {self.congregation})

    def test_manage_check_is_strictly_local(self):
        self.assertTrue(can_manage_church(self.tecnico, self.congregation))
        self.assertFalse(can_manage_church(self.tecnico, self.sede))
        self.assertFalse(can_manage_church(self.tecnico, self.sibling))
        self.assertFalse(can_manage_church(self.tecnico, self.unrelated))

    def test_church_list_endpoint_hides_other_churches(self):
        response = self._client(self.tecnico).get(reverse('church-list'))

        self.assertEqual(response.status_code, 200)
        returned_ids = {church['id'] for church in response.json()}
        self.assertEqual(returned_ids, {self.congregation.id})

    def test_church_detail_of_sibling_returns_404(self):
        response = self._client(self.tecnico).get(
            reverse('church-detail', args=[self.sibling.id]),
        )
        self.assertEqual(response.status_code, 404)

    def test_switch_church_to_sibling_is_denied(self):
        response = self._client(self.tecnico).post(
            reverse('switch-church'),
            {'church_id': self.sibling.id},
            format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_capability_flags_are_false(self):
        self.assertFalse(self.tecnico.can_manage_churches)
        self.assertFalse(self.tecnico.can_approve_congregations)

    def test_me_exposes_capabilities(self):
        response = self._client(self.tecnico).get(reverse('me'))

        self.assertEqual(response.status_code, 200)
        user = response.json()['user']
        self.assertEqual(user['role'], 'ADMIN_TECNICO')
        self.assertEqual(user['role_display'], 'Administrador(a) Técnico(a)')
        self.assertTrue(user['can_manage_church_users'])
        self.assertFalse(user['can_manage_churches'])
        self.assertFalse(user['can_approve_congregations'])
        self.assertNotIn('PASTOR', user['assignable_roles'])
        self.assertNotIn('ADMIN_TECNICO', user['assignable_roles'])
        self.assertIn('SECRETARIA', user['assignable_roles'])

    def test_admin_tecnico_in_sede_sees_the_sede_and_approved_daughters(self):
        tecnico_sede = make_user_with_membership(
            'tecnico-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.ADMIN_TECNICO,
        )

        churches = set(accessible_churches(tecnico_sede))

        self.assertEqual(
            churches, {self.sede, self.congregation, self.sibling},
        )
        self.assertTrue(can_manage_church(tecnico_sede, self.congregation))
        self.assertTrue(can_manage_church(tecnico_sede, self.sibling))
        self.assertFalse(can_manage_church(tecnico_sede, self.unrelated))

    def test_memberships_in_multiple_local_churches_are_visible(self):
        add_membership(self.tecnico, self.unrelated, ChurchMembership.Role.MEMBRO)

        churches = set(accessible_churches(self.tecnico))

        self.assertEqual(churches, {self.congregation, self.unrelated})

    def test_pastor_visibility_is_unchanged(self):
        pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.PASTOR,
        )

        churches = set(accessible_churches(pastor))

        self.assertIn(self.sede, churches)
        self.assertIn(self.congregation, churches)
