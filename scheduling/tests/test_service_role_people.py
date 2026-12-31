"""Várias pessoas em uma função de culto (ActivityServiceRolePerson)."""
from datetime import date, time

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    make_member,
    make_user,
    make_user_with_membership,
)
from accounts.models import ChurchMembership, Member

from scheduling.models import (
    ActivityServiceRole,
    ActivityServiceRolePerson,
    DepartmentRole,
    Scale,
)
from scheduling.permissions import can_reorder_activity_groups
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_scheduling_church,
    make_settings,
    make_team,
)

DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
OVERVIEW_URL = '/api/scheduling/overview/'
PREVIEW_URL = '/api/scheduling/exports/monthly/preview/'
TEXT_URL = '/api/scheduling/exports/monthly/text/'
COPY_URL = '/api/scheduling/activities/{target_id}/scale/copy-from/{source_id}/'
MANUAL_NAME = 'Pessoa Visitante Manual'


class ServiceRolePeopleTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Pessoas Fictícia')
        make_settings(self.church)
        self.other_church = make_scheduling_church('Outra Igreja Pessoas')
        self.media = make_department(self.church, name='Mídia')
        self.team = make_team(self.media, name='Diáconos')
        self.secretaria = make_user_with_membership(
            'secretaria.pessoas@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.member_one = make_member(
            self.church, name='Pessoa Fictícia 1',
        )
        self.member_two = make_member(
            self.church, name='Pessoa Fictícia 2',
        )
        self.visitor_member = make_member(
            self.church,
            name='Pessoa Visitante Cadastrada',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
        )
        self.foreign_member = make_member(
            self.other_church, name='Pessoa de Outra Igreja',
        )
        self.activity = make_activity(
            self.church,
            title='Culto Pessoas Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        self.target_activity = make_activity(
            self.church,
            title='Culto Destino Fictício',
            occurrence_date=date(2026, 12, 20),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        Scale.objects.create(activity=self.activity)
        Scale.objects.create(activity=self.target_activity)
        self.client = APIClient()
        self.client.force_authenticate(self.secretaria)

    def _patch_roles(self, roles):
        return self.client.patch(
            DETAIL_URL.format(activity_id=self.activity.id),
            {'service_roles': roles},
            format='json',
        )

    def _put_scale(self, roles, activity=None):
        activity = activity or self.activity
        return self.client.put(
            SCALE_URL.format(activity_id=activity.id),
            {
                'departments': [{
                    'department': self.media.id,
                    'positions': [],
                }],
                'service_roles': roles,
            },
            format='json',
        )

    def _role(self, roles, name):
        return next(role for role in roles if role['name'] == name)

    def test_patch_cria_funcao_com_varias_pessoas_registradas(self):
        response = self._patch_roles([{
            'name': 'Preletor',
            'people': [
                {'member': self.member_one.id},
                {'member': self.member_two.id},
            ],
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = self._role(response.data['service_roles'], 'Preletor')
        self.assertEqual(role['target_type'], 'MEMBER')
        self.assertEqual(
            role['person'],
            'Pessoa Fictícia 1, Pessoa Fictícia 2',
        )
        self.assertEqual(role['member_id'], self.member_one.id)
        self.assertEqual(role['manual_name'], '')
        self.assertTrue(role['has_responsible'])
        self.assertFalse(role['is_visitor'])
        self.assertEqual(
            [person['name'] for person in role['people']],
            ['Pessoa Fictícia 1', 'Pessoa Fictícia 2'],
        )
        self.assertEqual(
            [person['member'] for person in role['people']],
            [self.member_one.id, self.member_two.id],
        )
        stored = ActivityServiceRole.objects.get(
            activity=self.activity, name='Preletor',
        )
        self.assertEqual(stored.member_id, self.member_one.id)
        self.assertEqual(stored.people.count(), 2)

        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        detail_role = self._role(detail.data['service_roles'], 'Preletor')
        self.assertEqual(len(detail_role['people']), 2)
        self.assertEqual(
            detail_role['person'],
            'Pessoa Fictícia 1, Pessoa Fictícia 2',
        )

        overview = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        row = next(
            item for item in overview.data['activities']
            if item['id'] == self.activity.id
        )
        overview_role = self._role(row['service_roles'], 'Preletor')
        self.assertEqual(len(overview_role['people']), 2)
        self.assertEqual(overview_role['person'], role['person'])

        scale = self.client.get(SCALE_URL.format(activity_id=self.activity.id))
        scale_role = self._role(scale.data['service_roles'], 'Preletor')
        self.assertEqual(len(scale_role['people']), 2)

        text = self.client.get(TEXT_URL, {'month': '2026-12'})
        self.assertEqual(text.status_code, status.HTTP_200_OK)
        self.assertIn(
            'Preletor: Pessoa Fictícia 1, Pessoa Fictícia 2',
            text.data['text'],
        )
        preview = self.client.get(PREVIEW_URL, {'month': '2026-12'})
        preview_row = next(
            item for item in preview.data['activities']
            if item['id'] == self.activity.id
        )
        preview_role = self._role(preview_row['service_roles'], 'Preletor')
        self.assertEqual(len(preview_role['people']), 2)

    def test_put_scale_aceita_pessoas_do_cadastro_e_manual(self):
        response = self._put_scale([{
            'name': 'Preletor',
            'people': [
                {'member': self.member_one.id},
                {'manual_name': MANUAL_NAME},
            ],
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = self._role(response.data['service_roles'], 'Preletor')
        self.assertEqual(role['member'], self.member_one.id)
        self.assertEqual(role['member_name'], 'Pessoa Fictícia 1')
        self.assertEqual(role['manual_name'], '')
        people = role['people']
        self.assertEqual(
            [(person['name'], person['is_visitor']) for person in people],
            [('Pessoa Fictícia 1', False), (MANUAL_NAME, True)],
        )
        self.assertEqual(people[1]['member'], None)
        self.assertEqual(people[1]['manual_name'], MANUAL_NAME)

    def test_departamento_com_varias_pessoas_responsaveis(self):
        response = self._patch_roles([{
            'name': 'Dirigente',
            'department': self.media.id,
            'people': [
                {'member': self.member_one.id},
                {'manual_name': MANUAL_NAME},
            ],
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = self._role(response.data['service_roles'], 'Dirigente')
        self.assertEqual(role['target_type'], 'DEPARTMENT')
        self.assertEqual(role['department_name'], 'Mídia')
        self.assertEqual(
            role['person'],
            f'Departamento · Mídia (Pessoa Fictícia 1, {MANUAL_NAME})',
        )
        self.assertEqual(role['assigned_member_id'], self.member_one.id)
        self.assertEqual(role['assigned_member_name'], 'Pessoa Fictícia 1')
        self.assertEqual(role['assigned_manual_name'], '')
        self.assertEqual(
            [person['name'] for person in role['people']],
            ['Pessoa Fictícia 1', MANUAL_NAME],
        )
        self.assertTrue(role['is_visitor'])

        text = self.client.get(TEXT_URL, {'month': '2026-12'})
        self.assertIn(
            f'Dirigente: Departamento · Mídia '
            f'(Pessoa Fictícia 1, {MANUAL_NAME})',
            text.data['text'],
        )

    def test_time_com_varias_pessoas_responsaveis(self):
        response = self._patch_roles([{
            'name': 'Ofertório',
            'team': self.team.id,
            'notes': 'palavra no ofertório',
            'people': [
                {'member': self.member_one.id},
                {'member': self.member_two.id},
            ],
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = self._role(response.data['service_roles'], 'Ofertório')
        self.assertEqual(role['target_type'], 'TEAM')
        self.assertEqual(role['team_id'], self.team.id)
        self.assertEqual(role['assigned_member_id'], self.member_one.id)
        self.assertEqual(
            [person['name'] for person in role['people']],
            ['Pessoa Fictícia 1', 'Pessoa Fictícia 2'],
        )
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        detail_role = self._role(detail.data['service_roles'], 'Ofertório')
        self.assertEqual(len(detail_role['people']), 2)
        text = self.client.get(TEXT_URL, {'month': '2026-12'})
        self.assertIn(
            'Ofertório: Diáconos (Pessoa Fictícia 1, Pessoa Fictícia 2)',
            text.data['text'],
        )

    def test_copia_leva_todas_as_pessoas_e_limpa_sem_pessoas(self):
        created = self._patch_roles([
            {
                'name': 'Preletor',
                'people': [
                    {'member': self.member_one.id},
                    {'member': self.member_two.id},
                ],
            },
            {
                'name': 'Dirigente',
                'department': self.media.id,
                'people': [
                    {'member': self.member_one.id},
                    {'manual_name': MANUAL_NAME},
                ],
            },
        ])
        self.assertEqual(created.status_code, status.HTTP_200_OK, created.data)

        copied = self.client.post(
            COPY_URL.format(
                target_id=self.target_activity.id,
                source_id=self.activity.id,
            ),
            {'include_people': True},
            format='json',
        )
        self.assertEqual(copied.status_code, status.HTTP_200_OK, copied.data)
        target_roles = {
            role.name: role
            for role in self.target_activity.service_roles.all()
        }
        self.assertEqual(target_roles['Preletor'].people.count(), 2)
        self.assertEqual(target_roles['Dirigente'].people.count(), 2)
        self.assertEqual(
            [
                person.member.name if person.member else person.manual_name
                for person in target_roles['Dirigente'].people.all()
            ],
            ['Pessoa Fictícia 1', MANUAL_NAME],
        )

        later = make_activity(
            self.church,
            title='Culto Destino Sem Pessoas',
            occurrence_date=date(2026, 12, 27),
        )
        Scale.objects.create(activity=later)
        structure_only = self.client.post(
            COPY_URL.format(
                target_id=later.id,
                source_id=self.activity.id,
            ),
            {
                'include_people': False,
                'selection': {
                    'service_role_names': ['Preletor', 'Dirigente'],
                },
            },
            format='json',
        )
        self.assertEqual(
            structure_only.status_code, status.HTTP_200_OK,
            structure_only.data,
        )
        later_roles = {
            role.name: role for role in later.service_roles.all()
        }
        self.assertNotIn('Preletor', later_roles)
        dirigente = later_roles['Dirigente']
        self.assertEqual(dirigente.department_id, self.media.id)
        self.assertEqual(dirigente.people.count(), 0)
        self.assertIsNone(dirigente.assigned_member_id)
        self.assertEqual(dirigente.assigned_manual_name, '')

    def test_validacao_de_pessoas_e_recusada_com_clareza(self):
        invalid_payloads = [
            [{
                'name': 'Preletor',
                'people': [
                    {'member': self.member_one.id},
                    {'member': self.member_one.id},
                ],
            }],
            [{
                'name': 'Preletor',
                'people': [{'member': self.foreign_member.id}],
            }],
            [{
                'name': 'Preletor',
                'people': [
                    {'member': self.member_one.id, 'manual_name': 'Nome'},
                ],
            }],
            [{
                'name': 'Preletor',
                'people': [{'manual_name': '   '}],
            }],
            [{'name': 'Preletor', 'people': []}],
            [{
                'name': 'Preletor',
                'member': self.member_one.id,
                'people': [{'member': self.member_two.id}],
            }],
            [{
                'name': 'Preletor',
                'team': self.team.id,
                'department': self.media.id,
                'people': [{'member': self.member_one.id}],
            }],
        ]
        for roles in invalid_payloads:
            with self.subTest(roles=roles):
                patch = self._patch_roles(roles)
                self.assertEqual(
                    patch.status_code, status.HTTP_400_BAD_REQUEST,
                )
                put = self._put_scale(roles)
                self.assertEqual(
                    put.status_code, status.HTTP_400_BAD_REQUEST,
                )
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(ActivityServiceRolePerson.objects.exists())

    def test_payload_legado_continua_funcionando(self):
        response = self._patch_roles([{
            'name': 'Dirigente do culto',
            'department': self.media.id,
            'assigned_manual_name': MANUAL_NAME,
        }])
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        role = self._role(response.data['service_roles'], 'Dirigente do culto')
        self.assertEqual(role['assigned_manual_name'], MANUAL_NAME)
        self.assertEqual(
            [person['name'] for person in role['people']],
            [MANUAL_NAME],
        )

    def test_reordenar_considera_qualquer_pessoa_dirigente(self):
        second_user = make_user_with_membership(
            'dirigente.segundo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        second_member = make_member(
            self.church,
            name='Segunda Pessoa Dirigente',
            user=second_user,
        )
        response = self._patch_roles([{
            'name': 'Dirigente',
            'people': [
                {'member': self.member_one.id},
                {'member': second_member.id},
            ],
        }])
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(
            can_reorder_activity_groups(second_user, self.activity),
        )



class DepartmentLeadersMemberIdTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Lideranças Fictícia')
        self.department = make_department(self.church, name='Missões')
        self.secretaria = make_user_with_membership(
            'secretaria.liderancas@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.leader_user = make_user(
            'lider.missoes@exemplo.invalid',
            name='Liderança Missões Fictícia',
            church=self.church,
        )
        self.leader_member = make_member(
            self.church,
            name='Liderança Missões Fictícia',
            user=self.leader_user,
        )
        DepartmentRole.objects.create(
            department=self.department,
            user=self.leader_user,
            role=DepartmentRole.Role.LEADER,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.secretaria)

    def test_departamento_expoe_member_id_das_liderancas(self):
        response = self.client.get(
            f'/api/scheduling/departments/{self.department.id}/',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['leaders'], [{
            'id': self.leader_user.id,
            'name': 'Liderança Missões Fictícia',
            'member_id': self.leader_member.id,
            'photo_url': None,
        }])

    def test_departamento_expoe_photo_url_da_lideranca(self):
        self.leader_member.photo.name = 'membros/lideranca-ficticia.png'
        self.leader_member.save(update_fields=['photo'])
        response = self.client.get(
            f'/api/scheduling/departments/{self.department.id}/',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        leader = response.data['leaders'][0]
        self.assertEqual(leader['member_id'], self.leader_member.id)
        self.assertIn('lideranca-ficticia.png', leader['photo_url'])
        self.assertTrue(leader['photo_url'].startswith('http://testserver/'))
