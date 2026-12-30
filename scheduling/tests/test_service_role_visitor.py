"""Flag `is_visitor` nas funções de culto (destaque de visitante)."""
from datetime import date

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_member
from accounts.models import Member

from scheduling.models import (
    ActivityDepartment,
    ActivityServiceRole,
)
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_department_user,
    make_scheduling_church,
)

DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
OVERVIEW_URL = '/api/scheduling/overview/'


class ServiceRoleVisitorFlagTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Visitante Fictícia')
        self.department = make_department(self.church, name='Louvor')
        self.leader = make_department_user(
            'lider.visitante@exemplo.invalid',
            self.church,
            self.department,
            name='Liderança Visitante',
        )
        self.activity = make_activity(
            self.church,
            title='Culto com Visitante Fictício',
            occurrence_date=date(2026, 12, 14),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.department,
        )
        visitor_member = make_member(
            self.church,
            name='Pessoa Visitante Cadastrada',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
        )
        active_member = make_member(
            self.church,
            name='Pessoa Membro Ativa',
            lifecycle_stage=Member.LifecycleStage.ACTIVE,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Preletor',
            manual_name='Pessoa Visitante Manual',
            sort_order=1,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            member=visitor_member,
            sort_order=2,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Ofertório',
            member=active_member,
            sort_order=3,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Recepção',
            department=self.department,
            assigned_member=visitor_member,
            sort_order=4,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.leader)

    def _by_name(self, roles):
        return {role['name']: role for role in roles}

    def test_detalhe_marca_visitante_sem_marcar_membro_ativo(self):
        response = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        roles = self._by_name(response.data['service_roles'])
        self.assertTrue(roles['Preletor']['is_visitor'])
        self.assertTrue(roles['Dirigente']['is_visitor'])
        self.assertFalse(roles['Ofertório']['is_visitor'])
        self.assertTrue(roles['Recepção']['is_visitor'])

    def test_visao_mensal_tambem_expoe_a_marca(self):
        response = self.client.get(f'{OVERVIEW_URL}?month=2026-12')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        roles = self._by_name(
            response.data['activities'][0]['service_roles'],
        )
        self.assertTrue(roles['Preletor']['is_visitor'])
        self.assertTrue(roles['Dirigente']['is_visitor'])
        self.assertFalse(roles['Ofertório']['is_visitor'])
