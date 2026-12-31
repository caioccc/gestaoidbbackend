"""Testes de GET/PATCH /settings/ (US5, T116).

Configuração da igreja (SchedulingSettings.for_church): colunas do PDF,
versículo/tradução, mensagem, contato institucional e default de confirmação.
Leitura e edição ficam com ADMIN e a gestão da igreja (Secretaria, Admin
Técnico e Pastor); liderança de departamento recebe 403 auditado e segue
editando o departamento. Não existem campos de autorização/aprovação.
"""
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import SchedulingSettings
from scheduling.tests.factories import (
    make_department,
    make_department_user,
    make_scheduling_church,
    make_settings,
)

SETTINGS_URL = '/api/scheduling/settings/'
ALLOWED_RESPONSE_KEYS = {
    'pdf_columns',
    'verse',
    'verse_reference',
    'verse_translation',
    'footer_message',
    'contact_text',
    'confirmation_required_default',
    'updated_at',
}


class SettingsApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Config US5')
        self.other_church = make_scheduling_church('Outra Igreja Config US5')
        self.media = make_department(self.church, name='Mídia')
        self.admin = make_user(
            'admin.config@exemplo.invalid',
            name='Admin Config',
            church=self.church,
            is_staff=True,
        )
        self.pastor = make_user_with_membership(
            'pastor.config@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Config',
        )
        self.secretaria = make_user_with_membership(
            'secretaria.config@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Config',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.config@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Config',
        )
        self.leader = make_department_user(
            'lider.config@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Config',
        )
        self.volunteer = make_user_with_membership(
            'voluntario.config@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Voluntário Config',
        )
        self.other_pastor = make_user_with_membership(
            'pastor.config.outro@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Outra Igreja',
        )
        self.client = APIClient()

    def _get(self, user):
        self.client.force_authenticate(user=user)
        return self.client.get(SETTINGS_URL)

    def _patch(self, user, payload):
        self.client.force_authenticate(user=user)
        return self.client.patch(SETTINGS_URL, payload, format='json')

    def test_get_returns_safe_defaults_for_church_management(self):
        for user in (
            self.admin,
            self.pastor,
            self.secretaria,
            self.admin_tecnico,
        ):
            response = self._get(user)

            self.assertEqual(
                response.status_code, status.HTTP_200_OK,
                f'{user.email}: {response.data}',
            )
            self.assertEqual(set(response.data.keys()), ALLOWED_RESPONSE_KEYS)
            self.assertEqual(response.data['pdf_columns'], [])
            self.assertEqual(response.data['verse'], '')
            self.assertEqual(response.data['verse_reference'], '')
            self.assertEqual(response.data['verse_translation'], '')
            self.assertEqual(response.data['footer_message'], '')
            self.assertEqual(response.data['contact_text'], '')
            self.assertTrue(response.data['confirmation_required_default'])
            self.assertIsNotNone(response.data['updated_at'])
            self.assertNotIn(
                'allow_admin_technician_reason_access', response.data,
            )
            self.assertNotIn(
                'substitution_approval_required_default', response.data,
            )

        self.assertEqual(
            SchedulingSettings.objects.filter(church=self.church).count(), 1,
        )
        self.assertFalse(
            SchedulingSettings.objects.filter(church=self.other_church).exists(),
        )

    def test_department_leader_and_volunteer_get_403_audited(self):
        for user in (self.leader, self.volunteer):
            response = self._get(user)
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(response.data['code'], 'scheduling.scope_denied')
            self.assertTrue(
                AuditEvent.objects.filter(
                    action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                    actor=user,
                    church=self.church,
                    entity_type=AuditEvent.EntityType.SCOPE,
                    result=AuditEvent.Result.DENIED,
                    metadata={'reason_code': 'scope_denied'},
                ).exists(),
            )

            patch = self._patch(user, {'verse': 'Tentativa fictícia'})
            self.assertEqual(patch.status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(patch.data['code'], 'scheduling.scope_denied')

        settings = SchedulingSettings.for_church(self.church)
        self.assertEqual(settings.verse, '')

    def test_department_leader_still_edits_department_settings(self):
        self.client.force_authenticate(user=self.leader)
        department_response = self.client.patch(
            f'/api/scheduling/departments/{self.media.id}/',
            {'planning_period': 'MONTH', 'confirmation_required': False},
            format='json',
        )
        self.assertEqual(
            department_response.status_code, status.HTTP_200_OK,
            department_response.data,
        )
        self.media.refresh_from_db()
        self.assertEqual(self.media.planning_period, 'MONTH')
        self.assertFalse(self.media.confirmation_required)

    def test_church_management_updates_settings_and_audits_without_pii(self):
        payload = {
            'pdf_columns': [
                {'key': 'date', 'visible': True, 'order': 0},
                {'key': 'activity', 'visible': True, 'order': 1},
                {'key': 'time', 'visible': False, 'order': 2},
            ],
            'verse': '  Texto bíblico fictício revisado.  ',
            'verse_reference': 'Sl 23:1',
            'verse_translation': 'Tradução Fictícia',
            'footer_message': 'Mensagem fictícia revisada.',
            'contact_text': 'Secretaria: (83) 0000-0000',
            'confirmation_required_default': False,
        }
        for user in (
            self.pastor,
            self.secretaria,
            self.admin_tecnico,
            self.admin,
        ):
            response = self._patch(user, payload)

            self.assertEqual(
                response.status_code, status.HTTP_200_OK,
                f'{user.email}: {response.data}',
            )
            self.assertEqual(
                set(response.data.keys()), ALLOWED_RESPONSE_KEYS,
            )
            self.assertEqual(
                response.data['verse'], 'Texto bíblico fictício revisado.',
            )
            self.assertEqual(response.data['verse_reference'], 'Sl 23:1')
            self.assertEqual(
                response.data['verse_translation'], 'Tradução Fictícia',
            )
            self.assertEqual(
                response.data['footer_message'], 'Mensagem fictícia revisada.',
            )
            self.assertEqual(
                response.data['contact_text'], 'Secretaria: (83) 0000-0000',
            )
            self.assertFalse(response.data['confirmation_required_default'])
            self.assertEqual(
                [column['key'] for column in response.data['pdf_columns']],
                ['date', 'activity', 'time'],
            )
            self.assertFalse(response.data['pdf_columns'][2]['visible'])

            settings = SchedulingSettings.objects.get(church=self.church)
            self.assertEqual(settings.updated_by, user)
            event = AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_UPDATED,
                actor=user,
                church=self.church,
                entity_type=AuditEvent.EntityType.CHURCH,
                entity_id=self.church.id,
            ).latest('id')
            self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
            allowed_keys = {
                'source', 'reason_code', 'channel', 'count', 'scope_type',
            }
            self.assertTrue(set(event.metadata).issubset(allowed_keys))
            self.assertNotIn('Texto bíblico fictício', str(event.metadata))
            self.assertNotIn(user.email, str(event.metadata))

    def test_pdf_columns_validation(self):
        valid = [
            {'key': 'date', 'label': 'Data', 'visible': True, 'order': 0},
            {'key': 'service_roles', 'visible': True, 'order': 1},
            {'key': 'status', 'visible': False, 'order': 2},
        ]
        response = self._patch(self.secretaria, {'pdf_columns': valid})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['pdf_columns']), 3)
        self.assertEqual(
            response.data['pdf_columns'][1]['label'], 'Funções de culto',
        )

        unknown = self._patch(
            self.secretaria,
            {'pdf_columns': [{'key': 'phone', 'visible': True}]},
        )
        self.assertEqual(unknown.status_code, status.HTTP_400_BAD_REQUEST)

        duplicated = self._patch(
            self.secretaria,
            {
                'pdf_columns': [
                    {'key': 'date', 'visible': True},
                    {'key': 'date', 'visible': False},
                ],
            },
        )
        self.assertEqual(duplicated.status_code, status.HTTP_400_BAD_REQUEST)

        not_a_list = self._patch(
            self.secretaria, {'pdf_columns': {'key': 'date'}},
        )
        self.assertEqual(not_a_list.status_code, status.HTTP_400_BAD_REQUEST)

        settings = SchedulingSettings.objects.get(church=self.church)
        self.assertEqual(len(settings.pdf_columns), 3)

    def test_text_fields_validation_limits(self):
        too_long = [
            {'verse_translation': 'x' * 51},
            {'verse_reference': 'x' * 101},
            {'contact_text': 'x' * 256},
            {'footer_message': 'x' * 501},
            {'verse': 'x' * 2001},
        ]
        for payload in too_long:
            response = self._patch(self.secretaria, payload)
            self.assertEqual(
                response.status_code, status.HTTP_400_BAD_REQUEST,
                f'{payload}: {response.data}',
            )

        cleared = self._patch(
            self.secretaria,
            {
                'verse': '   ',
                'verse_reference': '',
                'footer_message': '',
                'contact_text': '',
            },
        )
        self.assertEqual(cleared.status_code, status.HTTP_200_OK)
        self.assertEqual(cleared.data['verse'], '')

    def test_patch_only_affects_active_church(self):
        make_settings(
            self.other_church,
            verse='Versículo de outra igreja fictícia.',
        )

        response = self._patch(
            self.secretaria, {'verse': 'Texto da igreja ativa fictícia.'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data['verse'], 'Texto da igreja ativa fictícia.',
        )
        other = SchedulingSettings.objects.get(church=self.other_church)
        self.assertEqual(other.verse, 'Versículo de outra igreja fictícia.')
        self.assertNotIn('Versículo de outra igreja', str(response.data))

        other_response = self._get(self.other_pastor)
        self.assertEqual(other_response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            other_response.data['verse'],
            'Versículo de outra igreja fictícia.',
        )
        self.assertNotIn('Texto da igreja ativa', str(other_response.data))
