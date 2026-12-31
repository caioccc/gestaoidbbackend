"""Testes da API de atividades da escala mensal (US1 / T034, T046)."""
from datetime import date, time

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_member, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from finance.models import CalendarEvent

from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    Participation,
    Scale,
    ScaleSection,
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

ACTIVITIES_URL = '/api/scheduling/activities/'


class ActivityApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Atividades Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Atividades')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.outside_department = make_department(
            self.other_church, name='Mídia Externa',
        )
        self.function = make_function(self.media, name='Fotografia')
        self.worship_function = make_function(self.worship, name='Vocal')
        self.team = make_team(self.media, name='Câmera')

        self.secretaria = make_user_with_membership(
            'secretaria.atividades@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.leader = make_department_user(
            'lider.atividades@exemplo.invalid',
            self.church,
            self.media,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.atividades@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.other_pastor = make_user_with_membership(
            'pastor.outra.atividades@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
        )
        self.client = APIClient()

    def _payload(self, **extra):
        payload = {
            'date': '2026-12-13',
            'start_time': '18:30',
            'end_time': '20:30',
            'title': 'Atividade Avulsa Fictícia',
            'category': 'evento',
            'requires_scale': True,
        }
        payload.update(extra)
        return payload

    def _post(self, user, payload):
        self.client.force_authenticate(user=user)
        return self.client.post(ACTIVITIES_URL, payload, format='json')

    def _detail(self, user, activity_id):
        self.client.force_authenticate(user=user)
        return self.client.get(f'{ACTIVITIES_URL}{activity_id}/')

    def _patch(self, user, activity_id, payload):
        self.client.force_authenticate(user=user)
        return self.client.patch(
            f'{ACTIVITIES_URL}{activity_id}/', payload, format='json',
        )

    def _cancel(self, user, activity_id):
        self.client.force_authenticate(user=user)
        return self.client.post(f'{ACTIVITIES_URL}{activity_id}/cancel/')

    # ------------------------------------------------------------------ #
    # Criação
    # ------------------------------------------------------------------ #
    def test_secretaria_creates_avulsa_activity_with_departments(self):
        response = self._post(
            self.secretaria,
            self._payload(departments=[self.media.id]),
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        activity = Activity.objects.get(pk=response.data['id'])
        self.assertEqual(activity.church, self.church)
        self.assertEqual(activity.source, Activity.Source.AVULSA)
        self.assertEqual(activity.occurrence_date, date(2026, 12, 13))
        self.assertEqual(activity.start_time, time(18, 30))
        self.assertEqual(response.data['source'], 'AVULSA')
        self.assertEqual(response.data['status'], 'OPEN_SLOTS')
        self.assertEqual(
            response.data['attention'], ['Escala ainda não montada.'],
        )
        self.assertIsNone(response.data['duplicate_warning'])
        self.assertEqual(
            [department['id'] for department in response.data['departments']],
            [self.media.id],
        )
        self.assertEqual(
            response.data['coverage'],
            {'required': 0, 'filled': 0, 'confirmed': 0,
             'pending_confirmation': 0},
        )

    def test_create_without_requires_scale_defaults_to_false(self):
        payload = self._payload()
        payload.pop('requires_scale')

        response = self._post(self.secretaria, payload)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        activity = Activity.objects.get(pk=response.data['id'])
        self.assertFalse(activity.requires_scale)
        self.assertEqual(response.data['status'], 'NO_SCALE')

    def test_duplicate_activity_warns_without_blocking_creation(self):
        first = self._post(self.secretaria, self._payload())
        second = self._post(self.secretaria, self._payload())

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(first.data['duplicate_warning'])
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            second.data['duplicate_warning']['code'],
            'scheduling.activity_duplicate',
        )
        self.assertTrue(second.data['duplicate_warning']['detail'])
        self.assertEqual(
            Activity.objects.filter(
                church=self.church, source=Activity.Source.AVULSA,
            ).count(),
            2,
        )

    def test_duplicate_warning_does_not_cross_churches(self):
        make_activity(
            self.other_church,
            occurrence_date=date(2026, 12, 13),
            title='Atividade Avulsa Fictícia',
            start_time=time(18, 30),
        )

        response = self._post(self.secretaria, self._payload())

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(response.data['duplicate_warning'])

    def test_leader_can_create_inside_own_scope_only(self):
        allowed = self._post(
            self.leader, self._payload(departments=[self.media.id]),
        )
        denied = self._post(
            self.leader, self._payload(departments=[self.worship.id]),
        )
        church_wide = self._post(self.leader, self._payload())

        self.assertEqual(allowed.status_code, status.HTTP_201_CREATED)
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied.data['code'], 'scheduling.scope_denied')
        self.assertEqual(church_wide.status_code, status.HTTP_403_FORBIDDEN)

    def test_volunteer_cannot_create_activity(self):
        response = self._post(self.volunteer, self._payload())

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')

    def test_create_rejects_department_from_another_church(self):
        response = self._post(
            self.secretaria,
            self._payload(departments=[self.outside_department.id]),
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('departments', response.data)

    def test_create_validates_required_fields(self):
        response = self._post(self.secretaria, {'title': ''})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('date', response.data)
        self.assertIn('title', response.data)

    # ------------------------------------------------------------------ #
    # Edição e cancelamento
    # ------------------------------------------------------------------ #
    def test_patch_published_activity_bumps_version_and_audits(self):
        activity = make_activity(self.church, title='Título Fictício')
        Scale.objects.create(
            activity=activity, status=Scale.Status.PUBLISHED, version=2,
        )

        response = self._patch(
            self.secretaria, activity.id, {'title': 'Título Atualizado'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        activity.refresh_from_db()
        scale = Scale.objects.get(activity=activity)
        self.assertEqual(activity.title, 'Título Atualizado')
        self.assertEqual(scale.version, 3)
        self.assertEqual(scale.updated_by, self.secretaria)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_UPDATED,
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=activity.id,
            ).exists(),
        )

    def test_calendar_activity_only_allows_local_fields(self):
        event = CalendarEvent.objects.create(
            church=self.church,
            title='Culto do Calendário',
            category=CalendarEvent.Category.CULTO,
            audience=CalendarEvent.Audience.GENERAL,
            date=date(2026, 12, 13),
            start_time=time(18, 30),
        )
        activity = Activity.objects.create(
            church=self.church,
            calendar_event=event,
            occurrence_date=date(2026, 12, 13),
            source=Activity.Source.CALENDAR,
            title='Culto do Calendário',
            category=CalendarEvent.Category.CULTO,
            start_time=time(18, 30),
        )

        blocked = self._patch(
            self.secretaria, activity.id, {'title': 'Título Local'},
        )
        allowed = self._patch(
            self.secretaria,
            activity.id,
            {
                'requires_scale': False,
                'location': 'Sala Fictícia',
                'description': 'Observação local',
            },
        )

        self.assertEqual(blocked.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(allowed.status_code, status.HTTP_200_OK, allowed.data)
        activity.refresh_from_db()
        self.assertEqual(activity.title, 'Culto do Calendário')
        self.assertFalse(activity.requires_scale)
        self.assertEqual(activity.location, 'Sala Fictícia')

    def test_cancel_preserves_participations_and_bumps_version(self):
        activity = make_activity(self.church)
        scale = Scale.objects.create(
            activity=activity, status=Scale.Status.PUBLISHED, version=1,
        )
        section = ScaleSection.objects.create(scale=scale, department=self.media)
        position = ActivityPosition.objects.create(
            activity=activity, department=self.media, function=self.function,
        )
        collaborator = make_collaborator(self.media)
        Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator=collaborator,
            status=Participation.Status.CONFIRMED,
        )

        response = self._cancel(self.secretaria, activity.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        activity.refresh_from_db()
        scale.refresh_from_db()
        self.assertEqual(activity.status, Activity.Status.CANCELLED)
        self.assertEqual(response.data['status'], 'CANCELLED')
        self.assertEqual(scale.version, 2)
        self.assertEqual(Participation.objects.filter(scale=scale).count(), 1)

    def test_leader_cannot_edit_activity_outside_scope(self):
        activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 20),
            title='Atividade do Louvor',
        )
        ActivityDepartment.objects.create(
            activity=activity, department=self.worship,
        )

        response = self._patch(self.leader, activity.id, {'title': 'Tentativa'})

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        activity.refresh_from_db()
        self.assertEqual(activity.title, 'Atividade do Louvor')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=activity.id,
            ).exists(),
        )

    def test_leader_detail_is_scoped_to_visible_departments(self):
        activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 13),
            title='Culto com Dois Departamentos',
        )
        scale = Scale.objects.create(activity=activity)
        for department, function, collaborator_name in (
            (self.media, self.function, 'Pessoa da Mídia'),
            (self.worship, self.worship_function, 'Pessoa do Louvor'),
        ):
            section = ScaleSection.objects.create(
                scale=scale, department=department,
            )
            position = ActivityPosition.objects.create(
                activity=activity, department=department, function=function,
            )
            Participation.objects.create(
                scale=scale,
                scale_section=section,
                position=position,
                collaborator=make_collaborator(
                    department,
                    manual_name=collaborator_name,
                ),
            )

        response = self._detail(self.leader, activity.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            [department['name'] for department in response.data['departments']],
            ['Mídia'],
        )
        self.assertNotIn('Pessoa do Louvor', response.content.decode('utf-8'))

    def test_leader_cannot_read_activity_outside_scope(self):
        activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 20),
            title='Atividade do Louvor',
        )
        ActivityDepartment.objects.create(
            activity=activity, department=self.worship,
        )

        response = self._detail(self.leader, activity.id)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')

    def test_volunteer_without_scope_cannot_read_general_programming(self):
        activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 24),
            title='Aviso Geral Fictício',
            requires_scale=False,
        )

        detail = self._detail(self.volunteer, activity.id)
        self.client.force_authenticate(self.volunteer)
        listing = self.client.get(ACTIVITIES_URL)

        self.assertEqual(detail.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(detail.data['code'], 'scheduling.scope_denied')
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(listing.data['count'], 0)

    def test_cross_church_activity_is_not_found(self):
        activity = make_activity(self.other_church, title='Atividade Externa')

        response = self._detail(self.secretaria, activity.id)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------------------------ #
    # Detalhe, funções de culto e privacidade
    # ------------------------------------------------------------------ #
    def test_detail_includes_positions_people_and_service_roles(self):
        activity = make_activity(self.church, title='Culto Detalhado')
        scale = Scale.objects.create(
            activity=activity, status=Scale.Status.PUBLISHED, version=1,
        )
        section = ScaleSection.objects.create(scale=scale, department=self.media)
        position = ActivityPosition.objects.create(
            activity=activity,
            department=self.media,
            function=self.function,
            team=self.team,
            required_count=1,
        )
        member = make_member(self.church, name='Pessoa Fictícia Detalhe')
        member.photo.name = 'membros/foto-ficticia.png'
        member.save(update_fields=['photo'])
        collaborator = make_collaborator(self.media, member=member)
        Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator=collaborator,
            status=Participation.Status.CONFIRMED,
        )
        ActivityServiceRole.objects.create(
            activity=activity, name='Dirigente', member=member,
        )
        ActivityServiceRole.objects.create(
            activity=activity, name='Ofertério', team=self.team,
        )
        ActivityServiceRole.objects.create(
            activity=activity, name='Preletor', manual_name='Pessoa Visitante',
        )

        response = self._detail(self.secretaria, activity.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        department = response.data['departments'][0]
        self.assertEqual(department['name'], 'Mídia')
        self.assertEqual(department['positions'][0]['function'], 'Fotografia')
        self.assertEqual(department['positions'][0]['state'], 'CONFIRMED')
        self.assertEqual(
            department['positions'][0]['state_label'], 'confirmada',
        )
        person = department['positions'][0]['people'][0]
        self.assertEqual(person['name'], 'Pessoa Fictícia Detalhe')
        self.assertIn('foto-ficticia.png', person['photo_url'])
        self.assertTrue(person['photo_url'].startswith('http://testserver/'))
        self.assertEqual(
            [role['person'] for role in response.data['service_roles']],
            ['Pessoa Fictícia Detalhe', 'Câmera', 'Pessoa Visitante'],
        )
        self.assertEqual(
            response.data['service_roles'][0]['target_type'], 'MEMBER',
        )
        self.assertEqual(
            response.data['service_roles'][0]['department_name'], '',
        )
        self.assertEqual(
            response.data['service_roles'][0]['assigned_member_name'], '',
        )
        self.assertEqual(response.data['scale']['version'], 1)

    def test_detail_never_exposes_phone_numbers(self):
        activity = make_activity(self.church, title='Culto Privado')
        scale = Scale.objects.create(activity=activity)
        section = ScaleSection.objects.create(scale=scale, department=self.media)
        position = ActivityPosition.objects.create(
            activity=activity, department=self.media, function=self.function,
        )
        member = make_member(
            self.church,
            name='Pessoa Fictícia Telefone',
            phone='(83) 99999-0000',
        )
        collaborator = make_collaborator(self.media, member=member)
        Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator=collaborator,
        )
        manual = Collaborator.objects.create(
            department=self.media,
            source=Collaborator.Source.MANUAL,
            manual_name='Pessoa Manual Fictícia',
            manual_phone='(83) 98888-7777',
        )
        Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=ActivityPosition.objects.create(
                activity=activity,
                department=self.media,
                function=make_function(self.media, name='Apoio'),
            ),
            collaborator=manual,
        )

        response = self._detail(self.secretaria, activity.id)
        content = response.content.decode('utf-8')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('Pessoa Fictícia Telefone', content)
        self.assertNotIn('99999-0000', content)
        self.assertNotIn('98888-7777', content)
        self.assertNotIn('manual_phone', content)
        people = {
            position['function']: position['people'][0]
            for position in response.data['departments'][0]['positions']
        }
        self.assertIsNone(people['Fotografia']['photo_url'])
        self.assertIsNone(people['Apoio']['photo_url'])
