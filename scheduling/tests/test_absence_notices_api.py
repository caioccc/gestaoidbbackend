"""Testes de `GET /api/scheduling/absence-notices/` (US4 / T099).

A lista mostra somente avisos do escopo de quem gerencia a vaga/unidade,
nunca expõe o motivo, traz o próximo passo e encerra o aviso quando a vaga é
repreenchida pela substituição direta ou quando a atividade recebe ciência de
pendências conhecidas (US8).
"""
from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone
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
    DepartmentAssignment,
    GroupAssignment,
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

NOTICES_URL = '/api/scheduling/absence-notices/'
SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
ACK_URL = '/api/scheduling/activities/{activity_id}/pending-acknowledgment/'
SECRET = 'Motivo confidencial da ausência fictícia 2468'


class AbsenceNoticesApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Avisos Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Avisos')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.missions = make_department(self.church, name='Missões')
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')

        self.media_leader = make_department_user(
            'lider.avisos.media@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança da Mídia Avisos',
        )
        self.worship_leader = make_department_user(
            'lider.avisos.louvor@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança do Louvor Avisos',
        )
        self.missions_leader = make_department_user(
            'coord.avisos.missoes@exemplo.invalid',
            self.church,
            self.missions,
            name='Coordenação da Atividade Avisos',
        )
        self.siloe_leader = make_user(
            'lider.avisos.siloe@exemplo.invalid',
            name='Liderança do Siloé Avisos',
            church=self.church,
        )
        add_membership(
            self.siloe_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.siloe, user=self.siloe_leader,
            role=TeamRole.Role.LEADER,
        )
        self.aguias_leader = make_user(
            'lider.avisos.aguias@exemplo.invalid',
            name='Liderança da Águia Avisos',
            church=self.church,
        )
        add_membership(
            self.aguias_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.aguias, user=self.aguias_leader,
            role=TeamRole.Role.LEADER,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.avisos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Avisos',
        )
        self.pastor = make_user_with_membership(
            'pastor.avisos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Avisos',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.avisos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Avisos',
        )
        self.admin = make_user(
            'admin.avisos@exemplo.invalid',
            name='Admin Avisos',
            church=self.church,
            is_staff=True,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.avisos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária Avisos',
        )

        self.activity = make_activity(
            self.church,
            title='Culto de Avisos Fictício',
            occurrence_date=date(2026, 12, 14),
        )
        for department in (self.media, self.worship, self.missions):
            ActivityDepartment.objects.create(
                activity=self.activity, department=department,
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
        self.missions_section = ScaleSection.objects.create(
            scale=self.scale, department=self.missions,
        )
        self.photography = make_function(self.media, name='Fotografia')
        self.media_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.photography,
            required_count=1,
        )
        self.sound = make_function(self.media, name='Som')
        self.sound_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.sound,
            required_count=1,
        )
        self.member = make_member(
            self.church, name='Pessoa Ausente Fictícia',
        )
        self.collaborator = make_collaborator(
            self.media, member=self.member,
        )
        self.absent_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=self.collaborator,
            status=Participation.Status.ABSENCE_NOTICED,
        )
        self.open_notice = AbsenceNotice.objects.create(
            participation=self.absent_participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text=SECRET,
        )
        self.second_member = make_member(
            self.church, name='Pessoa Encerrada Fictícia',
        )
        self.second_collaborator = make_collaborator(
            self.media, member=self.second_member,
        )
        self.closed_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.sound_position,
            collaborator=self.second_collaborator,
            status=Participation.Status.ABSENCE_NOTICED,
        )
        self.closed_notice = AbsenceNotice.objects.create(
            participation=self.closed_participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text=SECRET,
            status=AbsenceNotice.Status.CLOSED,
            closed_at=timezone.now() - timedelta(hours=2),
        )

        self.siloe_notice = self._group_notice(
            self.siloe, self.worship_leader,
        )
        self.aguias_notice = self._group_notice(
            self.aguias, self.worship_leader,
        )
        self.missions_assignment = DepartmentAssignment.objects.create(
            scale=self.scale,
            scale_section=self.missions_section,
            department=self.missions,
            status=DepartmentAssignment.Status.ABSENCE_NOTICED,
        )
        self.department_notice = AbsenceNotice.objects.create(
            department_assignment=self.missions_assignment,
            requested_by=self.missions_leader,
            owner=self.missions_leader,
            reason_text=SECRET,
        )

        # Atividade de outro mês (janeiro/2027) no mesmo departamento.
        self.january_activity = make_activity(
            self.church,
            title='Culto de Janeiro Fictício',
            occurrence_date=date(2027, 1, 10),
        )
        ActivityDepartment.objects.create(
            activity=self.january_activity, department=self.media,
        )
        january_scale = Scale.objects.create(
            activity=self.january_activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        january_section = ScaleSection.objects.create(
            scale=january_scale, department=self.media,
        )
        january_position = ActivityPosition.objects.create(
            activity=self.january_activity,
            department=self.media,
            function=self.photography,
            required_count=1,
        )
        january_member = make_member(
            self.church, name='Pessoa de Janeiro Fictícia',
        )
        january_participation = Participation.objects.create(
            scale=january_scale,
            scale_section=january_section,
            position=january_position,
            collaborator=make_collaborator(
                self.media, member=january_member,
            ),
            status=Participation.Status.ABSENCE_NOTICED,
        )
        self.january_notice = AbsenceNotice.objects.create(
            participation=january_participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text=SECRET,
        )

        # Outra igreja: nunca aparece para a igreja A.
        other_media = make_department(self.other_church, name='Mídia')
        other_activity = make_activity(
            self.other_church,
            title='Culto de Outra Igreja',
            occurrence_date=date(2026, 12, 14),
        )
        other_scale = Scale.objects.create(
            activity=other_activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        other_section = ScaleSection.objects.create(
            scale=other_scale, department=other_media,
        )
        other_position = ActivityPosition.objects.create(
            activity=other_activity,
            department=other_media,
            function=make_function(other_media, name='Fotografia'),
            required_count=1,
        )
        other_member = make_member(
            self.other_church, name='Pessoa de Outra Igreja',
        )
        other_participation = Participation.objects.create(
            scale=other_scale,
            scale_section=other_section,
            position=other_position,
            collaborator=make_collaborator(
                other_media, member=other_member,
            ),
            status=Participation.Status.ABSENCE_NOTICED,
        )
        self.other_church_notice = AbsenceNotice.objects.create(
            participation=other_participation,
            reason_text=SECRET,
        )
        self.other_church_pastor = make_user_with_membership(
            'pastor.avisos.outra@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
            name='Pastor de Outra Igreja Avisos',
        )
        self.client = APIClient()

    def _group_notice(self, team, requested_by):
        assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=team,
            status=GroupAssignment.Status.ABSENCE_NOTICED,
        )
        return AbsenceNotice.objects.create(
            group_assignment=assignment,
            requested_by=requested_by,
            owner=requested_by,
            reason_text=SECRET,
        )

    def _get(self, user, params=None):
        self.client.force_authenticate(user)
        return self.client.get(NOTICES_URL, params or {})

    def _rows(self, response):
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertIn('results', response.data)
        self.assertIn('count', response.data)
        return response.data['results']

    def _ids(self, response):
        return {row['id'] for row in self._rows(response)}

    # ------------------------------------------------------------------ #
    # Escopo e privacidade
    # ------------------------------------------------------------------ #
    def test_lideranca_do_departamento_ve_somente_o_proprio_escopo_sem_motivo(
        self,
    ):
        response = self._get(self.media_leader)

        rows = self._rows(response)
        self.assertEqual(response.data['count'], 3)
        self.assertEqual(
            {row['id'] for row in rows},
            {
                self.open_notice.id,
                self.closed_notice.id,
                self.january_notice.id,
            },
        )
        self.assertNotIn(SECRET, str(response.data))
        open_row = next(
            row for row in rows if row['id'] == self.open_notice.id
        )
        self.assertEqual(open_row['status'], 'OPEN')
        self.assertEqual(open_row['status_label'], 'Aberto')
        self.assertTrue(open_row['has_reason'])
        self.assertEqual(open_row['next_step'], 'CHOOSE_SUBSTITUTE')
        self.assertEqual(open_row['target_type'], 'PARTICIPATION')
        self.assertEqual(
            open_row['target_id'], self.absent_participation.id,
        )
        self.assertEqual(
            open_row['target_name'], 'Pessoa Ausente Fictícia',
        )
        self.assertEqual(open_row['function_name'], 'Fotografia')
        self.assertEqual(open_row['team_name'], '')
        self.assertEqual(open_row['position_id'], self.media_position.id)
        self.assertEqual(open_row['activity'], self.activity.id)
        self.assertEqual(
            open_row['activity_title'], 'Culto de Avisos Fictício',
        )
        self.assertEqual(open_row['activity_date'], '2026-12-14')
        self.assertEqual(open_row['activity_start_time'], '18:30')
        self.assertEqual(open_row['department'], self.media.id)
        self.assertEqual(open_row['department_name'], 'Mídia')
        self.assertEqual(
            open_row['requested_by_name'], 'Liderança da Mídia Avisos',
        )
        self.assertEqual(
            open_row['owner_name'], 'Liderança da Mídia Avisos',
        )
        self.assertIsNotNone(open_row['created_at'])
        self.assertIsNone(open_row['closed_at'])
        self.assertNotIn('reason_text', open_row)
        self.assertNotIn('reason', open_row)
        self.assertNotIn('coverage', open_row)
        self.assertNotIn('invites', open_row)

        closed_row = next(
            row for row in rows if row['id'] == self.closed_notice.id
        )
        self.assertEqual(closed_row['status'], 'CLOSED')
        self.assertEqual(closed_row['status_label'], 'Encerrado')
        self.assertIsNone(closed_row['next_step'])
        self.assertIsNotNone(closed_row['closed_at'])

    def test_lideranca_de_grupo_ve_somente_o_proprio_grupo(self):
        siloe_rows = self._rows(self._get(self.siloe_leader))
        self.assertEqual(
            {row['id'] for row in siloe_rows}, {self.siloe_notice.id},
        )
        siloe = siloe_rows[0]
        self.assertEqual(siloe['target_type'], 'GROUP_ASSIGNMENT')
        self.assertEqual(siloe['target_name'], 'Siloé')
        self.assertEqual(siloe['team_name'], 'Siloé')
        self.assertEqual(siloe['next_step'], 'REGISTER_ACKNOWLEDGMENT')

        aguias_rows = self._rows(self._get(self.aguias_leader))
        self.assertEqual(
            {row['id'] for row in aguias_rows}, {self.aguias_notice.id},
        )

        worship_rows = self._rows(self._get(self.worship_leader))
        self.assertEqual(
            {row['id'] for row in worship_rows},
            {self.siloe_notice.id, self.aguias_notice.id},
        )

    def test_coordenacao_da_atividade_ve_avisos_da_atividade(self):
        rows = self._rows(self._get(self.missions_leader))

        self.assertEqual(
            {row['id'] for row in rows},
            {
                self.open_notice.id,
                self.closed_notice.id,
                self.siloe_notice.id,
                self.aguias_notice.id,
                self.department_notice.id,
            },
        )
        mission_row = next(
            row for row in rows if row['id'] == self.department_notice.id
        )
        self.assertEqual(mission_row['target_type'], 'DEPARTMENT_ASSIGNMENT')
        self.assertEqual(mission_row['target_name'], 'Missões')
        self.assertEqual(mission_row['department_name'], 'Missões')

    def test_gestao_da_igreja_ve_todos_os_avisos_da_igreja_sem_outra_igreja(
        self,
    ):
        expected = {
            self.open_notice.id,
            self.closed_notice.id,
            self.siloe_notice.id,
            self.aguias_notice.id,
            self.department_notice.id,
            self.january_notice.id,
        }
        for user in (
            self.secretaria,
            self.pastor,
            self.admin_tecnico,
            self.admin,
        ):
            response = self._get(user)
            self.assertEqual(self._ids(response), expected)
            self.assertNotIn(SECRET, str(response.data))

        other_rows = self._rows(self._get(self.other_church_pastor))
        self.assertEqual(
            {row['id'] for row in other_rows},
            {self.other_church_notice.id},
        )

    def test_voluntario_recebe_403_auditado(self):
        response = self._get(self.volunteer)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertNotIn(SECRET, str(response.data))
        event = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=self.volunteer,
            result=AuditEvent.Result.DENIED,
        )
        self.assertEqual(event.metadata.get('reason_code'), 'scope_denied')

    # ------------------------------------------------------------------ #
    # Filtros
    # ------------------------------------------------------------------ #
    def test_filtros_status_departamento_e_mes(self):
        open_rows = self._rows(
            self._get(self.media_leader, {'status': 'OPEN'}),
        )
        self.assertEqual(
            {row['id'] for row in open_rows},
            {self.open_notice.id, self.january_notice.id},
        )

        closed_rows = self._rows(
            self._get(self.media_leader, {'status': 'CLOSED'}),
        )
        self.assertEqual(
            {row['id'] for row in closed_rows}, {self.closed_notice.id},
        )

        december = self._rows(
            self._get(self.media_leader, {'month': '2026-12'}),
        )
        self.assertEqual(
            {row['id'] for row in december},
            {self.open_notice.id, self.closed_notice.id},
        )
        january = self._rows(
            self._get(self.media_leader, {'month': '2027-01'}),
        )
        self.assertEqual(
            {row['id'] for row in january}, {self.january_notice.id},
        )

        worship = self._rows(
            self._get(
                self.secretaria, {'department': self.worship.id},
            ),
        )
        self.assertEqual(
            {row['id'] for row in worship},
            {self.siloe_notice.id, self.aguias_notice.id},
        )

        media = self._rows(
            self._get(
                self.media_leader, {'department': self.media.id},
            ),
        )
        self.assertEqual(len(media), 3)

    def test_filtro_de_departamento_fora_do_escopo_nega_e_audita(self):
        response = self._get(
            self.media_leader, {'department': self.worship.id},
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=self.media_leader,
                result=AuditEvent.Result.DENIED,
            ).exists(),
        )

    def test_filtros_invalidos_retornam_400(self):
        self.client.force_authenticate(self.secretaria)
        for params in (
            {'status': 'INVALIDO'},
            {'month': '2026-13'},
            {'department': 'abc'},
        ):
            response = self.client.get(NOTICES_URL, params)
            self.assertEqual(
                response.status_code, status.HTTP_400_BAD_REQUEST,
                f'{params} deveria ser recusado',
            )

    # ------------------------------------------------------------------ #
    # Encerramento do aviso
    # ------------------------------------------------------------------ #
    def _substitute_payload(self):
        substitute_member = make_member(
            self.church, name='Pessoa Substituta de Avisos',
        )
        substitute = make_collaborator(
            self.media, member=substitute_member,
        )
        return {
            'departments': [{
                'department': self.media.id,
                'notes': '',
                'positions': [
                    {
                        'id': self.media_position.id,
                        'function': self.photography.id,
                        'team': None,
                        'required_count': 1,
                        'collaborators': [
                            self.collaborator.id, substitute.id,
                        ],
                        'substitutions': [{
                            'original': self.collaborator.id,
                            'substitute': substitute.id,
                        }],
                    },
                    {
                        'id': self.sound_position.id,
                        'function': self.sound.id,
                        'team': None,
                        'required_count': 1,
                        'collaborators': [self.second_collaborator.id],
                    },
                ],
                'group_assignments': [],
                'department_assignments': [],
            }],
            'notes': '',
        }

    def test_substituicao_direta_encerra_o_aviso_sem_expor_motivo(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._substitute_payload(),
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

        self.open_notice.refresh_from_db()
        self.assertEqual(self.open_notice.status, AbsenceNotice.Status.CLOSED)
        self.assertIsNotNone(self.open_notice.closed_at)
        closure = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=self.open_notice.id,
        ).latest('id')
        self.assertEqual(
            closure.metadata.get('reason_code'),
            'absence_closed_substitution',
        )
        self.assertNotIn(SECRET, str(closure.metadata))

        open_rows = self._rows(
            self._get(self.media_leader, {'status': 'OPEN'}),
        )
        self.assertEqual(
            {row['id'] for row in open_rows}, {self.january_notice.id},
        )
        closed_rows = self._rows(
            self._get(self.media_leader, {'status': 'CLOSED'}),
        )
        self.assertEqual(
            {row['id'] for row in closed_rows},
            {self.open_notice.id, self.closed_notice.id},
        )
        self.january_notice.refresh_from_db()
        self.assertEqual(self.january_notice.status, AbsenceNotice.Status.OPEN)

    def test_ciencia_de_pendencias_encerra_avisos_abertos_da_atividade(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            ACK_URL.format(activity_id=self.activity.id),
            {'reason_category': 'NO_SUBSTITUTE'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

        for notice in (
            self.open_notice,
            self.siloe_notice,
            self.aguias_notice,
            self.department_notice,
        ):
            notice.refresh_from_db()
            self.assertEqual(
                notice.status, AbsenceNotice.Status.CLOSED,
                f'Aviso {notice.id} deveria ter sido encerrado',
            )
            self.assertIsNotNone(notice.closed_at)
            closure = AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_UPDATED,
                entity_type=AuditEvent.EntityType.ABSENCE,
                entity_id=notice.id,
            ).latest('id')
            self.assertEqual(
                closure.metadata.get('reason_code'),
                'absence_closed_acknowledgment',
            )
            self.assertNotIn(SECRET, str(closure.metadata))
        self.january_notice.refresh_from_db()
        self.assertEqual(self.january_notice.status, AbsenceNotice.Status.OPEN)

        rows = self._rows(
            self._get(self.secretaria, {'status': 'OPEN'}),
        )
        self.assertEqual(
            {row['id'] for row in rows}, {self.january_notice.id},
        )

        undone = self.client.post(
            ACK_URL.format(activity_id=self.activity.id),
            {'undo': True},
            format='json',
        )
        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.open_notice.refresh_from_db()
        self.assertEqual(self.open_notice.status, AbsenceNotice.Status.CLOSED)
