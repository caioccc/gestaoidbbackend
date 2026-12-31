"""Atividades futuras gerenciáveis para reusar uma escala (Card 3.1)."""
from datetime import date, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import ActivityDepartment
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_department_user,
    make_scheduling_church,
)

NOW = date(2026, 12, 30)
LOCAL_NOW_PATCH = 'scheduling.services.activity_time.local_now'
FIXED_NOW = __import__('datetime').datetime(
    2026, 12, 30, 12, 0, tzinfo=ZoneInfo('America/Sao_Paulo'),
)


def candidates_url(activity_id):
    return (
        f'/api/scheduling/activities/{activity_id}/scale/use-candidates/'
    )


class ScaleUseCandidatesTests(TestCase):
    @patch(LOCAL_NOW_PATCH, return_value=FIXED_NOW)
    def setUp(self, _now):
        self.church = make_scheduling_church('Igreja Reuso Futuro Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Reuso')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.secretaria = make_user_with_membership(
            'secretaria.reuso.futuro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.media_leader = make_department_user(
            'lider.media.reuso.futuro@exemplo.invalid',
            self.church,
            self.media,
        )
        self.worship_leader = make_department_user(
            'lider.louvor.reuso.futuro@exemplo.invalid',
            self.church,
            self.worship,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.reuso.futuro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.origin = make_activity(
            self.church,
            title='Culto Origem Fictício',
            occurrence_date=date(2026, 12, 30),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.origin, department=self.media,
        )
        self.future_one = make_activity(
            self.church,
            title='Culto Futuro Um',
            occurrence_date=date(2026, 12, 31),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        self.future_two = make_activity(
            self.church,
            title='Culto Futuro Dois',
            occurrence_date=date(2027, 1, 2),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.future_two, department=self.media,
        )
        self.no_scale = make_activity(
            self.church,
            title='Aviso Sem Escala',
            occurrence_date=date(2026, 12, 31),
            requires_scale=False,
        )
        self.cancelled = make_activity(
            self.church,
            title='Culto Cancelado',
            occurrence_date=date(2026, 12, 31),
            status='CANCELLED',
        )
        self.past = make_activity(
            self.church,
            title='Culto Passado',
            occurrence_date=date(2026, 12, 29),
        )
        self.before_origin = make_activity(
            self.church,
            title='Culto Antes da Origem',
            occurrence_date=date(2026, 12, 30),
            start_time=time(13, 0),
            end_time=time(14, 0),
        )
        make_activity(
            self.other_church,
            title='Culto Outra Igreja',
            occurrence_date=date(2027, 1, 5),
        )
        self.client = APIClient()

    @patch(LOCAL_NOW_PATCH, return_value=FIXED_NOW)
    def test_retorna_futuras_gerenciaveis_ordenadas_sem_as_descartadas(
        self, _now,
    ):
        self.client.force_authenticate(self.secretaria)
        response = self.client.get(candidates_url(self.origin.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['id'] for row in response.data],
            [self.future_one.id, self.future_two.id],
        )
        self.assertEqual(
            set(response.data[0].keys()),
            {'id', 'title', 'date', 'start_time', 'end_time', 'status'},
        )
        self.assertEqual(response.data[0]['title'], 'Culto Futuro Um')
        self.assertEqual(response.data[0]['date'], '2026-12-31')
        self.assertEqual(response.data[0]['start_time'], '09:00')
        self.assertNotIn(self.no_scale.id, [r['id'] for r in response.data])
        self.assertNotIn(self.cancelled.id, [r['id'] for r in response.data])
        self.assertNotIn(self.past.id, [r['id'] for r in response.data])
        self.assertNotIn(
            self.before_origin.id, [r['id'] for r in response.data],
        )
        self.assertNotIn(self.origin.id, [r['id'] for r in response.data])

    @patch(LOCAL_NOW_PATCH, return_value=FIXED_NOW)
    def test_lideranca_de_departamento_so_ve_atividades_do_proprio_escopo(
        self, _now,
    ):
        self.client.force_authenticate(self.media_leader)
        response = self.client.get(candidates_url(self.origin.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['id'] for row in response.data], [self.future_two.id],
        )

    @patch(LOCAL_NOW_PATCH, return_value=FIXED_NOW)
    def test_sem_escopo_recebe_403_auditado(self, _now):
        for user in (self.volunteer, self.worship_leader):
            self.client.force_authenticate(user)
            response = self.client.get(candidates_url(self.origin.id))
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN, user.email,
            )
            self.assertEqual(response.data['code'], 'scheduling.scope_denied')
            self.assertTrue(AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=user,
            ).exists())
