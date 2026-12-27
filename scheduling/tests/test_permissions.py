"""Testes de autorização e escopo do módulo de escalas (T024)."""
from datetime import date, datetime, timezone

from django.test import TestCase

from accounts.factories import make_member, make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.exceptions import ScopeDenied
from scheduling.models import (
    AbsenceNotice,
    Activity,
    ActivityPosition,
    Collaborator,
    DepartmentFunction,
    DepartmentRole,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
)
from scheduling.permissions import (
    can_manage_schedule,
    can_view_reason,
    get_manageable_departments,
    get_visible_departments,
    require_department_scope,
)
from scheduling.tests.factories import (
    make_activity,
    make_department,
    make_department_user,
    make_scheduling_church,
    make_sector,
    make_sector_user,
)


class SchedulingScopeTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Escopo Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Escopo')
        self.sector = make_sector(self.church, name='Comunicação')
        self.media = make_department(self.church, name='Mídia')
        self.sound = make_department(
            self.church, name='Som', sector=self.sector,
        )
        self.external_department = make_department(
            self.other_church, name='Mídia Externa',
        )

        self.admin = make_user(
            'admin.escala@exemplo.invalid', church=self.church, is_staff=True,
        )
        self.pastor = make_user_with_membership(
            'pastor.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.leader = make_department_user(
            'lider.media@exemplo.invalid',
            self.church,
            self.media,
            role=DepartmentRole.Role.LEADER,
        )
        self.coordinator = make_department_user(
            'coord.som@exemplo.invalid',
            self.church,
            self.sound,
            role=DepartmentRole.Role.COORDINATOR,
        )
        self.sector_leader = make_sector_user(
            'lider.setor@exemplo.invalid',
            self.church,
            self.sector,
            role=DepartmentRole.Role.LEADER,
        )
        self.volunteer = make_user_with_membership(
            'voluntario.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.outsider_pastor = make_user_with_membership(
            'pastor.externo@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
        )
        self.cross_church_leader = make_department_user(
            'lider.externo@exemplo.invalid',
            self.other_church,
            self.external_department,
            role=DepartmentRole.Role.LEADER,
        )
        self.cross_church_leader.church = self.church
        self.cross_church_leader.save(update_fields=['church'])

    def _ids(self, queryset):
        return set(queryset.values_list('id', flat=True))

    def test_visible_departments_by_role(self):
        self.assertEqual(
            self._ids(get_visible_departments(self.admin)),
            {self.media.id, self.sound.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.pastor)),
            {self.media.id, self.sound.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.secretaria)),
            {self.media.id, self.sound.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.admin_tecnico)),
            {self.media.id, self.sound.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.leader)), {self.media.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.coordinator)), {self.sound.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.sector_leader)), {self.sound.id},
        )
        self.assertEqual(self._ids(get_visible_departments(self.volunteer)), set())

    def test_manageable_departments_include_church_roles_and_scope(self):
        all_church_ids = {self.media.id, self.sound.id}
        self.assertEqual(
            self._ids(get_manageable_departments(self.admin)),
            all_church_ids,
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.pastor)),
            all_church_ids,
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.secretaria)),
            all_church_ids,
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.admin_tecnico)),
            all_church_ids,
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.leader)), {self.media.id},
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.coordinator)), {self.sound.id},
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.sector_leader)),
            {self.sound.id},
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.volunteer)), set(),
        )

    def test_deleted_department_is_out_of_visible_and_manageable_scopes(self):
        deleted = make_department(
            self.church,
            name='Departamento Excluído',
            deleted_at=datetime.now(timezone.utc),
            is_active=False,
        )

        for user in (self.admin, self.pastor, self.secretaria, self.admin_tecnico):
            self.assertNotIn(
                deleted.id, self._ids(get_visible_departments(user)),
            )
            self.assertNotIn(
                deleted.id, self._ids(get_manageable_departments(user)),
            )
        self.assertNotIn(
            deleted.id, self._ids(get_visible_departments(self.leader)),
        )
        self.assertFalse(can_manage_schedule(self.admin, deleted))

    def test_cross_church_isolation(self):
        self.assertEqual(
            self._ids(get_visible_departments(self.outsider_pastor)),
            {self.external_department.id},
        )
        self.assertEqual(
            self._ids(get_visible_departments(self.cross_church_leader)), set(),
        )
        with self.assertRaises(ScopeDenied):
            require_department_scope(
                self.cross_church_leader,
                self.external_department,
                manage=True,
            )

    def test_scope_denial_is_audited_without_pii(self):
        self.assertTrue(
            require_department_scope(self.leader, self.media, manage=True),
        )

        with self.assertRaises(ScopeDenied):
            require_department_scope(self.leader, self.sound, manage=True)

        event = AuditEvent.objects.get(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        )
        self.assertEqual(event.result, AuditEvent.Result.DENIED)
        self.assertEqual(event.actor, self.leader)
        self.assertEqual(event.church, self.church)
        self.assertEqual(event.entity_type, AuditEvent.EntityType.DEPARTMENT)
        self.assertEqual(event.entity_id, self.sound.id)
        self.assertEqual(event.metadata, {'reason_code': 'scope_denied'})

    def test_church_roles_manage_all_departments_of_church(self):
        for user in (self.pastor, self.secretaria, self.admin_tecnico):
            self.assertTrue(
                require_department_scope(user, self.media, manage=False),
            )
            self.assertTrue(
                require_department_scope(user, self.media, manage=True),
            )
            self.assertTrue(
                require_department_scope(user, self.sound, manage=True),
            )
        with self.assertRaises(ScopeDenied):
            require_department_scope(
                self.pastor, self.external_department, manage=True,
            )

    def test_can_manage_schedule(self):
        self.assertTrue(can_manage_schedule(self.leader, self.media))
        self.assertFalse(can_manage_schedule(self.leader, self.sound))
        self.assertTrue(can_manage_schedule(self.coordinator, self.sound))
        self.assertTrue(can_manage_schedule(self.pastor, self.media))
        self.assertTrue(can_manage_schedule(self.secretaria, self.sound))
        self.assertTrue(can_manage_schedule(self.admin_tecnico, self.media))
        self.assertTrue(can_manage_schedule(self.admin, self.media))
        self.assertFalse(can_manage_schedule(self.volunteer, self.media))

    def test_user_without_active_church_has_no_scope(self):
        user = make_user('sem.igreja@exemplo.invalid')

        self.assertEqual(self._ids(get_visible_departments(user)), set())
        self.assertEqual(self._ids(get_manageable_departments(user)), set())
        with self.assertRaises(ScopeDenied):
            require_department_scope(user, self.media, manage=False)

    def _make_absence(self, department):
        activity = Activity.objects.create(
            church=self.church,
            occurrence_date=date(2026, 12, 13),
            source=Activity.Source.AVULSA,
            title=f'Atividade {department.name}',
        )
        scale = Scale.objects.create(activity=activity)
        section = ScaleSection.objects.create(scale=scale, department=department)
        function, _ = DepartmentFunction.objects.get_or_create(
            department=department, name='Fotografia',
        )
        position = ActivityPosition.objects.create(
            activity=activity, department=department, function=function,
        )
        member = make_member(
            self.church, name='Pessoa Fictícia', email='pessoa@exemplo.invalid',
        )
        collaborator = Collaborator.objects.create(
            department=department,
            member=member,
            source=Collaborator.Source.MEMBER,
        )
        participation = Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator=collaborator,
        )
        return AbsenceNotice.objects.create(
            participation=participation,
            reason_text='Compromisso pessoal fictício',
        )

    def test_can_view_reason_follows_the_permission_matrix(self):
        notice = self._make_absence(self.media)

        self.assertTrue(can_view_reason(self.leader, notice))
        self.assertFalse(can_view_reason(self.coordinator, notice))
        self.assertTrue(can_view_reason(self.pastor, notice))
        self.assertFalse(can_view_reason(self.secretaria, notice))
        self.assertFalse(can_view_reason(self.admin_tecnico, notice))
        self.assertTrue(can_view_reason(self.admin, notice))
        self.assertFalse(can_view_reason(self.volunteer, notice))
        self.assertFalse(can_view_reason(self.outsider_pastor, notice))

    def test_admin_tecnico_reason_access_requires_church_authorization(self):
        notice = self._make_absence(self.media)
        settings = SchedulingSettings.for_church(self.church)

        self.assertFalse(can_view_reason(self.admin_tecnico, notice))

        settings.allow_admin_technician_reason_access = True
        settings.save(update_fields=[
            'allow_admin_technician_reason_access', 'updated_at',
        ])

        self.assertTrue(can_view_reason(self.admin_tecnico, notice))

    def test_sector_scope_grants_reason_access_for_its_departments(self):
        notice = self._make_absence(self.sound)

        self.assertTrue(can_view_reason(self.sector_leader, notice))
        self.assertFalse(can_view_reason(self.leader, notice))

    def test_secretaria_views_reason_only_with_own_department_scope(self):
        secretaria_leader = make_department_user(
            'secretaria.lider@exemplo.invalid',
            self.church,
            self.media,
            role=DepartmentRole.Role.COORDINATOR,
        )
        secretaria_leader.church_memberships.update(
            role=ChurchMembership.Role.SECRETARIA,
        )
        notice = self._make_absence(self.media)

        self.assertTrue(can_view_reason(secretaria_leader, notice))
        self.assertFalse(can_view_reason(self.secretaria, notice))
