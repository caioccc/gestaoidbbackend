"""Testes do comando de dados de demonstração anonimizados (T031)."""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from accounts.models import Church, Member

from scheduling.models import (
    Activity,
    ActivityServiceRole,
    Collaborator,
    Department,
    Participation,
    Scale,
    SchedulingSettings,
    Team,
)
from scheduling.tests.factories import make_scheduling_church


class SeedSchedulingDemoCommandTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Seed Fictícia')

    def tearDown(self):
        self.church.refresh_from_db()
        if self.church.logo:
            self.church.logo.delete(save=False)
        super().tearDown()

    def _seed(self):
        output = StringIO()
        call_command(
            'seed_scheduling_demo',
            church_id=self.church.id,
            stdout=output,
        )
        return output.getvalue()

    def test_seed_creates_the_quickstart_scenarios(self):
        output = self._seed()

        self.assertTrue(SchedulingSettings.objects.filter(church=self.church).exists())
        self.assertTrue(
            Department.objects.filter(church=self.church, name='Mídia').exists(),
        )
        self.assertGreaterEqual(
            Team.objects.filter(department__church=self.church).count(), 2,
        )
        activities = Activity.objects.filter(church=self.church)
        self.assertGreaterEqual(activities.count(), 4)
        self.assertTrue(activities.filter(requires_scale=False).exists())
        self.assertTrue(
            activities.filter(source=Activity.Source.CALENDAR).exists(),
        )
        self.assertTrue(Participation.objects.filter(
            scale__activity__church=self.church,
        ).exists())
        self.assertTrue(
            Department.objects.filter(
                church=self.church, name='Louvor',
            ).exists(),
        )
        first_activity = Activity.objects.get(
            church=self.church, title='Culto da Manhã',
        )
        self.assertGreaterEqual(
            first_activity.positions.values('department').distinct().count(),
            4,
        )
        scale = first_activity.scale
        self.assertEqual(scale.status, Scale.Status.PUBLISHED)
        self.assertGreaterEqual(scale.version, 1)
        self.assertNotIn('cpf', output.lower())
        self.assertNotIn('telefone', output.lower())

    def test_seed_attaches_demo_logo_when_church_has_none(self):
        self.assertFalse(self.church.logo)
        self._seed()

        self.church.refresh_from_db()
        self.assertTrue(self.church.logo)
        self.assertIn('idbcen-demo-logo', self.church.logo.name)

    def test_seed_configures_fictional_verse_and_service_roles(self):
        self._seed()

        settings = SchedulingSettings.objects.get(church=self.church)
        self.assertTrue(settings.verse)
        self.assertTrue(settings.verse_reference)
        self.assertTrue(settings.verse_translation)
        first_activity = Activity.objects.get(
            church=self.church, title='Culto da Manhã',
        )
        roles = {
            role.name: role
            for role in ActivityServiceRole.objects.filter(
                activity=first_activity,
            )
        }
        self.assertEqual(
            set(roles), {'Dirigente', 'Preletor', 'Ofertório'},
        )
        self.assertIsNotNone(roles['Dirigente'].department_id)
        self.assertEqual(roles['Dirigente'].department.name, 'Mídia')
        self.assertIsNotNone(
            roles['Dirigente'].assigned_member_id,
        )
        self.assertIsNone(roles['Dirigente'].member_id)
        self.assertTrue(roles['Preletor'].manual_name)
        self.assertTrue(
            roles['Ofertório'].member_id or roles['Ofertório'].team_id,
        )

        night = Activity.objects.get(
            church=self.church, title='Culto da Noite',
        )
        night_role = ActivityServiceRole.objects.get(
            activity=night, name='Dirigente',
        )
        self.assertEqual(night_role.department.name, 'Mocidade')
        self.assertIsNone(night_role.assigned_member_id)

        conference = Activity.objects.get(
            church=self.church, title='Conferência Fictícia',
        )
        conference_role = ActivityServiceRole.objects.get(
            activity=conference, name='Dirigente',
        )
        self.assertIsNotNone(conference_role.member_id)
        self.assertIsNone(conference_role.department_id)

    def test_seed_is_idempotent(self):
        self._seed()
        counts = (
            Department.objects.filter(church=self.church).count(),
            Activity.objects.filter(church=self.church).count(),
            Team.objects.filter(department__church=self.church).count(),
            Collaborator.objects.filter(department__church=self.church).count(),
            Participation.objects.filter(scale__activity__church=self.church).count(),
            ActivityServiceRole.objects.filter(
                activity__church=self.church,
            ).count(),
        )

        self._seed()

        self.assertEqual(
            counts,
            (
                Department.objects.filter(church=self.church).count(),
                Activity.objects.filter(church=self.church).count(),
                Team.objects.filter(department__church=self.church).count(),
                Collaborator.objects.filter(department__church=self.church).count(),
                Participation.objects.filter(
                    scale__activity__church=self.church,
                ).count(),
                ActivityServiceRole.objects.filter(
                    activity__church=self.church,
                ).count(),
            ),
        )

    def test_seed_uses_only_fictional_people(self):
        self._seed()

        self.assertTrue(
            Member.objects.filter(
                church=self.church, name__startswith='Pessoa Fictícia',
            ).exists(),
        )
        for collaborator in Collaborator.objects.filter(
            department__church=self.church,
        ):
            if collaborator.member_id:
                self.assertIn('Fictíc', collaborator.member.name)
            else:
                self.assertIn('Fictíc', collaborator.manual_name)

    def test_seed_creates_a_fictional_church_when_none_is_given(self):
        call_command('seed_scheduling_demo', stdout=StringIO())

        self.assertTrue(
            Church.objects.filter(
                name='Igreja Demonstração Fictícia',
            ).exists(),
        )
