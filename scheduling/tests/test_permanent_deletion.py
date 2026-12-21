"""Testes de exclusão definitiva de grupos, funções e pessoas (US2).

Decisões de produto (2026-12-14):
- só itens já desativados podem ser excluídos definitivamente;
- apenas gestão plena do departamento (ou ADMIN) executa a exclusão;
- vínculos atuais são desvinculados automaticamente;
- histórico de escalas é preservado por cópia de nome (snapshot);
- função usada em escala não impede a exclusão;
- grupo excluído move as funções para o departamento;
- pessoa com histórico é removida do cadastro e o nome fica no histórico;
- toda exclusão é auditada sem PII.
"""
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership
from rest_framework.status import (
    HTTP_204_NO_CONTENT,
    HTTP_403_FORBIDDEN,
    HTTP_409_CONFLICT,
)

from scheduling.models import (
    AbsenceNotice,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    CollaboratorFunction,
    Coverage,
    CoverageInvite,
    DepartmentFunction,
    Participation,
    Scale,
    ScaleSection,
    Team,
    TeamRole,
)
from scheduling.services.alerts import (
    service_role_has_responsible,
    service_role_label,
    service_role_target_type,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_participation,
    make_scheduling_church,
    make_team,
)


class PermanentDeletionBase(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Exclusão Fictícia')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.media_leader = make_department_user(
            'lider.exclusao@exemplo.invalid', self.church, self.media,
        )
        self.team = make_team(
            self.media, name='Siloé', is_active=False,
        )
        self.group_leader_user = make_user_with_membership(
            'lider.grupo.exclusao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.team,
            user=self.group_leader_user,
            role=TeamRole.Role.LEADER,
        )
        self.client = APIClient()

    def make_scale_position(self, function, team=None, *, confirmed=False):
        activity = make_activity(self.church, title='Culto Fictício')
        scale = Scale.objects.create(activity=activity)
        section = ScaleSection.objects.create(
            scale=scale, department=self.media,
        )
        position = ActivityPosition.objects.create(
            activity=activity,
            department=self.media,
            function=function,
            team=team,
            required_count=1,
        )
        collaborator = make_collaborator(self.media, manual_name='Pessoa Fictícia')
        participation = make_participation(
            scale,
            section,
            position,
            collaborator,
            status=(
                Participation.Status.CONFIRMED
                if confirmed else Participation.Status.PENDING
            ),
        )
        return {
            'activity': activity,
            'scale': scale,
            'section': section,
            'position': position,
            'collaborator': collaborator,
            'participation': participation,
        }


class DepartmentFunctionPermanentDeletionTests(PermanentDeletionBase):
    def test_excluir_definitivamente_funcao_inativa_limpa_vinculos_e_preserva_historico(self):
        function = make_function(
            self.media, name='Fotografia', team=self.team, is_active=False,
        )
        collaborator = make_collaborator(
            self.media, manual_name='Pessoa da Função',
        )
        CollaboratorFunction.objects.create(
            collaborator=collaborator, function=function,
        )
        setup = self.make_scale_position(function, team=self.team)
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/functions/{function.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_204_NO_CONTENT)
        self.assertFalse(
            DepartmentFunction.objects.filter(pk=function.id).exists(),
        )
        self.assertFalse(
            CollaboratorFunction.objects.filter(function_id=function.id).exists(),
        )
        position = ActivityPosition.objects.get(pk=setup['position'].id)
        self.assertIsNone(position.function_id)
        self.assertEqual(position.function_name, 'Fotografia')
        self.assertTrue(
            Participation.objects.filter(pk=setup['participation'].id).exists(),
        )
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=self.media.id,
            actor=self.media_leader,
        ).latest('id')
        self.assertEqual(
            event.metadata.get('reason_code'),
            'function_deleted_permanently',
        )
        self.assertNotIn('Pessoa', str(event.metadata))

    def test_excluir_definitivamente_funcao_ativa_e_recusado(self):
        function = make_function(
            self.media, name='Fotografia', is_active=True,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/functions/{function.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.function_must_be_inactive',
        )
        self.assertTrue(
            DepartmentFunction.objects.filter(pk=function.id).exists(),
        )

    def test_lider_de_grupo_nao_exclui_definitivamente_funcao_do_proprio_grupo(self):
        function = make_function(
            self.media, name='Vocal', team=self.team, is_active=False,
        )
        self.client.force_authenticate(self.group_leader_user)

        response = self.client.delete(
            f'/api/scheduling/functions/{function.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertTrue(
            DepartmentFunction.objects.filter(pk=function.id).exists(),
        )

    def test_excluir_funcao_sem_permanent_continua_sendo_desativacao(self):
        function = make_function(
            self.media, name='Fotografia', is_active=True,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/functions/{function.id}/',
        )

        self.assertEqual(response.status_code, HTTP_204_NO_CONTENT)
        function.refresh_from_db()
        self.assertFalse(function.is_active)


class TeamPermanentDeletionTests(PermanentDeletionBase):
    def test_excluir_definitivamente_grupo_inativo_move_funcoes_e_preserva_historico(self):
        function = make_function(
            self.media, name='Vocal', team=self.team, is_active=True,
        )
        collaborator = make_collaborator(
            self.media, manual_name='Pessoa do Grupo', team=self.team,
        )
        setup = self.make_scale_position(function, team=self.team)
        service_role = ActivityServiceRole.objects.create(
            activity=setup['activity'],
            name='Dirigente do culto',
            team=self.team,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/teams/{self.team.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_204_NO_CONTENT)
        self.assertFalse(Team.objects.filter(pk=self.team.id).exists())
        function.refresh_from_db()
        self.assertIsNone(function.team_id)
        self.assertEqual(function.name, 'Vocal')
        self.assertTrue(function.is_active)
        collaborator.refresh_from_db()
        self.assertIsNone(collaborator.team_id)
        self.assertFalse(
            TeamRole.objects.filter(team_id=self.team.id).exists(),
        )
        position = ActivityPosition.objects.get(pk=setup['position'].id)
        self.assertIsNone(position.team_id)
        self.assertEqual(position.team_name, 'Siloé')
        service_role.refresh_from_db()
        self.assertIsNone(service_role.team_id)
        self.assertEqual(service_role.team_name, 'Siloé')
        self.assertEqual(service_role_label(service_role), 'Siloé')
        self.assertEqual(service_role_target_type(service_role), 'TEAM')
        self.assertTrue(service_role_has_responsible(service_role))
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=self.media.id,
            actor=self.media_leader,
        ).latest('id')
        self.assertEqual(
            event.metadata.get('reason_code'),
            'group_deleted_permanently',
        )

    def test_excluir_definitivamente_grupo_com_conflito_de_nome_e_recusado_sem_apagar(self):
        make_function(
            self.media, name='Vocal', team=self.team, is_active=False,
        )
        make_function(
            self.media, name='Vocal', team=None, is_active=True,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/teams/{self.team.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'],
            'scheduling.team_function_name_conflict',
        )
        self.assertTrue(Team.objects.filter(pk=self.team.id).exists())
        self.assertTrue(
            DepartmentFunction.objects.filter(
                department=self.media, team=self.team, name='Vocal',
            ).exists(),
        )

    def test_excluir_definitivamente_grupo_ativo_e_recusado(self):
        team = make_team(self.media, name='Câmera', is_active=True)
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/teams/{team.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.team_must_be_inactive',
        )
        self.assertTrue(Team.objects.filter(pk=team.id).exists())

    def test_lider_de_grupo_nao_renomeia_nem_desativa_grupo(self):
        team = make_team(self.media, name='Ativo', is_active=True)
        TeamRole.objects.create(
            team=team,
            user=self.group_leader_user,
            role=TeamRole.Role.LEADER,
        )
        self.client.force_authenticate(self.group_leader_user)

        rename = self.client.patch(
            f'/api/scheduling/teams/{team.id}/',
            {'name': 'Renomeado'},
            format='json',
        )
        deactivate = self.client.delete(
            f'/api/scheduling/teams/{team.id}/',
        )

        self.assertEqual(rename.status_code, HTTP_403_FORBIDDEN)
        self.assertEqual(deactivate.status_code, HTTP_403_FORBIDDEN)
        team.refresh_from_db()
        self.assertEqual(team.name, 'Ativo')
        self.assertTrue(team.is_active)

    def test_lider_de_grupo_nao_exclui_definitivamente_grupo(self):
        self.client.force_authenticate(self.group_leader_user)

        response = self.client.delete(
            f'/api/scheduling/teams/{self.team.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_403_FORBIDDEN)
        self.assertTrue(Team.objects.filter(pk=self.team.id).exists())

    def test_lider_de_grupo_reativa_o_proprio_grupo_desativado(self):
        self.client.force_authenticate(self.group_leader_user)

        response = self.client.patch(
            f'/api/scheduling/teams/{self.team.id}/',
            {'is_active': True},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.team.refresh_from_db()
        self.assertTrue(self.team.is_active)


class CollaboratorPermanentDeletionTests(PermanentDeletionBase):
    def test_excluir_definitivamente_pessoa_inativa_com_historico_copia_nome(self):
        collaborator = make_collaborator(
            self.media,
            manual_name='Cadastro Manual Fictício',
            is_active=False,
        )
        activity = make_activity(self.church, title='Culto Fictício')
        scale = Scale.objects.create(activity=activity)
        section = ScaleSection.objects.create(
            scale=scale, department=self.media,
        )
        function = make_function(self.media, name='Fotografia')
        position = ActivityPosition.objects.create(
            activity=activity,
            department=self.media,
            function=function,
            required_count=1,
        )
        participation = make_participation(
            scale,
            section,
            position,
            collaborator,
            status=Participation.Status.CONFIRMED,
        )
        notice = AbsenceNotice.objects.create(participation=participation)
        coverage = Coverage.objects.create(absence_notice=notice)
        invite = CoverageInvite.objects.create(
            coverage=coverage, collaborator=collaborator,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/collaborators/{collaborator.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_204_NO_CONTENT)
        self.assertFalse(
            Collaborator.objects.filter(pk=collaborator.id).exists(),
        )
        participation.refresh_from_db()
        self.assertIsNone(participation.collaborator_id)
        self.assertEqual(
            participation.collaborator_name, 'Cadastro Manual Fictício',
        )
        self.assertTrue(AbsenceNotice.objects.filter(pk=notice.id).exists())
        invite.refresh_from_db()
        self.assertIsNone(invite.collaborator_id)
        self.assertEqual(invite.collaborator_name, 'Cadastro Manual Fictício')
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=self.media.id,
            actor=self.media_leader,
        ).latest('id')
        self.assertEqual(
            event.metadata.get('reason_code'),
            'collaborator_deleted_permanently',
        )

        detail = self.client.get(
            f'/api/scheduling/activities/{activity.id}/',
        )
        self.assertEqual(detail.status_code, 200)
        names = [
            person['name']
            for department in detail.data['departments']
            for position_row in department['positions']
            for person in position_row['people']
        ]
        self.assertIn('Cadastro Manual Fictício', names)

    def test_excluir_definitivamente_pessoa_ativa_e_recusado(self):
        collaborator = make_collaborator(
            self.media, manual_name='Pessoa Ativa Fictícia', is_active=True,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/collaborators/{collaborator.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'],
            'scheduling.collaborator_must_be_inactive',
        )
        self.assertTrue(
            Collaborator.objects.filter(pk=collaborator.id).exists(),
        )

    def test_excluir_definitivamente_pessoa_sem_historico_remove(self):
        collaborator = make_collaborator(
            self.media, manual_name='Cadastro por Engano', is_active=False,
        )
        self.client.force_authenticate(self.media_leader)

        response = self.client.delete(
            f'/api/scheduling/collaborators/{collaborator.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_204_NO_CONTENT)
        self.assertFalse(
            Collaborator.objects.filter(pk=collaborator.id).exists(),
        )

    def test_lider_de_grupo_nao_exclui_definitivamente_pessoa(self):
        collaborator = make_collaborator(
            self.media,
            manual_name='Pessoa do Grupo',
            team=self.team,
            is_active=False,
        )
        self.client.force_authenticate(self.group_leader_user)

        response = self.client.delete(
            f'/api/scheduling/collaborators/{collaborator.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, HTTP_403_FORBIDDEN)
        self.assertTrue(
            Collaborator.objects.filter(pk=collaborator.id).exists(),
        )
