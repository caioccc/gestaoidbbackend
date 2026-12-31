"""Auditoria detalhada da gestão de usuários (data-model.md §2.1)."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_member,
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership


class UserManagementAuditTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Auditoria Usuários')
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

    def _list_url(self):
        return reverse('church-users', args=[self.congregation.id])

    def _detail_url(self, membership):
        return reverse(
            'church-user-detail',
            args=[self.congregation.id, membership.id],
        )

    def _last_event(self, action):
        return AuditEvent.objects.filter(action=action).latest('id')

    def test_create_emits_user_created_event(self):
        self._client(self.tecnico).post(
            self._list_url(),
            {
                'email': 'novo@exemplo.invalid',
                'name': 'Nova Pessoa',
                'role': 'SECRETARIA',
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )

        event = self._last_event(AuditEvent.Action.USER_CREATED)
        self.assertEqual(event.actor, self.tecnico)
        self.assertEqual(event.church, self.congregation)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        self.assertEqual(event.role_after, ChurchMembership.Role.SECRETARIA)
        self.assertEqual(event.route, 'church-users')
        self.assertEqual(event.method, 'POST')
        self.assertIsNotNone(event.entity_id)
        self.assertTrue(event.request_id)
        self.assertTrue(event.trace_id)

    def test_role_change_records_before_and_after(self):
        membership = ChurchMembership.objects.get(
            user=self.membro, church=self.congregation,
        )
        self._client(self.tecnico).patch(
            self._detail_url(membership),
            {'role': 'TESOUREIRO'},
            format='json',
        )

        event = self._last_event(AuditEvent.Action.USER_ROLE_CHANGED)
        self.assertEqual(event.entity_type, AuditEvent.EntityType.MEMBERSHIP)
        self.assertEqual(event.entity_id, membership.id)
        self.assertEqual(event.role_before, ChurchMembership.Role.MEMBRO)
        self.assertEqual(event.role_after, ChurchMembership.Role.TESOUREIRO)
        self.assertEqual(event.actor, self.tecnico)

    def test_member_link_change_is_audited(self):
        member = make_member(self.congregation, name='Membro Associado')
        membership = ChurchMembership.objects.get(
            user=self.membro, church=self.congregation,
        )
        response = self._client(self.tecnico).patch(
            self._detail_url(membership),
            {'member': member.id},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        event = self._last_event(AuditEvent.Action.USER_MEMBER_LINK_CHANGED)
        self.assertEqual(event.entity_type, AuditEvent.EntityType.MEMBERSHIP)
        self.assertEqual(event.entity_id, membership.id)
        self.assertEqual(event.metadata['member_before'], None)
        self.assertEqual(event.metadata['member_after'], member.id)
        self.assertEqual(event.actor, self.tecnico)

    def test_member_link_on_user_creation_is_audited(self):
        member = make_member(self.congregation, name='Professor EBD')
        response = self._client(self.tecnico).post(
            self._list_url(),
            {
                'email': 'professor@exemplo.invalid',
                'name': 'Professor EBD',
                'role': 'PROFESSOR_EBD',
                'member': member.id,
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        event = self._last_event(AuditEvent.Action.USER_MEMBER_LINK_CHANGED)
        self.assertEqual(event.metadata['member_before'], None)
        self.assertEqual(event.metadata['member_after'], member.id)
        self.assertEqual(event.actor, self.tecnico)

    def test_removal_records_role_before(self):
        membership = ChurchMembership.objects.get(
            user=self.membro, church=self.congregation,
        )
        self._client(self.tecnico).delete(self._detail_url(membership))

        event = self._last_event(AuditEvent.Action.USER_REMOVED)
        self.assertEqual(event.entity_id, membership.id)
        self.assertEqual(event.role_before, ChurchMembership.Role.MEMBRO)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)

    def test_password_reset_of_existing_account_is_audited(self):
        self._client(self.tecnico).post(
            self._list_url(),
            {
                'email': self.membro.email,
                'name': 'Membro',
                'role': 'SECRETARIA',
                'password': 'N0v@senha',
                'password2': 'N0v@senha',
            },
            format='json',
        )

        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.USER_PASSWORD_RESET,
                actor=self.tecnico,
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.USER_CREATED,
                actor=self.tecnico,
            ).exists()
        )

    def test_denied_management_is_audited(self):
        membership = ChurchMembership.objects.get(
            user=self.pastor, church=self.congregation,
        )
        response = self._client(self.tecnico).patch(
            self._detail_url(membership),
            {'role': 'MEMBRO'},
            format='json',
        )
        self.assertEqual(response.status_code, 403)

        events = AuditEvent.objects.filter(
            action=AuditEvent.Action.USER_MANAGEMENT_DENIED,
        )
        self.assertTrue(events.exists(), response.data)
        event = events.latest('id')
        self.assertEqual(event.result, AuditEvent.Result.DENIED)
        self.assertEqual(event.entity_id, membership.id)
        self.assertEqual(event.requested_role, ChurchMembership.Role.MEMBRO)
        self.assertEqual(event.actor, self.tecnico)

    def test_events_contain_no_personal_data(self):
        self._client(self.tecnico).post(
            self._list_url(),
            {
                'email': 'sem-pii@exemplo.invalid',
                'name': 'Nome Sensível',
                'role': 'SECRETARIA',
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )

        event = self._last_event(AuditEvent.Action.USER_CREATED)
        serialized = ' '.join(str(value) for value in event.__dict__.values())
        self.assertNotIn('sem-pii@exemplo.invalid', serialized)
        self.assertNotIn('Nome Sensível', serialized)
        self.assertEqual(event.metadata, {})

    def test_admin_actions_are_audited_too(self):
        self._client(self.admin).post(
            self._list_url(),
            {
                'email': 'admin-criou@exemplo.invalid',
                'name': 'Criado pelo Admin',
                'role': 'SECRETARIA',
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )

        event = self._last_event(AuditEvent.Action.USER_CREATED)
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
