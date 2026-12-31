"""Testes da exportação pessoal GET /my-schedule/export/ (US7, T141).

Somente as próprias participações publicadas, em todos os departamentos,
com estado/versão e sem motivo, telefone ou dados de terceiros; a
exportação gera auditoria sem PII.
"""
from datetime import date, time

from django.conf import settings as django_settings
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_member, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import (
    AbsenceNotice,
    ActivityDepartment,
    ActivityPosition,
    Participation,
    Scale,
    ScaleSection,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_function,
    make_scheduling_church,
)

EXPORT_URL = '/api/scheduling/my-schedule/export/'
OFFICIAL_URL = django_settings.FRONTEND_URL.rstrip('/') + '/escalas'
PERSONAL_PHONE = '(83) 99999-1111'
OTHER_PHONE = '(83) 98888-2222'
REASON = 'Motivo sigiloso de exportação 7788'
OTHER_NAME = 'Outra Pessoa Fictícia Exportação'


class MyScheduleExportTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Minha Escala US7')
        self.other_church = make_scheduling_church('Outra Igreja Minha Escala')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.outside = make_department(self.other_church, name='Externo')

        self.user = make_user_with_membership(
            'pessoa.minha.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa da Minha Escala',
        )
        self.member = make_member(
            self.church,
            name='Pessoa da Minha Escala',
            phone=PERSONAL_PHONE,
            user=self.user,
        )
        self.other_member = make_member(
            self.church,
            name=OTHER_NAME,
            phone=OTHER_PHONE,
        )
        self.other_user = make_user_with_membership(
            'outra.pessoa.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name=OTHER_NAME,
        )

        self.activity = make_activity(
            self.church,
            title='Culto da Noite Minha Escala',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
            location='Templo Fictício',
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
        media_function = make_function(self.media, name='Fotografia')
        self.media_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=media_function,
            required_count=2,
        )
        worship_function = make_function(self.worship, name='Vocal')
        self.worship_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.worship,
            function=worship_function,
            required_count=1,
        )
        self.my_media = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=make_collaborator(self.media, member=self.member),
            status=Participation.Status.CONFIRMED,
            source=Participation.Source.LEADER,
        )

        # A mesma pessoa em outro departamento (segunda atividade publicada,
        # versão 4) para cobrir todos os departamentos na exportação pessoal.
        self.second_activity = make_activity(
            self.church,
            title='Ensaio do Louvor Minha Escala',
            occurrence_date=date(2026, 12, 20),
            start_time=time(19, 0),
            end_time=time(21, 0),
            location='Salão Fictício',
        )
        self.second_scale = Scale.objects.create(
            activity=self.second_activity,
            status=Scale.Status.PUBLISHED,
            version=4,
        )
        second_section = ScaleSection.objects.create(
            scale=self.second_scale, department=self.worship,
        )
        second_position = ActivityPosition.objects.create(
            activity=self.second_activity,
            department=self.worship,
            function=worship_function,
            required_count=1,
        )
        self.my_second = Participation.objects.create(
            scale=self.second_scale,
            scale_section=second_section,
            position=second_position,
            collaborator=make_collaborator(
                self.worship, member=self.member,
            ),
            status=Participation.Status.PENDING,
        )

        self.other_participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.media_section,
            position=self.media_position,
            collaborator=make_collaborator(
                self.media, member=self.other_member,
            ),
            status=Participation.Status.CONFIRMED,
        )

        # Escala em rascunho e atividade cancelada não entram.
        draft_activity = make_activity(
            self.church,
            title='Rascunho Fictício Minha Escala',
            occurrence_date=date(2026, 12, 27),
        )
        draft_scale = Scale.objects.create(activity=draft_activity)
        draft_section = ScaleSection.objects.create(
            scale=draft_scale, department=self.media,
        )
        draft_position = ActivityPosition.objects.create(
            activity=draft_activity,
            department=self.media,
            function=media_function,
        )
        Participation.objects.create(
            scale=draft_scale,
            scale_section=draft_section,
            position=draft_position,
            collaborator=self.my_media.collaborator,
            status=Participation.Status.CONFIRMED,
        )
        cancelled_activity = make_activity(
            self.church,
            title='Cancelada Fictícia Minha Escala',
            occurrence_date=date(2026, 12, 28),
        )
        cancelled_activity.status = 'CANCELLED'
        cancelled_activity.save(update_fields=['status'])
        cancelled_scale = Scale.objects.create(
            activity=cancelled_activity, status=Scale.Status.PUBLISHED,
        )
        cancelled_section = ScaleSection.objects.create(
            scale=cancelled_scale, department=self.media,
        )
        cancelled_position = ActivityPosition.objects.create(
            activity=cancelled_activity,
            department=self.media,
            function=media_function,
        )
        Participation.objects.create(
            scale=cancelled_scale,
            scale_section=cancelled_section,
            position=cancelled_position,
            collaborator=self.my_media.collaborator,
            status=Participation.Status.CONFIRMED,
        )

        self.reason_notice = AbsenceNotice.objects.create(
            participation=self.my_second,
            requested_by=self.user,
            reason_text=REASON,
        )
        self.client = APIClient()

    def test_exports_only_own_published_participations(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(EXPORT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        rows = response.data['participations']
        self.assertEqual(
            {row['participation'] for row in rows},
            {self.my_media.id, self.my_second.id},
        )
        self.assertEqual(
            {row['department_name'] for row in rows}, {'Mídia', 'Louvor'},
        )
        self.assertEqual(
            {row['activity_title'] for row in rows},
            {'Culto da Noite Minha Escala', 'Ensaio do Louvor Minha Escala'},
        )
        first = next(
            row for row in rows if row['participation'] == self.my_media.id
        )
        self.assertEqual(first['date'], '2026-12-13')
        self.assertEqual(first['start_time'], '18:30')
        self.assertEqual(first['function_name'], 'Fotografia')
        self.assertEqual(first['status'], 'CONFIRMED')
        self.assertEqual(first['status_label'], 'Confirmada')
        self.assertNotIn(self.other_participation.id, [
            row['participation'] for row in rows
        ])
        payload = str(response.data)
        self.assertNotIn(OTHER_NAME, payload)
        self.assertNotIn(OTHER_PHONE, payload)
        self.assertNotIn('Rascunho Fictício', payload)
        self.assertNotIn('Cancelada Fictícia', payload)

    def test_version_and_updated_at_reflect_latest_published_scale(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(EXPORT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['version'], 4)
        self.assertTrue(response.data['updated_at'].endswith('Z'))
        self.assertEqual(response.data['official_url'], OFFICIAL_URL)
        self.assertEqual(
            response.data['church_name'], 'Igreja Minha Escala US7',
        )
        self.assertIn('Versão 4', response.data['text'])
        self.assertIn('Atualizado em', response.data['text'])
        self.assertIn(OFFICIAL_URL, response.data['text'])

    def test_text_has_state_and_never_exposes_reason_or_phone(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(EXPORT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        text = response.data['text']
        self.assertIn('Culto da Noite Minha Escala', text)
        self.assertIn('Mídia · Fotografia', text)
        self.assertIn('Confirmada', text)
        self.assertIn('Aguardando confirmação', text)
        self.assertIn('Templo Fictício', text)
        for forbidden in (
            REASON, PERSONAL_PHONE, OTHER_PHONE, OTHER_NAME,
            'Motivo', 'CPF',
        ):
            self.assertNotIn(forbidden, text)
            self.assertNotIn(forbidden, str(response.data))
        self.assertNotIn('reason_text', response.data)
        self.assertNotIn('phone', response.data)

    def test_export_without_participations_is_calm_and_empty(self):
        loner = make_user_with_membership(
            'sem.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa Sem Escala',
        )
        self.client.force_authenticate(user=loner)
        response = self.client.get(EXPORT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['participations'], [])
        self.assertEqual(response.data['version'], 1)
        self.assertTrue(response.data['text'].strip())
        self.assertIn('Você ainda não tem escalas publicadas.', response.data['text'])

    def test_requires_authentication(self):
        response = self.client.get(EXPORT_URL)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_export_is_scoped_to_active_church(self):
        other_activity = make_activity(
            self.other_church,
            title='Culto de Outra Igreja Minha Escala',
            occurrence_date=date(2026, 12, 15),
        )
        other_scale = Scale.objects.create(
            activity=other_activity,
            status=Scale.Status.PUBLISHED,
            version=1,
        )
        other_section = ScaleSection.objects.create(
            scale=other_scale, department=self.outside,
        )
        other_position = ActivityPosition.objects.create(
            activity=other_activity,
            department=self.outside,
            function=make_function(self.outside, name='Fotografia'),
        )
        Participation.objects.create(
            scale=other_scale,
            scale_section=other_section,
            position=other_position,
            collaborator=self.my_media.collaborator,
            status=Participation.Status.CONFIRMED,
        )
        self.client.force_authenticate(user=self.user)
        response = self.client.get(EXPORT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertNotIn(
            'Culto de Outra Igreja Minha Escala', str(response.data),
        )
        self.assertEqual(
            {row['participation'] for row in response.data['participations']},
            {self.my_media.id, self.my_second.id},
        )

    def test_export_audits_without_pii(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(EXPORT_URL)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        event = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_EXPORTED,
            actor=self.user,
            church=self.church,
            entity_type=AuditEvent.EntityType.EXPORT,
        )
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        allowed_keys = {
            'source', 'reason_code', 'channel', 'count', 'scope_type',
        }
        self.assertTrue(set(event.metadata).issubset(allowed_keys))
        self.assertNotIn(PERSONAL_PHONE, str(event.metadata))
        self.assertNotIn(REASON, str(event.metadata))
        self.assertNotIn(self.user.email, str(event.metadata))
