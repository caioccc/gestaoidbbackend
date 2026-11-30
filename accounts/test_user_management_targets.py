"""Alvos protegidos e autoridade pastoral (FR-019/SC-009)."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership


class ProtectedTargetTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Alvos')
        self.congregation = make_congregation(self.sede)
        self.pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.outro_tecnico = make_user_with_membership(
            'tecnico2@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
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

    def _membership(self, user, church=None):
        return ChurchMembership.objects.get(
            user=user, church=church or self.congregation,
        )

    def _detail_url(self, membership):
        return reverse(
            'church-user-detail',
            args=[membership.church_id, membership.id],
        )

    def _list_url(self, church=None):
        return reverse('church-users', args=[(church or self.congregation).id])

    def test_tecnico_cannot_change_pastor_role(self):
        membership = self._membership(self.pastor)
        response = self._client(self.tecnico).patch(
            self._detail_url(membership), {'role': 'MEMBRO'}, format='json',
        )
        self.assertEqual(response.status_code, 403)
        membership.refresh_from_db()
        self.assertEqual(membership.role, ChurchMembership.Role.PASTOR)

    def test_tecnico_cannot_remove_pastor(self):
        membership = self._membership(self.pastor)
        response = self._client(self.tecnico).delete(
            self._detail_url(membership),
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            ChurchMembership.objects.filter(pk=membership.pk).exists()
        )

    def test_tecnico_cannot_manage_another_tecnico(self):
        membership = self._membership(self.outro_tecnico)
        client = self._client(self.tecnico)

        patch_response = client.patch(
            self._detail_url(membership), {'role': 'MEMBRO'}, format='json',
        )
        delete_response = client.delete(self._detail_url(membership))

        self.assertEqual(patch_response.status_code, 403)
        self.assertEqual(delete_response.status_code, 403)

    def test_tecnico_cannot_change_own_membership(self):
        membership = self._membership(self.tecnico)
        response = self._client(self.tecnico).patch(
            self._detail_url(membership), {'role': 'MEMBRO'}, format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_tecnico_cannot_reset_pastor_password_by_email(self):
        client = self._client(self.tecnico)
        response = client.post(
            self._list_url(),
            {
                'email': self.pastor.email,
                'name': 'Tentativa',
                'role': 'SECRETARIA',
                'password': 'N0v@senha',
                'password2': 'N0v@senha',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 403)
        self.pastor.refresh_from_db()
        self.assertTrue(self.pastor.check_password('S3nh@segura'))

    def test_tecnico_cannot_target_staff_account(self):
        response = self._client(self.tecnico).post(
            self._list_url(),
            {
                'email': self.admin.email,
                'name': 'Admin',
                'role': 'SECRETARIA',
                'password': 'N0v@senha',
                'password2': 'N0v@senha',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_pastor_revokes_admin_tecnico_at_any_time(self):
        membership = self._membership(self.tecnico)
        response = self._client(self.pastor).patch(
            self._detail_url(membership), {'role': 'MEMBRO'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        membership.refresh_from_db()
        self.assertEqual(membership.role, ChurchMembership.Role.MEMBRO)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.USER_ROLE_CHANGED,
                entity_id=membership.id,
                role_before=ChurchMembership.Role.ADMIN_TECNICO,
                role_after=ChurchMembership.Role.MEMBRO,
            ).exists()
        )

    def test_admin_can_manage_pastor_membership(self):
        membership = self._membership(self.pastor)
        response = self._client(self.admin).patch(
            self._detail_url(membership), {'role': 'SECRETARIA'}, format='json',
        )
        self.assertEqual(response.status_code, 200)

    def test_pastor_can_manage_other_pastor(self):
        outro_pastor = make_user_with_membership(
            'pastor2@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        membership = self._membership(outro_pastor)
        response = self._client(self.pastor).delete(
            self._detail_url(membership),
        )
        self.assertEqual(response.status_code, 204)

    def test_tecnico_managing_self_denial_is_not_a_success_event(self):
        membership = self._membership(self.tecnico)
        self._client(self.tecnico).patch(
            self._detail_url(membership), {'role': 'MEMBRO'}, format='json',
        )

        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.USER_ROLE_CHANGED,
                entity_id=membership.id,
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.USER_MANAGEMENT_DENIED,
                result=AuditEvent.Result.DENIED,
            ).exists()
        )
