"""Testes do acesso ao motivo da ausência por escopo (US5, T115).

Regra revisada em 2026-12-27: quem gerencia o escopo da vaga/unidade lê o
motivo (sem flag nem autorização especial por perfil); quem não gerencia
recebe 403 auditado. A leitura e a negativa são auditadas sem o texto do
motivo; listagens, exportações e erros nunca trazem o motivo.
"""
import logging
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
    ActivityServiceRole,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
    TeamRole,
)
from scheduling.permissions import can_view_reason
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_sector,
    make_sector_user,
    make_team,
)

REASON = 'Motivo privado fictício US5 4321'


class ReasonAccessApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Motivo US5')
        self.other_church = make_scheduling_church('Outra Igreja Motivo US5')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.coordination = make_department(self.church, name='Direção')
        self.sector = make_sector(self.church, name='Comunicação')
        self.media.sector = self.sector
        self.media.save(update_fields=['sector'])
        self.siloe = make_team(self.worship, name='Siloé')

        self.media_leader = make_department_user(
            'lider.motivo.media@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Mídia',
        )
        self.media_coordinator = make_department_user(
            'coord.motivo.media@exemplo.invalid',
            self.church,
            self.media,
            role='COORDINATOR',
            name='Coordenação Mídia',
        )
        self.worship_leader = make_department_user(
            'lider.motivo.louvor@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança Louvor',
        )
        self.sector_leader = make_sector_user(
            'lider.motivo.setor@exemplo.invalid',
            self.church,
            self.sector,
            name='Liderança Setor',
        )
        self.group_leader = make_user(
            'lider.motivo.grupo@exemplo.invalid',
            name='Liderança Grupo',
            church=self.church,
        )
        add_membership(self.group_leader, self.church, ChurchMembership.Role.MEMBRO)
        TeamRole.objects.create(
            team=self.siloe, user=self.group_leader, role=TeamRole.Role.LEADER,
        )
        self.coordinator_leader = make_department_user(
            'coord.motivo.atividade@exemplo.invalid',
            self.church,
            self.coordination,
            name='Coordenação da Atividade',
        )
        self.pastor = make_user_with_membership(
            'pastor.motivo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Fictício',
        )
        self.secretaria = make_user_with_membership(
            'secretaria.motivo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Fictícia',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.motivo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Fictício',
        )
        self.admin = make_user(
            'admin.motivo@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.motivo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária',
        )
        self.other_pastor = make_user_with_membership(
            'pastor.motivo.outro@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
            name='Pastor de Outra Igreja',
        )

        self.activity = make_activity(
            self.church,
            title='Culto Motivo Fictício',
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
        ActivityServiceRole.objects.create(
            activity=self.activity,
            name='Dirigente',
            department=self.coordination,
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
        media_function = make_function(self.media, name='Fotografia')
        self.media_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=media_function,
            required_count=1,
        )
        worship_function = make_function(
            self.worship, name='Vocal', team=self.siloe,
        )
        self.worship_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=worship_function,
            team=self.siloe,
            required_count=1,
        )
        collaborator = make_collaborator(
            self.media,
            member=make_member(
                self.church,
                name='Pessoa Escalada Motivo',
                user=self.volunteer,
            ),
        )
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=collaborator,
        )
        self.notice = AbsenceNotice.objects.create(
            participation=self.participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text=REASON,
        )
        self.group_assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=self.siloe,
            status=GroupAssignment.Status.ABSENCE_NOTICED,
        )
        self.group_notice = AbsenceNotice.objects.create(
            group_assignment=self.group_assignment,
            requested_by=self.worship_leader,
            owner=self.worship_leader,
            reason_text=REASON,
        )
        self.client = APIClient()

    def _reason_url(self, notice):
        return f'/api/scheduling/absence-notices/{notice.id}/reason/'

    def _get_reason(self, user, notice):
        self.client.force_authenticate(user=user)
        return self.client.get(self._reason_url(notice))

    def test_scope_managers_read_reason_with_minimal_payload_and_audit(self):
        managers = [
            self.media_leader,
            self.media_coordinator,
            self.sector_leader,
            self.coordinator_leader,
            self.pastor,
            self.secretaria,
            self.admin_tecnico,
            self.admin,
        ]
        for user in managers:
            response = self._get_reason(user, self.notice)

            self.assertEqual(
                response.status_code, status.HTTP_200_OK,
                f'{user.email}: {response.data}',
            )
            self.assertEqual(
                set(response.data.keys()),
                {'id', 'reason_text', 'has_reason'},
            )
            self.assertEqual(response.data['id'], self.notice.id)
            self.assertEqual(response.data['reason_text'], REASON)
            self.assertTrue(response.data['has_reason'])
            viewed = AuditEvent.objects.get(
                action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
                actor=user,
                entity_type=AuditEvent.EntityType.ABSENCE,
                entity_id=self.notice.id,
            )
            self.assertEqual(viewed.result, AuditEvent.Result.SUCCESS)
            self.assertEqual(viewed.church, self.church)
            self.assertNotIn(REASON, str(viewed.metadata))

    def test_group_leader_reads_only_own_group_notice(self):
        response = self._get_reason(self.group_leader, self.group_notice)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['reason_text'], REASON)

        denied = self._get_reason(self.group_leader, self.notice)
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_wrong_department_leader_is_denied_and_audited(self):
        response = self._get_reason(self.worship_leader, self.notice)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.reason_forbidden')
        self.assertNotIn(REASON, str(response.data))
        denied = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=self.worship_leader,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=self.notice.id,
        )
        self.assertEqual(denied.result, AuditEvent.Result.DENIED)
        self.assertEqual(denied.metadata, {'reason_code': 'reason_forbidden'})
        self.assertNotIn(REASON, str(denied.metadata))
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
                actor=self.worship_leader,
            ).exists(),
        )

    def test_volunteer_gets_audited_403_without_reason(self):
        response = self._get_reason(self.volunteer, self.notice)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.reason_forbidden')
        self.assertNotIn(REASON, str(response.data))
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=self.volunteer,
                entity_type=AuditEvent.EntityType.ABSENCE,
                entity_id=self.notice.id,
                result=AuditEvent.Result.DENIED,
            ).exists(),
        )
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
                actor=self.volunteer,
            ).exists(),
        )

    def test_other_church_cannot_read_reason(self):
        response = self._get_reason(self.other_pastor, self.notice)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertNotIn(REASON, str(response.data))
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
                actor=self.other_pastor,
            ).exists(),
        )

    def test_missing_notice_returns_404(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            '/api/scheduling/absence-notices/999999/reason/',
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_requires_authentication(self):
        response = self.client.get(self._reason_url(self.notice))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_no_reason_in_lists_detail_exports_or_logs(self):
        records = []

        class CaptureHandler(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = CaptureHandler()
        root = logging.getLogger()
        previous_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            self.client.force_authenticate(user=self.media_leader)
            notices = self.client.get('/api/scheduling/absence-notices/')
            self.assertEqual(notices.status_code, status.HTTP_200_OK)
            self.assertNotIn(REASON, str(notices.data))

            detail = self.client.get(
                f'/api/scheduling/activities/{self.activity.id}/',
            )
            self.assertEqual(detail.status_code, status.HTTP_200_OK)
            self.assertNotIn(REASON, str(detail.data))

            preview = self.client.get(
                '/api/scheduling/exports/monthly/preview/',
                {'month': '2026-12', 'department': self.media.id},
            )
            self.assertEqual(preview.status_code, status.HTTP_200_OK)
            self.assertNotIn(REASON, str(preview.data))

            text = self.client.get(
                '/api/scheduling/exports/monthly/text/',
                {'month': '2026-12', 'department': self.media.id},
            )
            self.assertEqual(text.status_code, status.HTTP_200_OK)
            self.assertNotIn(REASON, str(text.data))

            denied = self._get_reason(self.volunteer, self.notice)
            self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
            self.assertNotIn(REASON, str(denied.data))
        finally:
            root.removeHandler(handler)
            root.setLevel(previous_level)

        for event in AuditEvent.objects.all():
            self.assertNotIn(REASON, str(event.metadata))
        self.assertFalse(
            any(REASON in message for message in records),
            msg='O motivo não pode aparecer em logs operacionais.',
        )

    def test_can_view_reason_requires_no_special_profile_flag(self):
        fields = {
            field.name
            for field in AbsenceNotice._meta.fields
        }
        self.assertNotIn('allow_admin_technician_reason_access', fields)
        self.assertTrue(can_view_reason(self.admin_tecnico, self.notice))
        self.assertTrue(can_view_reason(self.media_leader, self.notice))
        self.assertFalse(can_view_reason(self.volunteer, self.notice))
