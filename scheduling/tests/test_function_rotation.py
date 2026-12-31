"""Testes da configuração de funções para o culto e do rodízio (FR-118)."""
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
    Activity,
    ActivityDepartment,
    ActivityPosition,
    CollaboratorFunction,
    Participation,
    ScaleSection,
    TeamRole,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_participation,
    make_scale,
    make_scheduling_church,
    make_team,
)

FUNCTIONS_URL = '/api/scheduling/functions/'
COLLABORATORS_URL = '/api/scheduling/collaborators/'


def rotation_url(activity):
    return f'/api/scheduling/activities/{activity.id}/rotation-suggestions/'


class FunctionRotationConfigTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Rodízio Config Fictícia')
        self.worship = make_department(self.church, name='Louvor')
        self.media = make_department(self.church, name='Mídia')
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.leader = make_department_user(
            'lider.rodizio.config@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança Louvor Config',
        )
        self.team_leader = make_user(
            'lider.grupo.rodizio@exemplo.invalid',
            name='Liderança Siloé Config',
            church=self.church,
        )
        add_membership(
            self.team_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.siloe, user=self.team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.vocal_siloe = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        self.vocal_aguias = make_function(
            self.worship, name='Vocal', team=self.aguias,
        )
        self.loose = make_function(self.worship, name='Recepção')
        self.client = APIClient()

    def test_padroes_da_configuracao_de_rodizio(self):
        function = make_function(self.media, name='Fotografia')
        self.assertFalse(function.used_in_activities)
        self.assertEqual(function.default_required_count, 1)
        self.assertTrue(function.rotation_enabled)

        member = make_member(self.church, name='Pessoa Fictícia Padrões')
        collaborator = make_collaborator(self.media, member=member)
        link = CollaboratorFunction.objects.create(
            collaborator=collaborator, function=function,
        )
        link.refresh_from_db()
        self.assertTrue(link.in_rotation)

    def test_criar_funcao_com_configuracao_e_padroes(self):
        self.client.force_authenticate(self.leader)
        configured = self.client.post(
            FUNCTIONS_URL,
            {
                'department': self.worship.id,
                'name': 'Backing Vocal',
                'used_in_activities': True,
                'default_required_count': 3,
                'rotation_enabled': False,
            },
            format='json',
        )
        self.assertEqual(configured.status_code, status.HTTP_201_CREATED)
        self.assertTrue(configured.data['used_in_activities'])
        self.assertEqual(configured.data['default_required_count'], 3)
        self.assertFalse(configured.data['rotation_enabled'])

        defaulted = self.client.post(
            FUNCTIONS_URL,
            {
                'department': self.worship.id,
                'name': 'Teclado',
            },
            format='json',
        )
        self.assertEqual(defaulted.status_code, status.HTTP_201_CREATED)
        self.assertFalse(defaulted.data['used_in_activities'])
        self.assertEqual(defaulted.data['default_required_count'], 1)
        self.assertTrue(defaulted.data['rotation_enabled'])

    def test_lider_configura_funcao_e_detalhe_expoe_os_campos(self):
        member = make_member(self.church, name='Pessoa Fictícia Config')
        collaborator = make_collaborator(
            self.worship, member=member, team=self.siloe,
        )
        CollaboratorFunction.objects.create(
            collaborator=collaborator,
            function=self.vocal_siloe,
            in_rotation=False,
        )
        self.client.force_authenticate(self.leader)
        response = self.client.patch(
            f'{FUNCTIONS_URL}{self.vocal_siloe.id}/',
            {
                'used_in_activities': True,
                'default_required_count': 2,
                'rotation_enabled': False,
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['used_in_activities'])
        self.assertEqual(response.data['default_required_count'], 2)
        self.assertFalse(response.data['rotation_enabled'])
        self.vocal_siloe.refresh_from_db()
        self.assertEqual(self.vocal_siloe.default_required_count, 2)

        detail = self.client.get(
            f'/api/scheduling/departments/{self.worship.id}/',
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        functions = {
            item['id']: item for item in detail.data['functions']
        }
        row = functions[self.vocal_siloe.id]
        self.assertTrue(row['used_in_activities'])
        self.assertEqual(row['default_required_count'], 2)
        self.assertFalse(row['rotation_enabled'])
        people = {
            item['id']: item for item in detail.data['collaborators']
        }
        link = next(
            item for item in people[collaborator.id]['functions']
            if item['function'] == self.vocal_siloe.id
        )
        self.assertFalse(link['in_rotation'])

    def test_contagem_padrao_invalida_e_recusada(self):
        self.client.force_authenticate(self.leader)
        self.client.patch(
            f'{FUNCTIONS_URL}{self.vocal_siloe.id}/',
            {'used_in_activities': True},
            format='json',
        )
        for invalid in (0, -1, 100):
            response = self.client.patch(
                f'{FUNCTIONS_URL}{self.vocal_siloe.id}/',
                {'default_required_count': invalid},
                format='json',
            )
            self.assertEqual(
                response.status_code,
                status.HTTP_400_BAD_REQUEST,
                f'{invalid} deveria ser recusado',
            )
        self.vocal_siloe.refresh_from_db()
        self.assertEqual(self.vocal_siloe.default_required_count, 1)

        created = self.client.post(
            FUNCTIONS_URL,
            {
                'department': self.worship.id,
                'name': 'Teclado',
                'default_required_count': 0,
            },
            format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_400_BAD_REQUEST)

    def test_lider_de_grupo_configura_so_a_funcao_do_proprio_grupo(self):
        self.client.force_authenticate(self.team_leader)
        own = self.client.patch(
            f'{FUNCTIONS_URL}{self.vocal_siloe.id}/',
            {'used_in_activities': True, 'default_required_count': 3},
            format='json',
        )
        self.assertEqual(own.status_code, status.HTTP_200_OK)
        self.vocal_siloe.refresh_from_db()
        self.assertEqual(self.vocal_siloe.default_required_count, 3)

        other = self.client.patch(
            f'{FUNCTIONS_URL}{self.vocal_aguias.id}/',
            {'used_in_activities': True},
            format='json',
        )
        self.assertEqual(other.status_code, status.HTTP_403_FORBIDDEN)
        self.vocal_aguias.refresh_from_db()
        self.assertFalse(self.vocal_aguias.used_in_activities)

        loose = self.client.patch(
            f'{FUNCTIONS_URL}{self.loose.id}/',
            {'used_in_activities': True},
            format='json',
        )
        self.assertEqual(loose.status_code, status.HTTP_403_FORBIDDEN)

    def test_colaborador_grava_in_rotation_e_preserva_quando_omitido(self):
        member = make_member(self.church, name='Pessoa Fictícia Vocal')
        collaborator = make_collaborator(
            self.worship, member=member, team=self.siloe,
        )
        link = CollaboratorFunction.objects.create(
            collaborator=collaborator,
            function=self.vocal_siloe,
            is_primary=True,
        )
        self.client.force_authenticate(self.leader)

        turned_off = self.client.patch(
            f'{COLLABORATORS_URL}{collaborator.id}/',
            {
                'functions': [{
                    'function': self.vocal_siloe.id,
                    'is_primary': True,
                    'in_rotation': False,
                }],
            },
            format='json',
        )
        self.assertEqual(turned_off.status_code, status.HTTP_200_OK)
        self.assertFalse(turned_off.data['functions'][0]['in_rotation'])
        link.refresh_from_db()
        self.assertFalse(link.in_rotation)

        omitted = self.client.patch(
            f'{COLLABORATORS_URL}{collaborator.id}/',
            {
                'functions': [{
                    'function': self.vocal_siloe.id,
                    'is_primary': True,
                }],
            },
            format='json',
        )
        self.assertEqual(omitted.status_code, status.HTTP_200_OK)
        link.refresh_from_db()
        self.assertFalse(link.in_rotation)

        turned_on = self.client.patch(
            f'{COLLABORATORS_URL}{collaborator.id}/',
            {
                'functions': [
                    {
                        'function': self.vocal_siloe.id,
                        'is_primary': True,
                        'in_rotation': True,
                    },
                    {
                        'function': self.loose.id,
                        'is_primary': False,
                    },
                ],
            },
            format='json',
        )
        self.assertEqual(turned_on.status_code, status.HTTP_200_OK)
        link.refresh_from_db()
        self.assertTrue(link.in_rotation)
        new_link = CollaboratorFunction.objects.get(
            collaborator=collaborator, function=self.loose,
        )
        self.assertTrue(new_link.in_rotation)


class RotationSuggestionsEndpointTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Rodízio Sugestões')
        self.worship = make_department(self.church, name='Louvor')
        self.media = make_department(self.church, name='Mídia')
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.leader = make_department_user(
            'lider.rodizio@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança Louvor Rodízio',
        )
        self.media_leader = make_department_user(
            'lider.media.rodizio@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Mídia Rodízio',
        )
        self.team_leader = make_user(
            'lider.siloe.rodizio@exemplo.invalid',
            name='Liderança Siloé Rodízio',
            church=self.church,
        )
        add_membership(
            self.team_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.siloe, user=self.team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.rodizio@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.rodizio@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.vocal = make_function(
            self.worship,
            name='Vocal',
            team=self.siloe,
            used_in_activities=True,
            default_required_count=2,
        )
        self.backing = make_function(
            self.worship,
            name='Backing',
            team=self.siloe,
            used_in_activities=True,
            default_required_count=1,
        )
        self.vocal_aguias = make_function(
            self.worship, name='Vocal', team=self.aguias,
        )
        self.photography = make_function(self.media, name='Fotografia')
        self.activity = make_activity(
            self.church,
            title='Culto Rodízio Fictício',
            occurrence_date=date(2026, 12, 20),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.client = APIClient()
        self._counter = 0

    def _collaborator(
        self,
        name,
        *,
        department=None,
        team=None,
        active=True,
        member=None,
    ):
        self._counter += 1
        if member is None:
            member = make_member(self.church, name=f'{name} {self._counter}')
        return make_collaborator(
            department or self.worship,
            member=member,
            team=team,
            is_active=active,
        )

    def _link(
        self, collaborator, function, *, in_rotation=True, active=True,
    ):
        return CollaboratorFunction.objects.create(
            collaborator=collaborator,
            function=function,
            in_rotation=in_rotation,
            is_active=active,
        )

    def _serve(
        self,
        collaborator,
        function,
        occurrence_date,
        *,
        status=Participation.Status.PENDING,
        activity_status=Activity.Status.ACTIVE,
    ):
        activity = make_activity(
            self.church,
            occurrence_date=occurrence_date,
            title='Atividade Histórico Fictícia',
            start_time=time(9, 0),
            end_time=time(10, 0),
            status=activity_status,
        )
        scale = make_scale(activity)
        section = ScaleSection.objects.create(
            scale=scale, department=function.department,
        )
        position = ActivityPosition.objects.create(
            activity=activity,
            department=function.department,
            function=function,
            required_count=1,
        )
        return make_participation(
            scale, section, position, collaborator, status=status,
        )

    def _other_participation(
        self,
        collaborator,
        *,
        day,
        start,
        end,
        activity_status=Activity.Status.ACTIVE,
        status=Participation.Status.PENDING,
    ):
        activity = make_activity(
            self.church,
            occurrence_date=day,
            title='Outra Atividade Fictícia',
            start_time=start,
            end_time=end,
            status=activity_status,
        )
        scale = make_scale(activity)
        section = ScaleSection.objects.create(
            scale=scale, department=self.worship,
        )
        position = ActivityPosition.objects.create(
            activity=activity,
            department=self.worship,
            function=self.backing,
            required_count=1,
        )
        return make_participation(
            scale, section, position, collaborator, status=status,
        )

    def _target_participation(
        self,
        collaborator,
        *,
        status=Participation.Status.PENDING,
    ):
        scale = self.__dict__.get('_target_scale')
        if scale is None:
            scale = make_scale(self.activity)
            section = ScaleSection.objects.create(
                scale=scale, department=self.worship,
            )
            position = ActivityPosition.objects.create(
                activity=self.activity,
                department=self.worship,
                function=self.vocal,
                required_count=5,
            )
            self._target_scale = scale
            self._target_section = section
            self._target_position = position
        return make_participation(
            self._target_scale,
            self._target_section,
            self._target_position,
            collaborator,
            status=status,
        )

    def _post(self, items, *, user=None, department=None):
        self.client.force_authenticate(user or self.leader)
        return self.client.post(
            rotation_url(self.activity),
            {
                'department': (department or self.worship).id,
                'items': items,
            },
            format='json',
        )

    def _ids(self, response, index=0):
        return [
            row['collaborator_id']
            for row in response.data['items'][index]['suggested']
        ]

    def test_sugestao_ordena_nunca_escalados_depois_mais_antigo_e_desempate(self):
        never_one = self._collaborator('Nunca Um')
        self._link(never_one, self.vocal)
        never_two = self._collaborator('Nunca Dois')
        self._link(never_two, self.vocal)
        september = self._collaborator('Setembro')
        self._link(september, self.vocal)
        self._serve(september, self.vocal, date(2026, 9, 1))
        october_first = self._collaborator('Outubro Um')
        self._link(october_first, self.vocal)
        self._serve(october_first, self.vocal, date(2026, 10, 1))
        october_second = self._collaborator('Outubro Dois')
        self._link(october_second, self.vocal)
        self._serve(october_second, self.vocal, date(2026, 10, 1))
        october_double = self._collaborator('Outubro Duas Vezes')
        self._link(october_double, self.vocal)
        self._serve(october_double, self.vocal, date(2026, 8, 1))
        self._serve(october_double, self.vocal, date(2026, 10, 1))

        response = self._post([{'function': self.vocal.id, 'count': 10}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            self._ids(response),
            [
                never_one.id,
                never_two.id,
                september.id,
                october_first.id,
                october_second.id,
                october_double.id,
            ],
        )

    def test_historico_ignora_canceladas_outros_estados_e_outra_funcao(self):
        absent = self._collaborator('Ausente')
        self._link(absent, self.vocal)
        self._serve(
            absent, self.vocal, date(2026, 11, 1),
            status=Participation.Status.ABSENCE_NOTICED,
        )
        declined = self._collaborator('Recusada')
        self._link(declined, self.vocal)
        self._serve(
            declined, self.vocal, date(2026, 11, 1),
            status=Participation.Status.DECLINED,
        )
        substituted = self._collaborator('Substituída')
        self._link(substituted, self.vocal)
        self._serve(
            substituted, self.vocal, date(2026, 11, 1),
            status=Participation.Status.SUBSTITUTED,
        )
        cancelled = self._collaborator('Cancelada')
        self._link(cancelled, self.vocal)
        self._serve(
            cancelled, self.vocal, date(2026, 11, 1),
            status=Participation.Status.CONFIRMED,
            activity_status=Activity.Status.CANCELLED,
        )
        other_function = self._collaborator('Outra Função')
        self._link(other_function, self.vocal)
        self._link(other_function, self.backing)
        self._serve(
            other_function, self.backing, date(2026, 11, 1),
            status=Participation.Status.CONFIRMED,
        )
        served = self._collaborator('Serviu')
        self._link(served, self.vocal)
        self._serve(
            served, self.vocal, date(2026, 11, 1),
            status=Participation.Status.CONFIRMED,
        )

        response = self._post([{'function': self.vocal.id, 'count': 10}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            self._ids(response),
            [
                absent.id,
                declined.id,
                substituted.id,
                cancelled.id,
                other_function.id,
                served.id,
            ],
        )

    def test_exclui_inativos_vinculos_desativados_e_fora_do_rodizio(self):
        eligible = self._collaborator('Elegível', team=self.siloe)
        self._link(eligible, self.vocal)
        inactive_collaborator = self._collaborator('Inativa', active=False)
        self._link(inactive_collaborator, self.vocal)
        inactive_link = self._collaborator('Vínculo Inativo')
        self._link(inactive_link, self.vocal, active=False)
        outside_rotation = self._collaborator('Fora do Rodízio')
        self._link(outside_rotation, self.vocal, in_rotation=False)
        self._collaborator('Sem Vínculo')

        response = self._post([{'function': self.vocal.id, 'count': 10}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), [eligible.id])

    def test_funcao_com_rodizio_desligado_nao_sugere(self):
        eligible = self._collaborator('Elegível')
        self._link(eligible, self.vocal)
        self.vocal.rotation_enabled = False
        self.vocal.save(update_fields=['rotation_enabled'])

        response = self._post([{'function': self.vocal.id, 'count': 10}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        item = response.data['items'][0]
        self.assertFalse(item['rotation_enabled'])
        self.assertEqual(item['suggested'], [])

    def test_exclui_quem_ja_esta_na_atividade_em_qualquer_estado(self):
        eligible = self._collaborator('Livre')
        self._link(eligible, self.vocal)
        confirmed = self._collaborator('Confirmada')
        self._link(confirmed, self.vocal)
        self._target_participation(
            confirmed, status=Participation.Status.CONFIRMED,
        )
        absent = self._collaborator('Ausente')
        self._link(absent, self.vocal)
        self._target_participation(
            absent, status=Participation.Status.ABSENCE_NOTICED,
        )

        response = self._post([{'function': self.vocal.id, 'count': 10}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), [eligible.id])

    def test_exclui_rascunho_por_colaborador_e_por_membro_de_outro_departamento(self):
        in_draft = self._collaborator('No Rascunho')
        self._link(in_draft, self.vocal)
        other_department = self._collaborator('Outro Departamento')
        self._link(other_department, self.vocal)
        media_collaborator = self._collaborator(
            'No Rascunho Mídia',
            department=self.media,
            member=other_department.member,
        )
        free = self._collaborator('Livre')
        self._link(free, self.vocal)

        response = self._post([{
            'function': self.vocal.id,
            'count': 10,
            'exclude_collaborator_ids': [
                in_draft.id, media_collaborator.id,
            ],
        }])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), [free.id])

    def test_exclui_conflito_de_horario_na_mesma_data(self):
        conflict = self._collaborator('Conflito')
        self._link(conflict, self.vocal)
        self._other_participation(
            conflict,
            day=date(2026, 12, 20),
            start=time(19, 30),
            end=time(21, 0),
        )
        early = self._collaborator('Manhã')
        self._link(early, self.vocal)
        self._other_participation(
            early,
            day=date(2026, 12, 20),
            start=time(8, 0),
            end=time(9, 0),
        )
        other_day = self._collaborator('Outro Dia')
        self._link(other_day, self.vocal)
        self._other_participation(
            other_day,
            day=date(2026, 12, 21),
            start=time(19, 30),
            end=time(21, 0),
        )
        cancelled = self._collaborator('Cancelada')
        self._link(cancelled, self.vocal)
        self._other_participation(
            cancelled,
            day=date(2026, 12, 20),
            start=time(19, 30),
            end=time(21, 0),
            activity_status=Activity.Status.CANCELLED,
        )

        response = self._post([{'function': self.vocal.id, 'count': 10}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            self._ids(response),
            [early.id, other_day.id, cancelled.id],
        )

    def test_count_maior_que_candidatos_devolve_os_disponiveis(self):
        first = self._collaborator('Primeira')
        self._link(first, self.vocal)
        second = self._collaborator('Segunda')
        self._link(second, self.vocal)

        response = self._post([{'function': self.vocal.id, 'count': 5}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), [first.id, second.id])

    def test_itens_em_ordem_excluem_quem_ja_foi_sugerido(self):
        first = self._collaborator('Primeira')
        self._link(first, self.vocal)
        self._link(first, self.backing)
        second = self._collaborator('Segunda')
        self._link(second, self.vocal)
        self._link(second, self.backing)
        third = self._collaborator('Terceira')
        self._link(third, self.backing)

        response = self._post([
            {'function': self.vocal.id, 'count': 1},
            {'function': self.backing.id, 'count': 2},
        ])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response, 0), [first.id])
        self.assertEqual(self._ids(response, 1), [second.id, third.id])

    def test_lider_de_grupo_recebe_so_pessoas_do_proprio_grupo(self):
        from_team = self._collaborator('Do Siloé', team=self.siloe)
        self._link(from_team, self.vocal)
        other_team = self._collaborator('Da Águia', team=self.aguias)
        self._link(other_team, self.vocal)

        response = self._post(
            [{'function': self.vocal.id, 'count': 10}],
            user=self.team_leader,
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), [from_team.id])

    def test_lider_de_grupo_nao_consulta_funcao_de_outro_grupo(self):
        self.client.force_authenticate(self.team_leader)
        response = self.client.post(
            rotation_url(self.activity),
            {
                'department': self.worship.id,
                'items': [{'function': self.vocal_aguias.id, 'count': 1}],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=self.team_leader,
                result=AuditEvent.Result.DENIED,
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=self.activity.id,
            ).exists(),
        )

    def test_sem_permissao_recebe_403_auditado_e_gestao_consulta(self):
        candidate = self._collaborator('Pessoa Fictícia Escopo')
        self._link(candidate, self.vocal)

        for user in (self.volunteer, self.media_leader):
            response = self._post(
                [{'function': self.vocal.id, 'count': 1}], user=user,
            )
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
            self.assertTrue(
                AuditEvent.objects.filter(
                    action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                    actor=user,
                    result=AuditEvent.Result.DENIED,
                    entity_type=AuditEvent.EntityType.ACTIVITY,
                    entity_id=self.activity.id,
                ).exists(),
            )

        allowed = self._post(
            [{'function': self.vocal.id, 'count': 1}],
            user=self.secretaria,
        )
        self.assertEqual(allowed.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(allowed), [candidate.id])

    def test_atividade_realizada_retorna_409(self):
        occurred = make_activity(
            self.church,
            title='Culto Já Realizado Fictício',
            occurrence_date=date(2026, 11, 1),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        ActivityDepartment.objects.create(
            activity=occurred, department=self.worship,
        )
        self.client.force_authenticate(self.leader)
        response = self.client.post(
            rotation_url(occurred),
            {
                'department': self.worship.id,
                'items': [{'function': self.vocal.id, 'count': 1}],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.activity_already_occurred',
        )

    def test_funcao_de_outro_departamento_e_payload_invalido_recusados(self):
        out_of_department = self._post([{
            'function': self.photography.id, 'count': 1,
        }])
        self.assertEqual(
            out_of_department.status_code, status.HTTP_400_BAD_REQUEST,
        )
        zero = self._post([{'function': self.vocal.id, 'count': 0}])
        self.assertEqual(zero.status_code, status.HTTP_400_BAD_REQUEST)
        huge = self._post([{'function': self.vocal.id, 'count': 100}])
        self.assertEqual(huge.status_code, status.HTTP_400_BAD_REQUEST)
        self.client.force_authenticate(self.leader)
        missing = self.client.post(
            rotation_url(self.activity),
            {'items': [{'function': self.vocal.id, 'count': 1}]},
            format='json',
        )
        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)

    def test_resposta_e_minima_e_calculo_nao_gera_auditoria(self):
        candidate = self._collaborator('Pessoa Fictícia Mínima')
        self._link(candidate, self.vocal)
        before = AuditEvent.objects.filter(
            action__startswith='SCHEDULE_',
        ).count()

        response = self._post([{'function': self.vocal.id, 'count': 1}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        row = response.data['items'][0]['suggested'][0]
        self.assertEqual(set(row.keys()), {'collaborator_id', 'name'})
        self.assertEqual(row['collaborator_id'], candidate.id)
        self.assertEqual(row['name'], candidate.member.name)
        self.assertEqual(
            AuditEvent.objects.filter(
                action__startswith='SCHEDULE_',
            ).count(),
            before,
        )
