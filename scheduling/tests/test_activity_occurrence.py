"""Atividades já realizadas não aceitam novos registros (decisão 2026-12-30).

Depois que a atividade aconteceu (data/hora no fuso da igreja), confirmação,
desfazer confirmação, registro de ausência e ciência de pendências conhecidas
ficam bloqueados no backend, deixam de ser oferecidos na interface e não
contam como cobrança ativa na visão mensal.
"""
from datetime import date, datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    make_member,
    make_user_with_membership,
)
from accounts.models import ChurchMembership

from scheduling.models import (
    AbsenceNotice,
    ActivityDepartment,
    ActivityPosition,
    DepartmentAssignment,
    GroupAssignment,
    Participation,
    PendingAcknowledgment,
    Scale,
    ScaleSection,
)
from scheduling.services.activity_time import (
    activity_has_occurred,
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
DEPARTMENT_ASSIGNMENTS_URL = '/api/scheduling/department-assignments/'
ACK_URL = '/api/scheduling/activities/{activity_id}/pending-acknowledgment/'
DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
OVERVIEW_URL = '/api/scheduling/overview/'
NOTICES_URL = '/api/scheduling/absence-notices/'

SAO_PAULO = ZoneInfo('America/Sao_Paulo')
BEFORE_ACTIVITY = datetime(2026, 12, 1, 12, 0, tzinfo=SAO_PAULO)
AFTER_ACTIVITY = datetime(2026, 12, 15, 12, 0, tzinfo=SAO_PAULO)
OCCURRED_PATCH = 'scheduling.services.activity_time.local_now'


class ActivityOccurrenceHelperTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Ocorrência Fictícia')
        self.activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 14),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )

    def test_considera_data_e_horario_no_fuso_da_igreja(self):
        self.assertFalse(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 13, 23, 59, tzinfo=SAO_PAULO),
        ))
        self.assertFalse(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 14, 8, 59, tzinfo=SAO_PAULO),
        ))
        self.assertFalse(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 14, 10, 0, tzinfo=SAO_PAULO),
        ))
        self.assertTrue(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 14, 11, 0, tzinfo=SAO_PAULO),
        ))
        self.assertTrue(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 15, 0, 0, tzinfo=SAO_PAULO),
        ))

    def test_converte_utc_para_o_fuso_da_igreja(self):
        # 2026-12-15 01:00 UTC = 2026-12-14 22:00 em São Paulo: já terminou.
        self.assertTrue(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 15, 1, 0, tzinfo=ZoneInfo('UTC')),
        ))
        # 2026-12-14 12:00 UTC = 2026-12-14 09:00 em São Paulo (em andamento).
        self.assertFalse(activity_has_occurred(
            self.activity,
            datetime(2026, 12, 14, 12, 0, tzinfo=ZoneInfo('UTC')),
        ))

    def test_atividade_de_dia_inteiro_so_termina_no_dia_seguinte(self):
        all_day = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 14),
            start_time=None,
            end_time=None,
        )
        self.assertFalse(activity_has_occurred(
            all_day,
            datetime(2026, 12, 14, 23, 59, tzinfo=SAO_PAULO),
        ))
        self.assertTrue(activity_has_occurred(
            all_day,
            datetime(2026, 12, 15, 0, 1, tzinfo=SAO_PAULO),
        ))


class OccurredActivityActionsTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Passada Fictícia')
        self.media = make_department(self.church, name='Mídia')
        self.leader = make_department_user(
            'lider.passada.media@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança da Mídia Passada',
        )
        self.volunteer = make_user_with_membership(
            'voluntario.passada@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária Passada',
        )
        self.team = make_team(self.media, name='Câmera')
        self.activity = make_activity(
            self.church,
            title='Culto Passado Fictício',
            occurrence_date=date(2026, 12, 14),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=2,
        )
        self.section = ScaleSection.objects.create(
            scale=self.scale, department=self.media,
        )
        self.function = make_function(self.media, name='Fotografia')
        self.position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.function,
            required_count=2,
        )
        member = make_member(self.church, name='Pessoa Escalada Passada')
        self.collaborator = make_collaborator(self.media, member=member)
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.section,
            position=self.position,
            collaborator=self.collaborator,
            status=Participation.Status.PENDING,
        )
        self.group_assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.section,
            team=self.team,
        )
        self.department_assignment = DepartmentAssignment.objects.create(
            scale=self.scale,
            scale_section=self.section,
            department=self.media,
            department_name=self.media.name,
        )
        self.client = APIClient()

    def _as_leader(self):
        self.client.force_authenticate(self.leader)

    @patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY)
    def test_confirmacao_e_desfazer_bloqueados_depois_da_atividade(self, _now):
        self._as_leader()
        confirm = self.client.post(
            f'{PARTICIPATIONS_URL}{self.participation.id}/confirm-on-behalf/',
            {},
            format='json',
        )
        self.assertEqual(confirm.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            confirm.data['code'], 'scheduling.activity_already_occurred',
        )
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.PENDING,
        )

        self.participation.status = Participation.Status.CONFIRMED
        self.participation.source = Participation.Source.LEADER
        self.participation.save(update_fields=['status', 'source'])
        undo = self.client.post(
            f'{PARTICIPATIONS_URL}{self.participation.id}/confirm-on-behalf/',
            {'undo': True},
            format='json',
        )
        self.assertEqual(undo.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            undo.data['code'], 'scheduling.activity_already_occurred',
        )
        self.participation.refresh_from_db()
        self.assertEqual(
            self.participation.status, Participation.Status.CONFIRMED,
        )

    @patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY)
    def test_ausencia_bloqueada_para_pessoa_grupo_e_departamento(self, _now):
        self._as_leader()
        cases = [
            (
                f'{PARTICIPATIONS_URL}{self.participation.id}/absence/',
                self.participation,
                Participation.Status.PENDING,
            ),
            (
                f'{GROUP_ASSIGNMENTS_URL}'
                f'{self.group_assignment.id}/absence/',
                self.group_assignment,
                GroupAssignment.Status.PENDING,
            ),
            (
                f'{DEPARTMENT_ASSIGNMENTS_URL}'
                f'{self.department_assignment.id}/absence/',
                self.department_assignment,
                DepartmentAssignment.Status.PENDING,
            ),
        ]
        for url, target, expected_status in cases:
            response = self.client.post(
                url, {'reason': 'Motivo fictício'}, format='json',
            )
            self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(
                response.data['code'], 'scheduling.activity_already_occurred',
            )
            target.refresh_from_db()
            self.assertEqual(target.status, expected_status)
        self.assertEqual(AbsenceNotice.objects.count(), 0)

    @patch(OCCURRED_PATCH, return_value=BEFORE_ACTIVITY)
    def test_ciencia_permitida_antes_e_bloqueada_depois_da_atividade(self, _now):
        self._as_leader()
        allowed = self.client.post(
            ACK_URL.format(activity_id=self.activity.id), {}, format='json',
        )
        self.assertEqual(allowed.status_code, status.HTTP_200_OK, allowed.data)
        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertTrue(record.active)

        overview = self.client.get(f'{OVERVIEW_URL}?month=2026-12')
        self.assertEqual(overview.data['summary']['attention'], 0)
        row = overview.data['activities'][0]
        self.assertEqual(row['status_label'], 'Falta 1 pessoa')
        self.assertTrue(row['pending_acknowledgment']['active'])

        with patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY):
            undo = self.client.post(
                ACK_URL.format(activity_id=self.activity.id),
                {'undo': True},
                format='json',
            )
        self.assertEqual(undo.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            undo.data['code'], 'scheduling.activity_already_occurred',
        )
        record.refresh_from_db()
        self.assertTrue(record.active)

    @patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY)
    def test_edicao_de_atividade_e_escala_bloqueadas_depois_da_atividade(
        self, _now,
    ):
        self._as_leader()
        publish = self.client.post(
            f'/api/scheduling/activities/{self.activity.id}/scale/publish/',
            {}, format='json',
        )
        self.assertEqual(publish.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            publish.data['code'], 'scheduling.activity_already_occurred',
        )
        save = self.client.put(
            f'/api/scheduling/activities/{self.activity.id}/scale/',
            {
                'departments': [{
                    'department': self.media.id,
                    'notes': '',
                    'positions': [],
                    'group_assignments': [],
                    'department_assignments': [],
                }],
                'notes': '',
            },
            format='json',
        )
        self.assertEqual(save.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            save.data['code'], 'scheduling.activity_already_occurred',
        )
        secretaria = make_user_with_membership(
            'secretaria.passada@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.client.force_authenticate(secretaria)
        edit = self.client.patch(
            DETAIL_URL.format(activity_id=self.activity.id),
            {'requires_scale': False},
            format='json',
        )
        self.assertEqual(edit.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            edit.data['code'], 'scheduling.activity_already_occurred',
        )
        self.scale.refresh_from_db()
        self.assertEqual(self.scale.status, Scale.Status.PUBLISHED)

    @patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY)
    def test_ciencia_bloqueada_depois_da_atividade(self, _now):
        self._as_leader()
        response = self.client.post(
            ACK_URL.format(activity_id=self.activity.id), {}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.activity_already_occurred',
        )
        self.assertEqual(PendingAcknowledgment.objects.count(), 0)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.status, 'ACTIVE')

    @patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY)
    def test_detalhe_e_visao_mensal_marcam_atividade_realizada(self, _now):
        self._as_leader()
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK, detail.data)
        self.assertTrue(detail.data['has_occurred'])
        self.assertFalse(detail.data['can_acknowledge_pending'])
        self.assertEqual(detail.data['status'], 'OPEN_SLOTS')
        self.assertEqual(detail.data['status_label'], 'Falta 1 pessoa')
        position = detail.data['departments'][0]['positions'][0]
        self.assertFalse(position['people'][0]['can_update_status'])
        self.assertEqual(
            detail.data['departments'][0]['group_assignments'][0][
                'can_update_status'
            ],
            False,
        )
        self.assertEqual(
            detail.data['departments'][0]['department_assignments'][0][
                'can_update_status'
            ],
            False,
        )

        overview = self.client.get(f'{OVERVIEW_URL}?month=2026-12')
        self.assertEqual(overview.status_code, status.HTTP_200_OK)
        self.assertEqual(overview.data['summary']['attention'], 0)
        row = overview.data['activities'][0]
        self.assertTrue(row['has_occurred'])
        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertEqual(row['status_label'], 'Falta 1 pessoa')
        self.assertFalse(row['can_acknowledge_pending'])
        self.assertFalse(
            row['departments'][0]['positions'][0]['people'][0][
                'can_update_status'
            ],
        )

    @patch(OCCURRED_PATCH, return_value=BEFORE_ACTIVITY)
    def test_atividade_futura_continua_com_acoes_e_cobranca(self, _now):
        self._as_leader()
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertFalse(detail.data['has_occurred'])
        self.assertTrue(detail.data['can_acknowledge_pending'])
        position = detail.data['departments'][0]['positions'][0]
        self.assertTrue(position['people'][0]['can_update_status'])

        overview = self.client.get(f'{OVERVIEW_URL}?month=2026-12')
        self.assertEqual(overview.data['summary']['attention'], 1)
        row = overview.data['activities'][0]
        self.assertFalse(row['has_occurred'])
        self.assertTrue(row['can_acknowledge_pending'])

    def test_avisos_de_atividade_realizada_nao_oferecem_proximo_passo(self):
        AbsenceNotice.objects.create(
            participation=self.participation,
            requested_by=self.leader,
            owner=self.leader,
        )
        self._as_leader()
        with patch(OCCURRED_PATCH, return_value=BEFORE_ACTIVITY):
            future = self.client.get(NOTICES_URL)
        self.assertEqual(future.status_code, status.HTTP_200_OK)
        self.assertEqual(
            future.data['results'][0]['next_step'], 'CHOOSE_SUBSTITUTE',
        )
        with patch(OCCURRED_PATCH, return_value=AFTER_ACTIVITY):
            past = self.client.get(NOTICES_URL)
        self.assertEqual(past.status_code, status.HTTP_200_OK)
        self.assertIsNone(past.data['results'][0]['next_step'])
