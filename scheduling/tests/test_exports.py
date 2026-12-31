"""Testes da exportação mensal: prévia, PDF, texto, versão e privacidade (T036)."""
import re
import unicodedata
from datetime import date, time
from io import BytesIO
from unittest import mock

from django.conf import settings as django_settings
from django.core.files.base import ContentFile
from django.test import TestCase
from PIL import Image
from pypdf import PdfReader
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_member, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import (
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    ExportSnapshot,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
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

PREVIEW_URL = '/api/scheduling/exports/monthly/preview/'
PDF_URL = '/api/scheduling/exports/monthly/pdf/'
TEXT_URL = '/api/scheduling/exports/monthly/text/'
OFFICIAL_URL = django_settings.FRONTEND_URL.rstrip('/') + '/escalas'
PERSONAL_PHONE = '(83) 99999-0000'
MANUAL_PHONE = '(83) 98888-7777'
INSTITUTIONAL_CONTACT = 'Secretaria: (83) 0000-0000'


def normalize(text):
    """Remove acentos para asserções robustas em texto extraído de PDF."""
    decomposed = unicodedata.normalize('NFKD', text or '')
    return ''.join(char for char in decomposed if not unicodedata.combining(char))


class ExportApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Exportação Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Exportação')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.outside_department = make_department(
            self.other_church, name='Mídia Externa',
        )
        self.photography = make_function(self.media, name='Fotografia')
        self.vocal = make_function(self.worship, name='Vocal')
        self.team = make_team(self.media, name='Equipe Câmera Fictícia')

        make_settings(
            self.church,
            verse='O Senhor é meu pastor, nada me faltará (texto fictício).',
            verse_reference='Sl 23:1',
            verse_translation='Tradução Fictícia',
            footer_message='Mensagem fictícia revisada pela liderança.',
            contact_text=INSTITUTIONAL_CONTACT,
        )

        self.media_activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 13),
            title='Culto da Noite Fictício',
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        self.media_scale = Scale.objects.create(
            activity=self.media_activity,
            status=Scale.Status.PUBLISHED,
            version=2,
        )
        section = ScaleSection.objects.create(
            scale=self.media_scale, department=self.media,
        )
        self.photography_position = ActivityPosition.objects.create(
            activity=self.media_activity,
            department=self.media,
            function=self.photography,
            required_count=1,
        )
        position = self.photography_position
        self.member = make_member(
            self.church,
            name='Pessoa Fictícia Confirmada',
            phone=PERSONAL_PHONE,
        )
        self.collaborator = make_collaborator(self.media, member=self.member)
        Participation.objects.create(
            scale=self.media_scale,
            scale_section=section,
            position=position,
            collaborator=self.collaborator,
            status=Participation.Status.CONFIRMED,
        )
        self.manual = make_collaborator(
            self.media,
            manual_name='Pessoa Manual Fictícia',
            manual_phone=MANUAL_PHONE,
        )
        manual_position = ActivityPosition.objects.create(
            activity=self.media_activity,
            department=self.media,
            function=make_function(self.media, name='Apoio'),
        )
        Participation.objects.create(
            scale=self.media_scale,
            scale_section=section,
            position=manual_position,
            collaborator=self.manual,
            status=Participation.Status.PENDING,
        )
        ActivityServiceRole.objects.create(
            activity=self.media_activity, name='Dirigente', member=self.member,
        )
        ActivityServiceRole.objects.create(
            activity=self.media_activity, name='Ofertório', team=self.team,
        )
        ActivityServiceRole.objects.create(
            activity=self.media_activity, name='Preletor',
            manual_name='Pessoa Visitante Fictícia',
        )
        missions = make_department(self.church, name='Missões')
        ActivityServiceRole.objects.create(
            activity=self.media_activity,
            name='Dirigente do culto',
            department=missions,
            assigned_member=self.member,
        )

        self.no_scale_activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 24),
            title='Aviso Sem Escala Fictício',
            start_time=time(19, 0),
            requires_scale=False,
        )

        self.worship_activity = make_activity(
            self.church,
            occurrence_date=date(2026, 12, 20),
            title='Ensaio do Louvor Fictício',
            start_time=time(19, 30),
        )
        worship_scale = Scale.objects.create(activity=self.worship_activity)
        worship_section = ScaleSection.objects.create(
            scale=worship_scale, department=self.worship,
        )
        worship_position = ActivityPosition.objects.create(
            activity=self.worship_activity,
            department=self.worship,
            function=self.vocal,
        )
        worship_member = make_member(
            self.church, name='Pessoa do Louvor Fictícia',
        )
        Participation.objects.create(
            scale=worship_scale,
            scale_section=worship_section,
            position=worship_position,
            collaborator=make_collaborator(
                self.worship, member=worship_member,
            ),
            status=Participation.Status.CONFIRMED,
        )

        self.secretaria = make_user_with_membership(
            'secretaria.exporta@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.leader = make_department_user(
            'lider.exporta@exemplo.invalid',
            self.church,
            self.media,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.exporta@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.other_pastor = make_user_with_membership(
            'pastor.outra.exporta@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
        )
        self.client = APIClient()
        self._attach_logo()

    def _attach_logo(self):
        buffer = BytesIO()
        Image.new('RGB', (10, 10), color=(255, 255, 255)).save(buffer, format='PNG')
        self.church.logo.save(
            'logo-ficticio.png',
            ContentFile(buffer.getvalue()),
            save=True,
        )

    def tearDown(self):
        try:
            self.church.logo.delete(save=False)
        except Exception:  # noqa: BLE001 - limpeza de teste
            pass
        super().tearDown()

    def _get(self, user, url, params=None):
        self.client.force_authenticate(user=user)
        return self.client.get(
            url, params or {'month': '2026-12'},
        )

    def _pdf_text(self, response):
        reader = PdfReader(BytesIO(response.content))
        return '\n'.join(page.extract_text() or '' for page in reader.pages), reader

    def _configure_worship_order(self):
        camera_team = self.team
        ofertorio_team = make_team(
            self.media, name='Equipe Ofertório Fictícia',
        )
        apoio_team = make_team(self.media, name='Equipe Apoio Fictícia')
        self.photography_position.team = camera_team
        self.photography_position.save(update_fields=['team'])
        manual_position = ActivityPosition.objects.get(
            activity=self.media_activity, function__name='Apoio',
        )
        manual_position.team = apoio_team
        manual_position.save(update_fields=['team'])
        ofertorio = ActivityServiceRole.objects.get(
            activity=self.media_activity, name='Ofertório',
        )
        ofertorio.team = ofertorio_team
        ofertorio.save(update_fields=['team'])
        for role_name in ('Dirigente', 'Dirigente do culto'):
            role = ActivityServiceRole.objects.get(
                activity=self.media_activity, name=role_name,
            )
            role.in_worship_order = False
            role.save(update_fields=['in_worship_order'])
        ActivityOrderItem.objects.create(
            scale=self.media_scale,
            kind=ActivityOrderItem.Kind.TEAM,
            team=camera_team,
            label=camera_team.name,
            sort_order=0,
        )
        ActivityOrderItem.objects.create(
            scale=self.media_scale,
            kind=ActivityOrderItem.Kind.SERVICE_ROLE,
            service_role=ofertorio,
            label=ofertorio.name,
            sort_order=1,
        )
        ActivityOrderItem.objects.create(
            scale=self.media_scale,
            kind=ActivityOrderItem.Kind.TEAM,
            team=apoio_team,
            label=apoio_team.name,
            sort_order=2,
        )
        return camera_team, ofertorio_team, apoio_team

    # ------------------------------------------------------------------ #
    # Prévia
    # ------------------------------------------------------------------ #
    def test_preview_contains_version_update_columns_identity_and_qr(self):
        response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        data = response.data
        self.assertEqual(data['month'], '2026-12')
        self.assertEqual(
            data['scope'],
            {'type': 'church', 'department': None, 'department_name': None},
        )
        self.assertEqual(data['version'], 2)
        self.assertTrue(data['updated_at'].endswith('Z'))
        self.assertEqual(
            [column['key'] for column in data['columns']],
            ['date', 'time', 'activity', 'departments', 'service_roles'],
        )
        self.assertIn('logo-ficticio.png', data['logo_url'])
        self.assertEqual(data['church_name'], 'Igreja Exportação Fictícia')
        self.assertEqual(data['verse_reference'], 'Sl 23:1')
        self.assertEqual(data['verse_translation'], 'Tradução Fictícia')
        self.assertEqual(data['contact_text'], INSTITUTIONAL_CONTACT)
        self.assertEqual(data['official_url'], OFFICIAL_URL)
        self.assertTrue(data['qr_url'].startswith('data:image/png;base64,'))
        titles = [row['title'] for row in data['activities']]
        self.assertEqual(
            titles,
            [
                'Culto da Noite Fictício',
                'Ensaio do Louvor Fictício',
                'Aviso Sem Escala Fictício',
            ],
        )
        no_scale = next(
            row for row in data['activities']
            if row['title'] == 'Aviso Sem Escala Fictício'
        )
        self.assertFalse(no_scale['requires_scale'])
        self.assertEqual(no_scale['departments'], [])
        media_row = next(
            row for row in data['activities']
            if row['title'] == 'Culto da Noite Fictício'
        )
        roles = {
            role['name']: role['person']
            for role in media_row['service_roles']
        }
        self.assertEqual(
            roles['Dirigente do culto'],
            'Departamento · Missões (Pessoa Fictícia Confirmada)',
        )
        self.assertNotIn(PERSONAL_PHONE, response.content.decode('utf-8'))
        self.assertNotIn(MANUAL_PHONE, response.content.decode('utf-8'))

    def test_preview_exposes_position_state_and_names_without_coverage_counts(self):
        response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        activity = next(
            row for row in response.data['activities']
            if row['title'] == 'Culto da Noite Fictício'
        )
        department = activity['departments'][0]
        self.assertNotIn('coverage', department)
        self.assertNotIn('attention', activity)
        positions = {
            position['function']: position
            for position in department['positions']
        }

        photography = positions['Fotografia']
        self.assertEqual(photography['state'], 'CONFIRMED')
        self.assertEqual(photography['state_label'], 'confirmada')
        self.assertEqual(
            photography['line'],
            'Fotografia — confirmada (Pessoa Fictícia Confirmada)',
        )
        self.assertNotIn('required', photography)
        self.assertNotIn('filled', photography)
        self.assertEqual(photography['people'][0]['name'], 'Pessoa Fictícia Confirmada')
        self.assertEqual(photography['people'][0]['status'], 'CONFIRMED')
        self.assertEqual(
            photography['people'][0]['display_state'], 'CONFIRMED',
        )

        support = positions['Apoio']
        self.assertEqual(support['state'], 'PENDING')
        self.assertEqual(support['state_label'], 'aguardando confirmação')
        self.assertEqual(
            support['line'],
            'Apoio — aguardando confirmação (Pessoa Manual Fictícia)',
        )
        self.assertEqual(support['people'][0]['status'], 'PENDING')
        self.assertEqual(support['people'][0]['display_state'], 'PENDING')

    def test_partial_position_reports_open_slots_and_keeps_confirmed_names(self):
        self.photography_position.required_count = 2
        self.photography_position.save(update_fields=['required_count'])

        response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        activity = next(
            row for row in response.data['activities']
            if row['title'] == 'Culto da Noite Fictício'
        )
        photography = next(
            position for position in activity['departments'][0]['positions']
            if position['function'] == 'Fotografia'
        )
        self.assertEqual(photography['state'], 'OPEN')
        self.assertEqual(photography['state_label'], 'vaga aberta')
        self.assertEqual(
            photography['line'],
            'Fotografia — confirmada (Pessoa Fictícia Confirmada); '
            'vaga em aberto',
        )
        self.assertEqual(
            photography['people'][0]['name'], 'Pessoa Fictícia Confirmada',
        )

    def test_text_renders_position_state_without_coverage_counts(self):
        response = self._get(self.secretaria, TEXT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        text = response.data['text']
        self.assertIn(
            'Fotografia — confirmada (Pessoa Fictícia Confirmada)', text,
        )
        self.assertIn(
            'Apoio — aguardando confirmação (Pessoa Manual Fictícia)', text,
        )
        self.assertIn(
            'Dirigente do culto: Departamento · Missões '
            '(Pessoa Fictícia Confirmada)',
            text,
        )
        self.assertNotRegex(text, r'(?<![\d/])1/1(?![\d/])')
        self.assertNotIn('confirmadas', text)
        self.assertNotIn(' vagas', text)

    def test_pdf_renders_position_state_without_coverage_counts(self):
        response = self._get(self.secretaria, PDF_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        text, _reader = self._pdf_text(response)
        plain = ' '.join(normalize(text).split())
        self.assertIn('Fotografia', plain)
        self.assertIn('Pessoa Ficticia Confirmada', plain)
        self.assertIn('Confirmada', plain)
        self.assertIn('Aguardando confirmacao', plain)
        self.assertIn('Apoio', plain)
        self.assertIn('Pessoa Manual Ficticia', plain)
        self.assertIn('Aguardando confirmacao', plain)
        self.assertNotRegex(plain, r'(?<![\d/])1/1(?![\d/])')
        self.assertNotIn(' vagas', plain)

    def test_preview_exposes_unified_worship_moments_and_render_fields(self):
        camera_team, _ofertorio_team, apoio_team = (
            self._configure_worship_order()
        )

        response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        activity = next(
            row for row in response.data['activities']
            if row['title'] == 'Culto da Noite Fictício'
        )
        worship = activity['worship']
        self.assertEqual(
            [moment['kind'] for moment in worship['moments']],
            ['TEAM', 'SERVICE_ROLE', 'TEAM', 'SERVICE_ROLE'],
        )
        self.assertEqual(
            [moment['order'] for moment in worship['moments']],
            [1, 2, 3, 4],
        )
        self.assertEqual(
            worship['moments'][0]['name'], camera_team.name,
        )
        self.assertEqual(
            worship['moments'][0]['department']['name'], 'Mídia',
        )
        self.assertIn('color', worship['moments'][0]['department'])
        self.assertEqual(
            worship['moments'][1]['role']['name'], 'Ofertório',
        )
        self.assertEqual(
            worship['moments'][2]['name'], apoio_team.name,
        )
        self.assertEqual(
            {role['name'] for role in worship['leadership_roles']},
            {'Dirigente', 'Dirigente do culto'},
        )
        self.assertEqual(worship['other_out_of_order_roles'], [])
        self.assertEqual(worship['fallback_departments'], [])
        department = activity['departments'][0]
        self.assertIn('color', department)
        positions = {row['function']: row for row in department['positions']}
        self.assertEqual(
            positions['Fotografia']['team_id'], camera_team.id,
        )
        self.assertIn('id', positions['Fotografia'])
        self.assertIn('open_count', positions['Fotografia'])

    def test_cards_pdf_and_text_follow_unified_moments_without_fixed_roles(self):
        self._configure_worship_order()

        text = self._get(self.secretaria, TEXT_URL).data['text']
        camera_pos = text.index('Equipe Câmera Fictícia')
        ofertorio_pos = text.index('Ofertório')
        apoio_pos = text.index('Equipe Apoio Fictícia')
        self.assertLess(camera_pos, ofertorio_pos)
        self.assertLess(ofertorio_pos, apoio_pos)
        self.assertIn(
            'Dirigente do culto: Departamento · Missões '
            '(Pessoa Fictícia Confirmada)',
            text,
        )

        cards_response = self._get(self.secretaria, PDF_URL)
        self.assertEqual(cards_response.status_code, status.HTTP_200_OK)
        cards_text, _reader = self._pdf_text(cards_response)
        plain = ' '.join(normalize(cards_text).split())
        self.assertIn('Momentos do culto', plain)
        self.assertIn('Fora da ordem', plain)
        self.assertNotIn('Funcoes de culto', plain)
        camera_pos = plain.index(normalize('Equipe Câmera Fictícia'))
        ofertorio_pos = plain.index('Ofertorio')
        apoio_pos = plain.index(normalize('Equipe Apoio Fictícia'))
        self.assertLess(camera_pos, ofertorio_pos)
        self.assertLess(ofertorio_pos, apoio_pos)
        self.assertIn('2o Ofertorio Equipe Ofertorio Ficticia', plain)
        self.assertIn('Confirmada', plain)
        self.assertIn('Aguardando confirmacao', plain)

        matrix_response = self._get(
            self.secretaria,
            PDF_URL,
            params={'month': '2026-12', 'pdf_format': 'matrix'},
        )
        self.assertEqual(matrix_response.status_code, status.HTTP_200_OK)
        matrix_text, _reader = self._pdf_text(matrix_response)
        matrix_plain = ' '.join(normalize(matrix_text).split())
        self.assertIn('Funcoes de culto', matrix_plain)
        self.assertIn('Ofertorio', matrix_plain)
        self.assertIn('Dirigente', matrix_plain)
        self.assertIn(
            normalize('Equipe Ofertório Fictícia'), matrix_plain,
        )
        self.assertIn('Pessoa Ficticia Confirmada', matrix_plain)

    def test_pdf_accepts_cards_and_matrix_formats(self):
        cards = self._get(
            self.secretaria,
            PDF_URL,
            params={'month': '2026-12', 'pdf_format': 'cards'},
        )
        matrix = self._get(
            self.secretaria,
            PDF_URL,
            params={'month': '2026-12', 'pdf_format': 'matrix'},
        )

        self.assertEqual(cards.status_code, status.HTTP_200_OK)
        self.assertTrue(cards.content.startswith(b'%PDF'))
        self.assertIn('escala-2026-12-cards.pdf', cards['Content-Disposition'])
        self.assertEqual(matrix.status_code, status.HTTP_200_OK)
        self.assertTrue(matrix.content.startswith(b'%PDF'))
        self.assertIn('escala-2026-12-matrix.pdf', matrix['Content-Disposition'])

        text, _reader = self._pdf_text(matrix)
        plain = ' '.join(normalize(text).split())
        self.assertIn('Funcoes de culto', plain)
        self.assertIn('Equipes por departamento', plain)
        self.assertIn('Midia', plain)
        self.assertIn('Louvor', plain)
        self.assertIn('Dirigente', plain)
        self.assertIn('Pessoa Ficticia Confirmada', plain)
        self.assertNotRegex(plain, r'(?<![\d/])1/1(?![\d/])')
        self.assertNotIn(' vagas', plain)

    def test_pdf_rejects_unknown_format(self):
        response = self._get(
            self.secretaria,
            PDF_URL,
            params={'month': '2026-12', 'pdf_format': 'poster'},
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data['detail'], 'Formato de PDF inválido.')

    def test_preview_without_settings_uses_safe_defaults(self):
        SchedulingSettings.objects.filter(church=self.church).delete()

        response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        data = response.data
        self.assertEqual(data['verse'], '')
        self.assertEqual(data['verse_reference'], '')
        self.assertEqual(data['contact_text'], '')
        self.assertEqual(
            [column['key'] for column in data['columns']],
            ['date', 'time', 'activity', 'departments', 'service_roles'],
        )
        self.assertTrue(SchedulingSettings.objects.filter(
            church=self.church,
        ).exists())

    def test_qr_uses_the_official_frontend_url(self):
        fake_qr = mock.Mock()
        fake_qr.png_data_uri.return_value = 'data:image/png;base64,ficticio'
        fake_make = mock.Mock(return_value=fake_qr)

        with mock.patch('scheduling.services.exports.segno.make', fake_make):
            response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        fake_make.assert_called_once_with(OFFICIAL_URL, error='m')
        self.assertEqual(response.data['qr_url'], 'data:image/png;base64,ficticio')

    # ------------------------------------------------------------------ #
    # PDF e texto
    # ------------------------------------------------------------------ #
    def test_pdf_contains_identity_version_update_link_and_activities(self):
        response = self._get(self.secretaria, PDF_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        text, reader = self._pdf_text(response)
        self.assertGreaterEqual(len(reader.pages), 1)
        plain = ' '.join(normalize(text).split())
        self.assertIn('Escala de Servicos', plain)
        self.assertIn('Dezembro de 2026', plain)
        self.assertIn('Igreja Exportacao Ficticia', plain)
        self.assertIn('Versao 2', plain)
        self.assertIn('Atualizado', plain)
        self.assertIn(OFFICIAL_URL, plain)
        self.assertIn('Culto da Noite Ficticio', plain)
        self.assertIn('Pessoa Ficticia Confirmada', plain)
        self.assertIn('Pessoa Manual Ficticia', plain)
        self.assertIn('Dirigente', plain)
        self.assertIn(normalize(INSTITUTIONAL_CONTACT), plain)
        self.assertIn('Sl 23:1', text)
        self.assertNotIn(PERSONAL_PHONE, text)
        self.assertNotIn(MANUAL_PHONE, text)
        self.assertGreaterEqual(len(reader.pages[0].images), 1)

    def test_text_contains_version_update_link_and_no_personal_phone(self):
        response = self._get(self.secretaria, TEXT_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['version'], 2)
        self.assertTrue(response.data['updated_at'].endswith('Z'))
        self.assertEqual(response.data['official_url'], OFFICIAL_URL)
        text = response.data['text']
        self.assertIn('Culto da Noite Fictício', text)
        self.assertIn('Pessoa Fictícia Confirmada', text)
        self.assertIn('Pessoa Manual Fictícia', text)
        self.assertIn('Dirigente', text)
        self.assertIn('Versão 2', text)
        self.assertIn('Atualizado em', text)
        self.assertIn(OFFICIAL_URL, text)
        self.assertNotIn(PERSONAL_PHONE, text)
        self.assertNotIn(MANUAL_PHONE, text)

    def test_export_records_snapshot_and_audit_without_pii(self):
        pdf_response = self._get(self.secretaria, PDF_URL)
        text_response = self._get(self.secretaria, TEXT_URL)

        self.assertEqual(pdf_response.status_code, status.HTTP_200_OK)
        self.assertEqual(text_response.status_code, status.HTTP_200_OK)
        snapshots = ExportSnapshot.objects.filter(church=self.church)
        self.assertEqual(snapshots.count(), 2)
        for snapshot in snapshots:
            self.assertEqual(snapshot.scope_type, ExportSnapshot.ScopeType.CHURCH)
            self.assertEqual(snapshot.month, date(2026, 12, 1))
            self.assertEqual(snapshot.version, 2)
            self.assertEqual(snapshot.generated_by, self.secretaria)

        events = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_EXPORTED,
            church=self.church,
        )
        self.assertEqual(events.count(), 2)
        allowed_keys = {'source', 'reason_code', 'channel', 'count', 'scope_type'}
        for event in events:
            self.assertTrue(set(event.metadata).issubset(allowed_keys))
            self.assertNotIn('phone', event.metadata)
            self.assertNotIn('reason_text', event.metadata)

    # ------------------------------------------------------------------ #
    # Escopos e permissões
    # ------------------------------------------------------------------ #
    def test_department_scope_limits_content_and_permissions(self):
        response = self._get(
            self.leader,
            PREVIEW_URL,
            {'month': '2026-12', 'scope': f'department:{self.media.id}'},
        )
        church_scope = self._get(self.leader, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            response.data['scope'],
            {
                'type': 'department',
                'department': self.media.id,
                'department_name': 'Mídia',
            },
        )
        titles = [row['title'] for row in response.data['activities']]
        self.assertIn('Culto da Noite Fictício', titles)
        self.assertNotIn('Ensaio do Louvor Fictício', titles)
        media_row = next(
            row for row in response.data['activities']
            if row['title'] == 'Culto da Noite Fictício'
        )
        self.assertEqual(
            [department['name'] for department in media_row['departments']],
            ['Mídia'],
        )
        self.assertEqual(church_scope.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(church_scope.data['code'], 'scheduling.scope_denied')

    def test_volunteer_cannot_export(self):
        response = self._get(self.volunteer, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')

    def test_department_from_another_church_is_denied(self):
        response = self._get(
            self.leader,
            PREVIEW_URL,
            {'month': '2026-12',
             'scope': f'department:{self.outside_department.id}'},
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')

    def test_other_church_pastor_exports_only_their_church(self):
        response = self._get(self.other_pastor, PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['activities'], [])
        self.assertEqual(response.data['scope']['type'], 'church')

    # ------------------------------------------------------------------ #
    # Versão e atividade sem escala
    # ------------------------------------------------------------------ #
    def test_export_version_tracks_the_latest_scale_version(self):
        self.media_scale.version = 4
        self.media_scale.save(update_fields=['version', 'updated_at'])

        response = self._get(self.secretaria, PREVIEW_URL)

        self.assertEqual(response.data['version'], 4)
        self.assertIn('Versão 4', self._get(
            self.secretaria, TEXT_URL,
        ).data['text'])

    def test_no_scale_activity_appears_in_text_without_slots(self):
        response = self._get(self.secretaria, TEXT_URL)

        self.assertIn('Aviso Sem Escala Fictício', response.data['text'])
        self.assertIn('não precisa de escala', response.data['text'].lower())

    def test_preview_shows_pending_acknowledgment_but_shared_text_and_pdf_omit_it(
        self,
    ):
        actor = make_department_user(
            'lider.ciencia.exporta@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Ciência Exportação',
        )
        self.client.force_authenticate(actor)
        ack_response = self.client.post(
            f'/api/scheduling/activities/{self.media_activity.id}'
            '/pending-acknowledgment/',
            {'reason_category': 'TEAM_REORGANIZED'},
            format='json',
        )
        self.assertEqual(
            ack_response.status_code, status.HTTP_200_OK, ack_response.data,
        )

        preview = self._get(self.secretaria, PREVIEW_URL)
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        activity = next(
            row for row in preview.data['activities']
            if row['title'] == 'Culto da Noite Fictício'
        )
        self.assertNotEqual(activity['status_label'], 'Escala completa')
        ack = activity['pending_acknowledgment']
        self.assertTrue(ack['active'])
        self.assertEqual(
            ack['acknowledged_by_name'], 'Liderança Ciência Exportação',
        )
        self.assertIsNotNone(ack['acknowledged_at'])
        self.assertEqual(ack['reason_category'], 'TEAM_REORGANIZED')

        text = self._get(self.secretaria, TEXT_URL).data['text']
        self.assertNotIn('Segue com pendências conhecidas', text)
        self.assertNotIn('Liderança Ciência Exportação', text)

        pdf_response = self._get(self.secretaria, PDF_URL)
        self.assertEqual(pdf_response.status_code, status.HTTP_200_OK)
        pdf_text, _reader = self._pdf_text(pdf_response)
        plain = ' '.join(normalize(pdf_text).split())
        self.assertNotIn('Segue com pendencias conhecidas', plain)
        self.assertNotIn('Lideranca Ciencia Exportacao', plain)
        # Outras atividades podem estar prontas; o bloco desta precisa manter
        # o status real mesmo com ciência registrada.
        target_block = plain.split('Culto da Noite Ficticio', 1)[1]
        target_block = target_block.split('Semana 3', 1)[0]
        self.assertNotIn('Escala completa', target_block)
        self.assertIn('Falta 1 confirmacao', target_block)

    # ------------------------------------------------------------------ #
    # Configurações da igreja na exportação (US5, T122)
    # ------------------------------------------------------------------ #
    def test_settings_patch_changes_preview_text_and_pdf(self):
        self.client.force_authenticate(user=self.secretaria)
        patch = self.client.patch(
            '/api/scheduling/settings/',
            {
                'verse': 'Versículo editado fictício.',
                'verse_reference': 'Jo 3:16',
                'verse_translation': 'Tradução Revisada',
                'footer_message': 'Mensagem editada fictícia.',
                'contact_text': 'Secretaria: (83) 0000-1111',
                'pdf_columns': [
                    {'key': 'activity', 'visible': True, 'order': 0},
                    {'key': 'date', 'visible': True, 'order': 1},
                    {'key': 'time', 'visible': False, 'order': 2},
                ],
            },
            format='json',
        )
        self.assertEqual(patch.status_code, status.HTTP_200_OK, patch.data)

        preview = self._get(self.secretaria, PREVIEW_URL)
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        self.assertEqual(preview.data['verse'], 'Versículo editado fictício.')
        self.assertEqual(preview.data['verse_reference'], 'Jo 3:16')
        self.assertEqual(preview.data['verse_translation'], 'Tradução Revisada')
        self.assertEqual(preview.data['footer_message'], 'Mensagem editada fictícia.')
        self.assertEqual(
            preview.data['contact_text'], 'Secretaria: (83) 0000-1111',
        )
        self.assertEqual(
            [column['key'] for column in preview.data['columns']],
            ['activity', 'date', 'time'],
        )
        self.assertFalse(preview.data['columns'][2]['visible'])

        text = self._get(self.secretaria, TEXT_URL).data['text']
        self.assertIn('Versículo editado fictício.', text)
        self.assertIn('Jo 3:16', text)
        self.assertIn('Tradução Revisada', text)
        self.assertIn('Mensagem editada fictícia.', text)
        self.assertIn('Secretaria: (83) 0000-1111', text)

        pdf_response = self._get(self.secretaria, PDF_URL)
        self.assertEqual(pdf_response.status_code, status.HTTP_200_OK)
        pdf_text, _reader = self._pdf_text(pdf_response)
        plain = ' '.join(normalize(pdf_text).split())
        self.assertIn('Versiculo editado ficticio.', plain)
        self.assertIn('Jo 3:16', pdf_text)
        self.assertIn('Traducao Revisada', plain)
        self.assertIn('Mensagem editada ficticia.', plain)
        self.assertIn('Secretaria: (83) 0000-1111', plain)
        self.assertNotIn(PERSONAL_PHONE, text)
        self.assertNotIn(PERSONAL_PHONE, pdf_text)
        self.assertNotIn(MANUAL_PHONE, text)
        self.assertNotIn(MANUAL_PHONE, pdf_text)

    def test_settings_patch_response_never_exposes_other_church(self):
        other_church = make_scheduling_church('Outra Igreja Config Export')
        make_settings(
            other_church,
            verse='Versículo sigiloso de outra igreja.',
        )
        self.client.force_authenticate(user=self.secretaria)
        response = self.client.patch(
            '/api/scheduling/settings/',
            {'verse': 'Texto da igreja da exportação.'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data['verse'], 'Texto da igreja da exportação.',
        )
        self.assertNotIn('outra igreja', str(response.data))
        self.assertEqual(
            SchedulingSettings.objects.get(church=other_church).verse,
            'Versículo sigiloso de outra igreja.',
        )
