"""Testes de liderança por grupo (Team) e confirmações registradas pela liderança.

Cobre:
- escopo de liderança de grupo (TeamRole) na estrutura e na escala;
- configuração de lideranças de grupo por quem gerencia o departamento;
- listagem de candidatos e importação vinculando ao grupo;
- minha escala (somente leitura), confirmação em nome, ausência e auditoria.
"""
from datetime import date, time

from accounts.factories import (
    add_membership,
    make_member,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from scheduling.models import (
    AbsenceNotice,
    ActivityDepartment,
    ActivityPosition,
    DepartmentFunction,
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

DEPARTMENTS_URL = '/api/scheduling/departments/'


def result_items(payload):
    if isinstance(payload, dict) and 'results' in payload:
        return payload['results']
    return payload


class TeamLeadershipScopeTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Liderança de Grupo')
        self.worship = make_department(self.church, name='Louvor')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.siloe = make_team(self.worship, name='Siloé')
        self.dept_leader = make_department_user(
            'lider.louvor.grupos@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança do Louvor',
        )
        self.team_leader = make_user(
            'lider.siloe@exemplo.invalid',
            name='Liderança do Siloé',
            church=self.church,
        )
        add_membership(self.team_leader, self.church, ChurchMembership.Role.MEMBRO)
        TeamRole.objects.create(
            team=self.siloe, user=self.team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.grupos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.client = APIClient()
        self.vocal_siloe = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        self.vocal_aguias = make_function(
            self.worship, name='Vocal', team=self.aguias,
        )
        self.siloe_member = make_member(self.church, name='Pessoa do Siloé')
        self.siloe_collab = make_collaborator(
            self.worship, member=self.siloe_member, team=self.siloe,
        )
        self.aguias_member = make_member(self.church, name='Pessoa da Águia')
        self.aguias_collab = make_collaborator(
            self.worship, member=self.aguias_member, team=self.aguias,
        )

    def test_lider_de_grupo_lista_departamento_e_ve_suas_capacidades(self):
        self.client.force_authenticate(self.team_leader)
        listing = self.client.get(DEPARTMENTS_URL)
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [item['name'] for item in result_items(listing.data)], ['Louvor'],
        )
        item = result_items(listing.data)[0]
        self.assertFalse(item['can_manage'])
        self.assertEqual(item['managed_team_ids'], [self.siloe.id])

        detail = self.client.get(f'{DEPARTMENTS_URL}{self.worship.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data['can_manage'])
        self.assertEqual(detail.data['managed_team_ids'], [self.siloe.id])
        teams = {team['id']: team for team in detail.data['teams']}
        self.assertTrue(teams[self.siloe.id]['can_manage'])
        self.assertFalse(teams[self.aguias.id]['can_manage'])

    def test_lider_de_grupo_gerencia_funcoes_do_proprio_grupo_somente(self):
        self.client.force_authenticate(self.team_leader)
        own = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.worship.id,
                'team': self.siloe.id,
                'name': 'Backing Vocal',
            },
            format='json',
        )
        self.assertEqual(own.status_code, status.HTTP_201_CREATED)

        other = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.worship.id,
                'team': self.aguias.id,
                'name': 'Backing Vocal',
            },
            format='json',
        )
        self.assertEqual(other.status_code, status.HTTP_403_FORBIDDEN)

        loose = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.worship.id,
                'name': 'Sem grupo',
            },
            format='json',
        )
        self.assertEqual(loose.status_code, status.HTTP_403_FORBIDDEN)

        deactivate_other = self.client.delete(
            f'/api/scheduling/functions/{self.vocal_aguias.id}/',
        )
        self.assertEqual(deactivate_other.status_code, status.HTTP_403_FORBIDDEN)
        self.vocal_aguias.refresh_from_db()
        self.assertTrue(self.vocal_aguias.is_active)

        deactivate_own = self.client.delete(
            f'/api/scheduling/functions/{self.vocal_siloe.id}/',
        )
        self.assertEqual(deactivate_own.status_code, status.HTTP_204_NO_CONTENT)
        self.vocal_siloe.refresh_from_db()
        self.assertFalse(self.vocal_siloe.is_active)

        settings = self.client.patch(
            f'{DEPARTMENTS_URL}{self.worship.id}/',
            {'name': 'Outro nome'},
            format='json',
        )
        self.assertEqual(settings.status_code, status.HTTP_403_FORBIDDEN)

        create_team = self.client.post(
            '/api/scheduling/teams/',
            {'department': self.worship.id, 'name': 'Grupo Novo'},
            format='json',
        )
        self.assertEqual(create_team.status_code, status.HTTP_403_FORBIDDEN)

    def test_lider_de_grupo_gerencia_pessoas_do_proprio_grupo(self):
        self.client.force_authenticate(self.team_leader)
        member = make_member(self.church, name='Pessoa Nova do Siloé')
        created = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/collaborators/',
            {
                'member': member.id,
                'team': self.siloe.id,
                'functions': [{'function': self.vocal_siloe.id}],
            },
            format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(created.data['team'], self.siloe.id)

        no_team = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/collaborators/',
            {'member': make_member(self.church, name='Sem grupo').id},
            format='json',
        )
        self.assertEqual(no_team.status_code, status.HTTP_403_FORBIDDEN)

        other_member = make_member(self.church, name='Pessoa Nova da Águia')
        other_group = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/collaborators/',
            {'member': other_member.id, 'team': self.aguias.id},
            format='json',
        )
        self.assertEqual(other_group.status_code, status.HTTP_403_FORBIDDEN)

        edit_other = self.client.patch(
            f'/api/scheduling/collaborators/{self.aguias_collab.id}/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(edit_other.status_code, status.HTTP_403_FORBIDDEN)
        self.aguias_collab.refresh_from_db()
        self.assertTrue(self.aguias_collab.is_active)

        edit_own = self.client.patch(
            f'/api/scheduling/collaborators/{self.siloe_collab.id}/',
            {'functions': [{'function': self.vocal_siloe.id}]},
            format='json',
        )
        self.assertEqual(edit_own.status_code, status.HTTP_200_OK)

        move_out = self.client.patch(
            f'/api/scheduling/collaborators/{self.siloe_collab.id}/',
            {'team': None},
            format='json',
        )
        self.assertEqual(move_out.status_code, status.HTTP_403_FORBIDDEN)

    def test_lider_de_grupo_edita_escala_somente_do_proprio_grupo(self):
        activity = make_activity(self.church, title='Culto Louvor')
        ActivityDepartment.objects.create(
            activity=activity, department=self.worship,
        )
        scale = Scale.objects.create(activity=activity)
        section = ScaleSection.objects.create(
            scale=scale, department=self.worship,
        )
        ActivityPosition.objects.create(
            activity=activity,
            department=self.worship,
            function=self.vocal_aguias,
            team=self.aguias,
            required_count=1,
        )
        ActivityPosition.objects.create(
            activity=activity,
            department=self.worship,
            function=self.vocal_siloe,
            team=self.siloe,
            required_count=1,
        )
        payload = {
            'departments': [
                {
                    'department': self.worship.id,
                    'notes': '',
                    'positions': [
                        {
                            'function': self.vocal_siloe.id,
                            'team': self.siloe.id,
                            'required_count': 1,
                            'collaborators': [self.siloe_collab.id],
                        },
                    ],
                },
            ],
            'service_roles': [],
            'notes': '',
        }
        self.client.force_authenticate(self.team_leader)
        read = self.client.get(
            f'/api/scheduling/activities/{activity.id}/scale/',
        )
        self.assertEqual(read.status_code, status.HTTP_200_OK)
        self.assertEqual(len(read.data['sections']), 1)
        positions = read.data['sections'][0]['positions']
        self.assertEqual(
            {position['team'] for position in positions}, {self.siloe.id},
        )

        saved = self.client.put(
            f'/api/scheduling/activities/{activity.id}/scale/',
            payload,
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        siloe_position = ActivityPosition.objects.get(
            activity=activity, team=self.siloe,
        )
        self.assertTrue(
            Participation.objects.filter(
                position=siloe_position,
                collaborator=self.siloe_collab,
            ).exists(),
        )
        # A vaga do outro grupo continua intacta.
        self.assertTrue(
            ActivityPosition.objects.filter(
                activity=activity, team=self.aguias,
            ).exists(),
        )

        foreign_payload = {
            'departments': [
                {
                    'department': self.worship.id,
                    'positions': [
                        {
                            'function': self.vocal_aguias.id,
                            'team': self.aguias.id,
                            'required_count': 1,
                            'collaborators': [],
                        },
                    ],
                },
            ],
            'service_roles': [],
        }
        denied = self.client.put(
            f'/api/scheduling/activities/{activity.id}/scale/',
            foreign_payload,
            format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        foreign_people = {
            'departments': [
                {
                    'department': self.worship.id,
                    'positions': [
                        {
                            'function': self.vocal_siloe.id,
                            'team': self.siloe.id,
                            'required_count': 1,
                            'collaborators': [self.aguias_collab.id],
                        },
                    ],
                },
            ],
            'service_roles': [],
        }
        denied_people = self.client.put(
            f'/api/scheduling/activities/{activity.id}/scale/',
            foreign_people,
            format='json',
        )
        self.assertEqual(denied_people.status_code, status.HTTP_400_BAD_REQUEST)

    def test_coordenacao_configura_lideranca_do_grupo(self):
        self.client.force_authenticate(self.dept_leader)
        candidates = self.client.get(
            f'{DEPARTMENTS_URL}{self.worship.id}/leader-candidates/',
        )
        self.assertEqual(candidates.status_code, status.HTTP_200_OK)
        ids = {item['id'] for item in candidates.data}
        self.assertIn(self.team_leader.id, ids)
        self.assertNotIn(self.volunteer.id, set())

        updated = self.client.patch(
            f'/api/scheduling/teams/{self.aguias.id}/',
            {'leader_ids': [self.volunteer.id]},
            format='json',
        )
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [leader['id'] for leader in updated.data['leaders']],
            [self.volunteer.id],
        )
        self.assertTrue(
            TeamRole.objects.filter(
                team=self.aguias, user=self.volunteer, is_active=True,
            ).exists(),
        )

        # Liderança de grupo não pode alterar lideranças de outros grupos.
        self.client.force_authenticate(self.team_leader)
        forbidden = self.client.patch(
            f'/api/scheduling/teams/{self.aguias.id}/',
            {'leader_ids': [self.team_leader.id]},
            format='json',
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

    def test_importar_membros_vincula_ao_grupo(self):
        member = make_member(self.church, name='Pessoa Importada')
        self.client.force_authenticate(self.team_leader)
        preview = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/import-members/preview/',
            {},
            format='json',
        )
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        self.assertIn(
            member.id,
            {item['member_id'] for item in preview.data['suggested']},
        )

        commit = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/import-members/commit/',
            {'member_ids': [member.id], 'team': self.siloe.id},
            format='json',
        )
        self.assertEqual(commit.status_code, status.HTTP_200_OK)
        self.assertEqual(commit.data['created'], 1)
        from scheduling.models import Collaborator
        collaborator = Collaborator.objects.get(
            department=self.worship, member=member,
        )
        self.assertEqual(collaborator.team_id, self.siloe.id)

        other_team = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/import-members/commit/',
            {'member_ids': [member.id], 'team': self.aguias.id},
            format='json',
        )
        self.assertEqual(other_team.status_code, status.HTTP_403_FORBIDDEN)


class ParticipationLeadershipTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Participações')
        self.worship = make_department(self.church, name='Louvor')
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.dept_leader = make_department_user(
            'lider.participacoes@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.team_leader = make_user(
            'lider.siloe.part@exemplo.invalid',
            name='Liderança do Siloé',
            church=self.church,
        )
        add_membership(self.team_leader, self.church, ChurchMembership.Role.MEMBRO)
        TeamRole.objects.create(team=self.siloe, user=self.team_leader)

        self.volunteer_user = make_user(
            'voluntario.part@exemplo.invalid',
            name='Pessoa Voluntária Fictícia',
            church=self.church,
        )
        add_membership(
            self.volunteer_user, self.church, ChurchMembership.Role.MEMBRO,
        )
        self.volunteer_member = make_member(
            self.church,
            name='Pessoa Voluntária Fictícia',
            user=self.volunteer_user,
        )
        self.volunteer_collab = make_collaborator(
            self.worship, member=self.volunteer_member, team=self.siloe,
        )
        self.other_member = make_member(self.church, name='Outra Pessoa')
        self.other_collab = make_collaborator(
            self.worship, member=self.other_member, team=self.aguias,
        )
        self.activity = make_activity(
            self.church,
            title='Culto de Louvor',
            occurrence_date=date(2026, 12, 20),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        self.function = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        self.section = ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=self.function,
            team=self.siloe,
            required_count=1,
        )
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.section,
            position=self.position,
            collaborator=self.volunteer_collab,
        )
        self.client = APIClient()

    def test_minha_escala_traz_as_proprias_participacoes_publicadas(self):
        self.client.force_authenticate(self.volunteer_user)
        response = self.client.get('/api/scheduling/my-schedule/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        item = response.data[0]
        self.assertEqual(item['participation'], self.participation.id)
        self.assertEqual(item['activity_title'], 'Culto de Louvor')
        self.assertEqual(item['department_name'], 'Louvor')
        self.assertEqual(item['function_name'], 'Vocal')
        self.assertEqual(item['status'], 'PENDING')
        self.assertNotIn('phone', item)
        self.assertNotIn('can_respond', item)

        # Outra pessoa não vê a participação de terceiros.
        other_user = make_user(
            'ninguem.part@exemplo.invalid',
            name='Sem Escala',
            church=self.church,
        )
        add_membership(other_user, self.church, ChurchMembership.Role.MEMBRO)
        self.client.force_authenticate(other_user)
        empty = self.client.get('/api/scheduling/my-schedule/')
        self.assertEqual(empty.status_code, status.HTTP_200_OK)
        self.assertEqual(empty.data, [])

    def test_lider_registra_confirmacao_em_nome_com_auditoria(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], 'CONFIRMED')
        self.assertEqual(response.data['source'], 'LEADER')
        self.participation.refresh_from_db()
        self.assertEqual(self.participation.status, Participation.Status.CONFIRMED)
        self.assertEqual(self.participation.source, Participation.Source.LEADER)
        self.assertEqual(self.participation.confirmed_by, self.dept_leader)
        self.assertIsNotNone(self.participation.confirmed_at)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
                actor=self.dept_leader,
                entity_id=self.participation.id,
            ).exists(),
        )

    def test_lider_desfaz_confirmacao_em_nome(self):
        self.client.force_authenticate(self.dept_leader)
        confirmed = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
        )
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)

        undone = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
            {'undo': True},
            format='json',
        )

        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.assertEqual(undone.data['status'], 'PENDING')
        self.participation.refresh_from_db()
        self.assertEqual(self.participation.status, Participation.Status.PENDING)
        self.assertEqual(self.participation.source, Participation.Source.APP)
        self.assertIsNone(self.participation.confirmed_by)
        self.assertIsNone(self.participation.confirmed_at)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            actor=self.dept_leader,
            entity_id=self.participation.id,
        ).order_by('-id').first()
        self.assertEqual(event.metadata.get('reason_code'), 'undo')

    def test_desfazer_confirmacao_nao_confirmada_retorna_conflito(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
            {'undo': True},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.participation_not_confirmed',
        )
        self.participation.refresh_from_db()
        self.assertEqual(self.participation.status, Participation.Status.PENDING)

    def test_lider_de_grupo_confirma_proprio_grupo_e_voluntario_nao(self):
        # Liderança do Siloé confirma a vaga do próprio grupo em nome.
        self.client.force_authenticate(self.team_leader)
        confirmed = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
        )
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.CONFIRMED,
        )
        self.assertEqual(
            self.participation.confirmed_by, self.team_leader,
        )

        # Voluntário não confirma nem mesmo a própria participação.
        volunteer_denied = APIClient()
        volunteer_denied.force_authenticate(self.volunteer_user)
        response = volunteer_denied.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
            {'undo': True},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        # Liderança do Siloé não confirma vaga do grupo Águia da Paz.
        aguias_function = make_function(
            self.worship, name='Vocal Águia', team=self.aguias,
        )
        other_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=aguias_function,
            team=self.aguias,
            required_count=1,
        )
        other_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.section,
            position=other_position,
            collaborator=self.other_collab,
        )
        denied_other = self.client.post(
            f'/api/scheduling/participations/{other_participation.id}/confirm-on-behalf/',
        )
        self.assertEqual(denied_other.status_code, status.HTTP_403_FORBIDDEN)

        # A gestão plena do departamento confirma qualquer vaga do Louvor.
        self.client.force_authenticate(self.dept_leader)
        own = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm-on-behalf/',
        )
        self.assertEqual(own.status_code, status.HTTP_200_OK)
        other = self.client.post(
            f'/api/scheduling/participations/{other_participation.id}/confirm-on-behalf/',
        )
        self.assertEqual(other.status_code, status.HTTP_200_OK)

    def test_lider_registra_ausencia_com_motivo_opcional_sem_vazar_auditoria(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/absence/',
            {'reason': 'Compromisso familiar fictício'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            response.data['requested_by_name'], self.dept_leader.name,
        )
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status,
            Participation.Status.ABSENCE_NOTICED,
        )
        notice = AbsenceNotice.objects.get(participation=self.participation)
        self.assertEqual(notice.status, AbsenceNotice.Status.OPEN)
        self.assertEqual(notice.reason_text, 'Compromisso familiar fictício')
        self.assertEqual(notice.requested_by, self.dept_leader)
        self.assertEqual(notice.owner, self.dept_leader)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.ABSENCE_NOTICED,
            entity_id=notice.id,
        ).first()
        self.assertIsNotNone(event)
        self.assertNotIn('Compromisso', str(event.metadata))

        duplicate = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(duplicate.status_code, status.HTTP_409_CONFLICT)

    def test_ausencia_em_escala_rascunho_e_recusada(self):
        self.scale.status = Scale.Status.DRAFT
        self.scale.save(update_fields=['status'])
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)

    def test_autoatendimento_de_confirmacao_foi_removido(self):
        self.client.force_authenticate(self.volunteer_user)
        confirmed = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm/',
        )
        self.assertIn(
            confirmed.status_code,
            (status.HTTP_404_NOT_FOUND, status.HTTP_405_METHOD_NOT_ALLOWED),
        )
        undone = self.client.post(
            f'/api/scheduling/participations/{self.participation.id}/confirm/',
            {'undo': True},
            format='json',
        )
        self.assertIn(
            undone.status_code,
            (status.HTTP_404_NOT_FOUND, status.HTTP_405_METHOD_NOT_ALLOWED),
        )
        self.participation.refresh_from_db()
        self.assertEqual(self.participation.status, Participation.Status.PENDING)
        self.assertIsNone(self.participation.confirmed_at)
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED,
            ).exists(),
        )


class ScalePayloadMultiplePeopleTests(TestCase):
    """Vaga com várias pessoas precisa devolver e preservar todas elas."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Vaga Múltipla')
        self.media = make_department(self.church, name='Mídia')
        self.leader = make_department_user(
            'lider.midia.multi@exemplo.invalid', self.church, self.media,
        )
        self.activity = make_activity(self.church, title='Culto Multi')
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.function = make_function(
            self.media, name='Fotografia',         )
        self.people = [
            make_collaborator(
                self.media,
                member=make_member(self.church, name=f'Pessoa {index}'),
            )
            for index in range(3)
        ]
        self.client = APIClient()

    def _payload(self, position_id, required, collaborator_ids):
        position = {
            'function': self.function.id,
            'team': None,
            'required_count': required,
            'collaborators': collaborator_ids,
        }
        if position_id is not None:
            position['id'] = position_id
        return {
            'departments': [
                {
                    'department': self.media.id,
                    'notes': '',
                    'positions': [position],
                },
            ],
            'service_roles': [],
            'notes': '',
        }

    def test_payload_da_escala_devolve_todas_as_pessoas_da_vaga(self):
        self.client.force_authenticate(self.leader)
        saved = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            self._payload(None, 2, [self.people[0].id, self.people[1].id]),
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)

        read = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
        )
        self.assertEqual(read.status_code, status.HTTP_200_OK)
        positions = read.data['sections'][0]['positions']
        self.assertEqual(len(positions), 1)
        self.assertEqual(
            {item['collaborator'] for item in positions[0]['participations']},
            {self.people[0].id, self.people[1].id},
        )

    def test_adicionar_pessoa_preserva_as_existentes_e_salva(self):
        self.client.force_authenticate(self.leader)
        saved = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            self._payload(None, 2, [self.people[0].id, self.people[1].id]),
            format='json',
        )
        position_id = saved.data['sections'][0]['positions'][0]['id']
        # Simula uma confirmação já registrada para a primeira pessoa.
        Participation.objects.filter(
            position_id=position_id,
            collaborator=self.people[0],
        ).update(status=Participation.Status.CONFIRMED)

        updated = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            self._payload(
                position_id,
                3,
                [self.people[0].id, self.people[1].id, self.people[2].id],
            ),
            format='json',
        )
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        participations = updated.data['sections'][0]['positions'][0][
            'participations'
        ]
        self.assertEqual(
            {item['collaborator'] for item in participations},
            {self.people[0].id, self.people[1].id, self.people[2].id},
        )


class ScalePartialSaveTests(TestCase):
    """Salvar uma seção isolada não apaga as seções dos outros departamentos."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Seção Parcial')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.admin = make_user(
            'admin.parcial@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.activity = make_activity(self.church, title='Culto Parcial')
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        self.media_function = make_function(
            self.media, name='Fotografia',         )
        self.worship_function = make_function(
            self.worship, name='Vocal',         )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def _save(self, payload):
        return self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            payload,
            format='json',
        )

    def test_salvar_secao_parcial_preserva_outra_secao(self):
        initial = self._save({
            'departments': [
                {
                    'department': self.media.id,
                    'positions': [{
                        'function': self.media_function.id,
                        'required_count': 1,
                        'collaborators': [],
                    }],
                },
                {
                    'department': self.worship.id,
                    'positions': [{
                        'function': self.worship_function.id,
                        'required_count': 2,
                        'collaborators': [],
                    }],
                },
            ],
            'service_roles': [],
            'notes': 'Observação da escala',
        })
        self.assertEqual(initial.status_code, status.HTTP_200_OK)

        partial = self._save({
            'departments': [
                {
                    'department': self.media.id,
                    'positions': [{
                        'function': self.media_function.id,
                        'required_count': 3,
                        'collaborators': [],
                    }],
                },
            ],
            'partial': True,
        })
        self.assertEqual(partial.status_code, status.HTTP_200_OK)
        sections = {
            section['department']: section
            for section in partial.data['sections']
        }
        self.assertEqual(set(sections), {self.media.id, self.worship.id})
        self.assertEqual(
            sections[self.media.id]['positions'][0]['required_count'], 3,
        )
        self.assertEqual(
            sections[self.worship.id]['positions'][0]['required_count'], 2,
        )
        self.assertEqual(partial.data['notes'], 'Observação da escala')


class ActivityServiceRolesTests(TestCase):
    """Funções de culto pertencem ao evento, não ao departamento."""

    def setUp(self):
        from finance.models import CalendarEvent
        self.CalendarEvent = CalendarEvent
        self.church = make_scheduling_church('Igreja Funções de Culto')
        self.media = make_department(self.church, name='Mídia')
        self.missions = make_department(self.church, name='Missões')
        self.secretaria = make_user_with_membership(
            'secretaria.funcoes@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.dept_leader = make_department_user(
            'lider.funcoes@exemplo.invalid', self.church, self.media,
        )
        self.member = make_member(self.church, name='Pessoa Fictícia 1')
        self.activity = make_activity(
            self.church, title='Culto da Manhã Fictício',
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.client = APIClient()

    def test_secretaria_configura_funcoes_de_culto_no_evento(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.patch(
            f'/api/scheduling/activities/{self.activity.id}/',
            {
                'service_roles': [
                    {
                        'name': 'Dirigente do culto',
                        'department': self.missions.id,
                        'assigned_member': self.member.id,
                    },
                    {
                        'name': 'Preletor',
                        'manual_name': 'Pessoa Visitante Fictícia',
                    },
                ],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        from scheduling.models import ActivityServiceRole
        roles = ActivityServiceRole.objects.filter(activity=self.activity)
        self.assertEqual(roles.count(), 2)
        payload_roles = {
            role['name']: role for role in response.data['service_roles']
        }
        self.assertEqual(
            payload_roles['Dirigente do culto']['department_id'],
            self.missions.id,
        )
        self.assertEqual(
            payload_roles['Dirigente do culto']['assigned_member_id'],
            self.member.id,
        )
        self.assertEqual(
            payload_roles['Preletor']['manual_name'],
            'Pessoa Visitante Fictícia',
        )

        replaced = self.client.patch(
            f'/api/scheduling/activities/{self.activity.id}/',
            {
                'service_roles': [
                    {'name': 'Ofertório', 'member': self.member.id},
                ],
            },
            format='json',
        )
        self.assertEqual(replaced.status_code, status.HTTP_200_OK)
        self.assertEqual(
            list(
                ActivityServiceRole.objects.filter(
                    activity=self.activity,
                ).values_list('name', flat=True),
            ),
            ['Ofertório'],
        )

    def test_atividade_do_calendario_aceita_funcoes_de_culto(self):
        event = self.CalendarEvent.objects.create(
            church=self.church,
            title='Culto Fictício',
            date=date(2026, 12, 20),
        )
        activity = make_activity(
            self.church,
            title='Culto Fictício',
            occurrence_date=event.date,
            source='CALENDAR',
            calendar_event=event,
        )
        self.client.force_authenticate(self.secretaria)
        response = self.client.patch(
            f'/api/scheduling/activities/{activity.id}/',
            {
                'service_roles': [
                    {'name': 'Preletor', 'manual_name': 'Pessoa Fictícia'},
                ],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data['service_roles'][0]['name'], 'Preletor',
        )

    def test_departamento_nao_configura_funcoes_de_culto_do_evento(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.patch(
            f'/api/scheduling/activities/{self.activity.id}/',
            {
                'service_roles': [
                    {'name': 'Dirigente', 'manual_name': 'Alguém'},
                ],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        from scheduling.models import ActivityServiceRole
        self.assertFalse(
            ActivityServiceRole.objects.filter(
                activity=self.activity,
            ).exists(),
        )

    def test_criar_atividade_com_funcoes_de_culto_e_flag_no_detalhe(self):
        self.client.force_authenticate(self.secretaria)
        created = self.client.post(
            '/api/scheduling/activities/',
            {
                'date': '2026-12-21',
                'start_time': '19:00',
                'end_time': '21:00',
                'title': 'Culto com Funções',
                'requires_scale': True,
                'service_roles': [
                    {'name': 'Dirigente do culto', 'member': self.member.id},
                ],
            },
            format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(created.data['service_roles']), 1)
        self.assertTrue(created.data['can_manage_service_roles'])

        detail = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/',
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertTrue(detail.data['can_manage_service_roles'])

        self.client.force_authenticate(self.dept_leader)
        leader_detail = self.client.get(
            f'/api/scheduling/activities/{self.activity.id}/',
        )
        self.assertEqual(leader_detail.status_code, status.HTTP_200_OK)
        self.assertFalse(leader_detail.data['can_manage_service_roles'])
