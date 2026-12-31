"""Testes da US4 — resolução direta da ausência pela liderança.

Cobre a troca direta via `PUT /activities/<id>/scale/` (`substitutions`),
o histórico `SUBSTITUTED`/`replaces_name`, o substituto que volta a se
ausentar, o encerramento do aviso original e a ausência de endpoints de
convite/aceite/aprovação de cobertura.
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

SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
OVERVIEW_URL = '/api/scheduling/overview/'
PARTICIPATIONS_URL = '/api/scheduling/participations/'
ABSENCE_NOTICES_URL = '/api/scheduling/absence-notices/'
REASON = 'Motivo reservado da ausência fictícia 4321'


class AbsenceResolutionApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Resolução US4')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.missions = make_department(self.church, name='Missões')
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')

        self.media_leader = make_department_user(
            'lider.resolucao.media@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança da Mídia Resolução',
        )
        self.worship_leader = make_department_user(
            'lider.resolucao.louvor@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança do Louvor Resolução',
        )
        self.siloe_leader = make_user(
            'lider.resolucao.siloe@exemplo.invalid',
            name='Liderança do Siloé Resolução',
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
            'lider.resolucao.aguias@exemplo.invalid',
            name='Liderança da Águia Resolução',
            church=self.church,
        )
        add_membership(
            self.aguias_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(
            team=self.aguias, user=self.aguias_leader,
            role=TeamRole.Role.LEADER,
        )
        self.missions_leader = make_department_user(
            'lider.resolucao.missoes@exemplo.invalid',
            self.church,
            self.missions,
            name='Liderança de Missões Resolução',
        )
        self.volunteer = make_user_with_membership(
            'voluntario.resolucao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária Resolução',
        )

        self.activity = make_activity(
            self.church,
            title='Culto Resolução Fictício',
            occurrence_date=date(2026, 12, 14),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.worship,
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=2,
        )
        self.media_section = ScaleSection.objects.create(
            scale=self.scale, department=self.media,
        )
        self.worship_section = ScaleSection.objects.create(
            scale=self.scale, department=self.worship,
        )
        self.photography = make_function(self.media, name='Fotografia')
        self.media_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.photography,
            required_count=1,
        )
        self.vocal = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        self.vocal_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=self.vocal,
            team=self.siloe,
            required_count=1,
        )
        self._collaborator_counter = 0
        self.original = self._collaborator(self.media, 'Pessoa Ausente')
        self.substitute = self._collaborator(self.media, 'Pessoa Substituta')
        self.other_media = self._collaborator(self.media, 'Pessoa Colega')
        self.original_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=self.original,
        )
        self.client = APIClient()

    def _collaborator(self, department, name):
        self._collaborator_counter += 1
        member = make_member(
            self.church,
            name=f'{name} {self._collaborator_counter}',
        )
        return make_collaborator(department, member=member)

    def _media_payload(self, *, collaborators, substitutions=None):
        position = {
            'id': self.media_position.id,
            'function': self.photography.id,
            'team': None,
            'required_count': 1,
            'collaborators': [person.id for person in collaborators],
        }
        if substitutions is not None:
            position['substitutions'] = substitutions
        return {
            'departments': [{
                'department': self.media.id,
                'notes': '',
                'positions': [position],
                'group_assignments': [],
                'department_assignments': [],
            }],
            'notes': '',
        }

    def _absence(self, participation, user, reason=REASON):
        self.client.force_authenticate(user)
        return self.client.post(
            f'{PARTICIPATIONS_URL}{participation.id}/absence/',
            {'reason': reason},
            format='json',
        )

    @staticmethod
    def _department(payload, department_id):
        return next(
            department for department in payload['departments']
            if department['id'] == department_id
        )

    def _substitute(self, user=None, substitute=None):
        substitute = substitute or self.substitute
        self.client.force_authenticate(user or self.media_leader)
        return self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._media_payload(
                collaborators=[self.original, substitute],
                substitutions=[{
                    'original': self.original.id,
                    'substitute': substitute.id,
                }],
            ),
            format='json',
        )

    # ------------------------------------------------------------------ #
    # Troca direta e histórico
    # ------------------------------------------------------------------ #
    def test_troca_direta_preserva_substituida_e_encerra_aviso(self):
        absence = self._absence(self.original_participation, self.media_leader)
        self.assertEqual(absence.status_code, status.HTTP_201_CREATED)
        notice = AbsenceNotice.objects.get(
            participation=self.original_participation,
        )
        self.assertEqual(notice.status, AbsenceNotice.Status.OPEN)

        response = self._substitute()

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.original_participation.refresh_from_db()
        self.assertEqual(
            self.original_participation.status,
            Participation.Status.SUBSTITUTED,
        )
        self.assertEqual(
            self.original_participation.substituted_by_name,
            self.substitute.member.name,
        )
        substitute_participation = Participation.objects.get(
            scale=self.scale, collaborator=self.substitute,
        )
        self.assertEqual(
            substitute_participation.status, Participation.Status.PENDING,
        )
        self.scale.refresh_from_db()
        self.assertEqual(self.scale.version, 3)

        notice.refresh_from_db()
        self.assertEqual(notice.status, AbsenceNotice.Status.CLOSED)
        self.assertIsNotNone(notice.closed_at)
        closure_event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=notice.id,
        ).latest('id')
        self.assertEqual(
            closure_event.metadata.get('reason_code'),
            'absence_closed_substitution',
        )
        self.assertNotIn(REASON, str(closure_event.metadata))

        rows = {
            row['collaborator']: row
            for row in response.data['sections'][0]['positions'][0][
                'participations'
            ]
        }
        self.assertNotIn(self.original.id, rows)
        self.assertEqual(rows[self.substitute.id]['status'], 'PENDING')
        self.assertEqual(
            rows[self.substitute.id]['replaces_name'],
            self.original.member.name,
        )

        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        media_row = self._department(detail.data, self.media.id)
        people = media_row['positions'][0]['people']
        self.assertEqual(len(people), 1)
        self.assertEqual(people[0]['name'], self.substitute.member.name)
        self.assertEqual(people[0]['replaces_name'], self.original.member.name)

        overview = self.client.get(
            OVERVIEW_URL, {'month': '2026-12'},
        )
        self.assertEqual(overview.status_code, status.HTTP_200_OK)
        overview_media = self._department(
            overview.data['activities'][0], self.media.id,
        )
        overview_people = overview_media['positions'][0]['people']
        self.assertEqual(
            [person['name'] for person in overview_people],
            [self.substitute.member.name],
        )

    def test_substituto_que_tambem_nao_pode_vai_reabre_a_vaga_com_novo_aviso(
        self,
    ):
        self._absence(self.original_participation, self.media_leader)
        self.assertEqual(self._substitute().status_code, status.HTTP_200_OK)
        original_notice = AbsenceNotice.objects.get(
            participation=self.original_participation,
        )
        self.assertEqual(original_notice.status, AbsenceNotice.Status.CLOSED)
        substitute_participation = Participation.objects.get(
            scale=self.scale, collaborator=self.substitute,
        )

        self.client.force_authenticate(self.media_leader)
        second_absence = self.client.post(
            f'{PARTICIPATIONS_URL}{substitute_participation.id}/absence/',
            {'reason': 'Segundo motivo fictício'},
            format='json',
        )

        self.assertEqual(
            second_absence.status_code, status.HTTP_201_CREATED,
            second_absence.data,
        )
        substitute_participation.refresh_from_db()
        self.assertEqual(
            substitute_participation.status,
            Participation.Status.ABSENCE_NOTICED,
        )
        new_notice = AbsenceNotice.objects.get(
            participation=substitute_participation,
        )
        self.assertEqual(new_notice.status, AbsenceNotice.Status.OPEN)
        self.assertNotEqual(new_notice.id, original_notice.id)
        original_notice.refresh_from_db()
        self.assertEqual(original_notice.status, AbsenceNotice.Status.CLOSED)
        self.original_participation.refresh_from_db()
        self.assertEqual(
            self.original_participation.status,
            Participation.Status.SUBSTITUTED,
        )

        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        department = self._department(detail.data, self.media.id)
        self.assertEqual(department['status'], 'OPEN_SLOTS')
        position = department['positions'][0]
        self.assertEqual(position['state'], 'OPEN')
        self.assertEqual(len(position['people']), 1)
        self.assertEqual(
            position['people'][0]['status'], 'ABSENCE_NOTICED',
        )

    # ------------------------------------------------------------------ #
    # Permissões da troca direta
    # ------------------------------------------------------------------ #
    def _seed_siloe_slot(self):
        first = self._collaborator(self.worship, 'Pessoa Siloé')
        second = self._collaborator(self.worship, 'Pessoa Siloé Nova')
        first.team = self.siloe
        first.save(update_fields=['team'])
        second.team = self.siloe
        second.save(update_fields=['team'])
        participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            position=self.vocal_position,
            collaborator=first,
        )
        absence = self._absence(participation, self.worship_leader)
        self.assertEqual(absence.status_code, status.HTTP_201_CREATED)
        return first, second, participation

    def _siloe_payload(self, first, second):
        return {
            'departments': [{
                'department': self.worship.id,
                'notes': '',
                'positions': [{
                    'id': self.vocal_position.id,
                    'function': self.vocal.id,
                    'team': self.siloe.id,
                    'required_count': 1,
                    'collaborators': [first.id, second.id],
                    'substitutions': [{
                        'original': first.id,
                        'substitute': second.id,
                    }],
                }],
                'group_assignments': [],
                'department_assignments': [],
            }],
            'notes': '',
        }

    def test_lideranca_do_proprio_grupo_troca_pessoa_no_seu_escopo(self):
        first, second, participation = self._seed_siloe_slot()
        self.client.force_authenticate(self.siloe_leader)

        response = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._siloe_payload(first, second),
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        participation.refresh_from_db()
        self.assertEqual(
            participation.status, Participation.Status.SUBSTITUTED,
        )

    def test_lideranca_de_outro_grupo_e_voluntario_recebem_403_auditado(self):
        first, second, participation = self._seed_siloe_slot()
        for user in (self.aguias_leader, self.volunteer):
            self.client.force_authenticate(user)
            payload = self._siloe_payload(first, second)
            response = self.client.put(
                SCALE_URL.format(activity_id=self.activity.id),
                payload,
                format='json',
            )
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN,
                f'{user} deveria receber 403',
            )
            self.assertTrue(
                AuditEvent.objects.filter(
                    action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                    actor=user,
                    result=AuditEvent.Result.DENIED,
                    entity_type=AuditEvent.EntityType.ACTIVITY,
                    entity_id=self.activity.id,
                ).exists(),
                f'A negativa de {user} deveria ser auditada',
            )
            participation.refresh_from_db()
            self.assertEqual(
                participation.status, Participation.Status.ABSENCE_NOTICED,
            )

    def test_lideranca_de_outro_grupo_nao_edita_vaga_com_resposta(self):
        first, second, participation = self._seed_siloe_slot()
        self.client.force_authenticate(self.aguias_leader)
        # O grupo da Águia é de outro time; a estrutura do Siloé não é sua.
        response = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            self._siloe_payload(first, second),
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        participation.refresh_from_db()
        self.assertEqual(
            participation.status, Participation.Status.ABSENCE_NOTICED,
        )

    # ------------------------------------------------------------------ #
    # Sem convite/aceite/aprovação de cobertura
    # ------------------------------------------------------------------ #
    def test_endpoints_de_cobertura_e_alertas_foram_removidos(self):
        self.client.force_authenticate(self.media_leader)
        notice = AbsenceNotice.objects.create(
            participation=self.original_participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text=REASON,
        )

        removed = [
            ('post', f'{ABSENCE_NOTICES_URL}{notice.id}/acknowledge/'),
            (
                'post',
                f'{ABSENCE_NOTICES_URL}{notice.id}/coverage/invite/',
            ),
            ('post', '/api/scheduling/coverage/1/remap/'),
            ('post', '/api/scheduling/coverage/1/close/'),
            ('get', '/api/scheduling/alerts/'),
        ]
        for method, url in removed:
            response = getattr(self.client, method)(url, {}, format='json')
            self.assertEqual(
                response.status_code,
                status.HTTP_404_NOT_FOUND,
                f'{method.upper()} {url} deveria estar removido',
            )

    def test_grupo_unidade_sem_aproximacao_de_convite_nao_expoe_cobertura(self):
        # Time sem vaga nomeada na seção: águia não colide com a vaga do Siloé.
        assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=self.aguias,
        )
        self.client.force_authenticate(self.worship_leader)
        detail = self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        worship_row = self._department(detail.data, self.worship.id)
        row = worship_row['group_assignments'][0]
        self.assertEqual(row['id'], assignment.id)
        self.assertNotIn('invites', row)
        self.assertNotIn('coverage', row)
        self.assertNotIn('approval', str(detail.data).lower())
