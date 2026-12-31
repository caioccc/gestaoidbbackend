"""Coordenação da escala pelo departamento designado nas funções de culto.

Regra decidida em 2026-12-14: qualquer função de culto da atividade cujo alvo
seja um departamento torna a liderança desse departamento coordenadora da
escala inteira daquela atividade (incluir outros departamentos, criar/editar
vagas e pessoas e publicar), sem lhe dar gestão da estrutura dos outros
departamentos.
"""
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_member
from accounts.models import ChurchMembership
from scheduling.models import (
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    Department,
    DepartmentFunction,
    Scale,
    ScaleSection,
    Team,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_participation,
    make_scheduling_church,
)


class ActivityCoordinatorTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Coordenação Fictícia')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.missions = make_department(self.church, name='Missões')
        self.media_leader = make_department_user(
            'lider.media.coord@exemplo.invalid', self.church, self.media,
        )
        self.worship_leader = make_department_user(
            'lider.louvor.coord@exemplo.invalid', self.church, self.worship,
        )
        self.missions_function = make_function(
            self.missions, name='Logística',
        )
        self.missions_member = make_member(
            self.church, name='Pessoa de Missões Fictícia',
        )
        self.missions_collaborator = make_collaborator(
            self.missions, member=self.missions_member,
        )
        self.worship_function = make_function(
            self.worship, name='Vocal',
        )
        self.worship_collaborator = make_collaborator(
            self.worship, manual_name='Pessoa do Louvor Fictícia',
        )
        self.media_function = make_function(
            self.media, name='Transmissão',
        )
        self.media_collaborator = make_collaborator(
            self.media, manual_name='Pessoa da Mídia Fictícia',
        )
        self.activity = make_activity(
            self.church, title='Culto da Manhã Fictício',
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        self.scale = Scale.objects.create(activity=self.activity)
        self.media_section = ScaleSection.objects.create(
            scale=self.scale, department=self.media,
        )
        self.worship_section = ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.media_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.media_function,
        )
        self.worship_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=self.worship_function,
        )
        self.role = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente do culto',
            department=self.media,
        )
        self.client = APIClient()

    def _payload(self):
        return {
            'departments': [
                {
                    'department': self.media.id,
                    'notes': '',
                    'positions': [{
                        'id': self.media_position.id,
                        'function': self.media_function.id,
                        'required_count': 1,
                        'collaborators': [self.media_collaborator.id],
                    }],
                },
                {
                    'department': self.worship.id,
                    'notes': '',
                    'positions': [{
                        'id': self.worship_position.id,
                        'function': self.worship_function.id,
                        'required_count': 1,
                        'collaborators': [self.worship_collaborator.id],
                    }],
                },
                {
                    'department': self.missions.id,
                    'notes': '',
                    'positions': [{
                        'function': self.missions_function.id,
                        'required_count': 1,
                        'collaborators': [self.missions_collaborator.id],
                    }],
                },
            ],
            'notes': '',
        }

    def test_coordenador_ve_visao_mensal_completa_da_atividade(self):
        month = self.activity.occurrence_date.strftime('%Y-%m')
        self.client.force_authenticate(self.media_leader)
        response = self.client.get(
            '/api/scheduling/overview/', {'month': month},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        row = next(
            item for item in response.data['activities']
            if item['id'] == self.activity.id
        )
        self.assertEqual(
            {department['name'] for department in row['departments']},
            {'Mídia', 'Louvor'},
        )

        self.client.force_authenticate(self.worship_leader)
        response = self.client.get(
            '/api/scheduling/overview/', {'month': month},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        row = next(
            item for item in response.data['activities']
            if item['id'] == self.activity.id
        )
        self.assertEqual(
            {department['name'] for department in row['departments']},
            {'Louvor'},
        )

    def test_departamento_dirigente_le_a_escala_inteira_e_detalhe_com_flag(self):
        self.client.force_authenticate(self.media_leader)

        detail = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/',
        )
        scale = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertTrue(detail.data['can_manage_scale'])
        self.assertTrue(detail.data['can_manage_all_scale'])
        department_ids = {item['id'] for item in detail.data['departments']}
        self.assertEqual(
            department_ids, {self.media.id, self.worship.id},
        )
        self.assertEqual(scale.status_code, status.HTTP_200_OK)
        section_ids = {item['department'] for item in scale.data['sections']}
        self.assertEqual(
            section_ids, {self.media.id, self.worship.id},
        )

    def test_departamento_dirigente_inclui_outro_departamento_e_salva(self):
        self.client.force_authenticate(self.media_leader)

        response = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            self._payload(),
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            ScaleSection.objects.filter(
                scale=self.scale, department=self.missions,
            ).exists(),
        )
        position = ActivityPosition.objects.get(
            activity=self.activity,
            department=self.missions,
            function=self.missions_function,
        )
        self.assertTrue(
            position.participations.filter(
                collaborator=self.missions_collaborator,
            ).exists(),
        )

    def test_departamento_dirigente_publica_a_escala_inteira(self):
        self.client.force_authenticate(self.media_leader)
        saved = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            self._payload(),
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)

        response = self.client.post(
            f'/api/scheduling/activities/{self.activity.id}/scale/publish/',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.scale.refresh_from_db()
        self.assertEqual(self.scale.status, Scale.Status.PUBLISHED)

    def test_departamento_dirigente_le_estrutura_e_candidatos_de_outro_departamento(self):
        self.client.force_authenticate(self.media_leader)

        listing = self.client.get('/api/scheduling/departments/')
        items = listing.data
        if isinstance(items, dict) and 'results' in items:
            items = items['results']
        self.assertEqual(
            {item['id'] for item in items},
            {self.media.id, self.worship.id, self.missions.id},
        )
        detail = self.client.get(
            f'/api/scheduling/departments/{self.missions.id}/',
        )
        candidates = self.client.get(
            f'/api/scheduling/departments/{self.missions.id}/candidates/',
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data['can_manage'])
        self.assertEqual(candidates.status_code, status.HTTP_200_OK)
        self.assertEqual(
            candidates.data['collaborators'][0]['id'],
            self.missions_collaborator.id,
        )

    def test_departamento_dirigente_cria_vinculo_em_outro_departamento(self):
        new_member = make_member(
            self.church, name='Pessoa Nova de Missões',
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.post(
            f'/api/scheduling/departments/{self.missions.id}/collaborators/',
            {
                'member': new_member.id,
                'functions': [{'function': self.missions_function.id}],
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(
            Collaborator.objects.filter(
                department=self.missions, member=new_member,
            ).exists(),
        )

    def test_departamento_dirigente_nao_edita_configuracao_do_outro_departamento(self):
        self.client.force_authenticate(self.media_leader)

        response = self.client.patch(
            f'/api/scheduling/departments/{self.missions.id}/',
            {'name': 'Missões Alteradas'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.missions.refresh_from_db()
        self.assertEqual(self.missions.name, 'Missões')

    def test_qualquer_funcao_de_culto_com_departamento_designa_coordenacao(self):
        self.role.name = 'Apoio'
        self.role.save(update_fields=['name'])
        self.client.force_authenticate(self.media_leader)

        detail = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/',
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertTrue(detail.data['can_manage_all_scale'])

    def test_funcao_de_culto_com_pessoa_ou_grupo_nao_designa_coordenacao(self):
        self.role.department = None
        self.role.manual_name = 'Pessoa Fictícia'
        self.role.save(update_fields=['department', 'manual_name'])
        self.client.force_authenticate(self.media_leader)
        payload = self._payload()

        response = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            payload,
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            ScaleSection.objects.filter(
                scale=self.scale, department=self.missions,
            ).exists(),
        )

    def test_outra_lideranca_continua_restrita_ao_proprio_escopo(self):
        self.client.force_authenticate(self.worship_leader)
        detail = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/',
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data['can_manage_all_scale'])
        scale = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
        )
        self.assertEqual(
            {item['department'] for item in scale.data['sections']},
            {self.worship.id},
        )
        payload = self._payload()
        forbidden = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            payload,
            format='json',
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)
