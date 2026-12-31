"""Permissões para editar funções de culto (D3 / B1 / B7).

Perfis: gestão da igreja (ADMIN, Secretaria, Admin Técnico, Pastor),
coordenação da atividade / Dirigente designado, liderança plena de
departamento ligado à atividade, liderança de grupo (somente leitura) e
voluntário. Nenhuma negativa grava PII na auditoria.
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
    ActivityPosition,
    ActivityServiceRole,
    Scale,
    ScaleSection,
    TeamRole,
)
from scheduling.permissions import (
    can_edit_activity_service_roles,
    can_reorder_activity_groups,
)
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_team,
)

SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
DETAIL_URL = '/api/scheduling/activities/{activity_id}/'


class ServiceRolePermissionBase(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Funções Perm Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Funções')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.missions = make_department(self.church, name='Missões')
        self.team_camera = make_team(self.media, name='Câmera')
        self.media_function = make_function(self.media, name='Fotografia')
        self.secretaria = make_user_with_membership(
            'secretaria.funcoes.perm@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.admin_tecnico = make_user_with_membership(
            'admtecnico.funcoes.perm@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.pastor = make_user_with_membership(
            'pastor.funcoes.perm@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.admin = make_user(
            'admin.funcoes.perm@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.media_leader = make_department_user(
            'lider.media.funcoes.perm@exemplo.invalid',
            self.church,
            self.media,
        )
        self.worship_leader = make_department_user(
            'lider.louvor.funcoes.perm@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.missions_leader = make_department_user(
            'lider.missoes.funcoes.perm@exemplo.invalid',
            self.church,
            self.missions,
        )
        self.group_leader = make_user(
            'lider.grupo.funcoes.perm@exemplo.invalid',
            name='Liderança de Grupo Fictícia',
            church=self.church,
        )
        add_membership(
            self.group_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(team=self.team_camera, user=self.group_leader)
        self.volunteer = make_user_with_membership(
            'voluntario.funcoes.perm@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.other_church_leader = make_department_user(
            'lider.outra.funcoes@exemplo.invalid',
            self.other_church,
            make_department(self.other_church, name='Mídia'),
        )
        self.activity = make_activity(
            self.church,
            title='Culto Funções Perm Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.client = APIClient()

    def _patch(self, user, payload):
        self.client.force_authenticate(user)
        return self.client.patch(
            DETAIL_URL.format(activity_id=self.activity.id),
            payload,
            format='json',
        )

    def _put_scale(self, user, payload):
        self.client.force_authenticate(user)
        return self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            payload,
            format='json',
        )

    def _detail(self, user):
        self.client.force_authenticate(user)
        return self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )

    def _denied_events(self, actor):
        return list(AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            result=AuditEvent.Result.DENIED,
            actor=actor,
        ))

    def _assert_denied_audited(self, actor):
        events = self._denied_events(actor)
        self.assertTrue(events)
        self.assertEqual(events[-1].metadata.get('reason_code'), 'scope_denied')
        self.assertNotIn('Pessoa Fictícia', str(events[-1].metadata))


class CanEditActivityServiceRolesTests(ServiceRolePermissionBase):
    def test_gestao_da_igreja_pode_editar_funcoes(self):
        for user in (
            self.secretaria,
            self.admin_tecnico,
            self.pastor,
            self.admin,
        ):
            self.assertTrue(
                can_edit_activity_service_roles(user, self.activity),
                user.email,
            )

    def test_coordenacao_da_atividade_pode_editar_funcoes(self):
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            department=self.media,
        )

        self.assertTrue(
            can_edit_activity_service_roles(self.media_leader, self.activity),
        )
        self.assertTrue(
            can_edit_activity_service_roles(self.secretaria, self.activity),
        )

    def test_dirigente_designado_pode_editar_funcoes(self):
        dirigente_user = make_user_with_membership(
            'dirigente.designado@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        dirigente_member = make_member(
            self.church,
            name='Pessoa Dirigente Fictícia',
            user=dirigente_user,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            member=dirigente_member,
        )
        self.assertTrue(
            can_edit_activity_service_roles(dirigente_user, self.activity),
        )
        self.assertTrue(
            can_reorder_activity_groups(dirigente_user, self.activity),
        )

        culto_user = make_user_with_membership(
            'dirigente.culto.designado@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        culto_member = make_member(
            self.church,
            name='Pessoa Dirigente do Culto Fictícia',
            user=culto_user,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente do culto',
            member=culto_member,
        )
        self.assertTrue(
            can_edit_activity_service_roles(culto_user, self.activity),
        )
        self.assertTrue(
            can_reorder_activity_groups(culto_user, self.activity),
        )

    def test_lideranca_plena_de_departamento_ligado_pode_editar(self):
        self.assertTrue(
            can_edit_activity_service_roles(self.media_leader, self.activity),
        )

        # Ligação por vaga (sem ActivityDepartment).
        ActivityDepartment.objects.filter(activity=self.activity).delete()
        ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=make_function(self.worship, name='Vocal'),
        )
        self.assertFalse(
            can_edit_activity_service_roles(self.missions_leader, self.activity),
        )
        self.assertTrue(
            can_edit_activity_service_roles(self.worship_leader, self.activity),
        )

        # Ligação por seção da escala.
        ActivityPosition.objects.filter(activity=self.activity).delete()
        scale = Scale.objects.create(activity=self.activity)
        ScaleSection.objects.create(scale=scale, department=self.worship)
        self.assertTrue(
            can_edit_activity_service_roles(self.worship_leader, self.activity),
        )
        self.assertFalse(
            can_edit_activity_service_roles(self.media_leader, self.activity),
        )

    def test_lideranca_de_grupo_fica_de_fora(self):
        self.assertFalse(
            can_edit_activity_service_roles(self.group_leader, self.activity),
        )

    def test_voluntario_outro_departamento_e_outra_igreja_ficam_de_fora(self):
        self.assertFalse(
            can_edit_activity_service_roles(self.volunteer, self.activity),
        )
        self.assertFalse(
            can_edit_activity_service_roles(
                self.missions_leader, self.activity,
            ),
        )
        self.assertFalse(
            can_edit_activity_service_roles(
                self.other_church_leader, self.activity,
            ),
        )


class ActivityServiceRolesApiPermissionTests(ServiceRolePermissionBase):
    def test_lideranca_de_departamento_do_escopo_edita_funcoes(self):
        response = self._patch(self.media_leader, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia Visitante',
            }],
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(
            ActivityServiceRole.objects.filter(
                activity=self.activity, name='Preletor',
            ).exists(),
        )
        self.assertTrue(response.data['can_manage_service_roles'])
        detail = self._detail(self.media_leader)
        self.assertTrue(detail.data['can_manage_service_roles'])

    def test_dirigente_designado_edita_funcoes_pelo_patch(self):
        dirigente_user = make_user_with_membership(
            'dirigente.patch@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        dirigente_member = make_member(
            self.church,
            name='Pessoa Dirigente Patch Fictícia',
            user=dirigente_user,
        )
        role = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            member=dirigente_member,
        )

        response = self._patch(dirigente_user, {
            'service_roles': [
                {
                    'id': role.id,
                    'name': 'Dirigente',
                    'member': dirigente_member.id,
                },
                {
                    'name': 'Ofertório',
                    'manual_name': 'Pessoa Fictícia 2',
                },
            ],
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            set(
                ActivityServiceRole.objects.filter(
                    activity=self.activity,
                ).values_list('name', flat=True),
            ),
            {'Dirigente', 'Ofertório'},
        )

    def test_coordenacao_pelo_departamento_edita_funcoes(self):
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Ofertório',
            department=self.media,
        )

        response = self._patch(self.media_leader, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 3',
            }],
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(
            ActivityServiceRole.objects.filter(
                activity=self.activity, name='Preletor',
            ).exists(),
        )

    def test_lideranca_de_grupo_recebe_403_auditado(self):
        response = self._patch(self.group_leader, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 4',
            }],
        })

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )
        self._assert_denied_audited(self.group_leader)
        detail = self._detail(self.group_leader)
        self.assertFalse(detail.data['can_manage_service_roles'])

    def test_voluntario_recebe_403_auditado(self):
        response = self._patch(self.volunteer, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 5',
            }],
        })

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self._assert_denied_audited(self.volunteer)
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )

    def test_lideranca_de_departamento_nao_ligado_recebe_403_auditado(self):
        response = self._patch(self.missions_leader, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 6',
            }],
        })

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self._assert_denied_audited(self.missions_leader)
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )

    def test_patch_de_quem_nao_e_gestao_so_aceita_service_roles(self):
        allowed = self._patch(self.media_leader, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 7',
            }],
        })
        self.assertEqual(allowed.status_code, status.HTTP_200_OK, allowed.data)

        for payload in (
            {'requires_scale': False},
            {'title': 'Título Alterado'},
            {'location': 'Local Alterado'},
            {
                'service_roles': [{
                    'name': 'Ofertório',
                    'manual_name': 'Pessoa Fictícia 8',
                }],
                'requires_scale': False,
            },
        ):
            response = self._patch(self.media_leader, payload)
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN, payload,
            )
            self.assertEqual(
                response.data['code'], 'scheduling.scope_denied', payload,
            )
        self.activity.refresh_from_db()
        self.assertTrue(self.activity.requires_scale)
        self.assertEqual(self.activity.title, 'Culto Funções Perm Fictício')
        self.assertEqual(self.activity.location, '')
        self.assertEqual(
            list(
                ActivityServiceRole.objects.filter(
                    activity=self.activity,
                ).values_list('name', flat=True),
            ),
            ['Preletor'],
        )
        self._assert_denied_audited(self.media_leader)

    def test_gestao_da_igreja_continua_editando_funcoes_e_campos(self):
        response = self._patch(self.secretaria, {
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 9',
            }],
            'location': 'Sala Fictícia',
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.location, 'Sala Fictícia')
        self.assertTrue(
            ActivityServiceRole.objects.filter(
                activity=self.activity, name='Preletor',
            ).exists(),
        )

    def test_put_scale_com_service_roles_exige_permissao(self):
        payload = {
            'departments': [{
                'department': self.media.id,
                'positions': [],
            }],
            'service_roles': [{
                'name': 'Preletor',
                'manual_name': 'Pessoa Fictícia 10',
            }],
        }
        denied = self._put_scale(self.group_leader, payload)

        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied.data['code'], 'scheduling.scope_denied')
        self.assertTrue(self._denied_events(self.group_leader))
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())

        allowed = self._put_scale(self.media_leader, payload)
        self.assertEqual(allowed.status_code, status.HTTP_200_OK, allowed.data)
        self.assertTrue(
            ActivityServiceRole.objects.filter(
                activity=self.activity, name='Preletor',
            ).exists(),
        )

    def test_put_scale_sem_service_roles_nao_exige_permissao_de_funcoes(self):
        response = self._put_scale(self.group_leader, {
            'departments': [{
                'department': self.media.id,
                'positions': [],
            }],
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(Scale.objects.filter(activity=self.activity).exists())

    def test_detalhe_expoe_flag_para_gestao_coordenacao_e_departamento(self):
        self.assertTrue(
            self._detail(self.secretaria).data['can_manage_service_roles'],
        )
        self.assertTrue(
            self._detail(self.media_leader).data['can_manage_service_roles'],
        )
        self.assertFalse(
            self._detail(self.group_leader).data['can_manage_service_roles'],
        )
