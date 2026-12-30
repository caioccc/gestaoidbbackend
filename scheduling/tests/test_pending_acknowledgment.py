"""Testes da US8 — ciência de pendências conhecidas (T208).

Cobre registro, idempotência, permissão por escopo, desfazer, invalidação
automática por nova vaga, novo pendente, nova ausência, nova versão publicada
ou alteração relevante, e auditoria sem PII.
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
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Participation,
    PendingAcknowledgment,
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

ACK_URL = '/api/scheduling/activities/{activity_id}/pending-acknowledgment/'
SCALE_URL = '/api/scheduling/activities/{activity_id}/scale/'
DETAIL_URL = '/api/scheduling/activities/{activity_id}/'
OVERVIEW_URL = '/api/scheduling/overview/'
PARTICIPATIONS_URL = '/api/scheduling/participations/'
MONTH = '2026-12'


class PendingAcknowledgmentTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Ciência Fictícia')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.missions = make_department(self.church, name='Missões')
        self.acolhimento = make_department(
            self.church, name='Acolhimento',
        )
        self.siloe = make_team(self.worship, name='Siloé')
        self.aguias = make_team(self.worship, name='Águia da Paz')

        self.media_leader = make_department_user(
            'lider.ciencia.media@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança da Mídia Ciência',
        )
        self.worship_leader = make_department_user(
            'lider.ciencia.louvor@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança do Louvor Ciência',
        )
        self.missions_leader = make_department_user(
            'coord.ciencia.missoes@exemplo.invalid',
            self.church,
            self.missions,
            name='Coordenação da Atividade Ciência',
        )
        self.other_dept_leader = make_department_user(
            'lider.ciencia.acolhimento@exemplo.invalid',
            self.church,
            self.acolhimento,
            name='Liderança do Acolhimento Ciência',
        )
        self.siloe_leader = make_user(
            'lider.ciencia.siloe@exemplo.invalid',
            name='Liderança do Siloé Ciência',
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
            'lider.ciencia.aguias@exemplo.invalid',
            name='Liderança da Águia Ciência',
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
            'secretaria.ciencia@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Ciência',
        )
        self.pastor = make_user_with_membership(
            'pastor.ciencia@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Ciência',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.ciencia@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Ciência',
        )
        self.admin = make_user(
            'admin.ciencia@exemplo.invalid',
            name='Admin Ciência',
            church=self.church,
            is_staff=True,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.ciencia@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária Ciência',
        )

        self.activity = make_activity(
            self.church,
            title='Culto da Ciência Fictício',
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
            version=3,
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
            required_count=2,
        )
        self.media_member = make_member(
            self.church, name='Pessoa da Mídia Ciência',
        )
        self.media_collaborator = make_collaborator(
            self.media, member=self.media_member,
        )
        self.media_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=self.media_collaborator,
            status=Participation.Status.PENDING,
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
        self.worship_member = make_member(
            self.church, name='Pessoa do Louvor Ciência',
        )
        self.worship_collaborator = make_collaborator(
            self.worship, member=self.worship_member, team=self.siloe,
        )
        self.worship_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            position=self.vocal_position,
            collaborator=self.worship_collaborator,
            status=Participation.Status.PENDING,
        )
        self.client = APIClient()

    def _ack(self, user, payload=None):
        self.client.force_authenticate(user)
        return self.client.post(
            ACK_URL.format(activity_id=self.activity.id),
            payload if payload is not None else {},
            format='json',
        )

    def _detail(self, user):
        self.client.force_authenticate(user)
        return self.client.get(
            DETAIL_URL.format(activity_id=self.activity.id),
        )

    # ------------------------------------------------------------------ #
    # Registro e estado real
    # ------------------------------------------------------------------ #
    def test_registra_ciencia_com_responsavel_data_e_escopo_sem_mudar_estado(
        self,
    ):
        before = self._detail(self.media_leader)

        response = self._ack(
            self.media_leader, {'reason_category': 'NO_SUBSTITUTE'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            set(response.data.keys()),
            {'activity', 'pending_acknowledgment', 'version'},
        )
        self.assertEqual(response.data['version'], 3)
        self.assertEqual(response.data['activity']['status'], 'OPEN_SLOTS')
        self.assertNotEqual(
            response.data['activity']['status_label'], 'Escala completa',
        )
        self.assertEqual(
            response.data['activity']['status_label'],
            before.data['status_label'],
        )
        self.assertEqual(
            response.data['activity']['coverage'],
            before.data['coverage'],
        )
        ack = response.data['pending_acknowledgment']
        self.assertTrue(ack['active'])
        self.assertEqual(
            ack['acknowledged_by_name'], 'Liderança da Mídia Ciência',
        )
        self.assertIsNotNone(ack['acknowledged_at'])
        self.assertEqual(ack['reason_category'], 'NO_SUBSTITUTE')
        self.assertIsNone(ack['invalidated_at'])
        self.assertEqual(ack['invalidated_reason'], '')

        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertTrue(record.active)
        self.assertEqual(record.church, self.church)
        self.assertEqual(record.acknowledged_by, self.media_leader)
        self.assertEqual(record.scope_department, self.media)
        self.assertEqual(record.reason_category, 'NO_SUBSTITUTE')
        self.assertTrue(record.state_fingerprint)

        self.scale.refresh_from_db()
        self.assertEqual(self.scale.version, 3)
        self.assertEqual(
            ActivityPosition.objects.filter(
                activity=self.activity,
            ).count(),
            2,
        )
        self.media_participation.refresh_from_db()
        self.worship_participation.refresh_from_db()
        self.assertEqual(
            self.media_participation.status, Participation.Status.PENDING,
        )
        self.assertEqual(
            self.worship_participation.status, Participation.Status.PENDING,
        )

        event = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGED,
            actor=self.media_leader,
            entity_type=AuditEvent.EntityType.ACTIVITY,
            entity_id=self.activity.id,
        )
        self.assertEqual(event.church, self.church)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        self.assertEqual(event.metadata.get('scope_type'), 'department')
        self.assertNotIn('Liderança', str(event.metadata))
        self.assertNotIn('exemplo.invalid', str(event.metadata))
        self.assertNotIn('NO_SUBSTITUTE', str(event.metadata))

        detail = self._detail(self.media_leader)
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data['status'], 'OPEN_SLOTS')
        self.assertNotEqual(detail.data['status_label'], 'Escala completa')
        self.assertTrue(detail.data['pending_acknowledgment']['active'])
        self.assertEqual(
            detail.data['pending_acknowledgment']['acknowledged_by_name'],
            'Liderança da Mídia Ciência',
        )
        self.assertTrue(detail.data['can_acknowledge_pending'])

        self.client.force_authenticate(self.media_leader)
        overview = self.client.get(OVERVIEW_URL, {'month': MONTH})
        self.assertEqual(overview.status_code, status.HTTP_200_OK)
        row = next(
            activity for activity in overview.data['activities']
            if activity['id'] == self.activity.id
        )
        self.assertEqual(row['status'], 'OPEN_SLOTS')
        self.assertNotEqual(row['status_label'], 'Escala completa')
        self.assertTrue(row['pending_acknowledgment']['active'])
        self.assertEqual(
            row['pending_acknowledgment']['acknowledged_by_name'],
            'Liderança da Mídia Ciência',
        )
        self.assertTrue(row['can_acknowledge_pending'])

    def test_sem_pendencia_real_retorna_409(self):
        ready = make_activity(
            self.church,
            title='Culto Pronto Fictício',
            occurrence_date=date(2026, 12, 20),
        )
        ActivityDepartment.objects.create(
            activity=ready, department=self.media,
        )
        ready_scale = Scale.objects.create(
            activity=ready,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        ready_section = ScaleSection.objects.create(
            scale=ready_scale, department=self.media,
        )
        ready_position = ActivityPosition.objects.create(
            activity=ready,
            department=self.media,
            function=make_function(self.media, name='Apoio'),
            required_count=1,
        )
        ready_member = make_member(self.church, name='Pessoa Pronta')
        Participation.objects.create(
            scale=ready_scale,
            scale_section=ready_section,
            position=ready_position,
            collaborator=make_collaborator(self.media, member=ready_member),
            status=Participation.Status.CONFIRMED,
        )
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            ACK_URL.format(activity_id=ready.id), {}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data['code'], 'scheduling.no_pending_to_acknowledge',
        )
        self.assertFalse(
            PendingAcknowledgment.objects.filter(activity=ready).exists(),
        )

        draft = make_activity(
            self.church,
            title='Culto em Rascunho Fictício',
            occurrence_date=date(2026, 12, 21),
        )
        ActivityDepartment.objects.create(
            activity=draft, department=self.media,
        )
        draft_scale = Scale.objects.create(
            activity=draft, status=Scale.Status.DRAFT, version=0,
        )
        ScaleSection.objects.create(
            scale=draft_scale, department=self.media,
        )
        ActivityPosition.objects.create(
            activity=draft,
            department=self.media,
            function=make_function(self.media, name='Mesa'),
            required_count=1,
        )
        draft_response = self.client.post(
            ACK_URL.format(activity_id=draft.id), {}, format='json',
        )
        self.assertEqual(
            draft_response.status_code, status.HTTP_409_CONFLICT,
        )
        self.assertEqual(
            draft_response.data['code'],
            'scheduling.no_pending_to_acknowledge',
        )

    def test_validacao_de_categoria_e_categoria_opcional(self):
        invalid = self._ack(
            self.media_leader, {'reason_category': 'OUTRA_COISA'},
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            PendingAcknowledgment.objects.filter(activity=self.activity).exists(),
        )

        optional = self._ack(self.media_leader, {})
        self.assertEqual(optional.status_code, status.HTTP_200_OK)
        self.assertEqual(
            optional.data['pending_acknowledgment']['reason_category'], '',
        )

    def test_registro_e_idempotente(self):
        first = self._ack(
            self.media_leader, {'reason_category': 'NO_SUBSTITUTE'},
        )
        second = self._ack(
            self.media_leader, {'reason_category': 'TEAM_REORGANIZED'},
        )

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(
            first.data['pending_acknowledgment']['id'],
            second.data['pending_acknowledgment']['id'],
        )
        self.assertEqual(
            PendingAcknowledgment.objects.filter(
                activity=self.activity,
            ).count(),
            1,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGED,
            ).count(),
            1,
        )

    # ------------------------------------------------------------------ #
    # Permissões
    # ------------------------------------------------------------------ #
    def test_permissoes_por_escopo(self):
        allowed = (
            self.media_leader,
            self.worship_leader,
            self.siloe_leader,
            self.missions_leader,
            self.admin,
            self.secretaria,
            self.pastor,
            self.admin_tecnico,
        )
        for user in allowed:
            PendingAcknowledgment.objects.filter(
                activity=self.activity,
            ).delete()
            response = self._ack(user, {'reason_category': 'NO_SUBSTITUTE'})
            self.assertEqual(
                response.status_code, status.HTTP_200_OK,
                f'{user} deveria poder registrar: {response.data}',
            )
            self.assertTrue(
                PendingAcknowledgment.objects.filter(
                    activity=self.activity, active=True,
                    acknowledged_by=user,
                ).exists(),
            )

        denied = (
            self.aguias_leader,
            self.other_dept_leader,
            self.volunteer,
        )
        for user in denied:
            PendingAcknowledgment.objects.filter(
                activity=self.activity,
            ).delete()
            response = self._ack(user, {})
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN,
                f'{user} deveria receber 403',
            )
            self.assertEqual(
                response.data['code'], 'scheduling.scope_denied',
            )
            self.assertFalse(
                PendingAcknowledgment.objects.filter(
                    activity=self.activity,
                ).exists(),
            )
            event = AuditEvent.objects.get(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=user,
                result=AuditEvent.Result.DENIED,
            )
            self.assertEqual(event.metadata.get('reason_code'), 'scope_denied')

    # ------------------------------------------------------------------ #
    # Desfazer
    # ------------------------------------------------------------------ #
    def test_desfazer_ciencia_manualmente(self):
        registered = self._ack(self.media_leader, {})
        self.assertEqual(registered.status_code, status.HTTP_200_OK)

        undone = self._ack(self.media_leader, {'undo': True})

        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        self.assertFalse(undone.data['pending_acknowledgment']['active'])
        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertFalse(record.active)
        self.assertIsNotNone(record.undone_at)
        self.assertEqual(record.undone_by, self.media_leader)
        undo_event = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGED,
            actor=self.media_leader,
            metadata__reason_code='undo',
        )
        self.assertEqual(undo_event.entity_id, self.activity.id)

        undone_again = self._ack(self.media_leader, {'undo': True})
        self.assertEqual(undone_again.status_code, status.HTTP_200_OK)
        self.assertEqual(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGED,
                metadata__reason_code='undo',
            ).count(),
            1,
        )

        registered_again = self._ack(self.media_leader, {})
        self.assertEqual(registered_again.status_code, status.HTTP_200_OK)
        self.assertTrue(
            registered_again.data['pending_acknowledgment']['active'],
        )
        self.assertNotEqual(
            registered_again.data['pending_acknowledgment']['id'],
            registered.data['pending_acknowledgment']['id'],
        )
        self.assertEqual(
            PendingAcknowledgment.objects.filter(
                activity=self.activity, active=True,
            ).count(),
            1,
        )

    # ------------------------------------------------------------------ #
    # Invalidação automática
    # ------------------------------------------------------------------ #
    def test_nova_versao_publicada_invalida_ciencia(self):
        self._ack(self.media_leader, {})
        self.client.force_authenticate(self.media_leader)
        saved = self.client.put(
            SCALE_URL.format(activity_id=self.activity.id),
            {
                'departments': [{
                    'department': self.media.id,
                    'notes': '',
                    'positions': [{
                        'id': self.media_position.id,
                        'function': self.photography.id,
                        'team': None,
                        'required_count': 2,
                        'collaborators': [self.media_collaborator.id],
                    }],
                    'group_assignments': [],
                    'department_assignments': [],
                }],
                'notes': '',
            },
            format='json',
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK, saved.data)

        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertFalse(record.active)
        self.assertIsNotNone(record.invalidated_at)
        self.assertEqual(record.invalidated_reason, 'new_version')
        invalidation = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGMENT_INVALIDATED,
            entity_type=AuditEvent.EntityType.ACTIVITY,
            entity_id=self.activity.id,
        )
        self.assertEqual(invalidation.metadata.get('reason_code'), 'new_version')
        self.assertNotIn('Liderança', str(invalidation.metadata))

        detail = self._detail(self.media_leader)
        self.assertFalse(detail.data['pending_acknowledgment']['active'])
        self.assertEqual(
            detail.data['pending_acknowledgment']['invalidated_reason'],
            'new_version',
        )
        self.assertIsNotNone(
            detail.data['pending_acknowledgment']['invalidated_at'],
        )
        self.assertEqual(detail.data['status'], 'OPEN_SLOTS')
        self.assertTrue(detail.data['can_acknowledge_pending'])

    def test_nova_ausencia_invalida_ciencia(self):
        self._ack(self.media_leader, {})
        self.client.force_authenticate(self.media_leader)
        absence = self.client.post(
            f'{PARTICIPATIONS_URL}{self.media_participation.id}/absence/',
            {'reason': 'Compromisso fictício'},
            format='json',
        )
        self.assertEqual(absence.status_code, status.HTTP_201_CREATED)

        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertFalse(record.active)
        self.assertIsNotNone(record.invalidated_at)
        self.assertEqual(record.invalidated_reason, 'state_changed')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=(
                    AuditEvent.Action
                    .SCHEDULE_PENDING_ACKNOWLEDGMENT_INVALIDATED
                ),
                actor=self.media_leader,
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=self.activity.id,
                metadata__reason_code='state_changed',
            ).exists(),
        )
        detail = self._detail(self.media_leader)
        self.assertEqual(detail.data['status'], 'OPEN_SLOTS')
        self.assertNotEqual(detail.data['status_label'], 'Escala completa')

    def test_novo_pendente_de_confirmacao_invalida_ciencia_na_leitura(self):
        self._ack(self.media_leader, {})
        new_member = make_member(
            self.church, name='Pessoa Nova Pendente Ciência',
        )
        new_collaborator = make_collaborator(
            self.media, member=new_member,
        )
        new_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=make_function(self.media, name='Apoio'),
            required_count=1,
        )
        Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=new_position,
            collaborator=new_collaborator,
            status=Participation.Status.PENDING,
        )

        detail = self._detail(self.media_leader)

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertFalse(record.active)
        self.assertIsNotNone(record.invalidated_at)
        self.assertEqual(record.invalidated_reason, 'state_changed')
        self.assertFalse(detail.data['pending_acknowledgment']['active'])
        self.assertTrue(
            AuditEvent.objects.filter(
                action=(
                    AuditEvent.Action
                    .SCHEDULE_PENDING_ACKNOWLEDGMENT_INVALIDATED
                ),
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=self.activity.id,
                metadata__reason_code='state_changed',
            ).exists(),
        )

    def test_confirmacao_pendente_resolvida_invalida_ciencia(self):
        self._ack(self.media_leader, {})
        self.client.force_authenticate(self.media_leader)
        confirmed = self.client.post(
            f'{PARTICIPATIONS_URL}{self.media_participation.id}'
            '/confirm-on-behalf/',
            {},
            format='json',
        )
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)

        record = PendingAcknowledgment.objects.get(activity=self.activity)
        self.assertFalse(record.active)
        self.assertIsNotNone(record.invalidated_at)
        self.assertEqual(record.invalidated_reason, 'state_changed')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=(
                    AuditEvent.Action
                    .SCHEDULE_PENDING_ACKNOWLEDGMENT_INVALIDATED
                ),
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=self.activity.id,
            ).exists(),
        )
