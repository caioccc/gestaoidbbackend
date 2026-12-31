"""Testes da US3 — confirmação e ausência pela liderança (T082).

Cobre:
- "Minhas escalas" somente leitura, sem `can_respond` e sem autoatendimento;
- `confirm-on-behalf/` idempotente, com `undo` e auditoria;
- registro de ausência pela liderança (pessoa e sem conta) com comprovante;
- `POST /participations/<id>/confirm/` removido e `SCHEDULE_CONFIRMED` sem
  novas emissões (mantido no enum como histórico);
- permissões: gestão de grupo/departamento no próprio escopo, coordenação da
  atividade, ADMIN, Secretaria, Admin Técnico e Pastor confirmam;
  liderança de outro grupo/departamento e voluntário recebem 403;
- departamento com confirmação desligada não gera pendência.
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
    AbsenceNotice,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
    TeamRole,
)
from scheduling.permissions import (
    can_manage_group_assignment,
    can_manage_participation,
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

PARTICIPATIONS_URL = '/api/scheduling/participations/'
GROUP_ASSIGNMENTS_URL = '/api/scheduling/group-assignments/'
OVERVIEW_URL = '/api/scheduling/overview/'
ACTIVITIES_URL = '/api/scheduling/activities/'
MONTH = '2026-12'


class ParticipationLeadershipTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Participação US3')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.missions = make_department(self.church, name='Missões')
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')

        self.media_leader = make_department_user(
            'lider.media.us3@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança da Mídia Fictícia',
        )
        self.worship_leader = make_department_user(
            'lider.louvor.us3@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança do Louvor Fictícia',
        )
        self.missions_leader = make_department_user(
            'lider.missoes.us3@exemplo.invalid',
            self.church,
            self.missions,
            name='Coordenação da Atividade Fictícia',
        )
        self.team_leader = make_user(
            'lider.siloe.us3@exemplo.invalid',
            name='Liderança do Siloé Fictícia',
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
            'secretaria.us3@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Fictícia',
        )
        self.admin = make_user(
            'admin.us3@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )

        self.volunteer_user = make_user_with_membership(
            'voluntario.us3@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária Fictícia',
        )
        self.volunteer_member = make_member(
            self.church,
            name='Pessoa Voluntária Fictícia',
            user=self.volunteer_user,
        )
        self.volunteer_collab = make_collaborator(
            self.media, member=self.volunteer_member, team=None,
        )
        self.manual_collab = make_collaborator(
            self.media, manual_name='Pessoa Sem Conta Fictícia',
        )
        self.worship_member = make_member(
            self.church, name='Pessoa do Louvor Fictícia',
        )
        self.worship_collab = make_collaborator(
            self.worship, member=self.worship_member, team=self.aguias,
        )

        self.activity = make_activity(
            self.church,
            title='Culto da Noite US3 Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            department=self.missions,
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        self.media_section = ScaleSection.objects.create(
            scale=self.scale, department=self.media,
        )
        self.worship_section = ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.media_function = make_function(self.media, name='Fotografia')
        self.media_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.media_function,
            required_count=2,
        )
        self.worship_function = make_function(
            self.worship, name='Vocal', team=self.aguias,
        )
        self.worship_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=self.worship_function,
            team=self.aguias,
            required_count=1,
        )
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=self.volunteer_collab,
        )
        self.manual_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=self.manual_collab,
        )
        self.worship_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            position=self.worship_position,
            collaborator=self.worship_collab,
        )
        self.group_assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=self.siloe,
        )
        self.client = APIClient()

    def _confirm(self, participation, user, data=None):
        self.client.force_authenticate(user)
        return self.client.post(
            f'{PARTICIPATIONS_URL}{participation.id}/confirm-on-behalf/',
            data or {},
            format='json',
        )

    def _absence(self, participation, user, data=None):
        self.client.force_authenticate(user)
        return self.client.post(
            f'{PARTICIPATIONS_URL}{participation.id}/absence/',
            data or {},
            format='json',
        )

    # ------------------------------------------------------------------ #
    # Minhas escalas / autoatendimento removido
    # ------------------------------------------------------------------ #
    def test_minha_escala_e_somente_leitura_sem_can_respond(self):
        self.client.force_authenticate(self.volunteer_user)
        response = self.client.get('/api/scheduling/my-schedule/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        item = response.data[0]
        self.assertEqual(item['participation'], self.participation.id)
        self.assertEqual(item['status'], 'PENDING')
        self.assertNotIn('can_respond', item)
        self.assertNotIn('actions', item)
        self.assertNotIn('phone', item)
        self.assertNotIn('reason', item)

    def test_endpoint_de_autoconfirmacao_foi_removido(self):
        self.client.force_authenticate(self.volunteer_user)
        response = self.client.post(
            f'{PARTICIPATIONS_URL}{self.participation.id}/confirm/',
        )
        self.assertIn(
            response.status_code,
            (status.HTTP_404_NOT_FOUND, status.HTTP_405_METHOD_NOT_ALLOWED),
        )
        undo = self.client.post(
            f'{PARTICIPATIONS_URL}{self.participation.id}/confirm/',
            {'undo': True},
            format='json',
        )
        self.assertIn(
            undo.status_code,
            (status.HTTP_404_NOT_FOUND, status.HTTP_405_METHOD_NOT_ALLOWED),
        )
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.PENDING,
        )
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED,
            ).exists(),
        )

    def test_schedule_confirmed_permanece_no_enum_como_historico(self):
        values = dict(AuditEvent.Action.choices)
        self.assertEqual(
            values[AuditEvent.Action.SCHEDULE_CONFIRMED],
            'Presença confirmada',
        )

    # ------------------------------------------------------------------ #
    # Confirmação em nome: idempotência, undo, auditoria
    # ------------------------------------------------------------------ #
    def test_confirmar_em_nome_e_idempotente_e_audita_sempre(self):
        first = self._confirm(self.participation, self.media_leader)
        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data['status'], 'CONFIRMED')
        self.assertEqual(first.data['source'], 'LEADER')
        self.assertEqual(
            first.data['confirmed_by_name'],
            'Liderança da Mídia Fictícia',
        )
        self.participation.refresh_from_db()
        first_confirmed_at = self.participation.confirmed_at
        self.assertEqual(self.participation.source, 'LEADER')
        self.assertEqual(self.participation.confirmed_by, self.media_leader)
        self.assertIsNotNone(first_confirmed_at)

        second = self._confirm(self.participation, self.media_leader)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(second.data['status'], 'CONFIRMED')
        self.assertEqual(second.data['source'], 'LEADER')
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.CONFIRMED,
        )
        self.assertEqual(
            self.participation.confirmed_at, first_confirmed_at,
        )
        events = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            entity_type=AuditEvent.EntityType.PARTICIPATION,
            entity_id=self.participation.id,
        )
        self.assertEqual(events.count(), 2)
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED,
            ).exists(),
        )
        for event in events:
            self.assertEqual(event.actor, self.media_leader)
            self.assertEqual(event.metadata, {'source': 'leader'})
            self.assertNotIn('Pessoa Voluntária', str(event.metadata))

    def test_confirmar_em_nome_atende_pessoa_sem_conta(self):
        response = self._confirm(self.manual_participation, self.media_leader)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], 'CONFIRMED')
        self.assertEqual(response.data['source'], 'LEADER')
        self.manual_participation.refresh_from_db()
        self.assertEqual(
            self.manual_participation.status, Participation.Status.CONFIRMED,
        )
        self.assertEqual(
            self.manual_participation.confirmed_by, self.media_leader,
        )

    def test_desfazer_confirmacao_em_nome_audita_undo(self):
        self._confirm(self.participation, self.media_leader)
        undone = self._confirm(
            self.participation, self.media_leader, {'undo': True},
        )
        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.assertEqual(undone.data['status'], 'PENDING')
        self.assertEqual(undone.data['source'], 'APP')
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.PENDING,
        )
        self.assertIsNone(self.participation.confirmed_by)
        self.assertIsNone(self.participation.confirmed_at)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            entity_id=self.participation.id,
        ).order_by('-id').first()
        self.assertEqual(event.metadata.get('reason_code'), 'undo')

    def test_desfazer_sem_confirmacao_retorna_conflito(self):
        response = self._confirm(
            self.participation, self.media_leader, {'undo': True},
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.participation_not_confirmed',
        )

    def test_confirmacao_em_rascunho_retorna_422(self):
        self.scale.status = Scale.Status.DRAFT
        self.scale.save(update_fields=['status'])
        response = self._confirm(self.participation, self.media_leader)
        self.assertEqual(
            response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(
            response.data['code'], 'scheduling.scale_not_published',
        )

    # ------------------------------------------------------------------ #
    # Permissões
    # ------------------------------------------------------------------ #
    def test_quem_nao_gerencia_a_vaga_recebe_403(self):
        # A vaga é da Mídia: a liderança do Siloé (Louvor) não tem escopo.
        denied_users = (
            self.team_leader,
            self.volunteer_user,
            self.worship_leader,
        )
        for user in denied_users:
            response = self._confirm(self.participation, user)
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN,
                msg=f'{user} deveria receber 403',
            )
            self.assertEqual(
                response.data['code'], 'scheduling.scope_denied',
            )
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.PENDING,
        )
        denied_events = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            entity_type=AuditEvent.EntityType.PARTICIPATION,
            entity_id=self.participation.id,
        )
        self.assertEqual(denied_events.count(), len(denied_users))
        for event in denied_events:
            self.assertEqual(event.result, AuditEvent.Result.DENIED)

    def test_lider_de_grupo_confirma_e_ausenta_o_proprio_grupo(self):
        self.client.force_authenticate(self.team_leader)
        group_confirm = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.group_assignment.id}/confirm/',
        )
        self.assertEqual(group_confirm.status_code, status.HTTP_200_OK)
        self.assertEqual(group_confirm.data['source'], 'LEADER')
        self.group_assignment.refresh_from_db()
        self.assertEqual(
            self.group_assignment.status, GroupAssignment.Status.CONFIRMED,
        )
        self.assertEqual(
            self.group_assignment.confirmed_by, self.team_leader,
        )
        undone = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.group_assignment.id}/confirm/',
            {'undo': True},
            format='json',
        )
        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.group_assignment.refresh_from_db()
        self.assertEqual(
            self.group_assignment.status, GroupAssignment.Status.PENDING,
        )
        group_absence = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.group_assignment.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(group_absence.status_code, status.HTTP_201_CREATED)
        self.group_assignment.refresh_from_db()
        self.assertEqual(
            self.group_assignment.status, GroupAssignment.Status.ABSENCE_NOTICED,
        )
        notice = AbsenceNotice.objects.get(
            group_assignment=self.group_assignment,
        )
        self.assertEqual(notice.requested_by, self.team_leader)

        # Grupo de outro líder no mesmo departamento continua negado.
        other_assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=self.aguias,
        )
        denied = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{other_assignment.id}/confirm/',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        denied_absence = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{other_assignment.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(
            denied_absence.status_code, status.HTTP_403_FORBIDDEN,
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
                actor=self.team_leader,
                entity_type=AuditEvent.EntityType.GROUP_ASSIGNMENT,
                entity_id=self.group_assignment.id,
            ).exists(),
        )

    def test_lider_de_grupo_confirma_e_ausenta_participacao_do_proprio_grupo(self):
        siloe_function = make_function(
            self.worship, name='Vocal Siloé', team=self.siloe,
        )
        siloe_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=siloe_function,
            team=self.siloe,
            required_count=1,
        )
        siloe_member = make_member(
            self.church, name='Pessoa do Siloé Fictícia',
        )
        siloe_collaborator = make_collaborator(
            self.worship, member=siloe_member, team=self.siloe,
        )
        siloe_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            position=siloe_position,
            collaborator=siloe_collaborator,
        )

        response = self._confirm(siloe_participation, self.team_leader)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['source'], 'LEADER')
        self.assertEqual(
            response.data['confirmed_by_name'], self.team_leader.name,
        )
        siloe_participation.refresh_from_db()
        self.assertEqual(
            siloe_participation.status, Participation.Status.CONFIRMED,
        )
        self.assertEqual(
            siloe_participation.confirmed_by, self.team_leader,
        )
        undone = self._confirm(
            siloe_participation, self.team_leader, {'undo': True},
        )
        self.assertEqual(undone.status_code, status.HTTP_200_OK)

        absent = self._absence(siloe_participation, self.team_leader)
        self.assertEqual(absent.status_code, status.HTTP_201_CREATED)
        notice = AbsenceNotice.objects.get(
            participation=siloe_participation,
        )
        self.assertEqual(notice.requested_by, self.team_leader)
        self.assertEqual(notice.owner, self.team_leader)

        # Vaga sem team explícito herda o grupo da função.
        fallback_function = make_function(
            self.worship, name='Ministro Siloé', team=self.siloe,
        )
        fallback_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=fallback_function,
            required_count=1,
        )
        fallback_collaborator = make_collaborator(
            self.worship,
            member=make_member(self.church, name='Pessoa Fallback Siloé'),
            team=self.siloe,
        )
        fallback_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            position=fallback_position,
            collaborator=fallback_collaborator,
        )
        fallback = self._confirm(fallback_participation, self.team_leader)
        self.assertEqual(fallback.status_code, status.HTTP_200_OK)

        # Pessoas de outro grupo ou sem grupo continuam negadas.
        denied = self._confirm(self.worship_participation, self.team_leader)
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        ungrouped_function = make_function(
            self.worship, name='Sem Grupo', team=None,
        )
        ungrouped_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=ungrouped_function,
            required_count=1,
        )
        ungrouped_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            position=ungrouped_position,
            collaborator=make_collaborator(
                self.worship,
                member=make_member(self.church, name='Pessoa Sem Grupo'),
            ),
        )
        ungrouped = self._confirm(
            ungrouped_participation, self.team_leader,
        )
        self.assertEqual(ungrouped.status_code, status.HTTP_403_FORBIDDEN)

    def test_coordenacao_da_atividade_confirma_e_ausenta_outro_departamento(self):
        response = self._confirm(
            self.participation, self.missions_leader,
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['source'], 'LEADER')
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.confirmed_by, self.missions_leader,
        )

        absent = self._absence(
            self.worship_participation, self.missions_leader,
        )
        self.assertEqual(absent.status_code, status.HTTP_201_CREATED)
        self.worship_participation.refresh_from_db()
        self.assertEqual(
            self.worship_participation.status,
            Participation.Status.ABSENCE_NOTICED,
        )

    def test_admin_confirma_e_desfaz(self):
        response = self._confirm(self.participation, self.admin)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['source'], 'LEADER')
        undone = self._confirm(
            self.participation, self.admin, {'undo': True},
        )
        self.assertEqual(undone.status_code, status.HTTP_200_OK)

    def test_permissoes_de_confirmacao_por_papel(self):
        expected = {
            self.media_leader: (True, False),
            self.worship_leader: (False, True),
            self.missions_leader: (True, True),
            # Liderança do Siloé confirma o grupo-unidade do Siloé, mas não
            # uma vaga da Mídia.
            self.team_leader: (False, True),
            self.volunteer_user: (False, False),
            self.secretaria: (True, True),
            self.admin: (True, True),
        }
        for user, (person_ok, group_ok) in expected.items():
            self.assertEqual(
                can_manage_participation(user, self.participation),
                person_ok,
                msg=f'participação para {user}',
            )
            self.assertEqual(
                can_manage_group_assignment(user, self.group_assignment),
                group_ok,
                msg=f'grupo-unidade para {user}',
            )

    def test_detalhe_indica_can_update_status_por_escopo(self):
        self.client.force_authenticate(self.media_leader)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        media_row = next(
            row for row in detail.data['departments']
            if row['id'] == self.media.id
        )
        person = next(
            item for item in media_row['positions'][0]['people']
            if item['participation'] == self.participation.id
        )
        self.assertTrue(person['can_update_status'])

        # Liderança do Siloé confirma o próprio grupo-unidade e não as
        # pessoas do grupo Águia da Paz.
        self.client.force_authenticate(self.team_leader)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        worship_row = next(
            row for row in detail.data['departments']
            if row['id'] == self.worship.id
        )
        group = next(
            item for item in worship_row['group_assignments']
            if item['id'] == self.group_assignment.id
        )
        self.assertTrue(group['can_update_status'])
        worship_person = next(
            item
            for position in worship_row['positions']
            for item in position['people']
            if item['participation'] == self.worship_participation.id
        )
        self.assertFalse(worship_person['can_update_status'])

        self.client.force_authenticate(self.secretaria)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        for row in detail.data['departments']:
            for position in row['positions']:
                for item in position['people']:
                    self.assertTrue(item['can_update_status'])
            for assignment in row.get('group_assignments', []):
                self.assertTrue(assignment['can_update_status'])

    # ------------------------------------------------------------------ #
    # Ausência pela liderança
    # ------------------------------------------------------------------ #
    def test_lideranca_registra_ausencia_com_comprovante_e_auditoria(self):
        response = self._absence(
            self.participation,
            self.media_leader,
            {'reason': 'Compromisso familiar fictício'},
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['status'], 'OPEN')
        self.assertEqual(
            response.data['requested_by_name'],
            'Liderança da Mídia Fictícia',
        )
        self.assertEqual(
            response.data['owner_name'], 'Liderança da Mídia Fictícia',
        )
        self.assertIsNotNone(response.data['created_at'])
        self.assertNotIn('reason_text', response.data)
        self.assertNotIn(
            'Compromisso familiar', str(response.data),
        )
        notice = AbsenceNotice.objects.get(participation=self.participation)
        self.assertEqual(notice.reason_text, 'Compromisso familiar fictício')
        self.assertEqual(notice.reason_visibility, 'DEPARTMENT_PASTOR')
        self.assertEqual(notice.requested_by, self.media_leader)
        self.assertEqual(notice.owner, self.media_leader)
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.ABSENCE_NOTICED,
        )
        event = AuditEvent.objects.get(
            action=AuditEvent.Action.ABSENCE_NOTICED,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=notice.id,
        )
        self.assertEqual(event.actor, self.media_leader)
        self.assertNotIn('Compromisso', str(event.metadata))
        self.assertNotIn('fictício', str(event.metadata))

    def test_ausencia_tem_motivo_opcional(self):
        response = self._absence(self.participation, self.media_leader)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        notice = AbsenceNotice.objects.get(participation=self.participation)
        self.assertEqual(notice.reason_text, '')
        self.assertEqual(notice.owner, self.media_leader)

    def test_ausencia_de_quem_nao_tem_conta_e_de_pessoa_confirmada(self):
        response = self._absence(
            self.manual_participation, self.media_leader,
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self._confirm(self.participation, self.media_leader)
        confirmed_absence = self._absence(
            self.participation, self.media_leader,
        )
        self.assertEqual(confirmed_absence.status_code, status.HTTP_201_CREATED)
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.ABSENCE_NOTICED,
        )

    def test_ausencia_duplicada_retorna_409_e_rascunho_422(self):
        self._absence(self.participation, self.media_leader)
        duplicate = self._absence(self.participation, self.media_leader)
        self.assertEqual(duplicate.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            duplicate.data['code'], 'scheduling.absence_already_open',
        )
        self.scale.status = Scale.Status.DRAFT
        self.scale.save(update_fields=['status'])
        draft = self._absence(self.manual_participation, self.media_leader)
        self.assertEqual(
            draft.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(draft.data['code'], 'scheduling.scale_not_published')

    def test_quem_nao_gerencia_a_vaga_nao_registra_ausencia(self):
        for user in (self.team_leader, self.volunteer_user):
            response = self._absence(self.participation, user)
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN,
                msg=f'{user} deveria receber 403',
            )
        self.assertFalse(
            AbsenceNotice.objects.filter(
                participation=self.participation,
            ).exists(),
        )

    # ------------------------------------------------------------------ #
    # Confirmação desligada no departamento
    # ------------------------------------------------------------------ #
    def test_departamento_sem_confirmacao_nao_gera_pendencia(self):
        self.media.confirmation_required = False
        self.media.save(update_fields=['confirmation_required'])
        # O grupo-unidade do Louvor continua pendente? O Louvor exige
        # confirmação, então o status global ainda fica pendente; conferimos
        # o recorte da Mídia no overview e no detalhe.
        self.client.force_authenticate(self.media_leader)
        overview = self.client.get(OVERVIEW_URL, {'month': MONTH})
        self.assertEqual(overview.status_code, status.HTTP_200_OK)
        activity = next(
            item for item in overview.data['activities']
            if item['id'] == self.activity.id
        )
        media_row = next(
            row for row in activity['departments']
            if row['id'] == self.media.id
        )
        self.assertEqual(media_row['pending_confirmation'], 0)
        self.assertEqual(media_row['status'], 'READY')
        self.assertEqual(media_row['attention_details'], [])
        position = media_row['positions'][0]
        self.assertEqual(position['state'], 'ASSIGNED')
        self.assertEqual(position['state_label'], 'escalada')
        for person in position['people']:
            self.assertEqual(person['display_state'], 'ASSIGNED')

    def test_departamento_sem_confirmacao_sem_outras_pendencias_fica_pronto(self):
        self.media.confirmation_required = False
        self.media.save(update_fields=['confirmation_required'])
        self.worship.confirmation_required = False
        self.worship.save(update_fields=['confirmation_required'])
        self.client.force_authenticate(self.worship_leader)
        overview = self.client.get(OVERVIEW_URL, {'month': MONTH})
        activity = next(
            item for item in overview.data['activities']
            if item['id'] == self.activity.id
        )
        # A Mídia tem uma vaga aberta (2 requeridas, 2 pessoas); o Louvor tem
        # vaga + grupo-unidade. Com confirmação desligada, não há pendência de
        # confirmação em nenhum dos dois departamentos.
        for department in activity['departments']:
            self.assertEqual(department['pending_confirmation'], 0)
            for position in department['positions']:
                self.assertNotEqual(position['state'], 'PENDING')
            for group in department['group_assignments']:
                self.assertNotEqual(group['state'], 'PENDING')
