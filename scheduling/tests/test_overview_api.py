"""Testes de contrato da visão mensal (US1 / T034)."""
from datetime import date, time

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_member, make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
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

MONTH = '2026-12'
OVERVIEW_URL = '/api/scheduling/overview/'

STATUS_LABELS = {
    'READY': 'Escala completa',
    'OPEN_SLOTS': 'Falta 1 pessoa',
    'PENDING_CONFIRMATION': 'Falta 1 confirmação',
    'NO_SCALE': 'Não precisa de escala',
    'CANCELLED': 'Cancelada',
}


class OverviewApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Visão Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Visão')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.outside_department = make_department(
            self.other_church, name='Mídia Externa',
        )
        self.photography = make_function(self.media, name='Fotografia')
        self.sound = make_function(self.media, name='Som')
        self.worship_function = make_function(self.worship, name='Vocal')

        self.secretaria = make_user_with_membership(
            'secretaria.visao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.leader = make_department_user(
            'lider.visao@exemplo.invalid',
            self.church,
            self.media,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.visao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.other_church_pastor = make_user_with_membership(
            'pastor.outra.visao@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
        )
        self.client = APIClient()

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _member_collaborator(self, department, name):
        member = make_member(department.church, name=name)
        return make_collaborator(department, member=member)

    def _add_position(self, activity, department, function, *, required_count=1,
                      people=()):
        """Cria vaga e participações. `people` = [(collaborator, status), ...]."""
        scale, _ = Scale.objects.get_or_create(activity=activity)
        section, _ = ScaleSection.objects.get_or_create(
            scale=scale, department=department,
        )
        ActivityDepartment.objects.get_or_create(
            activity=activity, department=department,
        )
        position = ActivityPosition.objects.create(
            activity=activity,
            department=department,
            function=function,
            required_count=required_count,
        )
        for collaborator, participation_status in people:
            Participation.objects.create(
                scale=scale,
                scale_section=section,
                position=position,
                collaborator=collaborator,
                status=participation_status,
            )
        return position

    def _get(self, user, params=None):
        self.client.force_authenticate(user=user)
        return self.client.get(OVERVIEW_URL, params or {'month': MONTH})

    def _activity(self, day, title, **extra):
        return make_activity(
            self.church,
            occurrence_date=date(2026, 12, day),
            title=title,
            **extra,
        )

    # ------------------------------------------------------------------ #
    # Status derivado
    # ------------------------------------------------------------------ #
    def test_overview_derives_all_us1_statuses(self):
        ready = self._activity(6, 'Culto Pronto')
        confirmed_people = [
            (self._member_collaborator(self.media, 'Pessoa Fictícia 1'),
             Participation.Status.CONFIRMED),
            (self._member_collaborator(self.media, 'Pessoa Fictícia 2'),
             Participation.Status.CONFIRMED),
        ]
        self._add_position(
            ready, self.media, self.photography,
            required_count=2, people=confirmed_people,
        )
        missions = make_department(self.church, name='Missões')
        ActivityServiceRole.objects.create(
            activity=ready,
            name='Dirigente do culto',
            department=missions,
            assigned_member=confirmed_people[0][0].member,
        )
        ActivityServiceRole.objects.create(
            activity=ready,
            name='Preletor',
            manual_name='Pessoa Visitante Fictícia',
        )

        open_slots = self._activity(13, 'Culto com Vaga Aberta')
        self._add_position(
            open_slots, self.media, self.photography,
            required_count=2,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 3'),
                Participation.Status.CONFIRMED,
            )],
        )

        pending = self._activity(20, 'Culto com Confirmação Pendente')
        self._add_position(
            pending, self.media, self.sound,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 4'),
                Participation.Status.PENDING,
            )],
        )

        no_scale = self._activity(24, 'Aviso Geral', requires_scale=False)
        cancelled = self._activity(
            27, 'Culto Cancelado', status=Activity.Status.CANCELLED,
        )

        response = self._get(self.secretaria)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        activities = response.data['activities']
        self.assertEqual(
            [row['id'] for row in activities],
            [ready.id, open_slots.id, pending.id, no_scale.id, cancelled.id],
        )
        by_id = {row['id']: row for row in activities}
        self.assertEqual(by_id[ready.id]['status'], 'READY')
        self.assertEqual(by_id[open_slots.id]['status'], 'OPEN_SLOTS')
        self.assertEqual(by_id[pending.id]['status'], 'PENDING_CONFIRMATION')
        self.assertEqual(by_id[no_scale.id]['status'], 'NO_SCALE')
        self.assertEqual(by_id[cancelled.id]['status'], 'CANCELLED')
        for row in activities:
            self.assertEqual(
                row['status_label'], STATUS_LABELS[row['status']],
            )

        self.assertEqual(
            by_id[ready.id]['coverage'],
            {'required': 2, 'filled': 2, 'confirmed': 2,
             'pending_confirmation': 0},
        )
        self.assertEqual(
            by_id[ready.id]['departments'][0]['pending_confirmation'], 0,
        )
        self.assertEqual(
            by_id[ready.id]['departments'][0]['attention_details'], [],
        )
        ready_position = by_id[ready.id]['departments'][0]['positions'][0]
        self.assertEqual(ready_position['state'], 'CONFIRMED')
        self.assertEqual(ready_position['state_label'], 'confirmada')
        self.assertEqual(ready_position['required'], 2)
        self.assertEqual(ready_position['filled'], 2)
        self.assertEqual(
            [person['name'] for person in ready_position['people']],
            ['Pessoa Fictícia 1', 'Pessoa Fictícia 2'],
        )
        self.assertEqual(
            {person['display_state'] for person in ready_position['people']},
            {'CONFIRMED'},
        )
        self.assertEqual(
            [
                (role['name'], role['person'], role['target_type'])
                for role in by_id[ready.id]['service_roles']
            ],
            [
                (
                    'Dirigente do culto',
                    'Departamento · Missões (Pessoa Fictícia 1)',
                    'DEPARTMENT',
                ),
                (
                    'Preletor',
                    'Pessoa Visitante Fictícia',
                    'MANUAL',
                ),
            ],
        )
        self.assertEqual(
            by_id[ready.id]['service_roles'][0]['department_name'],
            'Missões',
        )
        self.assertEqual(
            by_id[ready.id]['service_roles'][0]['assigned_member_name'],
            'Pessoa Fictícia 1',
        )
        self.assertEqual(
            by_id[ready.id]['service_roles'][1]['department_name'], '',
        )
        self.assertEqual(
            by_id[open_slots.id]['coverage'],
            {'required': 2, 'filled': 1, 'confirmed': 1,
             'pending_confirmation': 0},
        )
        self.assertTrue(
            any('Mídia' in item and 'Fotografia' in item
                for item in by_id[open_slots.id]['attention']),
        )
        self.assertEqual(
            by_id[open_slots.id]['departments'][0]['attention_details'],
            ['Fotografia — vaga em aberto.'],
        )
        open_position = by_id[open_slots.id]['departments'][0]['positions'][0]
        self.assertEqual(open_position['state'], 'OPEN')
        self.assertEqual(open_position['state_label'], 'vaga aberta')
        self.assertEqual(open_position['required'], 2)
        self.assertEqual(open_position['filled'], 1)
        self.assertEqual(
            [person['name'] for person in open_position['people']],
            ['Pessoa Fictícia 3'],
        )
        self.assertEqual(
            by_id[pending.id]['departments'][0]['pending_confirmation'], 1,
        )
        self.assertEqual(
            by_id[pending.id]['departments'][0]['attention_details'],
            ['Som — aguardando confirmação.'],
        )
        pending_position = by_id[pending.id]['departments'][0]['positions'][0]
        self.assertEqual(pending_position['required'], 1)
        self.assertEqual(pending_position['filled'], 1)
        self.assertEqual(pending_position['state'], 'PENDING')
        self.assertEqual(
            pending_position['state_label'], 'aguardando confirmação',
        )
        self.assertTrue(
            any('aguardando confirmação' in item
                for item in by_id[pending.id]['attention']),
        )
        self.assertEqual(by_id[no_scale.id]['attention'], [])
        self.assertEqual(by_id[cancelled.id]['attention'], [])

        self.assertEqual(
            response.data['summary'],
            {'activities': 5, 'attention': 2, 'ready': 1},
        )
        self.assertEqual(response.data['month'], MONTH)
        self.assertEqual(
            response.data['scope'],
            {'type': 'church', 'department': None, 'department_name': None},
        )

    def test_pending_confirmation_only_counts_when_department_requires_it(self):
        optional = make_department(
            self.church, name='Som Opcional', confirmation_required=False,
        )
        optional_function = make_function(optional, name='Auxiliar')
        pending_optional = self._activity(6, 'Atividade sem confirmação')
        self._add_position(
            pending_optional, optional, optional_function,
            people=[(
                self._member_collaborator(optional, 'Pessoa Fictícia 5'),
                Participation.Status.PENDING,
            )],
        )

        required = self._activity(13, 'Atividade com confirmação')
        self._add_position(
            required, self.media, self.photography,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 6'),
                Participation.Status.PENDING,
            )],
        )

        response = self._get(self.secretaria)
        by_id = {row['id']: row for row in response.data['activities']}

        self.assertEqual(by_id[pending_optional.id]['status'], 'READY')
        self.assertEqual(
            by_id[pending_optional.id]['coverage']['pending_confirmation'], 0,
        )
        optional_position = by_id[pending_optional.id]['departments'][0][
            'positions'
        ][0]
        self.assertEqual(optional_position['state'], 'ASSIGNED')
        self.assertEqual(optional_position['state_label'], 'escalada')
        self.assertEqual(
            optional_position['people'][0]['display_state'], 'ASSIGNED',
        )
        self.assertEqual(by_id[required.id]['status'], 'PENDING_CONFIRMATION')
        required_position = by_id[required.id]['departments'][0]['positions'][0]
        self.assertEqual(required_position['state'], 'PENDING')

    def test_absence_and_declined_people_open_slots(self):
        absent = self._activity(6, 'Atividade com Ausência')
        self._add_position(
            absent, self.media, self.photography,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 7'),
                Participation.Status.ABSENCE_NOTICED,
            )],
        )
        declined = self._activity(13, 'Atividade com Recusa')
        self._add_position(
            declined, self.media, self.sound,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 8'),
                Participation.Status.DECLINED,
            )],
        )

        response = self._get(self.secretaria)
        by_id = {row['id']: row for row in response.data['activities']}

        self.assertEqual(by_id[absent.id]['status'], 'OPEN_SLOTS')
        self.assertTrue(
            any('ausência avisada' in item
                for item in by_id[absent.id]['attention']),
        )
        self.assertEqual(
            by_id[absent.id]['departments'][0]['attention_details'],
            ['Fotografia — vaga aberta (ausência avisada).'],
        )
        absent_position = by_id[absent.id]['departments'][0]['positions'][0]
        self.assertEqual(absent_position['state'], 'OPEN')
        self.assertEqual(absent_position['people'], [])
        self.assertEqual(by_id[declined.id]['status'], 'OPEN_SLOTS')

    def test_required_activity_without_positions_needs_attention(self):
        activity = self._activity(6, 'Atividade sem vagas definidas')

        response = self._get(self.secretaria)
        row = response.data['activities'][0]

        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertEqual(row['status_label'], 'Falta 1 pessoa')
        self.assertEqual(
            row['coverage'],
            {'required': 0, 'filled': 0, 'confirmed': 0,
             'pending_confirmation': 0},
        )
        self.assertEqual(row['attention'], ['Escala ainda não montada.'])
        self.assertEqual(response.data['summary']['attention'], 1)
        self.assertEqual(response.data['summary']['ready'], 0)

    def test_overview_department_exposes_status_label(self):
        activity = self._activity(20, 'Culto com Confirmação Pendente')
        self._add_position(
            activity, self.media, self.sound,
            people=[(
                self._member_collaborator(
                    self.media, 'Pessoa Fictícia 12',
                ),
                Participation.Status.PENDING,
            )],
        )

        response = self._get(self.secretaria)
        department = response.data['activities'][0]['departments'][0]

        self.assertEqual(department['status'], 'PENDING_CONFIRMATION')
        self.assertEqual(department['status_label'], 'Falta 1 confirmação')

    def test_no_scale_activity_is_never_incomplete(self):
        activity = self._activity(6, 'Aviso Geral', requires_scale=False)
        self._add_position(
            activity, self.media, self.photography,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 9'),
                Participation.Status.PENDING,
            )],
        )

        response = self._get(self.secretaria)
        row = response.data['activities'][0]

        self.assertEqual(row['status'], 'NO_SCALE')
        self.assertEqual(row['attention'], [])
        self.assertEqual(response.data['summary']['attention'], 0)

    # ------------------------------------------------------------------ #
    # Versão, atualização e meses
    # ------------------------------------------------------------------ #
    def test_version_and_updated_at_reflect_the_month(self):
        activity = self._activity(6, 'Culto Versionado')
        Scale.objects.create(activity=activity, version=3)

        response = self._get(self.secretaria)

        self.assertEqual(response.data['version'], 3)
        self.assertIsNotNone(response.data['updated_at'])
        self.assertFalse(response.data['updated_at'].endswith('+00:00'))
        self.assertTrue(response.data['updated_at'].endswith('Z'))

    def test_empty_month_has_safe_defaults(self):
        response = self._get(self.secretaria, {'month': '2027-02'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['version'], 1)
        self.assertIsNone(response.data['updated_at'])
        self.assertEqual(response.data['activities'], [])
        self.assertEqual(
            response.data['summary'],
            {'activities': 0, 'attention': 0, 'ready': 0},
        )

    def test_month_only_returns_activities_from_that_month(self):
        december = self._activity(31, 'Atividade de Dezembro')
        make_activity(
            self.church,
            occurrence_date=date(2026, 11, 30),
            title='Atividade de Novembro',
        )
        make_activity(
            self.church,
            occurrence_date=date(2027, 1, 1),
            title='Atividade de Janeiro',
        )

        response = self._get(self.secretaria)

        self.assertEqual(
            [row['title'] for row in response.data['activities']],
            [december.title],
        )

    def test_month_is_required_and_validated(self):
        self.client.force_authenticate(self.secretaria)

        missing = self.client.get(OVERVIEW_URL)
        invalid = self.client.get(OVERVIEW_URL, {'month': '2026-13'})
        malformed = self.client.get(OVERVIEW_URL, {'month': 'dezembro'})

        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(malformed.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn('Traceback', str(invalid.data))

    def test_calendar_view_uses_the_same_activity_data(self):
        self._activity(6, 'Culto Calendário')

        list_response = self._get(self.secretaria, {'month': MONTH, 'view': 'list'})
        calendar_response = self._get(
            self.secretaria, {'month': MONTH, 'view': 'calendar'},
        )

        self.assertEqual(
            [row['id'] for row in list_response.data['activities']],
            [row['id'] for row in calendar_response.data['activities']],
        )
        self.assertEqual(
            list_response.data['activities'][0]['status'], 'OPEN_SLOTS',
        )
        self.assertEqual(
            calendar_response.data['activities'][0]['status'], 'OPEN_SLOTS',
        )

    # ------------------------------------------------------------------ #
    # Igreja, escopo e privacidade
    # ------------------------------------------------------------------ #
    def test_church_without_settings_uses_safe_defaults(self):
        SchedulingSettings.objects.filter(church=self.church).delete()
        self._activity(6, 'Culto sem Configuração')

        response = self._get(self.secretaria)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data['activities'][0]['status'], 'OPEN_SLOTS',
        )
        self.assertEqual(
            response.data['activities'][0]['attention'],
            ['Escala ainda não montada.'],
        )

    def test_cross_church_activities_are_never_listed(self):
        own = self._activity(6, 'Culto da Igreja Ativa')
        make_activity(
            self.other_church,
            occurrence_date=date(2026, 12, 6),
            title='Culto de Outra Igreja',
        )

        response = self._get(self.secretaria)
        other_response = self._get(
            self.other_church_pastor, {'month': MONTH},
        )

        titles = {row['title'] for row in response.data['activities']}
        self.assertEqual(titles, {own.title})
        self.assertNotIn(
            'Culto da Igreja Ativa',
            {row['title'] for row in other_response.data['activities']},
        )
        self.assertEqual(
            {row['title'] for row in other_response.data['activities']},
            {'Culto de Outra Igreja'},
        )

    def test_department_leader_sees_only_their_scope(self):
        media_activity = self._activity(6, 'Atividade da Mídia')
        self._add_position(
            media_activity, self.media, self.photography,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 10'),
                Participation.Status.CONFIRMED,
            )],
        )
        worship_activity = self._activity(13, 'Atividade do Louvor')
        self._add_position(
            worship_activity, self.worship, self.worship_function,
        )
        general_notice = self._activity(
            20, 'Aviso Geral', requires_scale=False,
        )
        linked_notice = self._activity(
            27, 'Aviso do Louvor', requires_scale=False,
        )
        ActivityDepartment.objects.create(
            activity=linked_notice, department=self.worship,
        )

        leader_response = self._get(self.leader)
        secretaria_response = self._get(self.secretaria)

        self.assertEqual(
            leader_response.data['scope'],
            {
                'type': 'department',
                'department': self.media.id,
                'department_name': 'Mídia',
            },
        )
        self.assertEqual(
            secretaria_response.data['scope'],
            {'type': 'church', 'department': None, 'department_name': None},
        )

        leader_ids = {row['id'] for row in leader_response.data['activities']}
        self.assertIn(media_activity.id, leader_ids)
        self.assertIn(general_notice.id, leader_ids)
        self.assertNotIn(worship_activity.id, leader_ids)
        self.assertNotIn(linked_notice.id, leader_ids)

        leader_media = next(
            row for row in leader_response.data['activities']
            if row['id'] == media_activity.id
        )
        self.assertEqual(
            [department['name'] for department in leader_media['departments']],
            ['Mídia'],
        )
        self.assertEqual(
            {row['id'] for row in secretaria_response.data['activities']},
            {media_activity.id, worship_activity.id,
             general_notice.id, linked_notice.id},
        )

    def test_overview_people_expose_one_tap_confirmation_fields(self):
        activity = self._activity(6, 'Culto com Pendência')
        collaborator = self._member_collaborator(
            self.media, 'Pessoa Fictícia 30',
        )
        position = self._add_position(
            activity, self.media, self.photography,
            people=[(collaborator, Participation.Status.PENDING)],
        )
        participation = Participation.objects.get(position=position)

        leader_response = self._get(self.leader)
        secretary_response = self._get(self.secretaria)

        leader_person = leader_response.data['activities'][0][
            'departments'
        ][0]['positions'][0]['people'][0]
        self.assertEqual(leader_person['participation'], participation.id)
        self.assertTrue(leader_person['can_update_status'])

        secretary_person = secretary_response.data['activities'][0][
            'departments'
        ][0]['positions'][0]['people'][0]
        self.assertEqual(secretary_person['participation'], participation.id)
        self.assertTrue(secretary_person['can_update_status'])

    def test_overview_group_leader_confirms_only_own_group_people(self):
        team = make_team(self.media, name='Câmera')
        group_leader = make_user_with_membership(
            'lider.camera.overview@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=team,
            user=group_leader,
            role=TeamRole.Role.LEADER,
        )
        own_function = make_function(self.media, name='Câmera', team=team)
        activity = self._activity(6, 'Culto com Grupos')
        self._add_position(
            activity,
            self.media,
            own_function,
            people=[(
                self._member_collaborator(self.media, 'Pessoa do Grupo'),
                Participation.Status.PENDING,
            )],
        )
        # A vaga sem team explícito herda o grupo da função.
        ActivityPosition.objects.filter(
            activity=activity, function=own_function,
        ).update(team=None)
        self._add_position(
            activity,
            self.media,
            self.photography,
            people=[(
                self._member_collaborator(self.media, 'Pessoa de Fora'),
                Participation.Status.PENDING,
            )],
        )

        response = self._get(group_leader)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        positions = response.data['activities'][0]['departments'][0][
            'positions'
        ]
        by_function = {
            position['function']: position['people'][0]
            for position in positions
        }
        self.assertTrue(by_function['Câmera']['can_update_status'])
        self.assertFalse(by_function['Fotografia']['can_update_status'])

    def test_activity_status_is_global_and_department_status_is_scoped(self):
        activity = self._activity(6, 'Atividade Mista')
        self._add_position(
            activity, self.media, self.photography,
            people=[(
                self._member_collaborator(self.media, 'Pessoa Fictícia 11'),
                Participation.Status.CONFIRMED,
            )],
        )
        self._add_position(
            activity, self.worship, self.worship_function,
            required_count=2,
        )

        leader_response = self._get(self.leader)
        secretaria_response = self._get(self.secretaria)
        scoped_response = self._get(
            self.secretaria,
            {'month': MONTH, 'scope': f'department:{self.media.id}'},
        )

        for response in (leader_response, secretaria_response, scoped_response):
            row = response.data['activities'][0]
            self.assertEqual(row['status'], 'OPEN_SLOTS')
            self.assertEqual(row['status_label'], 'Faltam 2 pessoas')
        leader_row = leader_response.data['activities'][0]
        self.assertEqual(
            [department['name'] for department in leader_row['departments']],
            ['Mídia'],
        )
        self.assertEqual(
            leader_row['departments'][0]['status'], 'READY',
        )
        self.assertEqual(
            leader_row['departments'][0]['status_label'], 'Escala completa',
        )
        scoped_row = scoped_response.data['activities'][0]
        self.assertEqual(
            scoped_row['departments'][0]['status_label'], 'Escala completa',
        )

    def test_department_scope_param_filters_and_requires_permission(self):
        media_activity = self._activity(6, 'Atividade da Mídia')
        self._add_position(
            media_activity, self.media, self.photography,
        )
        self._add_position(
            media_activity, self.worship, self.worship_function,
        )

        self.client.force_authenticate(self.leader)
        response = self.client.get(
            OVERVIEW_URL,
            {'month': MONTH, 'scope': f'department:{self.media.id}'},
        )
        forbidden = self.client.get(
            OVERVIEW_URL,
            {'month': MONTH, 'scope': f'department:{self.worship.id}'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data['scope'],
            {
                'type': 'department',
                'department': self.media.id,
                'department_name': 'Mídia',
            },
        )
        self.assertEqual(
            [department['name']
             for department in response.data['activities'][0]['departments']],
            ['Mídia'],
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(forbidden.data['code'], 'scheduling.scope_denied')

    def test_volunteer_without_scope_is_denied_and_audited(self):
        self._activity(6, 'Culto da Igreja')

        response = self._get(self.volunteer)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                church=self.church,
            ).exists(),
        )

    def test_user_without_active_church_gets_business_error(self):
        user = make_user('sem.igreja.visao@exemplo.invalid')
        self.client.force_authenticate(user=user)

        response = self.client.get(OVERVIEW_URL, {'month': MONTH})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data['code'], 'scheduling.active_church_required',
        )

    def test_pending_acknowledgment_is_visible_and_invalidated_without_hiding_status(
        self,
    ):
        activity = self._activity(13, 'Culto com Ciência')
        self._add_position(activity, self.media, self.photography)
        scale = Scale.objects.get(activity=activity)
        scale.status = Scale.Status.PUBLISHED
        scale.version = 2
        scale.save(update_fields=['status', 'version'])

        self.client.force_authenticate(self.leader)
        ack_response = self.client.post(
            f'/api/scheduling/activities/{activity.id}/pending-acknowledgment/',
            {'reason_category': 'NO_SUBSTITUTE'},
            format='json',
        )
        self.assertEqual(
            ack_response.status_code, status.HTTP_200_OK, ack_response.data,
        )

        response = self._get(self.secretaria)
        row = next(
            item for item in response.data['activities']
            if item['id'] == activity.id
        )
        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertEqual(row['status_label'], 'Falta 1 pessoa')
        self.assertNotEqual(row['status_label'], 'Escala completa')
        ack = row['pending_acknowledgment']
        self.assertTrue(ack['active'])
        self.assertEqual(
            ack['acknowledged_by_name'], self.leader.name,
        )
        self.assertIsNotNone(ack['acknowledged_at'])
        self.assertEqual(ack['reason_category'], 'NO_SUBSTITUTE')
        self.assertIsNone(ack['invalidated_at'])
        self.assertEqual(ack['invalidated_reason'], '')
        self.assertTrue(row['can_acknowledge_pending'])

        scale.version = 3
        scale.save(update_fields=['version'])
        invalidated = self._get(self.secretaria)
        invalidated_row = next(
            item for item in invalidated.data['activities']
            if item['id'] == activity.id
        )
        self.assertEqual(invalidated_row['status'], 'OPEN_SLOTS')
        self.assertEqual(
            invalidated_row['status_label'], 'Falta 1 pessoa',
        )
        self.assertFalse(
            invalidated_row['pending_acknowledgment']['active'],
        )
        self.assertIsNotNone(
            invalidated_row['pending_acknowledgment']['invalidated_at'],
        )
        self.assertEqual(
            invalidated_row['pending_acknowledgment']['invalidated_reason'],
            'new_version',
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action=(
                    AuditEvent.Action
                    .SCHEDULE_PENDING_ACKNOWLEDGMENT_INVALIDATED
                ),
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=activity.id,
            ).exists(),
        )
