"""Testes da fundação da Central de Escalas e da migração do Louvor."""
import io
from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Church, ChurchMembership, Member
from music.models import Ministry, MinistryRole, RosterAssignment, VolunteerRoster
from schedules.models import (
    Department,
    DepartmentMember,
    Schedule,
    ScheduleActivity,
    ScheduleAllocation,
    ScheduleNotification,
    ScheduleRole,
    ScheduleRevision,
    ScheduleSwap,
    Unavailability,
)
from schedules.notifications import NotificationType
from schedules.recurrence import generate_recurring_schedules

User = get_user_model()


class SchedulesFixturesMixin:
    def setUp(self):
        super().setUp()
        self.church = Church.objects.create(
            name='Igreja Escalas Teste',
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
            is_approved=True,
            city='Campina Grande',
            state='PB',
        )
        self.leader = self._user('leader@sched.test', 'Líder Louvor')
        self.member_user = self._user('member@sched.test', 'Voluntário')
        self.leader_member = Member.objects.create(
            church=self.church, name='Líder Louvor', user=self.leader,
        )
        self.member = Member.objects.create(
            church=self.church, name='Voluntário', user=self.member_user,
        )
        self.ministry = Ministry.objects.create(
            church=self.church, name='Louvor', leader=self.leader,
        )
        self.role = MinistryRole.objects.create(
            ministry=self.ministry, name='Vocal',
        )
        self.roster = VolunteerRoster.objects.create(
            church=self.church,
            date=date(2026, 1, 11),
            time=time(19, 0),
            theme='Culto de Celebração',
            is_published=True,
            created_by=self.leader,
        )
        self.assignment = RosterAssignment.objects.create(
            roster=self.roster,
            ministry=self.ministry,
            role=self.role,
            user=self.member_user,
            status=RosterAssignment.Status.CONFIRMED,
        )

    def _user(self, email, name):
        user = User.objects.create(
            email=email, name=name, church=self.church, is_active=True,
        )
        user.set_password('S3nh@segura')
        user.save(update_fields=['password', 'is_active'])
        ChurchMembership.objects.create(
            user=user, church=self.church, role=ChurchMembership.Role.MUSICO,
        )
        return user

    def _run(self, *args):
        out = io.StringIO()
        call_command('migrate_music_to_schedules', *args, stdout=out)
        return out.getvalue()


class MigrateMusicCommandTests(SchedulesFixturesMixin, TestCase):
    def test_migrates_ministry_role_roster_and_assignment(self):
        self._run('--church', str(self.church.id))

        department = Department.objects.get(legacy_ministry=self.ministry)
        self.assertEqual(department.church_id, self.church.id)

        role = ScheduleRole.objects.get(legacy_role=self.role)
        self.assertEqual(role.department_id, department.id)

        schedule = Schedule.objects.get(legacy_roster=self.roster)
        self.assertEqual(schedule.department_id, department.id)
        self.assertEqual(schedule.status, Schedule.Status.PUBLISHED)
        self.assertEqual(schedule.period_start, date(2026, 1, 11))
        self.assertIsNotNone(schedule.published_at)

        activity = ScheduleActivity.objects.get(schedules=schedule)
        self.assertEqual(activity.title, 'Culto de Celebração')
        self.assertTrue(timezone.is_aware(activity.start_at))
        self.assertEqual(
            timezone.localtime(activity.start_at).time(), time(19, 0),
        )

        allocation = ScheduleAllocation.objects.get(
            legacy_assignment=self.assignment,
        )
        self.assertEqual(allocation.schedule_id, schedule.id)
        self.assertEqual(
            allocation.confirmation_status,
            ScheduleAllocation.ConfirmationStatus.CONFIRMED,
        )
        self.assertEqual(
            allocation.attendance_status,
            ScheduleAllocation.AttendanceStatus.PENDING,
        )
        self.assertFalse(allocation.is_substitute)

        department_member = DepartmentMember.objects.get(
            department=department, member=self.member,
        )
        self.assertEqual(
            department_member.level, DepartmentMember.Level.COLLABORATOR,
        )
        leader_membership = DepartmentMember.objects.get(
            department=department, member=self.leader_member,
        )
        self.assertEqual(
            leader_membership.level, DepartmentMember.Level.LEADER,
        )

    def test_is_idempotent(self):
        self._run('--church', str(self.church.id))
        first = (
            Department.objects.count(),
            ScheduleRole.objects.count(),
            Schedule.objects.count(),
            ScheduleAllocation.objects.count(),
        )

        self._run('--church', str(self.church.id))
        second = (
            Department.objects.count(),
            ScheduleRole.objects.count(),
            Schedule.objects.count(),
            ScheduleAllocation.objects.count(),
        )

        self.assertEqual(first, second)
        self.assertEqual(ScheduleAllocation.objects.count(), 1)

    def test_dry_run_rolls_back(self):
        output = self._run('--church', str(self.church.id), '--dry-run')
        self.assertIn('DRY-RUN', output)
        self.assertEqual(Department.objects.count(), 0)
        self.assertEqual(Schedule.objects.count(), 0)
        self.assertEqual(ScheduleAllocation.objects.count(), 0)

    def test_skips_assignment_without_member(self):
        orphan = self._user('orphan@sched.test', 'Sem Ficha')
        RosterAssignment.objects.create(
            roster=self.roster,
            ministry=self.ministry,
            role=self.role,
            user=orphan,
            status=RosterAssignment.Status.PENDING,
        )

        output = self._run('--church', str(self.church.id))

        self.assertIn('no_member', output)
        self.assertFalse(
            ScheduleAllocation.objects.filter(
                department_member__member__user=orphan,
            ).exists()
        )

    def test_blocks_cross_church_member(self):
        other_church = Church.objects.create(
            name='Outra Igreja',
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
            is_approved=True,
        )
        other_user = User.objects.create(
            email='other@sched.test', name='De Outra Igreja',
            church=other_church, is_active=True,
        )
        other_member = Member.objects.create(
            church=other_church, name='De Outra Igreja', user=other_user,
        )
        RosterAssignment.objects.create(
            roster=self.roster,
            ministry=self.ministry,
            role=self.role,
            user=other_user,
            status=RosterAssignment.Status.PENDING,
        )

        output = self._run('--church', str(self.church.id))

        self.assertIn('cross_church', output)
        self.assertFalse(
            ScheduleAllocation.objects.filter(
                department_member__member=other_member,
            ).exists()
        )


class SchedulesApiTests(TestCase):
    """Permissões, isolamento por igreja, publicação e trocas."""

    def setUp(self):
        self.church = self._church('Igreja API')
        self.manager = self._user(
            'manager@api.test', 'Gestor', self.church, 'LOUVOR',
        )
        self.collab_user = self._user(
            'collab@api.test', 'Colaborador', self.church, 'MUSICO',
        )
        self.manager_member = Member.objects.create(
            church=self.church, name='Gestor', user=self.manager,
        )
        self.collab = Member.objects.create(
            church=self.church, name='Colaborador', user=self.collab_user,
        )
        self.department = Department.objects.create(
            church=self.church, name='Midia',
        )
        self.manager_dm = DepartmentMember.objects.create(
            department=self.department, member=self.manager_member,
            level=DepartmentMember.Level.LEADER,
        )
        self.collab_dm = DepartmentMember.objects.create(
            department=self.department, member=self.collab,
        )
        self.role = ScheduleRole.objects.create(
            department=self.department, name='Camera',
        )
        start = timezone.now() + timedelta(days=1)
        self.activity = ScheduleActivity.objects.create(
            department=self.department, title='Culto', start_at=start,
            end_at=start + timedelta(hours=2),
        )
        self.schedule = Schedule.objects.create(
            church=self.church, department=self.department,
            activity=self.activity, period_start=date(2026, 1, 11),
            period_end=date(2026, 1, 11), created_by=self.manager,
        )
        self.allocation = ScheduleAllocation.objects.create(
            schedule=self.schedule, department_member=self.collab_dm,
            role=self.role,
        )
        self.client = APIClient()

    def _church(self, name):
        return Church.objects.create(
            name=name,
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
            is_approved=True,
        )

    def _user(self, email, name, church, role):
        user = User.objects.create(
            email=email, name=name, church=church, is_active=True,
        )
        user.set_password('S3nh@segura')
        user.save(update_fields=['password'])
        ChurchMembership.objects.create(
            user=user, church=church, role=role,
        )
        return user

    def _auth(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def test_collaborator_can_confirm_own_allocation(self):
        response = self._auth(self.collab_user).post(
            f'/api/schedules/allocations/{self.allocation.id}/confirm/',
            {'status': ScheduleAllocation.ConfirmationStatus.CONFIRMED},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.allocation.refresh_from_db()
        self.assertEqual(
            self.allocation.confirmation_status,
            ScheduleAllocation.ConfirmationStatus.CONFIRMED,
        )

    def test_collaborator_cannot_confirm_other_allocation(self):
        other_role = ScheduleRole.objects.create(
            department=self.department, name='Som',
        )
        manager_allocation = ScheduleAllocation.objects.create(
            schedule=self.schedule, department_member=self.manager_dm,
            role=other_role,
        )
        response = self._auth(self.collab_user).post(
            f'/api/schedules/allocations/{manager_allocation.id}/confirm/',
            {'status': ScheduleAllocation.ConfirmationStatus.CONFIRMED},
            format='json',
        )
        self.assertEqual(response.status_code, 403, response.data)

    def test_only_manager_sets_attendance(self):
        url = f'/api/schedules/allocations/{self.allocation.id}/attendance/'
        forbidden = self._auth(self.collab_user).post(
            url, {'status': ScheduleAllocation.AttendanceStatus.PRESENT},
            format='json',
        )
        self.assertEqual(forbidden.status_code, 403, forbidden.data)
        allowed = self._auth(self.manager).post(
            url, {'status': ScheduleAllocation.AttendanceStatus.PRESENT},
            format='json',
        )
        self.assertEqual(allowed.status_code, 200, allowed.data)
        self.allocation.refresh_from_db()
        self.assertEqual(
            self.allocation.attendance_status,
            ScheduleAllocation.AttendanceStatus.PRESENT,
        )

    def test_publish_creates_revision_and_marks_published(self):
        response = self._auth(self.manager).post(
            f'/api/schedules/schedules/{self.schedule.id}/publish/',
            {'reason': 'primeira publicacao'},
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.schedule.refresh_from_db()
        self.assertEqual(self.schedule.status, Schedule.Status.PUBLISHED)
        revision = ScheduleRevision.objects.get(schedule=self.schedule)
        self.assertEqual(revision.version, 1)
        self.assertEqual(revision.snapshot['allocations'][0]['role'], 'Camera')

    def test_swap_accept_auto_approves_and_preserves_original(self):
        substitute_user = self._user(
            'sub@api.test', 'Substituto', self.church, 'MUSICO',
        )
        substitute = Member.objects.create(
            church=self.church, name='Substituto', user=substitute_user,
        )
        substitute_dm = DepartmentMember.objects.create(
            department=self.department, member=substitute,
        )
        created = self._auth(self.collab_user).post(
            '/api/schedules/swaps/',
            {'allocation': self.allocation.id, 'substitute': substitute_dm.id},
            format='json',
        )
        self.assertEqual(created.status_code, 201, created.data)
        swap_id = created.data['id']
        accepted = self._auth(substitute_user).post(
            f'/api/schedules/swaps/{swap_id}/accept/', {}, format='json',
        )
        self.assertEqual(accepted.status_code, 200, accepted.data)
        swap = ScheduleSwap.objects.get(pk=swap_id)
        self.assertEqual(swap.state, ScheduleSwap.State.APPROVED)
        self.allocation.refresh_from_db()
        self.assertIsNotNone(self.allocation.superseded_by_id)
        new_allocation = self.allocation.superseded_by
        self.assertTrue(new_allocation.is_substitute)
        self.assertEqual(new_allocation.department_member_id, substitute_dm.id)
        self.assertEqual(
            new_allocation.original_allocation_id, self.allocation.id,
        )

    def test_swap_with_blocking_conflict_awaits_manager_approval(self):
        substitute_user = self._user(
            'sub2@api.test', 'Substituto 2', self.church, 'MUSICO',
        )
        substitute = Member.objects.create(
            church=self.church, name='Substituto 2', user=substitute_user,
        )
        substitute_dm = DepartmentMember.objects.create(
            department=self.department, member=substitute,
        )
        overlapping = ScheduleActivity.objects.create(
            department=self.department, title='Ensaio',
            start_at=self.activity.start_at + timedelta(minutes=30),
            end_at=self.activity.end_at + timedelta(minutes=30),
        )
        other_schedule = Schedule.objects.create(
            church=self.church, department=self.department,
            activity=overlapping, period_start=date(2026, 1, 10),
            period_end=date(2026, 1, 10),
        )
        ScheduleAllocation.objects.create(
            schedule=other_schedule, department_member=substitute_dm,
            role=self.role,
        )
        created = self._auth(self.collab_user).post(
            '/api/schedules/swaps/',
            {'allocation': self.allocation.id, 'substitute': substitute_dm.id},
            format='json',
        )
        swap_id = created.data['id']
        accepted = self._auth(substitute_user).post(
            f'/api/schedules/swaps/{swap_id}/accept/', {}, format='json',
        )
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.assertEqual(
            accepted.data['swap']['state'],
            ScheduleSwap.State.AWAITING_APPROVAL,
        )
        self.assertEqual(
            accepted.data['conflicts'][0]['severity'], 'BLOCKING',
        )

        approved = self._auth(self.manager).post(
            f'/api/schedules/swaps/{swap_id}/approve/',
            {'note': 'aprovado com conflito'},
            format='json',
        )
        self.assertEqual(approved.status_code, 200, approved.data)
        self.assertEqual(
            approved.data['swap']['state'], ScheduleSwap.State.APPROVED,
        )
        self.allocation.refresh_from_db()
        self.assertIsNotNone(self.allocation.superseded_by_id)

    def test_owner_registers_unavailability(self):
        start = timezone.now() + timedelta(days=2)
        response = self._auth(self.collab_user).post(
            '/api/schedules/unavailabilities/',
            {
                'department_member': self.collab_dm.id,
                'start_at': start.isoformat(),
                'end_at': (start + timedelta(hours=1)).isoformat(),
                'reason': 'Viagem',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            Unavailability.objects.filter(
                department_member=self.collab_dm,
            ).count(),
            1,
        )

    def test_collaborator_cannot_register_other_unavailability(self):
        _, other_dm = self._substitute('outra@api.test', 'Outra Pessoa')
        start = timezone.now() + timedelta(days=2)
        response = self._auth(self.collab_user).post(
            '/api/schedules/unavailabilities/',
            {
                'department_member': other_dm.id,
                'start_at': start.isoformat(),
                'end_at': (start + timedelta(hours=1)).isoformat(),
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(
            Unavailability.objects.filter(department_member=other_dm).exists(),
        )

    def test_manager_registers_unavailability_for_other(self):
        _, other_dm = self._substitute('outra2@api.test', 'Outra Pessoa 2')
        start = timezone.now() + timedelta(days=3)
        response = self._auth(self.manager).post(
            '/api/schedules/unavailabilities/',
            {
                'department_member': other_dm.id,
                'start_at': start.isoformat(),
                'end_at': (start + timedelta(hours=2)).isoformat(),
                'reason': 'Férias',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(
            Unavailability.objects.filter(department_member=other_dm).exists(),
        )

    def test_attendance_report_json_for_manager(self):
        response = self._auth(self.manager).get(
            '/api/schedules/reports/attendance/',
            {'department': self.department.id, 'month': '2026-01'},
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['month'], '2026-01')
        self.assertGreaterEqual(response.data['totals']['allocations'], 1)
        self.assertTrue(
            any(
                row['member_name'] == self.collab_user.member_profile.name
                for row in response.data['rows']
            ),
        )

    def test_attendance_report_csv_and_pdf(self):
        csv_response = self._auth(self.manager).get(
            '/api/schedules/reports/attendance/',
            {'department': self.department.id, 'export': 'csv'},
        )
        self.assertEqual(csv_response.status_code, 200)
        self.assertIn('text/csv', csv_response['Content-Type'])
        self.assertIn('Colaborador', csv_response.content.decode('utf-8'))

        pdf_response = self._auth(self.manager).get(
            '/api/schedules/reports/attendance/',
            {'department': self.department.id, 'export': 'pdf'},
        )
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response['Content-Type'], 'application/pdf')
        self.assertTrue(pdf_response.content.startswith(b'%PDF'))

    def test_attendance_report_forbidden_for_collaborator(self):
        response = self._auth(self.collab_user).get(
            '/api/schedules/reports/attendance/',
            {'department': self.department.id},
        )
        self.assertEqual(response.status_code, 403, response.data)

    def test_manager_generates_recurrence(self):
        response = self._auth(self.manager).post(
            '/api/schedules/recurrence/',
            {
                'department': self.department.id,
                'title': 'Culto recorrente',
                'start_date': '2026-02-02',
                'end_date': '2026-02-15',
                'weekdays': [6],
                'start_time': '10:00',
                'duration_minutes': 60,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['created'], 2)

    def test_collaborator_cannot_generate_recurrence(self):
        response = self._auth(self.collab_user).post(
            '/api/schedules/recurrence/',
            {
                'department': self.department.id,
                'title': 'Culto recorrente',
                'start_date': '2026-02-02',
                'end_date': '2026-02-15',
                'weekdays': [6],
                'start_time': '10:00',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 403, response.data)

    def test_whatsapp_links_for_manager(self):
        member = self.collab_dm.member
        member.phone = '(83) 99999-0000'
        member.save(update_fields=['phone'])
        response = self._auth(self.manager).get(
            f'/api/schedules/schedules/{self.schedule.id}/whatsapp-links/',
        )
        self.assertEqual(response.status_code, 200, response.data)
        links = response.data['links']
        self.assertTrue(links)
        self.assertTrue(
            links[0]['url'].startswith('https://wa.me/5583999990000'),
            links[0]['url'],
        )

    def test_whatsapp_links_forbidden_for_collaborator(self):
        response = self._auth(self.collab_user).get(
            f'/api/schedules/schedules/{self.schedule.id}/whatsapp-links/',
        )
        self.assertEqual(response.status_code, 403, response.data)

    def _publish(self):
        return self._auth(self.manager).post(
            f'/api/schedules/schedules/{self.schedule.id}/publish/',
            {'reason': 'publicacao'},
            format='json',
        )

    def _substitute(self, email='sub@api.test', name='Substituto'):
        user = self._user(email, name, self.church, 'MUSICO')
        member = Member.objects.create(church=self.church, name=name, user=user)
        department_member = DepartmentMember.objects.create(
            department=self.department, member=member,
        )
        return user, department_member

    def test_publish_notifies_allocated_collaborator(self):
        response = self._publish()
        self.assertEqual(response.status_code, 201, response.data)

        notification = ScheduleNotification.objects.get(
            recipient=self.collab_user,
        )
        self.assertEqual(
            notification.notification_type,
            NotificationType.SCHEDULE_PUBLISHED,
        )
        self.assertEqual(notification.payload['roles'], ['Camera'])
        self.assertEqual(notification.payload['version'], 1)
        self.assertEqual(notification.church_id, self.church.id)
        self.assertFalse(
            ScheduleNotification.objects.filter(recipient=self.manager).exists(),
        )

    def test_second_publish_sends_update_notification(self):
        self._publish()
        self._publish()
        notifications = ScheduleNotification.objects.filter(
            recipient=self.collab_user,
        ).order_by('created_at', 'id')
        self.assertEqual(notifications.count(), 2)
        self.assertEqual(
            notifications[0].notification_type,
            NotificationType.SCHEDULE_PUBLISHED,
        )
        self.assertEqual(
            notifications[1].notification_type,
            NotificationType.SCHEDULE_UPDATED,
        )
        self.assertEqual(notifications[1].payload['version'], 2)

    def test_notification_api_marks_read_and_scopes_to_recipient(self):
        self._publish()
        client = self._auth(self.collab_user)

        unread = client.get('/api/schedules/notifications/unread-count/')
        self.assertEqual(unread.status_code, 200, unread.data)
        self.assertEqual(unread.data['count'], 1)

        listing = client.get('/api/schedules/notifications/?unread=1')
        self.assertEqual(listing.status_code, 200, listing.data)
        self.assertEqual(len(listing.data), 1)

        marked = client.post('/api/schedules/notifications/read-all/')
        self.assertEqual(marked.status_code, 200, marked.data)
        self.assertEqual(marked.data['updated'], 1)
        unread = client.get('/api/schedules/notifications/unread-count/')
        self.assertEqual(unread.data['count'], 0)

        manager_listing = self._auth(self.manager).get(
            '/api/schedules/notifications/',
        )
        self.assertEqual(manager_listing.status_code, 200)
        self.assertEqual(manager_listing.data, [])

        hidden = ScheduleNotification.objects.create(
            church=self.church, recipient=self.manager,
            notification_type=NotificationType.SCHEDULE_PUBLISHED,
        )
        forbidden = self._auth(self.collab_user).get(
            f'/api/schedules/notifications/{hidden.id}/',
        )
        self.assertEqual(forbidden.status_code, 404)

    def test_swap_requested_and_approved_notifications(self):
        substitute_user, substitute_dm = self._substitute()
        created = self._auth(self.collab_user).post(
            '/api/schedules/swaps/',
            {'allocation': self.allocation.id, 'substitute': substitute_dm.id},
            format='json',
        )
        self.assertEqual(created.status_code, 201, created.data)
        swap_id = created.data['id']
        self.assertTrue(
            ScheduleNotification.objects.filter(
                recipient=substitute_user,
                notification_type=NotificationType.SWAP_REQUESTED,
            ).exists(),
        )

        accepted = self._auth(substitute_user).post(
            f'/api/schedules/swaps/{swap_id}/accept/', {}, format='json',
        )
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.assertTrue(
            ScheduleNotification.objects.filter(
                recipient=self.collab_user,
                notification_type=NotificationType.SWAP_APPROVED,
            ).exists(),
        )
        self.assertFalse(
            ScheduleNotification.objects.filter(
                recipient=substitute_user,
                notification_type=NotificationType.SWAP_APPROVED,
            ).exists(),
        )

    def test_blocking_swap_notifies_managers_then_approval_notifies_all(self):
        substitute_user, substitute_dm = self._substitute(
            'sub3@api.test', 'Substituto 3',
        )
        overlapping = ScheduleActivity.objects.create(
            department=self.department, title='Ensaio',
            start_at=self.activity.start_at + timedelta(minutes=30),
            end_at=self.activity.end_at + timedelta(minutes=30),
        )
        other_schedule = Schedule.objects.create(
            church=self.church, department=self.department,
            activity=overlapping, period_start=date(2026, 1, 10),
            period_end=date(2026, 1, 10),
        )
        ScheduleAllocation.objects.create(
            schedule=other_schedule, department_member=substitute_dm,
            role=self.role,
        )
        created = self._auth(self.collab_user).post(
            '/api/schedules/swaps/',
            {'allocation': self.allocation.id, 'substitute': substitute_dm.id},
            format='json',
        )
        swap_id = created.data['id']
        accepted = self._auth(substitute_user).post(
            f'/api/schedules/swaps/{swap_id}/accept/', {}, format='json',
        )
        self.assertEqual(
            accepted.data['swap']['state'],
            ScheduleSwap.State.AWAITING_APPROVAL,
        )
        self.assertTrue(
            ScheduleNotification.objects.filter(
                recipient=self.manager,
                notification_type=NotificationType.SWAP_AWAITING_APPROVAL,
            ).exists(),
        )

        approved = self._auth(self.manager).post(
            f'/api/schedules/swaps/{swap_id}/approve/', {}, format='json',
        )
        self.assertEqual(approved.status_code, 200, approved.data)
        for recipient in (self.collab_user, substitute_user):
            self.assertTrue(
                ScheduleNotification.objects.filter(
                    recipient=recipient,
                    notification_type=NotificationType.SWAP_APPROVED,
                ).exists(),
            )

    def test_declined_confirmation_notifies_managers(self):
        response = self._auth(self.collab_user).post(
            f'/api/schedules/allocations/{self.allocation.id}/confirm/',
            {'status': ScheduleAllocation.ConfirmationStatus.DECLINED},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(
            ScheduleNotification.objects.filter(
                recipient=self.manager,
                notification_type=NotificationType.CONFIRMATION_DECLINED,
            ).exists(),
        )
        self.assertFalse(
            ScheduleNotification.objects.filter(
                recipient=self.collab_user,
                notification_type=NotificationType.CONFIRMATION_DECLINED,
            ).exists(),
        )

    def test_editing_published_schedule_creates_revision_and_resets_confirmations(self):
        self._publish()
        self._auth(self.collab_user).post(
            f'/api/schedules/allocations/{self.allocation.id}/confirm/',
            {'status': ScheduleAllocation.ConfirmationStatus.CONFIRMED},
            format='json',
        )
        self.allocation.refresh_from_db()
        self.assertEqual(
            self.allocation.confirmation_status,
            ScheduleAllocation.ConfirmationStatus.CONFIRMED,
        )

        response = self._auth(self.manager).patch(
            f'/api/schedules/schedules/{self.schedule.id}/',
            {'notes': 'horario ajustado'},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)

        self.allocation.refresh_from_db()
        self.assertEqual(
            self.allocation.confirmation_status,
            ScheduleAllocation.ConfirmationStatus.PENDING,
        )
        self.assertIsNone(self.allocation.confirmation_updated_at)
        self.assertEqual(
            ScheduleRevision.objects.filter(schedule=self.schedule).count(), 2,
        )
        update_notifications = ScheduleNotification.objects.filter(
            recipient=self.collab_user,
            notification_type=NotificationType.SCHEDULE_UPDATED,
        )
        self.assertEqual(update_notifications.count(), 1)

    def test_new_allocation_on_published_schedule_creates_revision(self):
        self._publish()
        extra_user, extra_dm = self._substitute('extra@api.test', 'Extra')
        response = self._auth(self.manager).post(
            '/api/schedules/allocations/',
            {
                'schedule': self.schedule.id,
                'department_member': extra_dm.id,
                'role': self.role.id,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            ScheduleRevision.objects.filter(schedule=self.schedule).count(), 2,
        )
        self.assertTrue(
            ScheduleNotification.objects.filter(
                recipient=extra_user,
                notification_type=NotificationType.SCHEDULE_UPDATED,
            ).exists(),
        )

    def test_revisions_api_lists_versions_for_schedule(self):
        self._publish()
        self._auth(self.manager).patch(
            f'/api/schedules/schedules/{self.schedule.id}/',
            {'notes': 'horario ajustado'},
            format='json',
        )
        response = self._auth(self.collab_user).get(
            f'/api/schedules/revisions/?schedule={self.schedule.id}',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            sorted(item['version'] for item in response.data), [1, 2],
        )

    def test_cross_church_isolation(self):
        other_church = self._church('Outra Igreja API')
        outsider = self._user(
            'out@api.test', 'Forasteiro', other_church, 'LOUVOR',
        )
        client = self._auth(outsider)
        listing = client.get('/api/schedules/departments/')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.data, [])
        retrieved = client.get(
            f'/api/schedules/departments/{self.department.id}/',
        )
        self.assertEqual(retrieved.status_code, 404)
        injected = client.post(
            '/api/schedules/schedules/',
            {
                'department': self.department.id,
                'activity': self.activity.id,
                'period_start': '2026-01-12',
                'period_end': '2026-01-12',
            },
            format='json',
        )
        self.assertEqual(injected.status_code, 400, injected.data)

class RecurringScheduleTests(SchedulesFixturesMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.department = Department.objects.create(
            church=self.church, name='Midia',
        )

    def _kwargs(self, **overrides):
        base = {
            'title': 'Culto de domingo',
            'start_date': date(2026, 1, 5),
            'end_date': date(2026, 1, 25),
            'weekdays': [6],
            'start_time': time(10, 0),
            'duration_minutes': 90,
        }
        base.update(overrides)
        return base

    def test_generates_weekly_activities_and_schedules(self):
        report = generate_recurring_schedules(
            self.department, **self._kwargs(),
        )
        self.assertEqual(report['created'], 3)
        self.assertEqual(
            ScheduleActivity.objects.filter(department=self.department).count(),
            3,
        )
        self.assertEqual(
            Schedule.objects.filter(department=self.department).count(),
            3,
        )
        activity = ScheduleActivity.objects.filter(
            department=self.department,
        ).order_by('start_at').first()
        self.assertIsNotNone(activity.end_at)

    def test_is_idempotent(self):
        first = generate_recurring_schedules(self.department, **self._kwargs())
        second = generate_recurring_schedules(self.department, **self._kwargs())
        self.assertEqual(first['created'], 3)
        self.assertEqual(second['created'], 0)
        self.assertEqual(second['existing'], 3)

    def test_dry_run_does_not_persist(self):
        report = generate_recurring_schedules(
            self.department, dry_run=True, **self._kwargs(),
        )
        self.assertEqual(report['created'], 3)
        self.assertFalse(
            ScheduleActivity.objects.filter(department=self.department).exists(),
        )

    def test_rejects_invalid_weekday(self):
        with self.assertRaises(ValueError):
            generate_recurring_schedules(
                self.department, **self._kwargs(weekdays=[9]),
            )

    def test_command_dry_run(self):
        out = io.StringIO()
        call_command(
            'generate_recurring_schedules',
            '--department', self.department.id,
            '--title', 'Culto de domingo',
            '--from', '2026-01-05',
            '--to', '2026-01-25',
            '--weekday', '6',
            '--start-time', '10:00',
            '--duration', '90',
            '--dry-run',
            stdout=out,
        )
        self.assertIn('DRY-RUN', out.getvalue())
        self.assertFalse(
            ScheduleActivity.objects.filter(department=self.department).exists(),
        )
