"""Testes de identidade e privacidade da exportação (US7, T142).

Logo, versículo/tradução, mensagem, contato institucional, versão,
atualização, link/QR e nomes internos vêm de ScheduleSettings/Church.logo;
nenhum telefone pessoal, CPF ou motivo aparece no material.
"""
import unicodedata
from datetime import date, time
from io import BytesIO
from pathlib import Path
from unittest import mock

from django.conf import settings as django_settings
from django.test import override_settings
from django.core.files.base import ContentFile
from django.test import TestCase
from PIL import Image
from pypdf import PdfReader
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
    make_settings,
)

PREVIEW_URL = '/api/scheduling/exports/monthly/preview/'
PDF_URL = '/api/scheduling/exports/monthly/pdf/'
TEXT_URL = '/api/scheduling/exports/monthly/text/'
OFFICIAL_URL = django_settings.FRONTEND_URL.rstrip('/') + '/escalas'
PERSONAL_PHONE = '(83) 99999-3333'
MANUAL_PHONE = '(83) 98888-4444'
PERSONAL_CPF = '123.456.789-00'
REASON = 'Motivo privado do export 5566'
VERSE = 'Texto bíblico fictício da igreja.'
VERSE_REFERENCE = 'Sl 23:1'
VERSE_TRANSLATION = 'Tradução Fictícia'
FOOTER_MESSAGE = 'Mensagem fictícia revisada pela liderança.'
CONTACT_TEXT = 'Secretaria: (83) 0000-0000'


def normalize(text):
    decomposed = unicodedata.normalize('NFKD', text or '')
    return ''.join(char for char in decomposed if not unicodedata.combining(char))


class ExportBrandingTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Identidade US7')
        self.media = make_department(self.church, name='Mídia')
        self.function = make_function(self.media, name='Fotografia')
        make_settings(
            self.church,
            verse=VERSE,
            verse_reference=VERSE_REFERENCE,
            verse_translation=VERSE_TRANSLATION,
            footer_message=FOOTER_MESSAGE,
            contact_text=CONTACT_TEXT,
            pdf_columns=[
                {'key': 'activity', 'visible': True, 'order': 0},
                {'key': 'date', 'visible': True, 'order': 1},
                {'key': 'time', 'visible': False, 'order': 2},
            ],
        )
        self.activity = make_activity(
            self.church,
            title='Culto da Identidade Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.scale = Scale.objects.create(
            activity=self.activity,
            status=Scale.Status.PUBLISHED,
            version=3,
        )
        section = ScaleSection.objects.create(
            scale=self.scale, department=self.media,
        )
        position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=self.function,
            required_count=1,
        )
        self.member = make_member(
            self.church,
            name='Pessoa Fictícia Identidade',
            phone=PERSONAL_PHONE,
            cpf=PERSONAL_CPF,
        )
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=section,
            position=position,
            collaborator=make_collaborator(self.media, member=self.member),
            status=Participation.Status.CONFIRMED,
        )
        AbsenceNotice.objects.create(
            participation=self.participation,
            requested_by=None,
            reason_text=REASON,
        )
        manual_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.media,
            function=make_function(self.media, name='Apoio'),
            required_count=1,
        )
        Participation.objects.create(
            scale=self.scale,
            scale_section=section,
            position=manual_position,
            collaborator=make_collaborator(
                self.media,
                manual_name='Pessoa Manual Identidade',
                manual_phone=MANUAL_PHONE,
            ),
            status=Participation.Status.PENDING,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.identidade@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Identidade',
        )
        self.client = APIClient()
        self._attach_logo()

    def _attach_logo(self):
        buffer = BytesIO()
        Image.new('RGB', (12, 12), color=(31, 68, 104)).save(
            buffer, format='PNG',
        )
        self.church.logo.save(
            'logo-identidade-ficticio.png',
            ContentFile(buffer.getvalue()),
            save=True,
        )

    def tearDown(self):
        try:
            self.church.logo.delete(save=False)
        except Exception:  # noqa: BLE001 - limpeza de teste
            pass
        super().tearDown()

    def _get(self, url, params=None):
        self.client.force_authenticate(user=self.secretaria)
        return self.client.get(url, params or {'month': '2026-12'})

    def _pdf_text(self, response):
        reader = PdfReader(BytesIO(response.content))
        return '\n'.join(
            page.extract_text() or '' for page in reader.pages
        )

    def test_preview_carries_identity_from_settings_and_logo(self):
        response = self._get(PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        data = response.data
        self.assertEqual(data['church_name'], 'Igreja Identidade US7')
        self.assertIsNotNone(data['logo_url'])
        self.assertIn('/media/', data['logo_url'])
        self.assertTrue(data['logo_url'].startswith('http://testserver/'))
        self.assertEqual(data['verse'], VERSE)
        self.assertEqual(data['verse_reference'], VERSE_REFERENCE)
        self.assertEqual(data['verse_translation'], VERSE_TRANSLATION)
        self.assertEqual(data['footer_message'], FOOTER_MESSAGE)
        self.assertEqual(data['contact_text'], CONTACT_TEXT)
        self.assertEqual(data['version'], 3)
        self.assertTrue(data['updated_at'].endswith('Z'))
        self.assertEqual(data['official_url'], OFFICIAL_URL)
        self.assertTrue(data['qr_url'].startswith('data:image/png;base64,'))
        self.assertEqual(
            [column['key'] for column in data['columns']],
            ['activity', 'date', 'time'],
        )
        self.assertFalse(data['columns'][2]['visible'])

    def test_text_and_pdf_keep_branding_and_drop_pii(self):
        text_response = self._get(TEXT_URL)
        pdf_response = self._get(PDF_URL)

        self.assertEqual(text_response.status_code, status.HTTP_200_OK)
        self.assertEqual(pdf_response.status_code, status.HTTP_200_OK)

        text = text_response.data['text']
        self.assertIn(VERSE, text)
        self.assertIn(VERSE_REFERENCE, text)
        self.assertIn(VERSE_TRANSLATION, text)
        self.assertIn(FOOTER_MESSAGE, text)
        self.assertIn(CONTACT_TEXT, text)
        self.assertIn('Versão 3', text)
        self.assertIn(OFFICIAL_URL, text)
        self.assertIn('Pessoa Fictícia Identidade', text)
        self.assertIn('Pessoa Manual Identidade', text)

        pdf_text = self._pdf_text(pdf_response)
        plain = ' '.join(normalize(pdf_text).split())
        self.assertIn(normalize(VERSE), ' '.join(normalize(pdf_text).split()))
        self.assertIn(VERSE_REFERENCE, pdf_text)
        self.assertIn(normalize(VERSE_TRANSLATION), plain)
        self.assertIn(normalize(FOOTER_MESSAGE), plain)
        self.assertIn(normalize(CONTACT_TEXT), ' '.join(normalize(pdf_text).split()))
        self.assertIn('Versao 3', plain)
        self.assertIn(OFFICIAL_URL, pdf_text)
        self.assertIn('Pessoa Ficticia Identidade', plain)
        self.assertIn('Pessoa Manual Identidade', plain)

        for forbidden in (
            PERSONAL_PHONE, MANUAL_PHONE, PERSONAL_CPF, REASON,
        ):
            self.assertNotIn(forbidden, text)
            self.assertNotIn(forbidden, pdf_text)
            self.assertNotIn(forbidden, str(text_response.data))

        text_events = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_EXPORTED,
            church=self.church,
        )
        self.assertEqual(text_events.count(), 2)
        for event in text_events:
            self.assertNotIn(PERSONAL_PHONE, str(event.metadata))
            self.assertNotIn(PERSONAL_CPF, str(event.metadata))
            self.assertNotIn(REASON, str(event.metadata))
            self.assertNotIn('Pessoa Fictícia Identidade', str(event.metadata))

    def test_without_logo_or_content_no_branding_is_invented(self):
        self.church.logo.delete(save=False)
        self.church.logo = None
        self.church.save(update_fields=['logo'])
        make_settings(
            self.church,
            verse='',
            verse_reference='',
            verse_translation='',
            footer_message='',
            contact_text='',
        )

        response = self._get(PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data['logo_url'])
        self.assertEqual(response.data['verse'], '')
        self.assertEqual(response.data['footer_message'], '')
        self.assertEqual(response.data['contact_text'], '')
        text = self._get(TEXT_URL).data['text']
        self.assertNotIn('"', text)
        self.assertNotIn('Mensagem', text)

    def test_qr_encodes_official_url(self):
        response = self._get(PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['official_url'], OFFICIAL_URL)
        self.assertTrue(response.data['qr_url'].startswith('data:image/png;base64,'))
        self.assertGreater(len(response.data['qr_url']), 100)

    def test_pdf_embeds_logo_when_storage_read_fails_but_local_file_exists(self):
        from scheduling.services import exports as export_service

        with mock.patch(
            'django.db.models.fields.files.FieldFile.open',
            side_effect=OSError('storage indisponível'),
        ):
            data_uri = export_service._logo_data_uri(self.church)

        self.assertTrue(data_uri.startswith('data:image/png;base64,'))
        self.assertTrue(
            (Path(django_settings.MEDIA_ROOT) / self.church.logo.name)
            .is_file(),
        )

    @override_settings(DEBUG=True)
    def test_logo_url_falls_back_to_local_media_when_storage_url_fails(self):
        from django.core.files.storage import FileSystemStorage

        with mock.patch.object(
            FileSystemStorage, 'url', side_effect=OSError('cloud indisponível'),
        ):
            response = self._get(PREVIEW_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertIsNotNone(response.data['logo_url'])
        self.assertIn('/media/', response.data['logo_url'])
        self.assertTrue(response.data['logo_url'].startswith('http://testserver/'))

    def test_pdf_without_logo_keeps_church_initials_text(self):
        self.church.logo.delete(save=False)
        self.church.logo = None
        self.church.save(update_fields=['logo'])

        response = self._get(PDF_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        text = self._pdf_text(response)
        self.assertIn('IIU', text)

