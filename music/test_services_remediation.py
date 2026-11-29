"""Cobertura dos serviços de música (remediação do piso de 80%)."""
from datetime import date, time

from django.test import TestCase

from accounts.factories import make_church, make_user

from .models import (
    Ministry,
    MinistryRole,
    RosterAssignment,
    SetlistItem,
    Song,
    VolunteerRoster,
    WorshipSetlist,
)
from .services import exports, youtube


class RosterExportTests(TestCase):
    def setUp(self):
        self.church = make_church('Igreja Música Serviços')
        self.user = make_user('musico@exemplo.invalid', church=self.church)
        self.ministry = Ministry.objects.create(
            church=self.church, name='Louvor', color='#123456',
        )
        self.role = MinistryRole.objects.create(
            ministry=self.ministry, name='Vocal',
        )
        self.roster = VolunteerRoster.objects.create(
            church=self.church,
            date=date(2026, 6, 7),
            time=time(18, 30),
            theme='Culto de Ceia',
            notes='Chegar 30 minutos antes.',
            is_published=True,
            created_by=self.user,
        )
        RosterAssignment.objects.create(
            roster=self.roster,
            ministry=self.ministry,
            role=self.role,
            user=self.user,
            status=RosterAssignment.Status.CONFIRMED,
        )

    def test_format_roster_export_includes_roster_data(self):
        text = exports.format_roster_export(self.roster)

        self.assertIn('Culto de Ceia', text)
        self.assertIn('07/06', text)
        self.assertIn('Domingo', text)
        self.assertIn('18:30', text)
        self.assertIn('Louvor', text)
        self.assertIn('Vocal', text)
        self.assertIn('Chegar 30 minutos antes.', text)

    def test_format_roster_export_includes_setlist_songs(self):
        song = Song.objects.create(
            church=self.church, title='Canção Teste', original_key='G',
        )
        setlist = WorshipSetlist.objects.create(
            roster=self.roster, created_by=self.user,
        )
        SetlistItem.objects.create(
            setlist=setlist, song=song, order=1, custom_key='A',
        )

        text = exports.format_roster_export(self.roster)

        self.assertIn('Canção Teste', text)
        self.assertIn('Tom: A', text)

    def test_build_roster_board_groups_assignments(self):
        board = exports.build_roster_board(self.roster)

        self.assertIn('Louvor', board)
        self.assertEqual(board['Louvor'][0]['role_name'], 'Vocal')
        self.assertEqual(board['Louvor'][0]['ministry_color'], '#123456')
        self.assertEqual(
            board['Louvor'][0]['status'], RosterAssignment.Status.CONFIRMED,
        )


class YoutubeHelperTests(TestCase):
    def test_extract_youtube_id_from_urls_and_raw_id(self):
        cases = {
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ': 'dQw4w9WgXcQ',
            'https://youtu.be/dQw4w9WgXcQ': 'dQw4w9WgXcQ',
            'texto sem link': None,
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(youtube.extract_youtube_id(text), expected)

    def test_seconds_to_string(self):
        self.assertEqual(youtube._seconds_to_str(65), '1:05')
        self.assertEqual(youtube._seconds_to_str(3725), '1:02:05')

    def test_unavailable_payload(self):
        payload = youtube.unavailable('falha de rede')

        self.assertEqual(payload['status'], 'unavailable')
        self.assertEqual(payload['results'], [])
        self.assertEqual(payload['reason'], 'falha de rede')

    def test_parse_video_renderer(self):
        parsed = youtube._parse_video_renderer({
            'videoId': 'abc123def45',
            'title': {'runs': [{'text': 'Título'}]},
            'ownerText': {'runs': [{'text': 'Canal'}]},
            'thumbnail': {'thumbnails': [{'url': 'https://img'}]},
            'lengthText': {'simpleText': '3:45'},
            'viewCountText': {'simpleText': '1 mil visualizações'},
        })

        self.assertEqual(parsed['youtube_id'], 'abc123def45')
        self.assertEqual(parsed['title'], 'Título')
        self.assertEqual(parsed['channel_name'], 'Canal')
        self.assertEqual(parsed['thumbnail_url'], 'https://img')
        self.assertIsNone(youtube._parse_video_renderer({}))

    def test_parse_video_renderer_falls_back_to_default_thumbnail(self):
        parsed = youtube._parse_video_renderer({
            'videoId': 'abc123def45',
            'title': {'simpleText': 'Simples'},
        })

        self.assertEqual(parsed['title'], 'Simples')
        self.assertIn('abc123def45', parsed['thumbnail_url'])

    def test_walk_video_renderers_nested_structure(self):
        node = {
            'contents': [
                {'videoRenderer': {'videoId': 'id1', 'title': {'simpleText': 'A'}}},
                {'videoRenderer': {'videoId': 'id2', 'title': {'simpleText': 'B'}}},
            ],
        }

        results = youtube._walk_video_renderers(node, [], limit=10)

        self.assertEqual([item['youtube_id'] for item in results], ['id1', 'id2'])

    def test_walk_video_renderers_respects_limit(self):
        node = {
            'videoRenderer': {'videoId': 'id1', 'title': {'simpleText': 'A'}},
        }

        results = youtube._walk_video_renderers(node, [], limit=1)

        self.assertEqual(len(results), 1)
