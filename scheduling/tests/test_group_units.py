"""Testes do modo grupo inteiro como unidade na escala.

Cobre:
- gravação da escala com `group_assignments` (misto com vagas por função,
  unicidade, escopo de grupo e preservação de respostas);
- confirmação e ausência registradas pela liderança, com auditoria sem PII;
- status/atenção/tudo pronto, detalhe, visão mensal e exportação;
- cópia de escala e snapshot ao excluir o grupo definitivamente.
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
    GroupAssignment,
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
    make_member,
    make_participation,
    make_scheduling_church,
    make_team,
)

SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
GROUP_ASSIGNMENTS_URL = '/api/scheduling/group-assignments/'
ACTIVITIES_URL = '/api/scheduling/activities/'


def result_items(payload):
    if isinstance(payload, dict) and 'results' in payload:
        return payload['results']
    return payload


class GroupUnitScaleApiTests(TestCase):
    """Gravação da escala com grupos-unidade no editor."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Grupo Unidade')
        self.worship = make_department(self.church, name='Louvor')
        self.media = make_department(self.church, name='Mídia')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.siloe = make_team(self.worship, name='Siloé')
        self.media_team = make_team(self.media, name='Câmera')
        self.dept_leader = make_department_user(
            'lider.louvor.unidade@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.team_leader = make_user(
            'lider.siloe.unidade@exemplo.invalid',
            name='Liderança do Siloé',
            church=self.church,
        )
        add_membership(
            self.team_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.siloe, user=self.team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.vocal_aguias = make_function(
            self.worship, name='Vocal', team=self.aguias,
        )
        self.vocal_siloe = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        self.member = make_member(self.church, name='Pessoa Fictícia Águia')
        self.aguias_collab = make_collaborator(
            self.worship, member=self.member, team=self.aguias,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Grupo Unidade',
            occurrence_date=date(2026, 12, 20),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        self.client = APIClient()

    def _payload(
        self,
        departments=None,
        *, team_scope_override=None,
    ):
        if departments is None:
            departments = [
                {
                    'department': self.worship.id,
                    'notes': '',
                    'positions': [
                        {
                            'function': self.vocal_aguias.id,
                            'team': self.aguias.id,
                            'required_count': 1,
                            'collaborators': [self.aguias_collab.id],
                        },
                    ],
                    'group_assignments': [
                        {'team': self.aguias.id},
                        {'team': self.siloe.id},
                    ],
                },
            ]
        payload = {
            'departments': departments,
            'notes': '',
        }
        if team_scope_override is not None:
            payload['team_scope_override'] = team_scope_override
        return payload

    def _save(self, payload=None, user=None):
        self.client.force_authenticate(user or self.dept_leader)
        return self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            payload if payload is not None else self._payload(),
            format='json',
        )

    def test_salvar_escala_com_grupo_unidade_e_mistura_permitida(self):
        response = self._save()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        section = response.data['sections'][0]
        self.assertEqual(
            sorted(
                item['team'] for item in section['group_assignments']
            ),
            sorted([self.aguias.id, self.siloe.id]),
        )
        # Modo misto: a mesma atividade tem vaga por função do grupo e o
        # grupo inteiro como unidade, sem bloqueio.
        self.assertEqual(len(section['positions']), 1)
        self.assertEqual(
            GroupAssignment.objects.filter(
                scale__activity=self.activity,
            ).count(),
            2,
        )
        for assignment in GroupAssignment.objects.filter(
            scale__activity=self.activity,
        ):
            self.assertEqual(assignment.status, GroupAssignment.Status.PENDING)
        siloe_row = next(
            item for item in section['group_assignments']
            if item['team'] == self.siloe.id
        )
        self.assertEqual(siloe_row['team_name'], 'Siloé')
        self.assertEqual(siloe_row['status_label'], 'Aguardando confirmação')

    def test_grupo_unidade_duplicado_no_payload_e_recusado(self):
        payload = self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [
                {'team': self.aguias.id},
                {'team': self.aguias.id},
            ],
        }])
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            GroupAssignment.objects.filter(
                scale__activity=self.activity,
            ).exists(),
        )

    def test_grupo_unidade_de_outro_departamento_e_recusado(self):
        payload = self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': self.media_team.id}],
        }])
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_grupo_inativo_nao_pode_entrar_como_unidade(self):
        inactive = make_team(self.worship, name='Grupo Inativo', is_active=False)
        payload = self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': inactive.id}],
        }])
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            GroupAssignment.objects.filter(team=inactive).exists(),
        )

    def test_lider_de_grupo_adiciona_unidade_somente_do_proprio_grupo(self):
        # Unidade existente de outro grupo não é tocada pelo líder do Siloé.
        self._save(self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': self.aguias.id}],
        }]))
        own_payload = self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': self.siloe.id}],
        }])
        response = self._save(own_payload, user=self.team_leader)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # O payload da liderança de grupo mostra só o próprio grupo, mas a
        # unidade do outro grupo continua preservada no banco.
        response_teams = {
            item['team']
            for item in response.data['sections'][0]['group_assignments']
        }
        self.assertEqual(response_teams, {self.siloe.id})
        self.assertEqual(
            set(
                GroupAssignment.objects.filter(
                    scale__activity=self.activity,
                ).values_list('team_id', flat=True),
            ),
            {self.aguias.id, self.siloe.id},
        )

        forbidden_payload = self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [
                {'team': self.siloe.id},
                {'team': self.aguias.id},
            ],
        }])
        denied = self._save(forbidden_payload, user=self.team_leader)
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied.data['code'], 'scheduling.scope_denied')

    def test_remover_unidade_com_resposta_e_permitido_pela_montagem(self):
        self._save(self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': self.aguias.id}],
        }]))
        assignment = GroupAssignment.objects.get(team=self.aguias)
        assignment.status = GroupAssignment.Status.CONFIRMED
        assignment.save(update_fields=['status'])

        removed = self._save(self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [],
        }]))
        self.assertEqual(removed.status_code, status.HTTP_200_OK)
        self.assertFalse(GroupAssignment.objects.filter(pk=assignment.pk).exists())

    def test_copiar_escala_copia_grupos_unidade_como_pendente(self):
        self._save(self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': self.aguias.id}],
        }]))
        assignment = GroupAssignment.objects.get(team=self.aguias)
        assignment.status = GroupAssignment.Status.CONFIRMED
        assignment.source = GroupAssignment.Source.LEADER
        assignment.confirmed_by = self.dept_leader
        assignment.save()

        target = make_activity(
            self.church,
            title='Culto Destino Unidade',
            occurrence_date=date(2026, 12, 27),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'{SCALE_URL.format(activity_id=target.id)}'
            f'copy-from/{self.activity.id}/',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied = GroupAssignment.objects.get(
            scale__activity=target, team=self.aguias,
        )
        self.assertEqual(copied.status, GroupAssignment.Status.PENDING)
        self.assertIsNone(copied.confirmed_by_id)
        self.assertIsNone(copied.confirmed_at)

    def test_excluir_grupo_definitivamente_preserva_nome_nas_unidades(self):
        self._save(self._payload(departments=[{
            'department': self.worship.id,
            'notes': '',
            'positions': [],
            'group_assignments': [{'team': self.aguias.id}],
        }]))
        assignment = GroupAssignment.objects.get(team=self.aguias)
        self.aguias.is_active = False
        self.aguias.save(update_fields=['is_active'])

        self.client.force_authenticate(self.dept_leader)
        response = self.client.delete(
            f'/api/scheduling/teams/{self.aguias.id}/?permanent=true',
        )
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        assignment.refresh_from_db()
        self.assertIsNone(assignment.team_id)
        self.assertEqual(assignment.team_name, 'Águia da Paz')


class GroupUnitParticipationApiTests(TestCase):
    """Confirmação e ausência do grupo-unidade pela liderança."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Grupo Confirmação')
        self.worship = make_department(self.church, name='Louvor')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.siloe = make_team(self.worship, name='Siloé')
        self.dept_leader = make_department_user(
            'lider.louvor.confirma@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.team_leader = make_user(
            'lider.siloe.confirma@exemplo.invalid',
            name='Liderança do Siloé',
            church=self.church,
        )
        add_membership(
            self.team_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.siloe, user=self.team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.other_team_leader = make_user(
            'lider.aguias.confirma@exemplo.invalid',
            name='Liderança da Águia',
            church=self.church,
        )
        add_membership(
            self.other_team_leader,
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.aguias, user=self.other_team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.unidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.unidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Grupo Confirmação',
            occurrence_date=date(2026, 12, 21),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        self.section = ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.section,
            team=self.siloe,
        )
        self.client = APIClient()

    def _confirm(self, data=None, user=None, assignment=None):
        self.client.force_authenticate(user or self.dept_leader)
        return self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}'
            f'{(assignment or self.assignment).id}/confirm/',
            data or {},
            format='json',
        )

    def test_lider_confirma_grupo_em_nome_desfaz_e_audita(self):
        confirmed = self._confirm()
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)
        self.assertEqual(confirmed.data['status'], 'CONFIRMED')
        self.assertEqual(confirmed.data['source'], 'LEADER')
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, GroupAssignment.Status.CONFIRMED)
        self.assertEqual(self.assignment.confirmed_by, self.dept_leader)
        self.assertIsNotNone(self.assignment.confirmed_at)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
                actor=self.dept_leader,
                entity_type=AuditEvent.EntityType.GROUP_ASSIGNMENT,
                entity_id=self.assignment.id,
            ).exists(),
        )

        repeated = self._confirm()
        self.assertEqual(repeated.status_code, status.HTTP_200_OK)
        self.assertEqual(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
                entity_type=AuditEvent.EntityType.GROUP_ASSIGNMENT,
                entity_id=self.assignment.id,
            ).count(),
            2,
        )

        undone = self._confirm({'undo': True})
        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.assertEqual(undone.data['status'], 'PENDING')
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, GroupAssignment.Status.PENDING)
        self.assertIsNone(self.assignment.confirmed_by_id)
        self.assertIsNone(self.assignment.confirmed_at)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            entity_type=AuditEvent.EntityType.GROUP_ASSIGNMENT,
            entity_id=self.assignment.id,
        ).order_by('-id').first()
        self.assertEqual(event.metadata.get('reason_code'), 'undo')

        again = self._confirm({'undo': True})
        self.assertEqual(again.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            again.data['code'], 'scheduling.group_assignment_not_confirmed',
        )

    def test_lider_de_grupo_confirma_o_proprio_grupo_e_outros_recebem_403(self):
        confirmed = self._confirm(user=self.team_leader)
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)
        self.assertEqual(confirmed.data['status'], 'CONFIRMED')
        self.assertEqual(confirmed.data['source'], 'LEADER')
        self.assignment.refresh_from_db()
        self.assertEqual(
            self.assignment.status, GroupAssignment.Status.CONFIRMED,
        )
        self.assertEqual(self.assignment.confirmed_by, self.team_leader)
        undone = self._confirm({'undo': True}, user=self.team_leader)
        self.assertEqual(undone.status_code, status.HTTP_200_OK)

        for user in (self.other_team_leader, self.volunteer):
            denied = self._confirm(user=user)
            self.assertEqual(
                denied.status_code, status.HTTP_403_FORBIDDEN,
                msg=f'{user} deveria receber 403',
            )
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, GroupAssignment.Status.PENDING)

    def test_escala_rascunho_recusa_confirmacao_e_ausencia(self):
        self.scale.status = Scale.Status.DRAFT
        self.scale.save(update_fields=['status'])
        confirmed = self._confirm()
        self.assertEqual(confirmed.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
        self.client.force_authenticate(self.dept_leader)
        absence = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.assignment.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(absence.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)

    def test_lider_registra_ausencia_do_grupo_sem_vazar_motivo(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.assignment.id}/absence/',
            {'reason': 'Compromisso familiar fictício'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            response.data['requested_by_name'], self.dept_leader.name,
        )
        self.assertEqual(response.data['owner_name'], self.dept_leader.name)
        self.assertNotIn('Compromisso', str(response.data))
        self.assignment.refresh_from_db()
        self.assertEqual(
            self.assignment.status, GroupAssignment.Status.ABSENCE_NOTICED,
        )
        notice = AbsenceNotice.objects.get(group_assignment=self.assignment)
        self.assertIsNone(notice.participation_id)
        self.assertEqual(notice.status, AbsenceNotice.Status.OPEN)
        self.assertEqual(notice.reason_text, 'Compromisso familiar fictício')
        self.assertEqual(notice.requested_by, self.dept_leader)
        self.assertEqual(notice.owner, self.dept_leader)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.ABSENCE_NOTICED,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=notice.id,
        ).first()
        self.assertIsNotNone(event)
        self.assertNotIn('Compromisso', str(event.metadata))

        duplicate = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.assignment.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(duplicate.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            duplicate.data['code'], 'scheduling.absence_already_open',
        )

    def test_lider_de_grupo_registra_ausencia_do_proprio_grupo(self):
        self.client.force_authenticate(self.team_leader)
        response = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.assignment.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            response.data['requested_by_name'], self.team_leader.name,
        )
        self.assignment.refresh_from_db()
        self.assertEqual(
            self.assignment.status, GroupAssignment.Status.ABSENCE_NOTICED,
        )
        notice = AbsenceNotice.objects.get(
            group_assignment=self.assignment,
        )
        self.assertEqual(notice.requested_by, self.team_leader)
        self.assertEqual(notice.owner, self.team_leader)

        # Liderança de outro grupo não registra ausência neste grupo.
        self.client.force_authenticate(self.other_team_leader)
        denied = self.client.post(
            f'{GROUP_ASSIGNMENTS_URL}{self.assignment.id}/absence/',
            {},
            format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_detalhe_expoe_grupos_unidade_com_permissao_por_papel(self):
        # Liderança do Siloé recebe ação no próprio grupo-unidade.
        self.client.force_authenticate(self.team_leader)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        row = detail.data['departments'][0]['group_assignments'][0]
        self.assertEqual(row['id'], self.assignment.id)
        self.assertEqual(row['team_name'], 'Siloé')
        self.assertEqual(row['status'], 'PENDING')
        self.assertTrue(row['can_update_status'])

        # Liderança de outro grupo lê, mas não recebe ação.
        self.client.force_authenticate(self.other_team_leader)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(
            detail.data['departments'][0]['group_assignments'][0][
                'can_update_status'
            ],
        )

        self.client.force_authenticate(self.dept_leader)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertTrue(
            detail.data['departments'][0]['group_assignments'][0][
                'can_update_status'
            ],
        )

        # A secretaria gerencia a atividade e registra confirmação de grupo.
        self.client.force_authenticate(self.secretaria)
        detail = self.client.get(f'{ACTIVITIES_URL}{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertTrue(
            detail.data['departments'][0]['group_assignments'][0][
                'can_update_status'
            ],
        )


class GroupUnitStatusAndExportTests(TestCase):
    """Status derivado, atenção, detalhe e exportação sem contadores."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Grupo Status')
        self.worship = make_department(self.church, name='Louvor')
        self.siloe = make_team(self.worship, name='Siloé')
        self.dept_leader = make_department_user(
            'lider.louvor.status@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Grupo Status',
            occurrence_date=date(2026, 12, 22),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        self.section = ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.section,
            team=self.siloe,
        )
        self.client = APIClient()

    def _overview_activity(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.get(
            '/api/scheduling/overview/',
            {'month': '2026-12'},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        activities = result_items(response.data['activities'])
        return next(
            item for item in activities if item['id'] == self.activity.id
        )

    def test_grupo_pendente_aguarda_confirmacao_e_nao_e_escala_nao_montada(self):
        activity = self._overview_activity()
        self.assertEqual(activity['status'], 'PENDING_CONFIRMATION')
        self.assertEqual(activity['departments'][0]['status'], 'PENDING_CONFIRMATION')
        self.assertNotIn('Escala ainda não montada.', activity['attention'])
        self.assertIn(
            'Louvor: Grupo Siloé — aguardando confirmação.',
            activity['attention'],
        )
        group = activity['departments'][0]['group_assignments'][0]
        self.assertEqual(group['team_name'], 'Siloé')
        self.assertEqual(group['state'], 'PENDING')

    def test_grupo_confirmado_deixa_atividade_pronta(self):
        self.assignment.status = GroupAssignment.Status.CONFIRMED
        self.assignment.save(update_fields=['status'])
        activity = self._overview_activity()
        self.assertEqual(activity['status'], 'READY')
        self.assertEqual(activity['attention'], [])
        group = activity['departments'][0]['group_assignments'][0]
        self.assertEqual(group['state'], 'CONFIRMED')
        self.assertEqual(group['state_label'], 'confirmado')

    def test_grupo_com_ausencia_avisada_fica_em_atencao(self):
        self.assignment.status = GroupAssignment.Status.ABSENCE_NOTICED
        self.assignment.save(update_fields=['status'])
        activity = self._overview_activity()
        self.assertEqual(activity['status'], 'OPEN_SLOTS')
        self.assertIn(
            'Louvor: Grupo Siloé — ausência avisada.',
            activity['attention'],
        )

    def test_departamento_sem_exigir_confirmacao_fica_escalado_pronto(self):
        self.worship.confirmation_required = False
        self.worship.save(update_fields=['confirmation_required'])
        activity = self._overview_activity()
        self.assertEqual(activity['status'], 'READY')
        group = activity['departments'][0]['group_assignments'][0]
        self.assertEqual(group['state'], 'ASSIGNED')
        self.assertEqual(group['state_label'], 'escalado')

    def test_grupo_unidade_suprimido_quando_mesmo_grupo_tem_vagas_nomeadas(self):
        function = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=function,
            team=self.siloe,
            team_name='Siloé',
            required_count=1,
            sort_order=0,
        )
        member = make_member(self.church, name='Pessoa Fictícia Siloé')
        collaborator = make_collaborator(
            self.worship, member=member, team=self.siloe,
        )
        make_participation(
            self.scale,
            self.section,
            position,
            collaborator,
            status='CONFIRMED',
            source='LEADER',
        )

        activity = self._overview_activity()
        self.assertEqual(activity['status'], 'READY')
        self.assertEqual(activity['attention'], [])
        department = activity['departments'][0]
        self.assertEqual(department['group_assignments'], [])
        self.assertEqual(len(department['positions']), 1)
        self.assertEqual(department['positions'][0]['state'], 'CONFIRMED')
        self.assertEqual(department['status'], 'READY')

        self.client.force_authenticate(self.dept_leader)
        preview = self.client.get(
            '/api/scheduling/exports/monthly/preview/',
            {'month': '2026-12', 'department': self.worship.id},
        )
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        activities = result_items(preview.data['activities'])
        exported = next(
            item for item in activities if item['id'] == self.activity.id
        )
        self.assertEqual(
            exported['departments'][0]['group_assignments'], [],
        )

        text = self.client.get(
            '/api/scheduling/exports/monthly/text/',
            {'month': '2026-12', 'department': self.worship.id},
        )
        self.assertEqual(text.status_code, status.HTTP_200_OK)
        self.assertNotIn('Grupo Siloé', text.data['text'])

    def test_exportacao_mostra_grupo_sem_nomes_nem_contadores(self):
        self.assignment.status = GroupAssignment.Status.CONFIRMED
        self.assignment.save(update_fields=['status'])
        self.client.force_authenticate(self.dept_leader)
        preview = self.client.get(
            '/api/scheduling/exports/monthly/preview/',
            {'month': '2026-12', 'department': self.worship.id},
        )
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        activities = result_items(preview.data['activities'])
        exported = next(
            item for item in activities if item['id'] == self.activity.id
        )
        groups = exported['departments'][0]['group_assignments']
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['line'], 'Grupo Siloé — confirmado')
        self.assertEqual(groups[0]['team_name'], 'Siloé')
        self.assertNotIn('1/1', str(exported))
        self.assertNotIn('people', groups[0])

        text = self.client.get(
            '/api/scheduling/exports/monthly/text/',
            {'month': '2026-12', 'department': self.worship.id},
        )
        self.assertEqual(text.status_code, status.HTTP_200_OK)
        self.assertIn('Grupo Siloé — confirmado', text.data['text'])
