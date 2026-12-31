"""Pessoa responsável de departamento sem cadastro (assigned_manual_name).

Cobre o novo campo `ActivityServiceRole.assigned_manual_name` (B3): escrita
validada nos dois caminhos (PATCH da atividade e PUT da escala), leitura em
overview/detalhe/escala/exportação com rótulo
`Departamento · X (Nome)` e `is_visitor=true`, cópia com/sem pessoas e
ausência de PII na auditoria.
"""
from datetime import date, time

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    make_member,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import (
    ActivityServiceRole,
    Scale,
)
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_scheduling_church,
    make_settings,
)

DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
OVERVIEW_URL = '/api/scheduling/overview/'
PREVIEW_URL = '/api/scheduling/exports/monthly/preview/'
TEXT_URL = '/api/scheduling/exports/monthly/text/'
COPY_URL = '/api/scheduling/activities/{target_id}/scale/copy-from/{source_id}/'
MANUAL_NAME = 'Pessoa Fictícia Manual'


class ServiceRoleManualResponsibleTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Manual Fictícia')
        make_settings(self.church)
        self.media = make_department(self.church, name='Mídia')
        self.secretaria = make_user_with_membership(
            'secretaria.manual@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.member = make_member(
            self.church, name='Pessoa Fictícia 1',
        )
        self.activity = make_activity(
            self.church,
            title='Culto Manual Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        Scale.objects.create(activity=self.activity)
        self.client = APIClient()
        self.client.force_authenticate(self.secretaria)

    def _role_payload(self, **extra):
        payload = {
            'name': 'Dirigente',
            'department': self.media.id,
            'assigned_manual_name': MANUAL_NAME,
        }
        payload.update(extra)
        return payload

    def _patch_roles(self, roles):
        return self.client.patch(
            DETAIL_URL.format(activity_id=self.activity.id),
            {'service_roles': roles},
            format='json',
        )

    def _put_scale(self, roles):
        return self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            {
                'departments': [{
                    'department': self.media.id,
                    'positions': [],
                }],
                'service_roles': roles,
            },
            format='json',
        )

    def _assert_read_side(self):
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        role = detail.data['service_roles'][0]
        self.assertEqual(role['assigned_manual_name'], MANUAL_NAME)
        self.assertEqual(
            role['person'], f'Departamento · Mídia ({MANUAL_NAME})',
        )
        self.assertTrue(role['is_visitor'])

        overview = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        row = next(
            item for item in overview.data['activities']
            if item['id'] == self.activity.id
        )
        overview_role = row['service_roles'][0]
        self.assertEqual(overview_role['assigned_manual_name'], MANUAL_NAME)
        self.assertEqual(overview_role['person'], role['person'])
        self.assertTrue(overview_role['is_visitor'])

        scale = self.client.get(
            SCALE_URL.format(activity_id=self.activity.id),
        )
        scale_role = scale.data['service_roles'][0]
        self.assertEqual(scale_role['assigned_manual_name'], MANUAL_NAME)

    def _assert_export_side(self):
        preview = self.client.get(PREVIEW_URL, {'month': '2026-12'})
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        row = next(
            item for item in preview.data['activities']
            if item['id'] == self.activity.id
        )
        role = row['service_roles'][0]
        self.assertEqual(role['assigned_manual_name'], MANUAL_NAME)
        self.assertEqual(
            role['person'], f'Departamento · Mídia ({MANUAL_NAME})',
        )
        self.assertTrue(role['is_visitor'])

        text = self.client.get(TEXT_URL, {'month': '2026-12'})
        self.assertEqual(text.status_code, status.HTTP_200_OK)
        self.assertIn(
            f'Dirigente: Departamento · Mídia ({MANUAL_NAME})',
            text.data['text'],
        )
        self.assertNotIn('Pessoa Fictícia 1', text.data['text'])

    def test_patch_salva_responsavel_manual_e_le_em_todas_as_views(self):
        response = self._patch_roles([self._role_payload()])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = ActivityServiceRole.objects.get(activity=self.activity)
        self.assertEqual(role.assigned_manual_name, MANUAL_NAME)
        self._assert_read_side()
        self._assert_export_side()
        self.assertFalse(any(
            MANUAL_NAME in str(event.metadata)
            for event in AuditEvent.objects.filter(
                entity_type=AuditEvent.EntityType.ACTIVITY,
            )
        ))

    def test_put_scale_salva_responsavel_manual(self):
        response = self._put_scale([self._role_payload()])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            response.data['service_roles'][0]['assigned_manual_name'],
            MANUAL_NAME,
        )
        self._assert_read_side()
        self.assertFalse(any(
            MANUAL_NAME in str(event.metadata)
            for event in AuditEvent.objects.filter(
                entity_type=AuditEvent.EntityType.SCHEDULE,
            )
        ))

    def test_responsavel_manual_exige_departamento(self):
        invalid = {
            'name': 'Preletor',
            'manual_name': 'Pessoa Fictícia 2',
            'assigned_manual_name': MANUAL_NAME,
        }
        patch_response = self._patch_roles([invalid])
        self.assertEqual(
            patch_response.status_code, status.HTTP_400_BAD_REQUEST,
        )
        put_response = self._put_scale([invalid])
        self.assertEqual(
            put_response.status_code, status.HTTP_400_BAD_REQUEST,
        )
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )

    def test_responsavel_manual_e_do_cadastro_sao_exclusivos(self):
        invalid = self._role_payload(assigned_member=self.member.id)
        patch_response = self._patch_roles([invalid])
        self.assertEqual(
            patch_response.status_code, status.HTTP_400_BAD_REQUEST,
        )
        put_response = self._put_scale([invalid])
        self.assertEqual(
            put_response.status_code, status.HTTP_400_BAD_REQUEST,
        )
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )

    def test_responsavel_do_cadastro_mantem_rotulo_e_nao_e_visitante(self):
        response = self._patch_roles([{
            'name': 'Dirigente',
            'department': self.media.id,
            'assigned_member': self.member.id,
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = response.data['service_roles'][0]
        self.assertEqual(role['assigned_manual_name'], '')
        self.assertEqual(
            role['person'], 'Departamento · Mídia (Pessoa Fictícia 1)',
        )
        self.assertFalse(role['is_visitor'])

    def test_nome_manual_em_branco_equivale_a_sem_responsavel(self):
        response = self._patch_roles([self._role_payload(
            assigned_manual_name='   ',
        )])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = response.data['service_roles'][0]
        self.assertEqual(role['assigned_manual_name'], '')
        self.assertEqual(role['person'], 'Departamento · Mídia')
        self.assertFalse(role['is_visitor'])

    def test_copia_copia_responsavel_manual_com_pessoas_e_limpa_sem_pessoas(self):
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            department=self.media,
            assigned_manual_name=MANUAL_NAME,
        )

        target = make_activity(
            self.church,
            title='Culto Manual Destino',
            occurrence_date=date(2026, 12, 20),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        copied = self.client.post(
            COPY_URL.format(target_id=target.id, source_id=self.activity.id),
        )
        self.assertEqual(copied.status_code, status.HTTP_200_OK, copied.data)
        copied_role = ActivityServiceRole.objects.get(activity=target)
        self.assertEqual(copied_role.assigned_manual_name, MANUAL_NAME)

        target2 = make_activity(
            self.church,
            title='Culto Manual Destino Estrutura',
            occurrence_date=date(2026, 12, 21),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        copied_structure = self.client.post(
            COPY_URL.format(target_id=target2.id, source_id=self.activity.id),
            {'include_people': False},
            format='json',
        )
        self.assertEqual(
            copied_structure.status_code,
            status.HTTP_200_OK,
            copied_structure.data,
        )
        structure_role = ActivityServiceRole.objects.get(activity=target2)
        self.assertEqual(structure_role.name, 'Dirigente')
        self.assertEqual(structure_role.department_id, self.media.id)
        self.assertEqual(structure_role.assigned_manual_name, '')
        self.assertEqual(structure_role.assigned_member_id, None)
        self.assertTrue(Scale.objects.filter(activity=target2).exists())
