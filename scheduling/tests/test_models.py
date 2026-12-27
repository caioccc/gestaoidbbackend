"""Testes de modelo da fundação de escalas (T014).

Cobrem constraints, escolhas, unicidades condicionais, máquinas de estado,
regras de integridade e isolamento por igreja descritos em data-model.md.
"""
from datetime import date, datetime, time

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.models import MinistryArea
from finance.models import CalendarEvent

from scheduling.models import (
    AbsenceNotice,
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    CollaboratorFunction,
    Coverage,
    CoverageInvite,
    Department,
    DepartmentFunction,
    DepartmentRole,
    ExportSnapshot,
    LegacyAssignment,
    LegacyScale,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
    Sector,
    SectorRole,
    Team,
)
from scheduling.tests.factories import (
    FICTIONAL_DATE,
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_member,
    make_scheduling_church,
    make_sector,
    make_team,
)


class SchedulingSettingsModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()

    def test_for_church_creates_safe_defaults(self):
        settings = SchedulingSettings.for_church(self.church)

        self.assertEqual(settings.church, self.church)
        self.assertEqual(settings.pdf_columns, [])
        self.assertEqual(settings.verse, '')
        self.assertEqual(settings.verse_reference, '')
        self.assertEqual(settings.verse_translation, '')
        self.assertEqual(settings.footer_message, '')
        self.assertEqual(settings.contact_text, '')
        self.assertTrue(settings.confirmation_required_default)
        self.assertTrue(settings.substitution_approval_required_default)
        self.assertFalse(settings.allow_admin_technician_reason_access)

    def test_for_church_is_idempotent(self):
        first = SchedulingSettings.for_church(self.church)
        second = SchedulingSettings.for_church(self.church)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(SchedulingSettings.objects.count(), 1)

    def test_church_is_one_to_one(self):
        SchedulingSettings.for_church(self.church)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SchedulingSettings.objects.create(church=self.church)


class SectorAndDepartmentModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.other_church = make_scheduling_church(
            name='Outra Igreja Fictícia',
        )

    def test_sector_name_is_unique_per_church(self):
        make_sector(self.church, name='Louvor')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_sector(self.church, name='Louvor')

        self.assertEqual(make_sector(self.other_church, name='Louvor').name, 'Louvor')

    def test_department_defaults_and_uniqueness(self):
        department = make_department(self.church, name='Mídia')

        self.assertEqual(department.planning_period, Department.PlanningPeriod.FORTNIGHT)
        self.assertTrue(department.is_active)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_department(self.church, name='Mídia')

        self.assertEqual(
            make_department(self.other_church, name='Mídia').church,
            self.other_church,
        )

    def test_department_name_is_free_after_permanent_deletion_marker(self):
        department = make_department(self.church, name='Mídia')
        department.deleted_at = timezone.now()
        department.is_active = False
        department.save(update_fields=['deleted_at', 'is_active', 'updated_at'])

        reused = make_department(self.church, name='Mídia')

        self.assertNotEqual(reused.id, department.id)
        self.assertIsNone(reused.deleted_at)

    def test_department_inherits_defaults_from_settings(self):
        SchedulingSettings.for_church(self.church)
        SchedulingSettings.objects.filter(church=self.church).update(
            confirmation_required_default=False,
            substitution_approval_required_default=False,
        )

        inherited = make_department(self.church, name='Som')
        explicit = make_department(
            self.church,
            name='Recepção',
            confirmation_required=True,
            substitution_approval_required=True,
        )

        self.assertFalse(inherited.confirmation_required)
        self.assertFalse(inherited.substitution_approval_required)
        self.assertTrue(explicit.confirmation_required)
        self.assertTrue(explicit.substitution_approval_required)

    def test_department_links_ministry_areas(self):
        area = MinistryArea.objects.create(church=self.church, name='Coral')
        department = make_department(self.church)
        department.ministry_areas.add(area)

        self.assertEqual(list(department.ministry_areas.all()), [area])

    def test_department_roles_are_unique_and_support_multiple_scopes(self):
        department = make_department(self.church)
        other = make_department(self.church, name='Som')
        user = make_department_user(
            'lider.ficticio@exemplo.invalid',
            self.church,
            department,
            role=DepartmentRole.Role.LEADER,
        )

        DepartmentRole.objects.create(
            department=other, user=user, role=DepartmentRole.Role.COORDINATOR,
        )
        DepartmentRole.objects.create(
            department=department, user=user, role=DepartmentRole.Role.SECRETARIAT,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DepartmentRole.objects.create(
                    department=department,
                    user=user,
                    role=DepartmentRole.Role.LEADER,
                )

    def test_sector_roles_are_unique(self):
        sector = make_sector(self.church)
        user = make_department_user(
            'lider.setor@exemplo.invalid',
            self.church,
            make_department(self.church),
        )

        SectorRole.objects.create(sector=sector, user=user, role=SectorRole.Role.LEADER)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SectorRole.objects.create(
                    sector=sector, user=user, role=SectorRole.Role.LEADER,
                )


class TeamAndFunctionModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.department = make_department(self.church)
        self.other_department = make_department(self.church, name='Som')

    def test_team_name_is_unique_per_department(self):
        make_team(self.department, name='Câmera')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_team(self.department, name='Câmera')

        self.assertEqual(
            make_team(self.other_department, name='Câmera').name, 'Câmera',
        )

    def test_function_unique(self):
        function = make_function(self.department, name='Fotografia')

        self.assertFalse(hasattr(function, 'requires_competency'))
        self.assertIsNone(function.team)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_function(self.department, name='Fotografia')


class CollaboratorModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.department = make_department(self.church)
        self.other_department = make_department(self.church, name='Som')

    def test_collaborator_requires_member_or_manual_name(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Collaborator.objects.create(
                    department=self.department,
                    source=Collaborator.Source.MANUAL,
                )

    def test_member_is_unique_per_department(self):
        member = make_member(self.church, name='Pessoa Fictícia')
        make_collaborator(self.department, member=member)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_collaborator(self.department, member=member)

        self.assertEqual(
            make_collaborator(self.other_department, member=member).member,
            member,
        )

    def test_manual_collaborators_do_not_collide(self):
        first = make_collaborator(self.department, manual_name='Visitante Fictício')
        second = make_collaborator(self.department, manual_name='Visitante Fictício')

        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.source, Collaborator.Source.MANUAL)

    def test_collaborator_function_is_unique(self):
        collaborator = make_collaborator(self.department)
        function = make_function(self.department)
        CollaboratorFunction.objects.create(
            collaborator=collaborator, function=function,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CollaboratorFunction.objects.create(
                    collaborator=collaborator, function=function,
                )


class ActivityModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.other_church = make_scheduling_church(name='Outra Igreja Fictícia')
        self.calendar_event = CalendarEvent.objects.create(
            church=self.church,
            audience=CalendarEvent.Audience.GENERAL,
            title='Culto Fictício',
            category=CalendarEvent.Category.CULTO,
            date=FICTIONAL_DATE,
            start_time=time(18, 30),
        )

    def test_calendar_activity_requires_calendar_event(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Activity.objects.create(
                    church=self.church,
                    occurrence_date=FICTIONAL_DATE,
                    source=Activity.Source.CALENDAR,
                    title='Culto sem evento',
                )

    def test_avulsa_activity_does_not_require_calendar_event(self):
        activity = make_activity(self.church)

        self.assertIsNone(activity.calendar_event)
        self.assertTrue(activity.requires_scale)
        self.assertEqual(activity.status, Activity.Status.ACTIVE)

    def test_calendar_occurrence_is_unique(self):
        Activity.objects.create(
            church=self.church,
            calendar_event=self.calendar_event,
            occurrence_date=FICTIONAL_DATE,
            source=Activity.Source.CALENDAR,
            title='Culto',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Activity.objects.create(
                    church=self.church,
                    calendar_event=self.calendar_event,
                    occurrence_date=FICTIONAL_DATE,
                    source=Activity.Source.CALENDAR,
                    title='Culto',
                )

        Activity.objects.create(
            church=self.church,
            calendar_event=self.calendar_event,
            occurrence_date=date(2026, 12, 14),
            source=Activity.Source.CALENDAR,
            title='Culto',
        )

    def test_avulsa_activities_may_repeat_date_and_title(self):
        first = make_activity(self.church)
        second = make_activity(self.church)

        self.assertNotEqual(first.pk, second.pk)

    def test_activities_are_isolated_by_church(self):
        own = make_activity(self.church)
        make_activity(self.other_church)

        self.assertEqual(
            list(Activity.objects.filter(church=self.church)), [own],
        )

    def test_activity_department_is_unique(self):
        activity = make_activity(self.church)
        department = make_department(self.church)
        ActivityDepartment.objects.create(activity=activity, department=department)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActivityDepartment.objects.create(
                    activity=activity, department=department,
                )

    def test_position_requires_count_and_is_unique(self):
        activity = make_activity(self.church)
        department = make_department(self.church)
        function = make_function(department)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActivityPosition.objects.create(
                    activity=activity,
                    department=department,
                    function=function,
                    required_count=0,
                )

        ActivityPosition.objects.create(
            activity=activity,
            department=department,
            function=function,
            required_count=2,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActivityPosition.objects.create(
                    activity=activity,
                    department=department,
                    function=function,
                    required_count=1,
                )

    def test_service_role_requires_member_team_or_manual_name(self):
        activity = make_activity(self.church)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActivityServiceRole.objects.create(
                    activity=activity, name='Dirigente',
                )

        member = make_member(self.church, name='Pessoa Fictícia')
        ActivityServiceRole.objects.create(
            activity=activity, name='Dirigente', member=member,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActivityServiceRole.objects.create(
                    activity=activity, name='Dirigente', manual_name='Outra Pessoa',
                )

    def test_service_role_names_are_unique_per_activity(self):
        activity = make_activity(self.church)
        ActivityServiceRole.objects.create(
            activity=activity, name='Preletor', manual_name='Pessoa Fictícia',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActivityServiceRole.objects.create(
                    activity=activity, name='Preletor', manual_name='Outra Pessoa',
                )


class ScaleModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.activity = make_activity(self.church)
        self.scale = Scale.objects.create(activity=self.activity)
        self.department = make_department(self.church)

    def test_scale_is_one_to_one_with_activity(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Scale.objects.create(activity=self.activity)

    def test_scale_defaults_and_version_check(self):
        self.assertEqual(self.scale.status, Scale.Status.DRAFT)
        self.assertEqual(self.scale.version, 0)
        self.assertEqual(set(Scale.Status.values), {'DRAFT', 'PUBLISHED'})

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Scale.objects.create(
                    activity=make_activity(self.church, title='Outra'),
                    version=-1,
                )

    def test_scale_has_no_persisted_ready_or_closed_state(self):
        field_names = {field.name for field in Scale._meta.fields}

        self.assertNotIn('ready', field_names)
        self.assertNotIn('is_ready', field_names)
        self.assertNotIn('closed_at', field_names)

    def test_scale_section_is_unique_per_department(self):
        ScaleSection.objects.create(scale=self.scale, department=self.department)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ScaleSection.objects.create(
                    scale=self.scale, department=self.department,
                )


class ParticipationModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.activity = make_activity(self.church)
        self.scale = Scale.objects.create(activity=self.activity)
        self.department = make_department(self.church)
        self.section = ScaleSection.objects.create(
            scale=self.scale, department=self.department,
        )
        self.function = make_function(self.department)
        self.position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.department,
            function=self.function,
        )
        self.collaborator = make_collaborator(self.department)

    def _participation(self, **extra):
        return Participation.objects.create(
            scale=self.scale,
            scale_section=self.section,
            position=self.position,
            collaborator=self.collaborator,
            **extra,
        )

    def test_defaults_and_choices(self):
        participation = self._participation()

        self.assertEqual(participation.status, Participation.Status.PENDING)
        self.assertEqual(participation.source, Participation.Source.APP)
        self.assertEqual(
            set(Participation.Status.values),
            {
                'PENDING',
                'CONFIRMED',
                'DECLINED',
                'ABSENCE_NOTICED',
                'SUBSTITUTED',
            },
        )

    def test_participation_has_no_presence_field(self):
        field_names = {field.name for field in Participation._meta.fields}

        self.assertNotIn('attended', field_names)
        self.assertNotIn('is_present', field_names)
        self.assertNotIn('attendance', field_names)

    def test_person_cannot_have_two_participations_in_the_same_scale(self):
        self._participation()
        other_function = make_function(self.department, name='Áudio')
        other_position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.department,
            function=other_function,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Participation.objects.create(
                    scale=self.scale,
                    scale_section=self.section,
                    position=other_position,
                    collaborator=self.collaborator,
                )

    def test_clean_rejects_section_and_position_from_another_activity(self):
        other_activity = make_activity(
            self.church, title='Outra Atividade', occurrence_date=date(2026, 12, 20),
        )
        other_scale = Scale.objects.create(activity=other_activity)
        other_section = ScaleSection.objects.create(
            scale=other_scale, department=self.department,
        )
        mismatched = Participation(
            scale=self.scale,
            scale_section=other_section,
            position=self.position,
            collaborator=self.collaborator,
        )

        with self.assertRaises(ValidationError):
            mismatched.full_clean()


class AbsenceAndCoverageModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()
        self.activity = make_activity(self.church)
        self.scale = Scale.objects.create(activity=self.activity)
        self.department = make_department(self.church)
        self.section = ScaleSection.objects.create(
            scale=self.scale, department=self.department,
        )
        self.function = make_function(self.department)
        self.position = ActivityPosition.objects.create(
            activity=self.activity,
            department=self.department,
            function=self.function,
        )
        self.collaborator = make_collaborator(self.department)
        self.participation = Participation.objects.create(
            scale=self.scale,
            scale_section=self.section,
            position=self.position,
            collaborator=self.collaborator,
        )

    def test_absence_notice_defaults_and_one_to_one(self):
        notice = AbsenceNotice.objects.create(participation=self.participation)

        self.assertEqual(notice.status, AbsenceNotice.Status.OPEN)
        self.assertEqual(
            notice.reason_visibility,
            AbsenceNotice.ReasonVisibility.DEPARTMENT_PASTOR,
        )
        self.assertEqual(notice.reason_text, '')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AbsenceNotice.objects.create(participation=self.participation)

    def test_coverage_defaults_choices_and_one_to_one(self):
        notice = AbsenceNotice.objects.create(participation=self.participation)
        coverage = Coverage.objects.create(absence_notice=notice)

        self.assertEqual(coverage.status, Coverage.Status.OPEN)
        self.assertIsNone(coverage.substitute_participation)
        self.assertIsNone(coverage.substitute_collaborator)
        self.assertEqual(
            set(Coverage.Status.values),
            {
                'OPEN',
                'INVITED',
                'ACCEPTED',
                'APPROVED',
                'SUBSTITUTED',
                'NO_REPLACEMENT',
                'CANCELLED',
            },
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Coverage.objects.create(absence_notice=notice)

    def test_coverage_invite_is_unique(self):
        notice = AbsenceNotice.objects.create(participation=self.participation)
        coverage = Coverage.objects.create(absence_notice=notice)
        CoverageInvite.objects.create(
            coverage=coverage, collaborator=self.collaborator,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CoverageInvite.objects.create(
                    coverage=coverage, collaborator=self.collaborator,
                )


class LegacyAndExportModelTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church()

    def test_legacy_source_roster_id_is_unique(self):
        LegacyScale.objects.create(
            church=self.church,
            source_roster_id=1001,
            date=FICTIONAL_DATE,
            theme='Culto Fictício',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                LegacyScale.objects.create(
                    church=self.church,
                    source_roster_id=1001,
                    date=date(2026, 12, 20),
                )

    def test_legacy_assignment_links_to_scale(self):
        legacy = LegacyScale.objects.create(
            church=self.church,
            source_roster_id=2002,
            date=FICTIONAL_DATE,
        )
        assignment = LegacyAssignment.objects.create(
            legacy_scale=legacy,
            ministry_name='Mídia',
            role_name='Fotografia',
            user_name='Pessoa Fictícia',
        )

        self.assertEqual(list(legacy.assignments.all()), [assignment])

    def test_export_snapshot_defaults(self):
        snapshot = ExportSnapshot.objects.create(
            church=self.church,
            scope_type=ExportSnapshot.ScopeType.CHURCH,
            month=date(2026, 12, 1),
            version=3,
        )

        self.assertIsNotNone(snapshot.generated_at)
        self.assertIsNone(snapshot.scope_department)
        self.assertIsInstance(snapshot.generated_at, datetime)
        self.assertEqual(
            set(ExportSnapshot.ScopeType.values), {'CHURCH', 'DEPARTMENT'},
        )
