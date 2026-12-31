"""Testes da API de departamentos, equipes, funções e colaboradores (US2).

TDD: estes testes descrevem o contrato da US2 antes da implementação.
"""
from accounts.factories import make_member, make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership, Member, MinistryArea

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from scheduling.models import (
    ActivityDepartment,
    Collaborator,
    CollaboratorFunction,
    Department,
    DepartmentFunction,
    DepartmentRole,
    SchedulingSettings,
    Team,
    TeamRole,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_sector,
    make_settings,
    make_team,
)

DEPARTMENTS_URL = '/api/scheduling/departments/'


def result_items(payload):
    """Aceita lista simples ou paginada do DRF."""
    if isinstance(payload, dict) and 'results' in payload:
        return payload['results']
    return payload


class DepartmentApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Departamentos Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Departamentos')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.outside = make_department(self.other_church, name='Mídia Externa')
        self.media_leader = make_department_user(
            'lider.departamentos@exemplo.invalid', self.church, self.media,
        )
        self.worship_leader = make_department_user(
            'lider.louvor@exemplo.invalid', self.church, self.worship,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.departamentos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.departamentos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.admin = make_user(
            'admin.departamentos@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.client = APIClient()

    # ------------------------------------------------------------------ #
    # Lista e detalhe
    # ------------------------------------------------------------------ #
    def test_secretaria_lista_departamentos_da_igreja(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.get(DEPARTMENTS_URL)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        names = {item['name'] for item in result_items(response.data)}
        self.assertEqual(names, {'Mídia', 'Louvor'})

    def test_lider_lista_apenas_departamentos_do_escopo(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.get(DEPARTMENTS_URL)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        names = {item['name'] for item in result_items(response.data)}
        self.assertEqual(names, {'Mídia'})

    def test_departamento_expoe_lideres_ativos_sem_coordenacao(self):
        from scheduling.models import DepartmentRole

        second_leader = make_department_user(
            'lider2.departamentos@exemplo.invalid',
            self.church,
            self.media,
            name='Segunda Liderança Fictícia',
        )
        coordinator = make_department_user(
            'coord.departamentos@exemplo.invalid',
            self.church,
            self.media,
            role=DepartmentRole.Role.COORDINATOR,
            name='Coordenação Fictícia',
        )
        inactive_leader = make_department_user(
            'inativo.departamentos@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Inativa Fictícia',
        )
        DepartmentRole.objects.filter(user=inactive_leader).update(
            is_active=False,
        )
        self.client.force_authenticate(self.secretaria)

        response = self.client.get(
            f'{DEPARTMENTS_URL}{self.media.id}/',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        leader_ids = {item['id'] for item in response.data['leaders']}
        leader_names = {item['name'] for item in response.data['leaders']}
        self.assertEqual(
            leader_ids,
            {self.media_leader.id, second_leader.id},
        )
        self.assertEqual(
            leader_names,
            {'Pessoa Fictícia', 'Segunda Liderança Fictícia'},
        )
        self.assertNotIn(coordinator.id, leader_ids)
        self.assertNotIn(inactive_leader.id, leader_ids)

        media_leader = make_department_user(
            'lider3.departamentos@exemplo.invalid',
            self.church,
            self.media,
            name='Terceira Liderança Fictícia',
        )
        self.assertNotEqual(media_leader.id, second_leader.id)

    def test_voluntario_sem_escopo_recebe_negacao_auditada(self):
        self.client.force_authenticate(self.volunteer)
        response = self.client.get(DEPARTMENTS_URL)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=self.volunteer,
            ).exists(),
        )

    def test_detalhe_traz_equipes_funcoes_colaboradores_e_capacidade(self):
        team = make_team(self.media, name='Câmera')
        function = make_function(
            self.media, name='Fotografia', team=team,
        )
        member = make_member(self.church, name='Pessoa Fictícia 1')
        collaborator = make_collaborator(self.media, member=member)
        CollaboratorFunction.objects.create(
            collaborator=collaborator, function=function, is_primary=True,
        )
        self.client.force_authenticate(self.media_leader)
        response = self.client.get(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['can_manage'])
        self.assertEqual(response.data['name'], 'Mídia')
        self.assertEqual(
            [item['name'] for item in response.data['teams']], ['Câmera'],
        )
        self.assertEqual(
            [item['name'] for item in response.data['functions']],
            ['Fotografia'],
        )
        self.assertEqual(len(response.data['collaborators']), 1)
        self.assertIsNotNone(
            response.data['collaborators'][0]['functions'][0]['function'],
        )

    def test_detalhe_fora_do_escopo_e_negado(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.get(f'{DEPARTMENTS_URL}{self.worship.id}/')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                entity_id=self.worship.id,
            ).exists(),
        )

    def test_telefone_manual_so_aparece_para_quem_gerencia_o_departamento(self):
        team = make_team(self.media, name='Câmera')
        group_leader = make_user_with_membership(
            'lider.grupo.telefone@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=team, user=group_leader, role=TeamRole.Role.LEADER,
        )
        make_collaborator(
            self.media,
            manual_name='Visitante Fictício',
            manual_phone='+55 83 90000-0000',
        )
        self.client.force_authenticate(group_leader)
        read_only = self.client.get(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertEqual(read_only.status_code, status.HTTP_200_OK)
        self.assertFalse(read_only.data['can_manage'])
        self.assertEqual(
            read_only.data['collaborators'][0]['manual_phone'], '',
        )

        self.client.force_authenticate(self.media_leader)
        managed = self.client.get(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertTrue(managed.data['can_manage'])
        self.assertEqual(
            managed.data['collaborators'][0]['manual_phone'],
            '+55 83 90000-0000',
        )

    # ------------------------------------------------------------------ #
    # Edição de departamento
    # ------------------------------------------------------------------ #
    def test_lider_edita_configuracoes_do_proprio_departamento(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.media.id}/',
            {
                'name': 'Mídia Renomeada',
                'confirmation_required': False,
                'planning_period': 'MONTH',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.media.refresh_from_db()
        self.assertEqual(self.media.name, 'Mídia Renomeada')
        self.assertFalse(self.media.confirmation_required)
        self.assertEqual(self.media.planning_period, 'MONTH')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
                entity_type=AuditEvent.EntityType.DEPARTMENT,
                entity_id=self.media.id,
                actor=self.media_leader,
            ).exists(),
        )

    def test_secretaria_edita_departamento_da_igreja(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.media.id}/',
            {'name': 'Outro nome'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.media.refresh_from_db()
        self.assertEqual(self.media.name, 'Outro nome')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
                entity_type=AuditEvent.EntityType.DEPARTMENT,
                entity_id=self.media.id,
                actor=self.secretaria,
            ).exists(),
        )

    def test_admin_edita_qualquer_departamento_da_igreja(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.worship.id}/',
            {'planning_period': 'WEEK'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_nao_permite_editar_departamento_de_outra_igreja(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.outside.id}/',
            {'name': 'Nome indevido'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.outside.refresh_from_db()
        self.assertEqual(self.outside.name, 'Mídia Externa')

    # ------------------------------------------------------------------ #
    # Equipes
    # ------------------------------------------------------------------ #
    def test_lider_cria_lista_e_edita_equipe(self):
        self.client.force_authenticate(self.media_leader)
        create = self.client.post(
            '/api/scheduling/teams/',
            {'department': self.media.id, 'name': 'Câmera'},
            format='json',
        )
        self.assertEqual(create.status_code, status.HTTP_201_CREATED)
        team_id = create.data['id']

        listing = self.client.get(
            f'{DEPARTMENTS_URL}{self.media.id}/teams/',
        )
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(len(result_items(listing.data)), 1)

        update = self.client.patch(
            f'/api/scheduling/teams/{team_id}/',
            {'name': 'Câmera e Som'},
            format='json',
        )
        self.assertEqual(update.status_code, status.HTTP_200_OK)
        self.assertEqual(
            Team.objects.get(pk=team_id).name, 'Câmera e Som',
        )

    def test_equipe_com_nome_repetido_e_recusada(self):
        make_team(self.media, name='Câmera')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            '/api/scheduling/teams/',
            {'department': self.media.id, 'name': 'Câmera'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_lider_nao_cria_equipe_em_departamento_fora_do_escopo(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            '/api/scheduling/teams/',
            {'department': self.worship.id, 'name': 'Equipe Indevida'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            Team.objects.filter(name='Equipe Indevida').exists(),
        )

    def test_excluir_equipe_desativa_sem_apagar(self):
        team = make_team(self.media, name='Câmera')
        self.client.force_authenticate(self.media_leader)
        response = self.client.delete(f'/api/scheduling/teams/{team.id}/')
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        team.refresh_from_db()
        self.assertFalse(team.is_active)

    def test_renomear_equipe_para_nome_inativo_e_recusado_com_clareza(self):
        active = make_team(self.media, name='Câmera')
        make_team(self.media, name='Som', is_active=False)
        self.client.force_authenticate(self.media_leader)
        response = self.client.patch(
            f'/api/scheduling/teams/{active.id}/',
            {'name': 'Som'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        active.refresh_from_db()
        self.assertEqual(active.name, 'Câmera')

    # ------------------------------------------------------------------ #
    # Funções
    # ------------------------------------------------------------------ #
    def test_lider_cria_funcao_com_equipe_do_departamento(self):
        team = make_team(self.media, name='Câmera')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.media.id,
                'team': team.id,
                'name': 'Fotografia',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        function = DepartmentFunction.objects.get(pk=response.data['id'])
        self.assertEqual(function.team_id, team.id)
        self.assertNotIn('requires_competency', response.data)
        self.assertFalse(hasattr(function, 'requires_competency'))

    def test_funcao_com_equipe_de_outro_departamento_e_recusada(self):
        other_team = make_team(self.worship, name='Banda')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.media.id,
                'team': other_team.id,
                'name': 'Fotografia',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_excluir_funcao_desativa_sem_apagar(self):
        function = make_function(self.media, name='Fotografia')
        self.client.force_authenticate(self.media_leader)
        response = self.client.delete(
            f'/api/scheduling/functions/{function.id}/',
        )
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        function.refresh_from_db()
        self.assertFalse(function.is_active)

    def test_funcao_com_mesmo_nome_em_grupos_diferentes_e_permitida(self):
        first = make_team(self.media, name='Águia da Paz')
        second = make_team(self.media, name='Siloé')
        self.client.force_authenticate(self.media_leader)
        for team in (first, second):
            response = self.client.post(
                '/api/scheduling/functions/',
                {
                    'department': self.media.id,
                    'team': team.id,
                    'name': 'Vocal',
                },
                format='json',
            )
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            DepartmentFunction.objects.filter(
                department=self.media, name='Vocal',
            ).count(),
            2,
        )
        duplicate = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.media.id,
                'team': first.id,
                'name': 'Vocal',
            },
            format='json',
        )
        self.assertEqual(
            duplicate.status_code, status.HTTP_400_BAD_REQUEST,
        )

    def test_renomear_funcao_para_nome_inativo_e_recusado_com_clareza(self):
        active = make_function(self.media, name='Fotografia')
        make_function(self.media, name='Som', is_active=False)
        self.client.force_authenticate(self.media_leader)
        response = self.client.patch(
            f'/api/scheduling/functions/{active.id}/',
            {'name': 'Som'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        active.refresh_from_db()
        self.assertEqual(active.name, 'Fotografia')

    # ------------------------------------------------------------------ #
    # Colaboradores
    # ------------------------------------------------------------------ #
    def test_lider_cria_colaborador_membro_com_funcao(self):
        member = make_member(self.church, name='Pessoa Fictícia 2')
        function = make_function(self.media, name='Fotografia')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {
                'member': member.id,
                'functions': [{'function': function.id, 'is_primary': True}],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        collaborator = Collaborator.objects.get(pk=response.data['id'])
        self.assertEqual(collaborator.member_id, member.id)
        self.assertEqual(collaborator.source, Collaborator.Source.MEMBER)
        self.assertFalse(response.data['has_account'])
        self.assertTrue(collaborator.functions.filter(
            function=function, is_primary=True,
        ).exists())

    def test_lider_cria_colaborador_no_geral_do_grupo_sem_funcao(self):
        team = make_team(self.media, name='Frutos do Espírito')
        member = make_member(self.church, name='Pessoa Fictícia 5')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'member': member.id, 'team': team.id, 'functions': []},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        collaborator = Collaborator.objects.get(pk=response.data['id'])
        self.assertEqual(collaborator.team_id, team.id)
        self.assertFalse(collaborator.functions.exists())
        self.assertEqual(response.data['team'], team.id)
        self.assertEqual(response.data['team_name'], team.name)

        detail = self.client.get(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(
            detail.data['collaborators'][0]['team_name'],
            'Frutos do Espírito',
        )

    def test_colaborador_com_grupo_de_outro_departamento_e_recusado(self):
        other_team = make_team(self.worship, name='Banda')
        member = make_member(self.church, name='Pessoa Fictícia 6')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'member': member.id, 'team': other_team.id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_colaborador_traz_has_account_quando_membro_tem_conta(self):
        account = make_user(
            'membro.conta@exemplo.invalid',
            name='Pessoa Fictícia 3',
            church=self.church,
        )
        member = make_member(
            self.church, name='Pessoa Fictícia 3', user=account,
        )
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'member': member.id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data['has_account'])

    def test_cadastro_manual_exige_nome_e_aceita_telefone(self):
        self.client.force_authenticate(self.media_leader)
        missing = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'manual_phone': '+55 83 90000-0000'},
            format='json',
        )
        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {
                'manual_name': 'Visitante Fictício',
                'manual_phone': '+55 83 90000-0000',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        collaborator = Collaborator.objects.get(pk=response.data['id'])
        self.assertEqual(collaborator.source, Collaborator.Source.MANUAL)
        self.assertEqual(collaborator.manual_phone, '+55 83 90000-0000')

    def test_nao_permite_vincular_membro_de_outra_igreja(self):
        outsider = make_member(self.other_church, name='Pessoa de Outra Igreja')
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'member': outsider.id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_nao_duplica_vinculo_ativo_do_mesmo_membro(self):
        member = make_member(self.church, name='Pessoa Fictícia 4')
        make_collaborator(self.media, member=member)
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'member': member.id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            Collaborator.objects.filter(
                department=self.media, member=member,
            ).count(),
            1,
        )

    def test_reativa_vinculo_inativo_do_mesmo_membro(self):
        member = make_member(self.church, name='Pessoa Fictícia 5')
        existing = make_collaborator(self.media, member=member, is_active=False)
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            f'{DEPARTMENTS_URL}{self.media.id}/collaborators/',
            {'member': member.id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        existing.refresh_from_db()
        self.assertTrue(existing.is_active)
        self.assertIsNone(existing.left_at)

    def test_excluir_colaborador_desativa_e_registra_saida(self):
        member = make_member(self.church, name='Pessoa Fictícia 6')
        collaborator = make_collaborator(self.media, member=member)
        self.client.force_authenticate(self.media_leader)
        response = self.client.delete(
            f'/api/scheduling/collaborators/{collaborator.id}/',
        )
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        collaborator.refresh_from_db()
        self.assertFalse(collaborator.is_active)
        self.assertIsNotNone(collaborator.left_at)

    # ------------------------------------------------------------------ #
    # Busca de candidatos (FR-021)
    # ------------------------------------------------------------------ #
    def test_busca_prioriza_colaboradores_e_exclui_inativos_visitantes_e_outra_igreja(self):
        media_area = MinistryArea.objects.create(
            church=self.church, name='Mídia Fictícia',
        )
        linked_member = make_member(self.church, name='Pessoa Vinculada')
        linked_collaborator = make_collaborator(
            self.media, member=linked_member,
        )
        linked_member.ministry_areas.add(media_area)

        available = make_member(self.church, name='Pessoa Disponível')
        available.photo.name = 'membros/disponivel-ficticia.png'
        available.save(update_fields=['photo'])
        available.ministry_areas.add(media_area)

        inactive = make_member(
            self.church,
            name='Pessoa Inativa',
            status=Member.Status.INACTIVE,
        )
        inactive.ministry_areas.add(media_area)

        visitor = make_member(
            self.church,
            name='Pessoa Visitante',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
        )
        visitor.ministry_areas.add(media_area)

        outsider = make_member(self.other_church, name='Pessoa Externa')
        outsider.ministry_areas.add(media_area)

        self.client.force_authenticate(self.media_leader)
        response = self.client.get(
            f'{DEPARTMENTS_URL}{self.media.id}/candidates/',
            {'search': 'Pessoa'},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        collaborator_names = [
            item['name'] for item in response.data['collaborators']
        ]
        directory_names = [
            item['name'] for item in response.data['directory']
        ]
        self.assertEqual(collaborator_names[0], 'Pessoa Vinculada')
        self.assertIn('Pessoa Disponível', directory_names)
        self.assertNotIn('Pessoa Inativa', directory_names)
        self.assertNotIn('Pessoa Visitante', directory_names)
        self.assertNotIn('Pessoa Externa', directory_names)
        self.assertEqual(
            response.data['collaborators'][0]['id'],
            linked_collaborator.id,
        )
        directory_rows = {
            item['name']: item for item in response.data['directory']
        }
        self.assertIn(
            'disponivel-ficticia.png',
            directory_rows['Pessoa Disponível']['photo_url'],
        )


class DepartmentCreateTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Cadastro Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Cadastro')
        self.media = make_department(self.church, name='Mídia')
        self.media_leader = make_department_user(
            'lider.cadastro@exemplo.invalid', self.church, self.media,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.cadastro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.pastor = make_user_with_membership(
            'pastor.cadastro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.cadastro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.admin = make_user(
            'admin.cadastro@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.cadastro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.client = APIClient()

    def test_secretaria_cria_departamento_com_nome_normalizado_e_defaults(self):
        make_settings(
            self.church,
            confirmation_required_default=False,
        )
        self.client.force_authenticate(self.secretaria)

        response = self.client.post(
            DEPARTMENTS_URL,
            {'name': '  Acolhimento  ', 'color': '#228be6'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['name'], 'Acolhimento')
        self.assertEqual(response.data['color'], '#228be6')
        self.assertTrue(response.data['active'])
        self.assertTrue(response.data['can_manage'])
        self.assertEqual(response.data['planning_period'], 'FORTNIGHT')
        self.assertFalse(response.data['confirmation_required'])
        self.assertNotIn('substitution_approval_required', response.data)
        department = Department.objects.get(pk=response.data['id'])
        self.assertEqual(department.church_id, self.church.id)
        self.assertEqual(department.name, 'Acolhimento')
        event = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=department.id,
        )
        self.assertEqual(event.actor, self.secretaria)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        self.assertNotIn('Acolhimento', str(event.metadata))

    def test_cria_com_campos_opcionais_da_mesma_igreja(self):
        sector = make_sector(self.church, name='Comunicação')
        area = MinistryArea.objects.create(
            church=self.church, name='Acolhimento',
        )
        self.client.force_authenticate(self.admin_tecnico)

        response = self.client.post(
            DEPARTMENTS_URL,
            {
                'name': 'Recepção',
                'color': '#2f9e44',
                'sector': sector.id,
                'planning_period': 'MONTH',
                'confirmation_required': True,
                'ministry_areas': [area.id],
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        department = Department.objects.get(pk=response.data['id'])
        self.assertEqual(department.sector_id, sector.id)
        self.assertEqual(department.planning_period, 'MONTH')
        self.assertTrue(department.confirmation_required)
        self.assertNotIn('substitution_approval_required', response.data)
        self.assertEqual(list(department.ministry_areas.all()), [area])

    def test_nome_duplicado_case_insensitive_e_recusado(self):
        self.client.force_authenticate(self.secretaria)

        for name in ('mídia', '  MÍDIA  '):
            response = self.client.post(
                DEPARTMENTS_URL, {'name': name}, format='json',
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            Department.objects.filter(church=self.church).count(), 1,
        )

    def test_nome_obrigatorio_e_sem_apenas_espacos(self):
        self.client.force_authenticate(self.secretaria)

        for payload in ({}, {'name': '   '}):
            response = self.client.post(
                DEPARTMENTS_URL, payload, format='json',
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            Department.objects.filter(church=self.church).count(), 1,
        )

    def test_setor_e_area_de_outra_igreja_sao_recusados(self):
        other_sector = make_sector(self.other_church, name='Setor Externo')
        other_area = MinistryArea.objects.create(
            church=self.other_church, name='Área Externa',
        )
        self.client.force_authenticate(self.secretaria)

        with_sector = self.client.post(
            DEPARTMENTS_URL,
            {'name': 'Novo 1', 'sector': other_sector.id},
            format='json',
        )
        with_area = self.client.post(
            DEPARTMENTS_URL,
            {'name': 'Novo 2', 'ministry_areas': [other_area.id]},
            format='json',
        )

        self.assertEqual(
            with_sector.status_code, status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            with_area.status_code, status.HTTP_400_BAD_REQUEST,
        )
        self.assertFalse(
            Department.objects.filter(church=self.church).exclude(
                pk=self.media.pk,
            ).exists(),
        )

    def test_mesmo_nome_em_outra_igreja_e_permitido(self):
        other_secretaria = make_user_with_membership(
            'secretaria.outra.cadastro@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.client.force_authenticate(other_secretaria)

        response = self.client.post(
            DEPARTMENTS_URL, {'name': 'Mídia'}, format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            Department.objects.get(pk=response.data['id']).church_id,
            self.other_church.id,
        )

    def test_gestao_da_igreja_cria_departamento(self):
        self.client.force_authenticate(self.admin)
        admin_response = self.client.post(
            DEPARTMENTS_URL, {'name': 'Admin Fictício'}, format='json',
        )
        self.client.force_authenticate(self.pastor)
        pastor_response = self.client.post(
            DEPARTMENTS_URL, {'name': 'Pastor Fictício'}, format='json',
        )
        self.client.force_authenticate(self.secretaria)
        secretaria_response = self.client.post(
            DEPARTMENTS_URL, {'name': 'Secretaria Fictícia'}, format='json',
        )
        self.client.force_authenticate(self.admin_tecnico)
        tecnico_response = self.client.post(
            DEPARTMENTS_URL, {'name': 'Técnico Fictício'}, format='json',
        )

        for response in (
            admin_response, pastor_response, secretaria_response,
            tecnico_response,
        ):
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_lideranca_e_voluntario_recebem_403_auditado(self):
        for user in (self.media_leader, self.volunteer):
            self.client.force_authenticate(user)
            response = self.client.post(
                DEPARTMENTS_URL, {'name': 'Não permitido'}, format='json',
            )
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                response.data['code'], 'scheduling.scope_denied',
            )
            event = AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=user,
            ).latest('id')
            self.assertEqual(event.result, AuditEvent.Result.DENIED)
            self.assertEqual(event.church_id, self.church.id)
        self.assertFalse(
            Department.objects.filter(name='Não permitido').exists(),
        )

    def test_sectors_lists_active_sectors_of_active_church(self):
        make_sector(self.church, name='Comunicação', is_active=True)
        make_sector(self.church, name='Inativo', is_active=False)
        make_sector(self.other_church, name='Externo')
        self.client.force_authenticate(self.secretaria)

        response = self.client.get('/api/scheduling/sectors/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [item['name'] for item in result_items(response.data)],
            ['Comunicação'],
        )

    def test_sectors_are_denied_for_leadership_with_audit(self):
        self.client.force_authenticate(self.media_leader)

        response = self.client.get('/api/scheduling/sectors/')

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=self.media_leader,
            ).exists(),
        )


class DepartmentLifecycleTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Ciclo Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Ciclo')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.outside = make_department(self.other_church, name='Externo')
        self.media_leader = make_department_user(
            'lider.ciclo@exemplo.invalid', self.church, self.media,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.ciclo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.pastor = make_user_with_membership(
            'pastor.ciclo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.ciclo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.admin = make_user(
            'admin.ciclo@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.ciclo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.client = APIClient()

    def test_gestao_da_igreja_edita_qualquer_departamento(self):
        for user in (
            self.admin, self.pastor, self.secretaria, self.admin_tecnico,
        ):
            self.client.force_authenticate(user)
            response = self.client.patch(
                f'{DEPARTMENTS_URL}{self.worship.id}/',
                {'planning_period': 'WEEK'},
                format='json',
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_lideranca_edita_somente_o_proprio_departamento(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.worship.id}/',
            {'planning_period': 'WEEK'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.worship.refresh_from_db()
        self.assertEqual(self.worship.planning_period, 'FORTNIGHT')

    def test_renomear_para_nome_existente_case_insensitive_e_recusado(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.media.id}/',
            {'name': 'LOUVOR'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.media.refresh_from_db()
        self.assertEqual(self.media.name, 'Mídia')

    def test_desativar_mantem_listado_como_inativo_e_reativa(self):
        self.client.force_authenticate(self.secretaria)

        deactivate = self.client.delete(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertEqual(
            deactivate.status_code, status.HTTP_204_NO_CONTENT,
        )
        self.media.refresh_from_db()
        self.assertFalse(self.media.is_active)
        self.assertIsNone(self.media.deleted_at)
        listing = self.client.get(DEPARTMENTS_URL)
        rows = {
            item['id']: item for item in result_items(listing.data)
        }
        self.assertIn(self.media.id, rows)
        self.assertFalse(rows[self.media.id]['active'])

        reactivate = self.client.patch(
            f'{DEPARTMENTS_URL}{self.media.id}/',
            {'is_active': True},
            format='json',
        )
        self.assertEqual(reactivate.status_code, status.HTTP_200_OK)
        self.media.refresh_from_db()
        self.assertTrue(self.media.is_active)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
                entity_type=AuditEvent.EntityType.DEPARTMENT,
                entity_id=self.media.id,
                actor=self.secretaria,
            ).exists(),
        )

    def test_lider_nao_desativa_departamento(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.delete(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.media.refresh_from_db()
        self.assertTrue(self.media.is_active)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=self.media_leader,
            ).exists(),
        )

    def test_lider_nao_altera_is_active(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.media.id}/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.media.refresh_from_db()
        self.assertTrue(self.media.is_active)

    def test_excluir_definitivamente_ativo_e_recusado(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.delete(
            f'{DEPARTMENTS_URL}{self.media.id}/?permanent=true',
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.department_must_be_inactive',
        )
        self.media.refresh_from_db()
        self.assertIsNone(self.media.deleted_at)

    def test_excluir_definitivamente_inativo_limpa_estrutura_e_libera_nome(self):
        team = make_team(self.media, name='Câmera')
        make_function(self.media, name='Fotografia', team=team)
        make_collaborator(self.media, manual_name='Pessoa Fictícia')
        activity = make_activity(self.church, title='Culto Fictício')
        ActivityDepartment.objects.create(
            activity=activity, department=self.media,
        )
        self.media.is_active = False
        self.media.save(update_fields=['is_active', 'updated_at'])
        self.client.force_authenticate(self.secretaria)

        response = self.client.delete(
            f'{DEPARTMENTS_URL}{self.media.id}/?permanent=true',
        )

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.media.refresh_from_db()
        self.assertIsNotNone(self.media.deleted_at)
        self.assertFalse(self.media.is_active)
        self.assertFalse(Team.objects.filter(pk=team.id).exists())
        self.assertFalse(
            DepartmentFunction.objects.filter(department_id=self.media.id).exists(),
        )
        self.assertFalse(
            Collaborator.objects.filter(department_id=self.media.id).exists(),
        )
        self.assertFalse(
            DepartmentRole.objects.filter(department_id=self.media.id).exists(),
        )
        self.assertFalse(
            ActivityDepartment.objects.filter(department_id=self.media.id).exists(),
        )
        listing = self.client.get(DEPARTMENTS_URL)
        self.assertNotIn(
            self.media.id,
            [item['id'] for item in result_items(listing.data)],
        )
        detail = self.client.get(f'{DEPARTMENTS_URL}{self.media.id}/')
        self.assertEqual(detail.status_code, status.HTTP_403_FORBIDDEN)

        # O nome pode ser reutilizado em um novo departamento.
        recreate = self.client.post(
            DEPARTMENTS_URL, {'name': 'Mídia'}, format='json',
        )
        self.assertEqual(recreate.status_code, status.HTTP_201_CREATED)
        self.assertNotEqual(recreate.data['id'], self.media.id)

        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=self.media.id,
            actor=self.secretaria,
        ).latest('id')
        self.assertEqual(
            event.metadata.get('reason_code'),
            'department_deleted_permanently',
        )
        self.assertNotIn('Pessoa Fictícia', str(event.metadata))

    def test_lideranca_e_voluntario_nao_excluem_nem_desativam(self):
        for user in (self.media_leader, self.volunteer):
            self.client.force_authenticate(user)
            response = self.client.delete(
                f'{DEPARTMENTS_URL}{self.media.id}/',
            )
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN,
            )
        self.media.is_active = False
        self.media.save(update_fields=['is_active', 'updated_at'])
        self.client.force_authenticate(self.volunteer)
        permanent = self.client.delete(
            f'{DEPARTMENTS_URL}{self.media.id}/?permanent=true',
        )
        self.assertEqual(permanent.status_code, status.HTTP_403_FORBIDDEN)
        self.media.refresh_from_db()
        self.assertIsNone(self.media.deleted_at)

    def test_nao_permite_desativar_departamento_de_outra_igreja(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.delete(
            f'{DEPARTMENTS_URL}{self.outside.id}/',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.outside.refresh_from_db()
        self.assertTrue(self.outside.is_active)

    def test_gestao_da_igreja_gerencia_estrutura_de_qualquer_departamento(self):
        self.client.force_authenticate(self.secretaria)
        team = self.client.post(
            '/api/scheduling/teams/',
            {'department': self.worship.id, 'name': 'Banda'},
            format='json',
        )
        function = self.client.post(
            '/api/scheduling/functions/',
            {
                'department': self.worship.id,
                'team': team.data['id'],
                'name': 'Violão',
            },
            format='json',
        )
        collaborator = self.client.post(
            f'{DEPARTMENTS_URL}{self.worship.id}/collaborators/',
            {'manual_name': 'Pessoa Fictícia'},
            format='json',
        )
        self.assertEqual(team.status_code, status.HTTP_201_CREATED)
        self.assertEqual(function.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            collaborator.status_code, status.HTTP_201_CREATED,
        )
