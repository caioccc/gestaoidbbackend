"""Busca leve de pessoas da igreja para funções de culto (B4 / D4).

Endpoint `GET /api/scheduling/service-role-people/`: somente para quem pode
editar funções de culto da atividade; resposta mínima (`id`, `name`,
`photo_url`, `is_visitor`), limite de 20, membros ativos + visitantes
cadastrados, sem registrar o termo de busca em auditoria/logs.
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
from accounts.models import AuditEvent, ChurchMembership, Member

from scheduling.models import ActivityDepartment, ActivityServiceRole, TeamRole
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_department_user,
    make_scheduling_church,
    make_team,
)

SEARCH_URL = '/api/scheduling/service-role-people/'


class ServiceRolePeopleSearchTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Busca Pessoas Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Busca')
        self.media = make_department(self.church, name='Mídia')
        self.missions = make_department(self.church, name='Missões')
        self.team_camera = make_team(self.media, name='Câmera')
        self.secretaria = make_user_with_membership(
            'secretaria.busca.pessoas@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.media_leader = make_department_user(
            'lider.media.busca@exemplo.invalid',
            self.church,
            self.media,
        )
        self.missions_leader = make_department_user(
            'lider.missoes.busca@exemplo.invalid',
            self.church,
            self.missions,
        )
        self.group_leader = make_user(
            'lider.grupo.busca@exemplo.invalid',
            name='Liderança de Grupo Busca Fictícia',
            church=self.church,
        )
        add_membership(
            self.group_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(team=self.team_camera, user=self.group_leader)
        self.volunteer = make_user_with_membership(
            'voluntario.busca@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Busca Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.active_member = make_member(
            self.church, name='Ana Busca Fictícia',
            phone='11999990001', email='ana.busca@exemplo.invalid',
        )
        self.visitor_member = make_member(
            self.church,
            name='Bruno Visitante Busca Fictício',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
        )
        self.inactive_member = make_member(
            self.church,
            name='Carla Inativa Busca Fictícia',
            status=Member.Status.INACTIVE,
        )
        self.sentinel = Member.get_church_sentinel(
            self.church, create=True,
        )
        self.other_member = make_member(
            self.other_church, name='Ana Busca Outra Igreja',
        )
        self.client = APIClient()

    def _get(self, user, params):
        self.client.force_authenticate(user)
        return self.client.get(SEARCH_URL, params)

    def test_busca_retorna_ativos_e_visitantes_com_resposta_minima(self):
        response = self._get(
            self.secretaria, {'activity': self.activity.id, 'search': 'busca'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        ids = [row['id'] for row in response.data]
        self.assertIn(self.active_member.id, ids)
        self.assertIn(self.visitor_member.id, ids)
        self.assertNotIn(self.inactive_member.id, ids)
        self.assertNotIn(self.other_member.id, ids)
        self.assertNotIn(self.sentinel.id, ids)
        active_row = next(
            row for row in response.data
            if row['id'] == self.active_member.id
        )
        visitor_row = next(
            row for row in response.data
            if row['id'] == self.visitor_member.id
        )
        self.assertEqual(
            set(active_row.keys()), {'id', 'name', 'photo_url', 'is_visitor'},
        )
        self.assertEqual(active_row['name'], 'Ana Busca Fictícia')
        self.assertIsNone(active_row['photo_url'])
        self.assertFalse(active_row['is_visitor'])
        self.assertTrue(visitor_row['is_visitor'])
        body = str(response.data)
        self.assertNotIn('11999990001', body)
        self.assertNotIn('ana.busca@exemplo.invalid', body)

    def test_busca_limita_a_20_resultados(self):
        for index in range(25):
            make_member(
                self.church, name=f'Pessoa Limite Busca {index:02d}',
            )

        response = self._get(
            self.secretaria, {'activity': self.activity.id, 'search': 'busca'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 20)

    def test_lideranca_de_departamento_e_dirigente_podem_buscar(self):
        media_response = self._get(
            self.media_leader,
            {'activity': self.activity.id, 'search': 'Ana'},
        )
        self.assertEqual(media_response.status_code, status.HTTP_200_OK)

        dirigente_user = make_user_with_membership(
            'dirigente.busca@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        dirigente_member = make_member(
            self.church,
            name='Pessoa Dirigente Busca Fictícia',
            user=dirigente_user,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            member=dirigente_member,
        )
        dirigente_response = self._get(
            dirigente_user,
            {'activity': self.activity.id, 'search': 'Ana'},
        )
        self.assertEqual(dirigente_response.status_code, status.HTTP_200_OK)

    def test_lideranca_de_grupo_voluntario_e_sem_escopo_recebem_403(self):
        for user in (
            self.group_leader,
            self.volunteer,
            self.missions_leader,
        ):
            response = self._get(
                user, {'activity': self.activity.id, 'search': 'Ana Busca'},
            )
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN, user.email,
            )
            self.assertEqual(
                response.data['code'], 'scheduling.scope_denied',
            )
            event = AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=user,
            ).order_by('-id').first()
            self.assertIsNotNone(event)
            self.assertEqual(
                event.metadata.get('reason_code'), 'scope_denied',
            )
            self.assertNotIn('Ana Busca', str(event.metadata))
            self.assertNotIn('Ana Busca', str(event.__dict__))

    def test_atividade_ausente_invalida_ou_de_outra_igreja(self):
        missing = self._get(self.secretaria, {'search': 'Ana'})
        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)

        invalid = self.client.get(
            SEARCH_URL, {'activity': 'abc', 'search': 'Ana'},
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)

        other_activity = make_activity(
            self.other_church, title='Culto Outra Igreja Busca',
        )
        foreign = self._get(
            self.secretaria,
            {'activity': other_activity.id, 'search': 'Ana'},
        )
        self.assertEqual(foreign.status_code, status.HTTP_404_NOT_FOUND)
