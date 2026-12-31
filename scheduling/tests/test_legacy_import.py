"""Testes da importação e leitura do histórico legado (US7, T145).

O comando import_legacy_rosters é idempotente por source_roster_id, gera
relatório de mapeamento e não altera music.VolunteerRoster/RosterAssignment.
A leitura (GET /legacy/) é somente leitura e restrita à igreja ativa.
"""
from datetime import date, time
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from music.models import (
    Ministry,
    MinistryRole,
    RosterAssignment,
    VolunteerRoster,
)
from scheduling.models import LegacyAssignment, LegacyScale
from scheduling.tests.factories import (
    make_department,
    make_department_user,
    make_scheduling_church,
)

LEGACY_URL = '/api/scheduling/legacy/'


class LegacyImportCommandTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Legado US7')
        self.other_church = make_scheduling_church('Outra Igreja Legado US7')
        self.creator = make_user_with_membership(
            'criador.legado@exemplo.invalid',
            self.church,
            ChurchMembership.Role.LOUVOR,
            name='Criador Legado',
        )
        self.volunteer_a = make_user_with_membership(
            'voluntario.a.legado@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MUSICO,
            name='Pessoa Voluntária A',
        )
        self.volunteer_b = make_user_with_membership(
            'voluntario.b.legado@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MUSICO,
            name='Pessoa Voluntária B',
        )
        self.other_volunteer = make_user_with_membership(
            'voluntario.outro.legado@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.MUSICO,
            name='Pessoa Outra Igreja',
        )
        self.ministry = Ministry.objects.create(
            church=self.church, name='Mídia',
        )
        self.ministry_role = MinistryRole.objects.create(
            ministry=self.ministry, name='Fotografia',
        )
        self.worship = Ministry.objects.create(
            church=self.church, name='Louvor',
        )
        self.worship_role = MinistryRole.objects.create(
            ministry=self.worship, name='Vocal',
        )
        self.other_ministry = Ministry.objects.create(
            church=self.other_church, name='Louvor',
        )
        self.other_role = MinistryRole.objects.create(
            ministry=self.other_ministry, name='Vocal',
        )

        self.roster_a = VolunteerRoster.objects.create(
            church=self.church,
            date=date(2026, 11, 1),
            time=time(18, 30),
            theme='Culto Legado Fictício',
            notes='Notas legadas fictícias.',
            is_published=True,
            created_by=self.creator,
        )
        RosterAssignment.objects.create(
            roster=self.roster_a,
            ministry=self.ministry,
            role=self.ministry_role,
            user=self.volunteer_a,
            status=RosterAssignment.Status.CONFIRMED,
            notes='Levar câmera fictícia.',
        )
        RosterAssignment.objects.create(
            roster=self.roster_a,
            ministry=self.worship,
            role=self.worship_role,
            user=self.volunteer_b,
            status=RosterAssignment.Status.PENDING,
        )
        self.roster_b = VolunteerRoster.objects.create(
            church=self.church,
            date=date(2026, 12, 6),
            time=time(9, 0),
            theme='Ensaio Legado Fictício',
            is_published=False,
            created_by=self.creator,
        )
        RosterAssignment.objects.create(
            roster=self.roster_b,
            ministry=self.ministry,
            role=self.ministry_role,
            user=self.volunteer_b,
            status=RosterAssignment.Status.DECLINED,
        )
        self.other_roster = VolunteerRoster.objects.create(
            church=self.other_church,
            date=date(2026, 11, 8),
            time=time(19, 0),
            theme='Culto Outra Igreja Legado',
            is_published=True,
            created_by=self.other_volunteer,
        )
        RosterAssignment.objects.create(
            roster=self.other_roster,
            ministry=self.other_ministry,
            role=self.other_role,
            user=self.other_volunteer,
            status=RosterAssignment.Status.CONFIRMED,
        )

    def _run(self, *args):
        output = StringIO()
        call_command('import_legacy_rosters', *args, stdout=output)
        return output.getvalue()

    def test_imports_rosters_and_assignments_with_mapping_report(self):
        output = self._run()

        self.assertEqual(LegacyScale.objects.count(), 3)
        self.assertEqual(LegacyAssignment.objects.count(), 4)
        self.assertIn('Escalas encontradas: 3', output)
        self.assertIn('Importadas: 3', output)
        self.assertIn('Já importadas: 0', output)
        self.assertIn('Atribuições importadas: 4', output)
        self.assertIn('Roster', output)
        self.assertIn('LegacyScale', output)
        # O relatório não expõe nomes de pessoas nem temas.
        self.assertNotIn('Pessoa Voluntária A', output)
        self.assertNotIn('Culto Legado Fictício', output)

        legacy = LegacyScale.objects.get(source_roster_id=self.roster_a.id)
        self.assertEqual(legacy.church, self.church)
        self.assertEqual(legacy.date, date(2026, 11, 1))
        self.assertEqual(legacy.time, time(18, 30))
        self.assertEqual(legacy.theme, 'Culto Legado Fictício')
        self.assertTrue(legacy.is_published)
        self.assertEqual(legacy.created_by_name, 'Criador Legado')
        assignments = {
            (a.ministry_name, a.role_name, a.user_name, a.status): a
            for a in legacy.assignments.all()
        }
        self.assertEqual(
            set(assignments),
            {
                (
                    'Mídia', 'Fotografia', 'Pessoa Voluntária A',
                    RosterAssignment.Status.CONFIRMED,
                ),
                (
                    'Louvor', 'Vocal', 'Pessoa Voluntária B',
                    RosterAssignment.Status.PENDING,
                ),
            },
        )
        photo = assignments[
            ('Mídia', 'Fotografia', 'Pessoa Voluntária A', 'CONFIRMED')
        ]
        self.assertEqual(photo.notes, 'Levar câmera fictícia.')

        other = LegacyScale.objects.get(
            source_roster_id=self.other_roster.id,
        )
        self.assertEqual(other.church, self.other_church)

    def test_command_is_idempotent_by_source_roster_id(self):
        first = self._run()
        self.assertIn('Importadas: 3', first)

        second = self._run()

        self.assertIn('Importadas: 0', second)
        self.assertIn('Já importadas: 3', second)
        self.assertIn('Atribuições importadas: 0', second)
        self.assertEqual(LegacyScale.objects.count(), 3)
        self.assertEqual(LegacyAssignment.objects.count(), 4)

    def test_import_does_not_change_music_models(self):
        rosters_before = list(
            VolunteerRoster.objects.order_by('id').values(
                'id', 'church_id', 'date', 'time', 'theme', 'notes',
                'is_published', 'created_by_id', 'updated_at',
            ),
        )
        assignments_before = list(
            RosterAssignment.objects.order_by('id').values(
                'id', 'roster_id', 'ministry_id', 'role_id', 'user_id',
                'status', 'notes',
            ),
        )

        self._run()

        self.assertEqual(
            list(
                VolunteerRoster.objects.order_by('id').values(
                    'id', 'church_id', 'date', 'time', 'theme', 'notes',
                    'is_published', 'created_by_id', 'updated_at',
                ),
            ),
            rosters_before,
        )
        self.assertEqual(
            list(
                RosterAssignment.objects.order_by('id').values(
                    'id', 'roster_id', 'ministry_id', 'role_id', 'user_id',
                    'status', 'notes',
                ),
            ),
            assignments_before,
        )

    def test_church_filter_limits_import(self):
        output = self._run('--church-id', str(self.church.id))

        self.assertIn('Importadas: 2', output)
        self.assertEqual(LegacyScale.objects.count(), 2)
        self.assertFalse(
            LegacyScale.objects.filter(
                church=self.other_church,
            ).exists(),
        )

    def test_dry_run_reports_without_writing(self):
        output = self._run('--dry-run')

        self.assertIn('Escalas encontradas: 3', output)
        self.assertIn('Modo simulação', output)
        self.assertEqual(LegacyScale.objects.count(), 0)
        self.assertEqual(LegacyAssignment.objects.count(), 0)


class LegacyApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Histórico US7')
        self.other_church = make_scheduling_church('Outra Igreja Histórico US7')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')

        self.secretaria = make_user_with_membership(
            'secretaria.historico@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Histórico',
        )
        self.media_leader = make_department_user(
            'lider.historico@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Histórico',
        )
        self.volunteer = make_user_with_membership(
            'voluntario.historico@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Voluntário Histórico',
        )
        self.other_secretaria = make_user_with_membership(
            'secretaria.historico.outro@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Outra Igreja',
        )

        self.legacy_media = LegacyScale.objects.create(
            church=self.church,
            source_roster_id=101,
            date=date(2026, 11, 1),
            time=time(18, 30),
            theme='Culto Legado Mídia',
            is_published=True,
            created_by_name='Criador Fictício',
        )
        LegacyAssignment.objects.create(
            legacy_scale=self.legacy_media,
            ministry_name='Mídia',
            role_name='Fotografia',
            user_name='Pessoa Legada A',
            status='CONFIRMED',
        )
        self.legacy_worship = LegacyScale.objects.create(
            church=self.church,
            source_roster_id=102,
            date=date(2026, 12, 6),
            time=time(9, 0),
            theme='Culto Legado Louvor',
            is_published=False,
        )
        LegacyAssignment.objects.create(
            legacy_scale=self.legacy_worship,
            ministry_name='Louvor',
            role_name='Vocal',
            user_name='Pessoa Legada B',
            status='PENDING',
        )
        self.other_legacy = LegacyScale.objects.create(
            church=self.other_church,
            source_roster_id=103,
            date=date(2026, 11, 8),
            theme='Culto Legado Outra Igreja',
        )
        LegacyAssignment.objects.create(
            legacy_scale=self.other_legacy,
            ministry_name='Louvor',
            role_name='Vocal',
            user_name='Pessoa Legada Outra',
            status='CONFIRMED',
        )
        self.client = APIClient()

    def _get(self, user, url, params=None):
        self.client.force_authenticate(user=user)
        return self.client.get(url, params or {})

    def test_list_and_detail_are_scoped_to_active_church(self):
        response = self._get(self.secretaria, LEGACY_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            {row['id'] for row in response.data},
            {self.legacy_media.id, self.legacy_worship.id},
        )
        media_row = next(
            row for row in response.data if row['id'] == self.legacy_media.id
        )
        self.assertEqual(media_row['date'], '2026-11-01')
        self.assertEqual(media_row['time'], '18:30')
        self.assertEqual(media_row['theme'], 'Culto Legado Mídia')
        self.assertTrue(media_row['is_published'])
        self.assertEqual(media_row['created_by_name'], 'Criador Fictício')
        self.assertEqual(len(media_row['assignments']), 1)
        self.assertEqual(
            media_row['assignments'][0]['user_name'], 'Pessoa Legada A',
        )

        detail = self._get(
            self.secretaria, f'{LEGACY_URL}{self.legacy_media.id}/',
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data['theme'], 'Culto Legado Mídia')
        self.assertEqual(len(detail.data['assignments']), 1)

        foreign = self._get(
            self.secretaria, f'{LEGACY_URL}{self.other_legacy.id}/',
        )
        self.assertEqual(foreign.status_code, status.HTTP_404_NOT_FOUND)

        other_listing = self._get(self.other_secretaria, LEGACY_URL)
        self.assertEqual(
            [row['id'] for row in other_listing.data],
            [self.other_legacy.id],
        )

    def test_query_filters_by_month_and_department(self):
        by_month = self._get(self.secretaria, LEGACY_URL, {'month': '2026-11'})
        self.assertEqual(
            [row['id'] for row in by_month.data], [self.legacy_media.id],
        )

        by_department = self._get(
            self.secretaria, LEGACY_URL, {'department': self.media.id},
        )
        self.assertEqual(
            [row['id'] for row in by_department.data], [self.legacy_media.id],
        )

        by_worship = self._get(
            self.secretaria, LEGACY_URL, {'department': self.worship.id},
        )
        self.assertEqual(
            [row['id'] for row in by_worship.data], [self.legacy_worship.id],
        )

        invalid_month = self._get(
            self.secretaria, LEGACY_URL, {'month': '2026-13'},
        )
        self.assertEqual(invalid_month.status_code, status.HTTP_400_BAD_REQUEST)

        invalid_department = self._get(
            self.secretaria, LEGACY_URL, {'department': 'abc'},
        )
        self.assertEqual(
            invalid_department.status_code, status.HTTP_400_BAD_REQUEST,
        )

        foreign_department = make_department(
            self.other_church, name='Mídia Externa',
        )
        denied = self._get(
            self.secretaria, LEGACY_URL, {'department': foreign_department.id},
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied.data['code'], 'scheduling.scope_denied')

    def test_department_leader_sees_only_own_department_and_volunteer_denied(self):
        response = self._get(self.media_leader, LEGACY_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['id'] for row in response.data], [self.legacy_media.id],
        )
        out_of_scope = self._get(
            self.media_leader, f'{LEGACY_URL}{self.legacy_worship.id}/',
        )
        self.assertEqual(out_of_scope.status_code, status.HTTP_403_FORBIDDEN)

        denied = self._get(self.volunteer, LEGACY_URL)
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied.data['code'], 'scheduling.scope_denied')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=self.volunteer,
                result=AuditEvent.Result.DENIED,
            ).exists(),
        )

    def test_legacy_endpoints_are_read_only(self):
        self.client.force_authenticate(user=self.secretaria)
        create = self.client.post(
            LEGACY_URL, {'theme': 'Tentativa'}, format='json',
        )
        self.assertEqual(create.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        url = f'{LEGACY_URL}{self.legacy_media.id}/'
        patch = self.client.patch(url, {'theme': 'Outro'}, format='json')
        self.assertEqual(patch.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        delete = self.client.delete(url)
        self.assertEqual(delete.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        self.legacy_media.refresh_from_db()
        self.assertEqual(self.legacy_media.theme, 'Culto Legado Mídia')
        self.assertEqual(LegacyScale.objects.count(), 3)

    def test_requires_authentication(self):
        response = self.client.get(LEGACY_URL)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
