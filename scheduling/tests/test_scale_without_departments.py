"""Escala sem departamentos e função de culto como parte da escala (D1).

Cobre: `departments: []` aceito para quem tem escopo de escala; remoção das
seções do escopo e dos vínculos órfãos; manutenção da `Scale` quando há
funções de culto (com ordem em `moment_order`); desmonte transacional quando
não sobra estrutura nem função, com auditoria `SCHEDULE_UPDATED` /
`reason_code=scale_dismantled` sem PII; status/atenção quando só há funções
de culto.
"""
from datetime import date, time

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    add_membership,
    make_member,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import (
    ActivityDepartment,
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    Participation,
    Scale,
    ScaleSection,
    TeamRole,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_team,
)

SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
OVERVIEW_URL = '/api/scheduling/overview/'


class ScaleWithoutDepartmentsTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Sem Depto Fictícia')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.media_leader = make_department_user(
            'lider.semdepto@exemplo.invalid', self.church, self.media,
        )
        self.worship_leader = make_department_user(
            'lider.louvor.semdepto@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.semdepto@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.semdepto@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Sem Depto Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.media_function = make_function(self.media, name='Fotografia')
        self.team_camera = make_team(self.media, name='Câmera')
        self.team_sound = make_team(self.media, name='Som')
        self.sound_function = make_function(
            self.media, name='Operador de som', team=self.team_sound,
        )
        self.member = make_member(self.church, name='Pessoa Fictícia 1')
        self.collaborator = make_collaborator(
            self.media, member=self.member, team=self.team_camera,
        )
        self.client = APIClient()

    def _payload(self, departments=None, **extra):
        payload = {
            'departments': (
                departments if departments is not None else [{
                    'department': self.media.id,
                    'notes': '',
                    'positions': [{
                        'function': self.media_function.id,
                        'team': None,
                        'required_count': 1,
                        'collaborators': [self.collaborator.id],
                    }],
                }]
            ),
            'notes': '',
        }
        payload.update(extra)
        return payload

    def _save(self, payload, user=None):
        self.client.force_authenticate(user or self.media_leader)
        return self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            payload,
            format='json',
        )

    def _dismantled_audit(self):
        for event in AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_type=AuditEvent.EntityType.SCHEDULE,
        ).order_by('-id'):
            if event.metadata.get('reason_code') == 'scale_dismantled':
                return event
        return None

    # ------------------------------------------------------------------ #
    # Manter a escala com funções de culto
    # ------------------------------------------------------------------ #
    def test_salvar_sem_departamentos_mantem_escala_com_funcoes_de_culto(self):
        role = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Ofertório',
            department=self.worship,
        )

        response = self._save({'departments': [], 'notes': ''})

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['exists'])
        self.assertEqual(response.data['sections'], [])
        self.assertEqual(
            [item['name'] for item in response.data['service_roles']],
            ['Ofertório'],
        )
        self.assertEqual(
            response.data['order_items'],
            [{
                'kind': 'SERVICE_ROLE',
                'team': None,
                'service_role': role.id,
                'name': 'Ofertório',
                'order': 1,
            }],
        )
        scale = Scale.objects.get(activity=self.activity)
        self.assertEqual(scale.sections.count(), 0)
        self.assertFalse(
            ActivityDepartment.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(
            ActivityPosition.objects.filter(activity=self.activity).exists(),
        )
        self.assertTrue(
            ActivityServiceRole.objects.filter(
                activity=self.activity, pk=role.id,
            ).exists(),
        )
        self.assertTrue(
            ActivityOrderItem.objects.filter(
                scale=scale, service_role=role,
            ).exists(),
        )
        self.assertIsNone(self._dismantled_audit())

    def test_salvar_sem_departamentos_com_funcoes_no_payload_cria_escala(self):
        payload = {
            'departments': [],
            'service_roles': [
                {
                    'name': 'Preletor',
                    'manual_name': 'Pessoa Fictícia Visitante',
                },
                {'name': 'Ofertório', 'member': self.member.id},
            ],
            'notes': '',
        }

        response = self._save(payload)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['exists'])
        self.assertEqual(response.data['sections'], [])
        self.assertEqual(
            {item['name'] for item in response.data['service_roles']},
            {'Preletor', 'Ofertório'},
        )
        self.assertEqual(len(response.data['order_items']), 2)
        scale = Scale.objects.get(activity=self.activity)
        self.assertEqual(scale.sections.count(), 0)
        self.assertEqual(
            ActivityOrderItem.objects.filter(scale=scale).count(), 2,
        )

    def test_moment_order_das_funcoes_e_persistido_sem_departamentos(self):
        first = self._save({
            'departments': [],
            'service_roles': [
                {'name': 'Preletor', 'manual_name': 'Pessoa Fictícia 1'},
                {'name': 'Ofertório', 'manual_name': 'Pessoa Fictícia 2'},
            ],
        }, user=self.secretaria)
        self.assertEqual(first.status_code, status.HTTP_200_OK, first.data)
        roles = {
            item['name']: item['id']
            for item in first.data['service_roles']
        }
        second = self._save({
            'departments': [],
            'service_roles': [
                {
                    'id': roles['Preletor'],
                    'name': 'Preletor',
                    'manual_name': 'Pessoa Fictícia 1',
                },
                {
                    'id': roles['Ofertório'],
                    'name': 'Ofertório',
                    'manual_name': 'Pessoa Fictícia 2',
                },
            ],
            'moment_order': [
                {'kind': 'SERVICE_ROLE', 'id': roles['Ofertório']},
                {'kind': 'SERVICE_ROLE', 'id': roles['Preletor']},
            ],
        }, user=self.secretaria)

        self.assertEqual(second.status_code, status.HTTP_200_OK, second.data)
        self.assertEqual(
            [(item['name'], item['order'])
             for item in second.data['order_items']],
            [('Ofertório', 1), ('Preletor', 2)],
        )
        scale = Scale.objects.get(activity=self.activity)
        rows = list(
            ActivityOrderItem.objects.filter(scale=scale).order_by(
                'sort_order', 'id',
            )
        )
        self.assertEqual(
            [row.service_role_id for row in rows],
            [roles['Ofertório'], roles['Preletor']],
        )

    # ------------------------------------------------------------------ #
    # Desmonte transacional
    # ------------------------------------------------------------------ #
    def test_remover_ultimo_departamento_sem_funcoes_apaga_escala_e_audita(self):
        saved = self._save(self._payload())
        self.assertEqual(saved.status_code, status.HTTP_200_OK, saved.data)
        scale_id = saved.data['id']
        scale = Scale.objects.get(pk=scale_id)
        scale.status = Scale.Status.PUBLISHED
        scale.version = 1
        scale.save(update_fields=['status', 'version'])
        participation = Participation.objects.get(scale=scale)
        participation.status = Participation.Status.CONFIRMED
        participation.save(update_fields=['status'])

        response = self._save({'departments': [], 'notes': ''})

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['exists'])
        self.assertIsNone(response.data['id'])
        self.assertEqual(response.data['sections'], [])
        self.assertEqual(response.data['service_roles'], [])
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())
        self.assertFalse(
            ActivityPosition.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(
            Participation.objects.filter(
                scale__activity=self.activity,
            ).exists(),
        )
        self.assertFalse(
            ActivityDepartment.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(ScaleSection.objects.filter(scale_id=scale_id).exists())
        event = self._dismantled_audit()
        self.assertIsNotNone(event)
        self.assertEqual(event.entity_id, scale_id)
        self.assertEqual(event.actor, self.media_leader)
        self.assertNotIn('Pessoa Fictícia', str(event.metadata))
        self.assertEqual(
            set(event.metadata.keys()), {'source', 'reason_code'},
        )
        self.client.force_authenticate(self.secretaria)
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data['status'], 'OPEN_SLOTS')
        self.assertIn('Escala ainda não montada.', detail.data['attention'])

    def test_remover_tudo_com_funcoes_vazias_tambem_desmonta(self):
        saved = self._save(self._payload(
            service_roles=[{
                'name': 'Preletor', 'manual_name': 'Pessoa Fictícia 1',
            }],
        ))
        self.assertEqual(saved.status_code, status.HTTP_200_OK, saved.data)

        response = self._save({
            'departments': [], 'service_roles': [], 'notes': '',
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['exists'])
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )
        self.assertIsNotNone(self._dismantled_audit())

    def test_lista_vazia_sem_escala_existente_nao_cria_escala(self):
        response = self._save({'departments': [], 'notes': ''})

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['exists'])
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CREATED,
                entity_type=AuditEvent.EntityType.SCHEDULE,
            ).exists(),
        )

    # ------------------------------------------------------------------ #
    # Escopo parcial
    # ------------------------------------------------------------------ #
    def test_lideranca_de_departamento_remove_somente_o_proprio_escopo(self):
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        worship_function = make_function(self.worship, name='Vocal')
        worship_collaborator = make_collaborator(self.worship)
        saved = self._save(self._payload([
            {
                'department': self.media.id,
                'positions': [{
                    'function': self.media_function.id,
                    'required_count': 1,
                    'collaborators': [self.collaborator.id],
                }],
            },
            {
                'department': self.worship.id,
                'positions': [{
                    'function': worship_function.id,
                    'required_count': 1,
                    'collaborators': [worship_collaborator.id],
                }],
            },
        ]), user=self.secretaria)
        self.assertEqual(saved.status_code, status.HTTP_200_OK, saved.data)
        scale = Scale.objects.get(activity=self.activity)

        response = self._save({'departments': [], 'notes': ''})

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['exists'])
        self.assertTrue(Scale.objects.filter(pk=scale.pk).exists())
        self.assertFalse(
            ScaleSection.objects.filter(
                scale=scale, department=self.media,
            ).exists(),
        )
        self.assertFalse(
            ActivityPosition.objects.filter(
                activity=self.activity, department=self.media,
            ).exists(),
        )
        self.assertTrue(
            ScaleSection.objects.filter(
                scale=scale, department=self.worship,
            ).exists(),
        )
        self.assertTrue(
            ActivityPosition.objects.filter(
                activity=self.activity, department=self.worship,
            ).exists(),
        )
        self.assertFalse(
            ActivityDepartment.objects.filter(
                activity=self.activity, department=self.media,
            ).exists(),
        )
        self.assertTrue(
            ActivityDepartment.objects.filter(
                activity=self.activity, department=self.worship,
            ).exists(),
        )
        self.assertIsNone(self._dismantled_audit())

    def test_lideranca_de_grupo_remove_somente_o_proprio_grupo(self):
        camera_function = make_function(
            self.media, name='Câmera', team=self.team_camera,
        )
        camera_collaborator = self.collaborator
        sound_collaborator = make_collaborator(
            self.media, manual_name='Pessoa do Som',
        )
        saved = self._save(self._payload([{
            'department': self.media.id,
            'positions': [
                {
                    'function': camera_function.id,
                    'team': self.team_camera.id,
                    'required_count': 1,
                    'collaborators': [camera_collaborator.id],
                },
                {
                    'function': self.sound_function.id,
                    'team': self.team_sound.id,
                    'required_count': 1,
                    'collaborators': [sound_collaborator.id],
                },
            ],
        }]))
        self.assertEqual(saved.status_code, status.HTTP_200_OK, saved.data)
        group_leader = make_user(
            'lider.grupo.camera@exemplo.invalid',
            name='Liderança de Grupo Fictícia',
            church=self.church,
        )
        add_membership(
            group_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(team=self.team_camera, user=group_leader)
        scale = Scale.objects.get(activity=self.activity)

        response = self._save({'departments': [], 'notes': ''}, user=group_leader)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['exists'])
        self.assertTrue(Scale.objects.filter(pk=scale.pk).exists())
        self.assertFalse(
            ActivityPosition.objects.filter(
                activity=self.activity,
                function=camera_function,
            ).exists(),
        )
        self.assertTrue(
            ActivityPosition.objects.filter(
                activity=self.activity,
                function=self.sound_function,
            ).exists(),
        )
        self.assertTrue(
            ScaleSection.objects.filter(
                scale=scale, department=self.media,
            ).exists(),
        )
        self.assertTrue(
            ActivityDepartment.objects.filter(
                activity=self.activity, department=self.media,
            ).exists(),
        )
        self.assertIsNone(self._dismantled_audit())

    def test_lista_vazia_sem_escopo_de_escala_e_negada_auditada(self):
        self._save(self._payload())

        response = self._save(
            {'departments': [], 'notes': ''}, user=self.worship_leader,
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertTrue(any(
            event.metadata.get('reason_code') == 'scope_denied'
            for event in AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=self.worship_leader,
            )
        ))
        self.assertTrue(
            Scale.objects.filter(activity=self.activity).exists(),
        )


class ServiceRoleOnlyStatusTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Só Funções Fictícia')
        self.secretaria = make_user_with_membership(
            'secretaria.sofuncoes@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Só Funções Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.secretaria)

    def _overview_row(self):
        response = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data, response.data['activities'][0]

    def test_funcoes_com_responsavel_ficam_como_escala_completa(self):
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Preletor',
            manual_name='Pessoa Fictícia 1',
        )

        overview, row = self._overview_row()

        self.assertEqual(row['status'], 'READY')
        self.assertEqual(row['status_label'], 'Escala completa')
        self.assertEqual(row['attention'], [])
        self.assertEqual(overview['summary']['ready'], 1)
        self.assertEqual(overview['summary']['attention'], 0)
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.data['status'], 'READY')
        self.assertEqual(detail.data['status_label'], 'Escala completa')
        self.assertEqual(detail.data['attention'], [])

    def test_funcao_sem_responsavel_nao_diz_escala_nao_montada(self):
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Ofertório',
            manual_name='   ',
        )

        _overview, row = self._overview_row()

        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertEqual(
            row['status_label'], 'Função de culto sem responsável',
        )
        self.assertEqual(
            row['attention'],
            ['Função de culto Ofertório ainda sem responsável.'],
        )
        self.assertNotIn('Escala ainda não montada.', row['attention'])

    def test_sem_vagas_nem_funcoes_continua_escala_nao_montada(self):
        _overview, row = self._overview_row()

        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertEqual(row['attention'], ['Escala ainda não montada.'])
