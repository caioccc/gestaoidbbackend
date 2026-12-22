"""Testes de privacidade do motivo da ausência (T083).

Regra decidida em 2026-12-21: o motivo é opcional, informado pela liderança no
registro, visível à coordenação do departamento e ao Pastor; o Admin Técnico
só acessa com `allow_admin_technician_reason_access`; colegas não veem; toda
leitura/negativa é auditada; o motivo nunca vai para logs, exportações,
auditoria ou notificações de colegas.
"""
import logging
from datetime import date, time

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    make_member,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership

from scheduling.exceptions import ReasonForbidden
from scheduling.models import (
    AbsenceNotice,
    ActivityDepartment,
    ActivityPosition,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
)
from scheduling.permissions import can_view_reason
from scheduling.serializers import (
    AbsenceNoticeResponseSerializer,
    AbsenceNoticeSerializer,
    absence_notice_reason_payload,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_settings,
    make_team,
)

PARTICIPATIONS_URL = '/api/scheduling/participations/'
GROUP_ASSIGNMENTS_URL = '/api/scheduling/group-assignments/'
REASON = 'Motivo privado fictício 9876'


class AbsencePrivacyTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Privacidade US3')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.siloe = make_team(self.worship, name='Siloé')
        self.outro_grupo = make_team(self.worship, name='Águia da Privacidade')
        self.media_leader = make_department_user(
            'lider.privacidade.media@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança da Mídia Privacidade',
        )
        self.worship_leader = make_department_user(
            'lider.privacidade.louvor@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança do Louvor Privacidade',
        )
        self.pastor = make_user_with_membership(
            'pastor.privacidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Fictício',
        )
        self.secretaria = make_user_with_membership(
            'secretaria.privacidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Fictícia',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.privacidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Fictício',
        )
        self.admin = make_user(
            'admin.privacidade@exemplo.invalid',
            name='Admin Fictício Privacidade',
            church=self.church,
            is_staff=True,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.privacidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Voluntária Privacidade',
        )

        self.activity = make_activity(
            self.church,
            title='Culto Privacidade Fictício',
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
                name='Pessoa Escalada Privacidade',
                user=self.volunteer,
            ),
        )
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=collaborator,
        )
        self.group_assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=self.siloe,
        )
        self.group_notice_assignment = GroupAssignment.objects.create(
            scale=self.scale,
            scale_section=self.worship_section,
            team=self.outro_grupo,
        )
        self.notice = AbsenceNotice.objects.create(
            participation=self.participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text=REASON,
        )
        self.group_notice = AbsenceNotice.objects.create(
            group_assignment=self.group_notice_assignment,
            requested_by=self.worship_leader,
            owner=self.worship_leader,
            reason_text=REASON,
        )
        self.client = APIClient()

    def test_motivo_visivel_para_coordenacao_e_pastor(self):
        for notice in (self.notice, self.group_notice):
            self.assertTrue(can_view_reason(self.pastor, notice))
        self.assertTrue(can_view_reason(self.media_leader, self.notice))
        self.assertTrue(can_view_reason(self.worship_leader, self.group_notice))
        self.assertFalse(can_view_reason(self.worship_leader, self.notice))
        self.assertFalse(can_view_reason(self.media_leader, self.group_notice))
        self.assertFalse(can_view_reason(self.secretaria, self.notice))
        self.assertFalse(can_view_reason(self.volunteer, self.notice))
        self.assertFalse(can_view_reason(self.admin_tecnico, self.notice))
        self.assertFalse(can_view_reason(self.admin_tecnico, self.group_notice))
        self.assertTrue(can_view_reason(self.admin, self.notice))

    def test_admin_tecnico_acessa_somente_com_autorizacao_e_audita(self):
        with self.assertRaises(ReasonForbidden):
            absence_notice_reason_payload(self.notice, self.admin_tecnico)
        denied = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=self.admin_tecnico,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=self.notice.id,
        )
        self.assertEqual(denied.result, AuditEvent.Result.DENIED)
        self.assertEqual(denied.metadata, {'reason_code': 'reason_forbidden'})
        self.assertNotIn(REASON, str(denied.metadata))

        make_settings(
            self.church, allow_admin_technician_reason_access=True,
        )
        payload = absence_notice_reason_payload(
            self.notice, self.admin_tecnico,
        )
        self.assertEqual(payload['reason_text'], REASON)
        self.assertEqual(payload['reason_visibility'], 'DEPARTMENT_PASTOR')
        self.assertTrue(payload['has_reason'])
        viewed = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
            actor=self.admin_tecnico,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=self.notice.id,
        )
        self.assertEqual(viewed.result, AuditEvent.Result.SUCCESS)
        self.assertNotIn(REASON, str(viewed.metadata))

    def test_leitura_do_motivo_e_auditada_sem_conteudo(self):
        payload = absence_notice_reason_payload(self.notice, self.pastor)
        self.assertEqual(payload['reason_text'], REASON)
        self.assertEqual(payload['id'], self.notice.id)
        viewed = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
            actor=self.pastor,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=self.notice.id,
        )
        self.assertEqual(viewed.church, self.church)
        self.assertNotIn(REASON, str(viewed.metadata))
        with self.assertRaises(ReasonForbidden):
            absence_notice_reason_payload(self.group_notice, self.media_leader)

    def test_negacao_de_leitura_e_auditada_sem_motivo(self):
        with self.assertRaises(ReasonForbidden):
            absence_notice_reason_payload(self.notice, self.volunteer)
        denied = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=self.volunteer,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=self.notice.id,
        )
        self.assertEqual(denied.result, AuditEvent.Result.DENIED)
        self.assertEqual(denied.metadata, {'reason_code': 'reason_forbidden'})
        self.assertNotIn(REASON, str(denied.metadata))
        self.assertFalse(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
                actor=self.volunteer,
            ).exists(),
        )

    def test_serializadores_de_ausencia_nao_expoem_o_motivo(self):
        summary = AbsenceNoticeSerializer(self.notice).data
        self.assertEqual(summary['reason_visibility'], 'DEPARTMENT_PASTOR')
        self.assertTrue(summary['has_reason'])
        self.assertNotIn('reason_text', summary)
        self.assertNotIn(REASON, str(summary))

        response = AbsenceNoticeResponseSerializer({
            'id': self.notice.id,
            'status': self.notice.status,
            'status_label': self.notice.get_status_display(),
            'created_at': '2026-12-14T12:00:00Z',
            'requested_by_name': 'Liderança',
        }).data
        self.assertNotIn('reason_text', response)
        self.assertNotIn(REASON, str(response))

    def test_motivo_nao_vai_para_auditoria_logs_nem_exportacoes(self):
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
            self.client.force_authenticate(self.worship_leader)
            absence = self.client.post(
                f'{GROUP_ASSIGNMENTS_URL}{self.group_assignment.id}/absence/',
                {'reason': REASON},
                format='json',
            )
            self.assertEqual(absence.status_code, status.HTTP_201_CREATED)
            self.assertNotIn(REASON, str(absence.data))

            self.client.force_authenticate(self.media_leader)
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

            pdf = self.client.get(
                '/api/scheduling/exports/monthly/pdf/',
                {'month': '2026-12', 'department': self.media.id},
            )
            self.assertEqual(pdf.status_code, status.HTTP_200_OK)
            self.assertNotIn(
                REASON.encode('utf-8'), pdf.content,
            )

            overview = self.client.get(
                '/api/scheduling/overview/',
                {'month': '2026-12'},
            )
            self.assertEqual(overview.status_code, status.HTTP_200_OK)
            self.assertNotIn(REASON, str(overview.data))

            detail = self.client.get(
                f'/api/scheduling/activities/{self.activity.id}/',
            )
            self.assertEqual(detail.status_code, status.HTTP_200_OK)
            self.assertNotIn(REASON, str(detail.data))
        finally:
            root.removeHandler(handler)
            root.setLevel(previous_level)

        for event in AuditEvent.objects.all():
            self.assertNotIn(REASON, str(event.metadata))
            self.assertNotIn(REASON, str(event.route))
        self.assertFalse(
            any(REASON in message for message in records),
            msg='O motivo não pode aparecer em logs operacionais.',
        )
