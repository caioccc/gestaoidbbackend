"""Testes da API de departamentos, equipes, funções e colaboradores (US2).

TDD: estes testes descrevem o contrato da US2 antes da implementação.
"""
from accounts.factories import make_member, make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership, Member, MinistryArea

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from scheduling.models import (
    Collaborator,
    CollaboratorFunction,
    DepartmentFunction,
    Team,
)
from scheduling.tests.factories import (
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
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
        make_collaborator(
            self.media,
            manual_name='Visitante Fictício',
            manual_phone='+55 83 90000-0000',
        )
        self.client.force_authenticate(self.secretaria)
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

    def test_secretaria_sem_escopo_nao_edita_departamento(self):
        self.client.force_authenticate(self.secretaria)
        response = self.client.patch(
            f'{DEPARTMENTS_URL}{self.media.id}/',
            {'name': 'Outro nome'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.media.refresh_from_db()
        self.assertEqual(self.media.name, 'Mídia')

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
