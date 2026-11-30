"""Auditoria genérica de ações de todos os papéis (data-model.md §2.1)."""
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


class AuditActionMiddlewareTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Auditoria Ações')
        self.congregation = make_congregation(self.sede)
        self.pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        self.membro = make_user_with_membership(
            'membro@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.MEMBRO,
        )

    def _authenticate(self, email, password='S3nh@segura'):
        client = APIClient()
        response = client.post(
            reverse('login'),
            {'email': email, 'password': password},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {response.data['access']}",
        )
        return client

    def test_write_generates_action_performed(self):
        client = self._authenticate(self.pastor.email)

        response = client.post(
            reverse('ministry-area-list'),
            {'name': 'Área de Teste'},
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        event = AuditEvent.objects.get(
            action=AuditEvent.Action.ACTION_PERFORMED,
        )
        self.assertEqual(event.actor, self.pastor)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        self.assertEqual(event.method, 'POST')
        self.assertEqual(event.route, 'ministry-area-list')
        self.assertEqual(event.church, self.congregation)

    def test_sensitive_read_generates_event(self):
        client = self._authenticate(self.pastor.email)

        response = client.get(
            reverse('church-members-list', args=[self.congregation.id]),
        )

        self.assertEqual(response.status_code, 200)
        event = AuditEvent.objects.get(action=AuditEvent.Action.SENSITIVE_READ)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        self.assertEqual(event.route, 'church-members-list')
        self.assertEqual(event.method, 'GET')

    def test_denied_sensitive_read_is_recorded(self):
        client = self._authenticate(self.membro.email)

        response = client.get(
            reverse('church-members-list', args=[self.congregation.id]),
        )

        self.assertEqual(response.status_code, 403)
        event = AuditEvent.objects.get(action=AuditEvent.Action.SENSITIVE_READ)
        self.assertEqual(event.result, AuditEvent.Result.DENIED)

    def test_correlation_headers_are_stored(self):
        client = APIClient()
        login = client.post(
            reverse('login'),
            {'email': self.pastor.email, 'password': 'S3nh@segura'},
            format='json',
        )
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {login.data['access']}",
            HTTP_X_REQUEST_ID='teste-correlacao-123',
        )

        client.post(
            reverse('ministry-area-list'),
            {'name': 'Área Correlacionada'},
            format='json',
        )

        event = AuditEvent.objects.get(action=AuditEvent.Action.ACTION_PERFORMED)
        self.assertEqual(event.request_id, 'teste-correlacao-123')
        self.assertTrue(event.trace_id)
        self.assertTrue(event.span_id)

    def test_no_body_or_query_string_is_stored(self):
        client = self._authenticate(self.pastor.email)

        client.post(
            reverse('ministry-area-list'),
            {'name': 'Conteúdo Confidencial'},
            format='json',
        )

        event = AuditEvent.objects.get(action=AuditEvent.Action.ACTION_PERFORMED)
        serialized = ' '.join(str(value) for value in event.__dict__.values())
        self.assertNotIn('Conteúdo Confidencial', serialized)
        self.assertNotIn('?', event.route)

    def test_login_is_not_audited_as_business_action(self):
        before = AuditEvent.objects.count()

        self._authenticate(self.pastor.email)

        self.assertEqual(AuditEvent.objects.count(), before)

    def test_one_event_per_audited_request(self):
        client = self._authenticate(self.pastor.email)

        client.post(
            reverse('ministry-area-list'),
            {'name': 'Área Única'},
            format='json',
        )

        self.assertEqual(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.ACTION_PERFORMED,
            ).count(),
            1,
        )
