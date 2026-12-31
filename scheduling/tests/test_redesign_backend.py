"""Testes dos pré-requisitos de backend do redesign de Escalas.

Cobre ordem de apresentação por atividade, unidade "Departamento
responsável" (DepartmentAssignment), confirmação/ausência, status/atenção,
exportação, cópia, permissões e auditoria sem PII.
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
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    DepartmentAssignment,
    GroupAssignment,
    DepartmentRole,
    Participation,
    Scale,
    ScaleGroupOrder,
    ScaleSection,
    TeamRole,
)
from scheduling.permissions import can_reorder_activity_groups
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_team,
)

SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
GROUP_ORDER_URL = '/api/scheduling/activities/{activity_id}/group-order/'
OVERVIEW_URL = '/api/scheduling/overview/'
EXPORT_URL = '/api/scheduling/exports/monthly/preview/'
DEPT_ASSIGNMENTS_URL = '/api/scheduling/department-assignments/'


class GroupOrderApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Ordem Fictícia')
        self.department = make_department(self.church, name='Louvor')
        self.aguias = make_team(self.department, name='Águia da Paz')
        self.frutos = make_team(
            self.department, name='Frutos do Espírito',
        )
        self.vocal_aguias = make_function(
            self.department, name='Vocal', team=self.aguias,
        )
        self.vocal_frutos = make_function(
            self.department, name='Vocal', team=self.frutos,
        )
        self.member = make_member(self.church, name='Pessoa Fictícia')
        self.aguias_collab = make_collaborator(
            self.department, member=self.member, team=self.aguias,
        )
        self.dept_leader = make_department_user(
            'lider.ordem@exemplo.invalid', self.church, self.department,
        )
        self.activity = make_activity(
            self.church,
            title='Culto da Manhã Fictício',
            occurrence_date=date(2026, 12, 7),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.department,
        )
        self.client = APIClient()
        self._save_scale()

    def _payload(self):
        return {
            'departments': [{
                'department': self.department.id,
                'notes': '',
                'positions': [
                    {
                        'function': self.vocal_aguias.id,
                        'team': self.aguias.id,
                        'required_count': 1,
                        'collaborators': [self.aguias_collab.id],
                    },
                    {
                        'function': self.vocal_frutos.id,
                        'team': self.frutos.id,
                        'required_count': 1,
                        'collaborators': [],
                    },
                ],
                'group_assignments': [],
            }],
            'notes': '',
        }

    def _save_scale(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._payload(),
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response

    def _publish(self):
        response = self.client.post(
            f'/api/scheduling/activities/{self.activity.id}/scale/publish/',
            {}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response

    def _director_user(self):
        user = make_user(
            'dirigente.ordem@exemplo.invalid',
            name='Dirigente Fictício',
            church=self.church,
        )
        add_membership(user, self.church, ChurchMembership.Role.MEMBRO)
        member = make_member(
            self.church, name='Dirigente Fictício', user=user,
        )
        ActivityServiceRole.objects.create(
            activity=self.activity, name='Dirigente', member=member,
        )
        DepartmentRole.objects.create(
            department=self.department,
            user=user,
            role=DepartmentRole.Role.LEADER,
        )
        return user

    def test_reordenar_persiste_devolve_ordenado_e_incrementa_versao(self):
        self._publish()
        before_version = Scale.objects.get(activity=self.activity).version
        director = self._director_user()
        self.client.force_authenticate(director)
        response = self.client.post(
            GROUP_ORDER_URL.format(activity_id=self.activity.id),
            {'teams': [self.frutos.id, self.aguias.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['team'] for row in response.data['group_order']],
            [self.frutos.id, self.aguias.id],
        )
        self.assertEqual(
            [row['order'] for row in response.data['group_order']], [1, 2],
        )
        scale = Scale.objects.get(activity=self.activity)
        self.assertEqual(scale.version, before_version + 1)
        self.assertEqual(
            list(
                ScaleGroupOrder.objects.filter(scale=scale)
                .order_by('sort_order')
                .values_list('team_id', flat=True)
            ),
            [self.frutos.id, self.aguias.id],
        )
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_type=AuditEvent.EntityType.SCHEDULE,
            entity_id=scale.id,
        ).latest('id')
        self.assertEqual(event.metadata.get('reason_code'), 'group_order')
        self.assertEqual(event.metadata.get('count'), 2)

        # Detalhe e visão mensal devolvem grupos já ordenados e numerados.
        self.client.force_authenticate(director)
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        department = detail.data['departments'][0]
        self.assertEqual(
            [row['team_name'] for row in department['group_order']],
            ['Frutos do Espírito', 'Águia da Paz'],
        )
        self.assertEqual(
            [row['team'] for row in department['positions']],
            [self.frutos.name, self.aguias.name],
        )
        self.assertEqual(
            [row['presentation_order'] for row in department['positions']],
            [1, 2],
        )
        self.assertTrue(detail.data['can_reorder_groups'])

        overview = self.client.get(
            OVERVIEW_URL, {'month': '2026-12'},
        )
        overview_dept = overview.data['activities'][0]['departments'][0]
        self.assertEqual(
            [row['team_name'] for row in overview_dept['group_order']],
            ['Frutos do Espírito', 'Águia da Paz'],
        )
        self.assertEqual(
            [row['team'] for row in overview_dept['positions']],
            ['Frutos do Espírito', 'Águia da Paz'],
        )

        export = self.client.get(EXPORT_URL, {
            'month': '2026-12',
            'scope': f'department:{self.department.id}',
            'department': self.department.id,
        })
        export_dept = export.data['activities'][0]['departments'][0]
        self.assertEqual(
            [row['team_name'] for row in export_dept['group_order']],
            ['Frutos do Espírito', 'Águia da Paz'],
        )

        scale_payload = self.client.get(
            SCALE_URL.format(activity_id=self.activity.id),
        )
        section = scale_payload.data['sections'][0]
        self.assertEqual(
            [row['team_name'] for row in section['group_order']],
            ['Frutos do Espírito', 'Águia da Paz'],
        )
        self.assertTrue(scale_payload.data['can_reorder_groups'])

    def test_reordenar_valida_lista_completa_e_sem_duplicidade(self):
        director = self._director_user()
        self.client.force_authenticate(director)
        for teams in (
            [self.aguias.id],
            [self.aguias.id, self.aguias.id],
            [self.aguias.id, 999999],
        ):
            response = self.client.post(
                GROUP_ORDER_URL.format(activity_id=self.activity.id),
                {'teams': teams},
                format='json',
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_permissoes_de_reordenar(self):
        pastor = make_user_with_membership(
            'pastor.ordem@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        secretaria = make_user_with_membership(
            'secretaria.ordem@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        volunteer = make_user_with_membership(
            'voluntario.ordem@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.assertTrue(can_reorder_activity_groups(pastor, self.activity))
        self.assertTrue(
            can_reorder_activity_groups(secretaria, self.activity),
        )
        # Liderança plena do departamento sem a função Dirigente não reordena.
        self.assertFalse(
            can_reorder_activity_groups(self.dept_leader, self.activity),
        )
        self.assertFalse(
            can_reorder_activity_groups(volunteer, self.activity),
        )
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            department=self.department,
        )
        self.assertTrue(
            can_reorder_activity_groups(self.dept_leader, self.activity),
        )
        self.client.force_authenticate(volunteer)
        response = self.client.post(
            GROUP_ORDER_URL.format(activity_id=self.activity.id),
            {'teams': [self.aguias.id, self.frutos.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            result=AuditEvent.Result.DENIED,
            actor=volunteer,
        ).exists())


class DepartmentAssignmentApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Depto Unidade')
        self.department = make_department(self.church, name='Recepção')
        self.other_department = make_department(self.church, name='Som')
        self.function = make_function(self.department, name='Portaria')
        self.member = make_member(self.church, name='Pessoa Fictícia')
        self.collab = make_collaborator(self.department, member=self.member)
        self.dept_leader = make_department_user(
            'lider.recepcao@exemplo.invalid', self.church, self.department,
        )
        self.team_leader = make_user(
            'lider.grupo.recepcao@exemplo.invalid',
            name='Liderança de Grupo Fictícia',
            church=self.church,
        )
        add_membership(
            self.team_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.recepcao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.activity = make_activity(
            self.church,
            title='Culto da Noite Fictício',
            occurrence_date=date(2026, 12, 14),
            start_time=time(19, 30),
            end_time=time(21, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.department,
        )
        self.client = APIClient()

    def _payload(self, *, with_unit=True, with_position=False):
        department_payload = {
            'department': self.department.id,
            'notes': '',
            'positions': (
                [{
                    'function': self.function.id,
                    'team': None,
                    'required_count': 1,
                    'collaborators': [self.collab.id],
                }]
                if with_position else []
            ),
            'group_assignments': [],
            'department_assignments': (
                [{'department': self.department.id}] if with_unit else []
            ),
        }
        return {'departments': [department_payload], 'notes': ''}

    def _save(self, payload=None, user=None):
        self.client.force_authenticate(user or self.dept_leader)
        return self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            payload if payload is not None else self._payload(),
            format='json',
        )

    def _publish(self):
        self.client.force_authenticate(self.dept_leader)
        response = self.client.post(
            f'/api/scheduling/activities/{self.activity.id}/scale/publish/',
            {}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_salva_unidade_coexistindo_com_vagas_nominais(self):
        response = self._save(self._payload(with_position=True))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        section = response.data['sections'][0]
        self.assertEqual(len(section['positions']), 1)
        self.assertEqual(len(section['department_assignments']), 1)
        row = section['department_assignments'][0]
        self.assertEqual(row['department'], self.department.id)
        self.assertEqual(row['department_name'], 'Recepção')
        self.assertEqual(row['status'], DepartmentAssignment.Status.PENDING)
        self.assertEqual(row['status_label'], 'Aguardando confirmação')
        self.assertEqual(
            DepartmentAssignment.objects.filter(
                scale__activity=self.activity,
            ).count(),
            1,
        )

    def test_valida_departamento_responsavel_da_mesma_secao_e_sem_duplicar(self):
        bad_other = self._payload()
        bad_other['departments'][0]['department_assignments'] = [
            {'department': self.other_department.id},
        ]
        self.assertEqual(
            self._save(bad_other).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        bad_dup = self._payload()
        bad_dup['departments'][0]['department_assignments'] = [
            {'department': self.department.id},
            {'department': self.department.id},
        ]
        self.assertEqual(
            self._save(bad_dup).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    def test_lider_de_grupo_nao_altera_unidade_de_departamento(self):
        self._save()
        self.client.force_authenticate(self.team_leader)
        payload = self._payload(with_unit=False)
        payload['departments'][0]['positions'] = []
        response = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            payload, format='json',
        )
        # Sem escopo no departamento, a liderança de grupo é negada.
        self.assertIn(
            response.status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_400_BAD_REQUEST),
        )
        # Presença da unidade continua preservada no banco.
        self.assertEqual(
            DepartmentAssignment.objects.filter(
                scale__activity=self.activity,
            ).count(),
            1,
        )

    def test_status_atencao_confirmacao_e_ausencia(self):
        response = self._save()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.data['status'], 'PENDING_CONFIRMATION')
        self.assertEqual(detail.data['status_label'], 'Falta 1 confirmação')
        department = detail.data['departments'][0]
        self.assertEqual(len(department['department_assignments']), 1)
        self.assertIn(
            'Recepção: aguardando confirmação.',
            department['attention'],
        )
        self.assertNotIn('Escala ainda não montada.', detail.data['attention'])

        self._publish()
        assignment_id = department['department_assignments'][0]['id']
        self.client.force_authenticate(self.dept_leader)
        confirmed = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment_id}/confirm/',
            {}, format='json',
        )
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)
        self.assertEqual(confirmed.data['status'], 'CONFIRMED')
        self.assertEqual(confirmed.data['status_label'], 'Confirmado')
        again = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment_id}/confirm/',
            {}, format='json',
        )
        self.assertEqual(again.status_code, status.HTTP_200_OK)
        self.assertTrue(AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            entity_type=AuditEvent.EntityType.DEPARTMENT_ASSIGNMENT,
            entity_id=assignment_id,
        ).exists())

        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.data['status'], 'READY')
        self.assertEqual(
            detail.data['departments'][0]['department_assignments'][0][
                'state'
            ],
            'CONFIRMED',
        )

        undone = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment_id}/confirm/',
            {'undo': True}, format='json',
        )
        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.assertEqual(undone.data['status'], 'PENDING')
        undone_again = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment_id}/confirm/',
            {'undo': True}, format='json',
        )
        self.assertEqual(undone_again.status_code, status.HTTP_409_CONFLICT)

        absence = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment_id}/absence/',
            {'reason': 'Compromisso fictício'},
            format='json',
        )
        self.assertEqual(absence.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            absence.data['department_assignment']['status'],
            'ABSENCE_NOTICED',
        )
        self.assertNotIn('reason', absence.data)
        notice = AbsenceNotice.objects.get(
            department_assignment_id=assignment_id,
        )
        self.assertEqual(notice.reason_text, 'Compromisso fictício')

        duplicate = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment_id}/absence/',
            {}, format='json',
        )
        self.assertEqual(duplicate.status_code, status.HTTP_409_CONFLICT)

        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.data['status'], 'OPEN_SLOTS')
        self.assertIn(
            'Recepção: ausência avisada.',
            detail.data['departments'][0]['attention'],
        )

    def test_confirmacao_e_ausencia_exigem_gestao_plena_e_escala_publicada(self):
        self._save()
        assignment = DepartmentAssignment.objects.get(
            scale__activity=self.activity,
        )
        self.client.force_authenticate(self.dept_leader)
        draft = self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment.id}/confirm/',
            {}, format='json',
        )
        self.assertEqual(
            draft.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self._publish()
        for user in (self.team_leader, self.volunteer):
            self.client.force_authenticate(user)
            denied = self.client.post(
                f'{DEPT_ASSIGNMENTS_URL}{assignment.id}/confirm/',
                {}, format='json',
            )
            self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
            denied_absence = self.client.post(
                f'{DEPT_ASSIGNMENTS_URL}{assignment.id}/absence/',
                {}, format='json',
            )
            self.assertEqual(
                denied_absence.status_code, status.HTTP_403_FORBIDDEN,
            )
        self.assertTrue(AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            entity_type=AuditEvent.EntityType.DEPARTMENT_ASSIGNMENT,
        ).exists())

    def test_sem_exigir_confirmacao_fica_pronto_escalado(self):
        self.department.confirmation_required = False
        self.department.save(update_fields=['confirmation_required'])
        self._save()
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        department = detail.data['departments'][0]
        self.assertEqual(department['department_assignments'][0]['state'], 'ASSIGNED')
        self.assertEqual(department['status'], 'READY')

    def test_copia_escala_copia_unidade_pendente_e_remove_respondida_permitida(self):
        self._save()
        target = make_activity(
            self.church,
            title='Culto Destino Fictício',
            occurrence_date=date(2026, 12, 21),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        self.client.force_authenticate(self.dept_leader)
        copy_response = self.client.post(
            f'/api/scheduling/activities/{target.id}/scale/copy-from/'
            f'{self.activity.id}/',
            {}, format='json',
        )
        self.assertEqual(copy_response.status_code, status.HTTP_200_OK)
        section = copy_response.data['sections'][0]
        self.assertEqual(len(section['department_assignments']), 1)
        self.assertEqual(
            section['department_assignments'][0]['status'], 'PENDING',
        )
        assignment = DepartmentAssignment.objects.get(
            scale__activity=self.activity,
        )
        assignment.status = DepartmentAssignment.Status.CONFIRMED
        assignment.save(update_fields=['status'])
        removed = self._save(self._payload(with_unit=False))
        self.assertEqual(removed.status_code, status.HTTP_200_OK)
        self.assertFalse(
            DepartmentAssignment.objects.filter(pk=assignment.pk).exists(),
        )

    def test_exportacao_mostra_departamento_responsavel_com_estado(self):
        self._save()
        self._publish()
        assignment = DepartmentAssignment.objects.get(
            scale__activity=self.activity,
        )
        self.client.force_authenticate(self.dept_leader)
        self.client.post(
            f'{DEPT_ASSIGNMENTS_URL}{assignment.id}/confirm/',
            {}, format='json',
        )
        export = self.client.get(EXPORT_URL, {
            'month': '2026-12',
            'scope': f'department:{self.department.id}',
            'department': self.department.id,
        })
        self.assertEqual(export.status_code, status.HTTP_200_OK)
        department = export.data['activities'][0]['departments'][0]
        self.assertEqual(len(department['department_assignments']), 1)
        self.assertEqual(
            department['department_assignments'][0]['line'],
            'Recepção — confirmado',
        )
        self.assertNotIn('1/1', str(export.data))


class DynamicStatusLabelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Rótulos Fictícia')
        self.department = make_department(self.church, name='Louvor')
        self.function = make_function(self.department, name='Vocal')
        self.pastor = make_user_with_membership(
            'pastor.rotulos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.pastor)

    def _activity_with_missing(self, day, required):
        activity = make_activity(
            self.church,
            title=f'Culto Rótulo {day}',
            occurrence_date=date(2026, 12, day),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        ActivityDepartment.objects.create(
            activity=activity, department=self.department,
        )
        ActivityPosition.objects.create(
            activity=activity,
            department=self.department,
            function=self.function,
            required_count=required,
        )
        return activity

    def test_frase_de_status_usa_singular_e_plural(self):
        self._activity_with_missing(7, 1)
        self._activity_with_missing(8, 3)
        response = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        rows = {
            row['date']: row for row in response.data['activities']
        }
        self.assertEqual(rows['2026-12-07']['status_label'], 'Falta 1 pessoa')
        self.assertEqual(rows['2026-12-08']['status_label'], 'Faltam 3 pessoas')

        pending_activity = self._activity_with_missing(9, 2)
        scale = Scale.objects.create(
            activity=pending_activity,
            status=Scale.Status.PUBLISHED,
        )
        section = ScaleSection.objects.create(
            scale=scale, department=self.department,
        )
        position = pending_activity.positions.first()
        for index in range(2):
            collaborator = make_collaborator(
                self.department, manual_name=f'Pessoa Fictícia {index}',
            )
            Participation.objects.create(
                scale=scale,
                scale_section=section,
                position=position,
                collaborator=collaborator,
                status=Participation.Status.PENDING,
            )
        response = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        rows = {
            row['date']: row for row in response.data['activities']
        }
        self.assertEqual(
            rows['2026-12-09']['status_label'],
            'Faltam 2 confirmações',
        )
        self.assertEqual(
            rows['2026-12-09']['departments'][0]['status_label'],
            'Faltam 2 confirmações',
        )


class ServiceRoleOverviewTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Funções Fictícia')
        self.department = make_department(self.church, name='Recepção')
        self.function = make_function(self.department, name='Portaria')
        self.team = make_team(self.department, name='Diáconos')
        self.pastor = make_user_with_membership(
            'pastor.funcoes@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.member = make_member(self.church, name='Pessoa Fictícia 8')
        self.client = APIClient()
        self.client.force_authenticate(self.pastor)

    def _ready_activity(self, day=7):
        activity = make_activity(
            self.church,
            title=f'Culto Funções {day}',
            occurrence_date=date(2026, 12, day),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        ActivityDepartment.objects.create(
            activity=activity, department=self.department,
        )
        position = ActivityPosition.objects.create(
            activity=activity,
            department=self.department,
            function=self.function,
            required_count=1,
        )
        scale = Scale.objects.create(
            activity=activity, status=Scale.Status.PUBLISHED,
        )
        section = ScaleSection.objects.create(
            scale=scale, department=self.department,
        )
        collaborator = make_collaborator(
            self.department, manual_name='Pessoa Fictícia 1',
        )
        Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator=collaborator,
            status=Participation.Status.CONFIRMED,
        )
        return activity

    def test_overview_devolve_notas_e_pessoa_da_funcao_de_culto(self):
        activity = self._ready_activity(7)
        ActivityServiceRole.objects.create(
            activity=activity,
            name='Ofertório',
            team=self.team,
            assigned_member=self.member,
            notes='palavra no ofertório',
            sort_order=0,
        )

        response = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        row = response.data['activities'][0]
        role = row['service_roles'][0]
        self.assertEqual(role['notes'], 'palavra no ofertório')
        self.assertEqual(role['assigned_member_name'], 'Pessoa Fictícia 8')
        self.assertEqual(role['target_type'], 'TEAM')
        self.assertEqual(role['person'], 'Diáconos')
        self.assertTrue(role['has_responsible'])
        self.assertEqual(row['status'], 'READY')

        detail = self.client.get(DETAIL_URL.format(activity_id=activity.id))
        detail_role = detail.data['service_roles'][0]
        self.assertEqual(detail_role['notes'], 'palavra no ofertório')
        self.assertEqual(
            detail_role['assigned_member_name'], 'Pessoa Fictícia 8',
        )

    def test_status_label_proprio_quando_so_falta_responsavel_na_funcao(self):
        activity = self._ready_activity(8)
        ActivityServiceRole.objects.create(
            activity=activity, name='Ofertório', manual_name='   ',
            sort_order=0,
        )

        response = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        row = response.data['activities'][0]
        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertEqual(
            row['status_label'], 'Função de culto sem responsável',
        )
        self.assertEqual(row['attention'], [
            'Função de culto Ofertório ainda sem responsável.',
        ])
        self.assertFalse(row['service_roles'][0]['has_responsible'])

class UnifiedWorshipOrderTests(TestCase):
    """Ordem única dos momentos do culto (grupos + funções de culto)."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Ordem Culto')
        self.worship = make_department(self.church, name='Louvor')
        self.aguias = make_team(self.worship, name='Águia da Paz')
        self.frutos = make_team(self.worship, name='Frutos do Espírito')
        self.vocal_aguias = make_function(
            self.worship, name='Vocal Águia', team=self.aguias,
        )
        self.vocal_frutos = make_function(
            self.worship, name='Vocal Frutos', team=self.frutos,
        )
        self.activity = make_activity(
            self.church,
            title='Culto com Liturgia',
            occurrence_date=date(2026, 12, 20),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.pos_aguias = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=self.vocal_aguias,
            team=self.aguias,
            required_count=1,
        )
        self.pos_frutos = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=self.vocal_frutos,
            team=self.frutos,
            required_count=1,
        )
        self.ofertorio = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Ofertório',
            team=self.aguias,
            sort_order=0,
        )
        self.preletor = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Preletor',
            manual_name='Pessoa Visitante Fictícia',
            sort_order=1,
        )
        self.admin = make_user(
            'admin.ordem.culto@exemplo.invalid',
            name='Admin Ordem',
            church=self.church,
            is_staff=True,
        )
        self.team_leader = make_user(
            'lider.aguias.ordem@exemplo.invalid',
            name='Liderança Águia',
            church=self.church,
        )
        add_membership(
            self.team_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.aguias, user=self.team_leader,
            role=TeamRole.Role.LEADER,
        )
        self.client = APIClient()

    def _order_url(self):
        return f'/api/scheduling/activities/{self.activity.id}/order/'

    def _all_items(self):
        return [
            {'kind': 'TEAM', 'id': self.aguias.id},
            {'kind': 'SERVICE_ROLE', 'id': self.ofertorio.id},
            {'kind': 'SERVICE_ROLE', 'id': self.preletor.id},
            {'kind': 'TEAM', 'id': self.frutos.id},
        ]

    def test_reordenar_momentos_intercala_grupos_e_funcoes_em_todas_as_views(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            self._order_url(), {'items': self._all_items()}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['name'] for row in response.data['order_items']],
            ['Águia da Paz', 'Ofertório', 'Preletor', 'Frutos do Espírito'],
        )
        self.assertEqual(
            [row['order'] for row in response.data['order_items']],
            [1, 2, 3, 4],
        )
        self.scale.refresh_from_db()
        self.assertEqual(self.scale.version, 2)
        self.assertEqual(
            list(
                ActivityOrderItem.objects.filter(scale=self.scale)
                .order_by('sort_order')
                .values_list('kind', 'sort_order'),
            ),
            [('TEAM', 0), ('SERVICE_ROLE', 1),
             ('SERVICE_ROLE', 2), ('TEAM', 3)],
        )
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_id=self.scale.id,
        ).latest('id')
        self.assertEqual(event.metadata.get('reason_code'), 'activity_order')

        detail = self.client.get(DETAIL_URL.format(
            activity_id=self.activity.id,
        ))
        self.assertEqual(
            [role['name'] for role in detail.data['service_roles']],
            ['Ofertório', 'Preletor'],
        )
        self.assertEqual(
            [role['presentation_order']
             for role in detail.data['service_roles']],
            [2, 3],
        )
        positions = detail.data['departments'][0]['positions']
        self.assertEqual(
            [(row['team'], row['team_id'], row['presentation_order'])
             for row in positions],
            [('Águia da Paz', self.aguias.id, 1),
             ('Frutos do Espírito', self.frutos.id, 4)],
        )
        self.assertEqual(
            [(row['kind'], row['order']) for row in detail.data['order_items']],
            [('TEAM', 1), ('SERVICE_ROLE', 2),
             ('SERVICE_ROLE', 3), ('TEAM', 4)],
        )

        overview = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        overview_row = overview.data['activities'][0]
        self.assertIn('color', overview_row['departments'][0])
        self.assertEqual(
            [role['name'] for role in overview_row['service_roles']],
            ['Ofertório', 'Preletor'],
        )
        self.assertEqual(
            [role['presentation_order']
             for role in overview_row['service_roles']],
            [2, 3],
        )
        self.assertEqual(
            [row['order'] for row in overview_row['order_items']],
            [1, 2, 3, 4],
        )

        scale_payload = self.client.get(SCALE_URL.format(
            activity_id=self.activity.id,
        ))
        self.assertEqual(
            [role['name'] for role in scale_payload.data['service_roles']],
            ['Ofertório', 'Preletor'],
        )
        self.assertEqual(
            [row['name'] for row in scale_payload.data['order_items']],
            ['Águia da Paz', 'Ofertório', 'Preletor', 'Frutos do Espírito'],
        )

        export = self.client.get(
            '/api/scheduling/exports/monthly/preview/',
            {'month': '2026-12', 'scope': 'church'},
        )
        export_row = export.data['activities'][0]
        self.assertEqual(
            [row['order'] for row in export_row['order_items']],
            [1, 2, 3, 4],
        )
        self.assertEqual(
            [role['presentation_order']
             for role in export_row['service_roles']],
            [2, 3],
        )

    def test_reordenar_valida_lista_e_permissao(self):
        self.client.force_authenticate(self.team_leader)
        denied = self.client.post(
            self._order_url(), {'items': self._all_items()}, format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.admin)
        incomplete = self.client.post(
            self._order_url(),
            {'items': [{'kind': 'TEAM', 'id': self.aguias.id}]},
            format='json',
        )
        self.assertEqual(incomplete.status_code, status.HTTP_400_BAD_REQUEST)
        duplicate = self.client.post(
            self._order_url(),
            {'items': [
                {'kind': 'TEAM', 'id': self.aguias.id},
                {'kind': 'TEAM', 'id': self.aguias.id},
                {'kind': 'SERVICE_ROLE', 'id': self.ofertorio.id},
                {'kind': 'SERVICE_ROLE', 'id': self.preletor.id},
                {'kind': 'TEAM', 'id': self.frutos.id},
            ]},
            format='json',
        )
        self.assertEqual(duplicate.status_code, status.HTTP_400_BAD_REQUEST)

    def test_funcao_fora_da_ordem_fica_independente_dos_momentos(self):
        self.client.force_authenticate(self.admin)
        dirigente = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            manual_name='Pessoa Dirigente Fictícia',
            sort_order=0,
            in_worship_order=False,
        )

        response = self.client.post(
            self._order_url(), {'items': self._all_items()}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['name'] for row in response.data['order_items']],
            ['Águia da Paz', 'Ofertório', 'Preletor', 'Frutos do Espírito'],
        )
        self.assertNotIn(
            'Dirigente',
            [row['name'] for row in response.data['order_items']],
        )

        including_dirigente = self.client.post(
            self._order_url(),
            {'items': self._all_items() + [
                {'kind': 'SERVICE_ROLE', 'id': dirigente.id},
            ]},
            format='json',
        )
        self.assertEqual(
            including_dirigente.status_code, status.HTTP_400_BAD_REQUEST,
        )

        detail = self.client.get(DETAIL_URL.format(
            activity_id=self.activity.id,
        ))
        detail_role = next(
            role for role in detail.data['service_roles']
            if role['id'] == dirigente.id
        )
        self.assertFalse(detail_role['in_worship_order'])
        self.assertIsNone(detail_role['presentation_order'])
        self.assertNotIn(
            'Dirigente',
            [row['name'] for row in detail.data['order_items']],
        )

        overview = self.client.get(OVERVIEW_URL, {'month': '2026-12'})
        overview_role = next(
            role for role in overview.data['activities'][0]['service_roles']
            if role['id'] == dirigente.id
        )
        self.assertFalse(overview_role['in_worship_order'])
        self.assertIsNone(overview_role['presentation_order'])

        scale_payload = self.client.get(SCALE_URL.format(
            activity_id=self.activity.id,
        ))
        scale_role = next(
            role for role in scale_payload.data['service_roles']
            if role['id'] == dirigente.id
        )
        self.assertFalse(scale_role['in_worship_order'])
        self.assertIsNone(scale_role['presentation_order'])
        self.assertEqual(
            [row['name'] for row in scale_payload.data['order_items']],
            ['Águia da Paz', 'Ofertório', 'Preletor', 'Frutos do Espírito'],
        )

        export = self.client.get(
            '/api/scheduling/exports/monthly/preview/',
            {'month': '2026-12', 'scope': 'church'},
        )
        export_row = export.data['activities'][0]
        export_role = next(
            role for role in export_row['service_roles']
            if role['id'] == dirigente.id
        )
        self.assertFalse(export_role['in_worship_order'])
        self.assertIsNone(export_role['presentation_order'])
        self.assertNotIn(
            'Dirigente',
            [row['name'] for row in export_row['order_items']],
        )

    def test_salvar_escala_persiste_flag_fora_da_ordem(self):
        self.client.force_authenticate(self.admin)
        dirigente = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            manual_name='Pessoa Dirigente Fictícia',
            sort_order=0,
            in_worship_order=False,
        )
        payload = {
            'departments': [{
                'department': self.worship.id,
                'positions': [
                    {
                        'id': self.pos_aguias.id,
                        'function': self.vocal_aguias.id,
                        'team': self.aguias.id,
                        'required_count': 1,
                        'collaborators': [],
                    },
                    {
                        'id': self.pos_frutos.id,
                        'function': self.vocal_frutos.id,
                        'team': self.frutos.id,
                        'required_count': 1,
                        'collaborators': [],
                    },
                ],
            }],
            'service_roles': [
                {
                    'id': self.ofertorio.id,
                    'name': 'Ofertório',
                    'team': self.aguias.id,
                    'in_worship_order': True,
                },
                {
                    'id': self.preletor.id,
                    'name': 'Preletor',
                    'manual_name': 'Pessoa Visitante Fictícia',
                    'in_worship_order': True,
                },
                {
                    'id': dirigente.id,
                    'name': 'Dirigente',
                    'manual_name': 'Pessoa Dirigente Fictícia',
                    'in_worship_order': False,
                },
            ],
        }
        saved = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id), payload,
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        self.assertNotIn(
            'Dirigente', [row['name'] for row in saved.data['order_items']],
        )
        saved_role = next(
            role for role in saved.data['service_roles']
            if role['id'] == dirigente.id
        )
        self.assertFalse(saved_role['in_worship_order'])
        self.assertIsNone(saved_role['presentation_order'])
        dirigente.refresh_from_db()
        self.assertFalse(dirigente.in_worship_order)

    def test_salvar_escala_persiste_ordem_e_lider_de_grupo_nao_reordena(self):
        self.client.force_authenticate(self.admin)
        payload = {
            'departments': [{
                'department': self.worship.id,
                'positions': [
                    {
                        'id': self.pos_aguias.id,
                        'function': self.vocal_aguias.id,
                        'team': self.aguias.id,
                        'required_count': 1,
                        'collaborators': [],
                    },
                    {
                        'id': self.pos_frutos.id,
                        'function': self.vocal_frutos.id,
                        'team': self.frutos.id,
                        'required_count': 1,
                        'collaborators': [],
                    },
                ],
            }],
            'moment_order': [
                {'kind': 'TEAM', 'id': self.frutos.id},
                {'kind': 'SERVICE_ROLE', 'id': self.ofertorio.id},
                {'kind': 'TEAM', 'id': self.aguias.id},
                {'kind': 'SERVICE_ROLE', 'id': self.preletor.id},
            ],
        }
        saved = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id), payload,
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['name'] for row in saved.data['order_items']],
            ['Frutos do Espírito', 'Ofertório',
             'Águia da Paz', 'Preletor'],
        )

        self.client.force_authenticate(self.team_leader)
        leader_payload = {
            'departments': [{
                'department': self.worship.id,
                'positions': [{
                    'id': self.pos_aguias.id,
                    'function': self.vocal_aguias.id,
                    'team': self.aguias.id,
                    'required_count': 1,
                    'collaborators': [],
                }],
            }],
            'moment_order': [
                {'kind': 'TEAM', 'id': self.aguias.id},
                {'kind': 'TEAM', 'id': self.frutos.id},
                {'kind': 'SERVICE_ROLE', 'id': self.ofertorio.id},
                {'kind': 'SERVICE_ROLE', 'id': self.preletor.id},
            ],
        }
        leader_saved = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            leader_payload, format='json',
        )
        self.assertEqual(leader_saved.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['name'] for row in leader_saved.data['order_items']],
            ['Frutos do Espírito', 'Ofertório',
             'Águia da Paz', 'Preletor'],
        )


class ActivityServiceRoleOrderFlagTests(TestCase):
    """Toggle de participar da ordem preserva ids e a ordem já gravada."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Flag Ordem')
        self.worship = make_department(self.church, name='Louvor')
        self.team = make_team(self.worship, name='Frutos')
        self.activity = make_activity(
            self.church,
            title='Culto Flag Ordem',
            occurrence_date=date(2026, 12, 21),
        )
        self.scale = Scale.objects.create(activity=self.activity)
        self.role = ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            manual_name='Pessoa Dirigente Fictícia',
            in_worship_order=False,
        )
        self.admin = make_user(
            'admin.flag.ordem@exemplo.invalid',
            name='Admin Flag',
            church=self.church,
            is_staff=True,
        )
        self.client = APIClient()

    def test_editar_funcoes_preserva_in_worship_order_e_id(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f'/api/scheduling/activities/{self.activity.id}/',
            {'service_roles': [{
                'id': self.role.id,
                'name': 'Dirigente',
                'manual_name': 'Pessoa Dirigente Fictícia',
                'in_worship_order': False,
            }]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.activity.refresh_from_db()
        roles = list(self.activity.service_roles.all())
        self.assertEqual(len(roles), 1)
        self.assertEqual(roles[0].id, self.role.id)
        self.assertFalse(roles[0].in_worship_order)

        response = self.client.patch(
            f'/api/scheduling/activities/{self.activity.id}/',
            {'service_roles': [{
                'id': self.role.id,
                'name': 'Dirigente',
                'manual_name': 'Pessoa Dirigente Fictícia',
                'in_worship_order': True,
            }]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.role.refresh_from_db()
        self.assertTrue(self.role.in_worship_order)


class ScaleDepartmentRemovalTests(TestCase):
    """Tirar um departamento da escala também tira o vínculo da atividade."""

    def setUp(self):
        self.church = make_scheduling_church('Igreja Remoção Depto')
        self.louvor = make_department(self.church, name='Louvor')
        self.missoes = make_department(self.church, name='Missões')
        self.leader = make_department_user(
            'lider.remocao@exemplo.invalid', self.church, self.louvor,
        )
        DepartmentRole.objects.get_or_create(
            user=self.leader, department=self.missoes,
            role=DepartmentRole.Role.LEADER,
            defaults={'is_active': True},
        )
        self.activity = make_activity(
            self.church,
            title='Culto Remoção Fictício',
            occurrence_date=date(2026, 12, 14),
            start_time=time(18, 30),
        )
        self.client = APIClient()

    def _payload(self, department_ids):
        return {
            'departments': [
                {
                    'department': department_id,
                    'positions': [],
                }
                for department_id in department_ids
            ],
        }

    def test_remover_departamento_da_escala_limpa_vinculo_e_detalhe(self):
        self.client.force_authenticate(self.leader)
        saved = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._payload([self.louvor.id, self.missoes.id]),
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(
                ActivityDepartment.objects.filter(
                    activity=self.activity,
                ).values_list('department_id', flat=True),
            ),
            {self.louvor.id, self.missoes.id},
        )

        removed = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._payload([self.missoes.id]),
            format='json',
        )
        self.assertEqual(removed.status_code, status.HTTP_200_OK)
        self.assertFalse(
            ActivityDepartment.objects.filter(
                activity=self.activity, department_id=self.louvor.id,
            ).exists(),
        )
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(
            [department['name'] for department in detail.data['departments']],
            ['Missões'],
        )
