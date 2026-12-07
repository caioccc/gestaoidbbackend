"""Migra as escalas do Louvor (``music``) para a Central de Escalas.

A execução é idempotente: pode ser repetida com segurança. Vínculos já criados
são reaproveitados via os campos ``legacy_*`` dos modelos de ``schedules``.

Mapeamento:
- ``music.Ministry``      -> ``schedules.Department``
- ``music.MinistryRole``  -> ``schedules.ScheduleRole``
- ``music.VolunteerRoster`` -> ``schedules.ScheduleActivity`` + ``Schedule``
- ``music.RosterAssignment`` -> ``schedules.ScheduleAllocation``

Usuários do Louvor sem ``Member`` correspondente (ou de outra igreja) não são
migrados; ficam registrados no relatório para regularização e nova execução.
"""
from __future__ import annotations

import json
from datetime import datetime, time as dtime

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from schedules.models import (
    Department,
    DepartmentMember,
    Schedule,
    ScheduleActivity,
    ScheduleAllocation,
    ScheduleRole,
)

CONFIRMATION_MAP = {
    'PENDING': ScheduleAllocation.ConfirmationStatus.PENDING,
    'CONFIRMED': ScheduleAllocation.ConfirmationStatus.CONFIRMED,
    'DECLINED': ScheduleAllocation.ConfirmationStatus.DECLINED,
}


class Command(BaseCommand):
    help = (
        'Migra ministérios, funções, escalas e atribuições do Louvor legado '
        'para a Central de Escalas (idempotente).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--church',
            type=int,
            default=None,
            help='Restringe a migração a uma igreja (ID).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Executa o mapeamento em transação e desfaz tudo no final.',
        )
        parser.add_argument(
            '--report-file',
            default=None,
            help='Caminho para gravar o relatório completo em JSON.',
        )

    def handle(self, *args, **options):
        from accounts.models import Member
        from music.models import Ministry, VolunteerRoster

        dry_run = options['dry_run']
        church_id = options['church']

        stats = {
            'departments': {'created': 0, 'linked': 0, 'existing': 0},
            'roles': {'created': 0, 'linked': 0, 'existing': 0},
            'department_members': {'created': 0, 'existing': 0},
            'schedules': {'created': 0, 'existing': 0},
            'allocations': {'created': 0, 'existing': 0, 'skipped': 0},
        }
        skipped: list[dict] = []

        ministries = Ministry.objects.select_related('church', 'leader')
        if church_id is not None:
            ministries = ministries.filter(church_id=church_id)

        try:
            with transaction.atomic():
                for ministry in ministries.iterator():
                    department = self._ensure_department(ministry, stats)
                    self._ensure_leader(
                        department, ministry, Member, stats, skipped,
                    )
                    self._ensure_roles(department, ministry, stats)

                    rosters = (
                        VolunteerRoster.objects
                        .filter(assignments__ministry=ministry)
                        .select_related('church')
                        .distinct()
                    )
                    for roster in rosters.iterator():
                        schedule = self._ensure_schedule(
                            department, ministry, roster, stats,
                        )
                        assignments = roster.assignments.filter(
                            ministry=ministry,
                        ).select_related('user', 'role')
                        for assignment in assignments:
                            self._migrate_assignment(
                                schedule, department, ministry, assignment,
                                Member, stats, skipped,
                            )

                if dry_run:
                    transaction.set_rollback(True)
        except Exception:
            self.stderr.write(self.style.ERROR('Migração abortada (rollback).'))
            raise

        report = {
            'dry_run': dry_run,
            'church_id': church_id,
            'stats': stats,
            'skipped': skipped,
        }
        self._print_report(report)

        report_file = options['report_file']
        if report_file:
            with open(report_file, 'w', encoding='utf-8') as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
            self.stdout.write(self.style.SUCCESS(f'Relatório gravado em {report_file}'))

    def _ensure_department(self, ministry, stats) -> Department:
        existing = Department.objects.filter(legacy_ministry=ministry).first()
        if existing:
            stats['departments']['existing'] += 1
            return existing

        by_name = Department.objects.filter(
            church_id=ministry.church_id, name=ministry.name,
        ).first()
        if by_name:
            if by_name.legacy_ministry_id is None:
                by_name.legacy_ministry = ministry
                by_name.save(update_fields=['legacy_ministry'])
            stats['departments']['linked'] += 1
            return by_name

        department = Department.objects.create(
            church_id=ministry.church_id,
            name=ministry.name,
            color=ministry.color or '#7c3aed',
            is_active=ministry.is_active,
            legacy_ministry=ministry,
        )
        stats['departments']['created'] += 1
        return department

    def _ensure_leader(self, department, ministry, Member, stats, skipped):
        if not ministry.leader_id:
            return
        member = Member.objects.filter(user_id=ministry.leader_id).first()
        if member is None:
            skipped.append({
                'scope': 'leader',
                'department': department.name,
                'church_id': department.church_id,
                'user_id': ministry.leader_id,
                'reason': 'no_member',
            })
            return
        if member.church_id != department.church_id:
            skipped.append({
                'scope': 'leader',
                'department': department.name,
                'church_id': department.church_id,
                'user_id': ministry.leader_id,
                'member_id': member.pk,
                'reason': 'cross_church',
            })
            return
        _, created = DepartmentMember.objects.get_or_create(
            department=department,
            member=member,
            defaults={
                'level': DepartmentMember.Level.LEADER,
                'status': DepartmentMember.Status.ACTIVE,
            },
        )
        key = 'created' if created else 'existing'
        stats['department_members'][key] += 1

    def _ensure_roles(self, department, ministry, stats):
        for role in ministry.roles.all():
            existing = ScheduleRole.objects.filter(legacy_role=role).first()
            if existing:
                stats['roles']['existing'] += 1
                continue
            by_name = ScheduleRole.objects.filter(
                department=department, name=role.name,
            ).first()
            if by_name:
                if by_name.legacy_role_id is None:
                    by_name.legacy_role = role
                    by_name.save(update_fields=['legacy_role'])
                stats['roles']['linked'] += 1
                continue
            ScheduleRole.objects.create(
                department=department,
                name=role.name,
                is_active=role.is_active,
                legacy_role=role,
            )
            stats['roles']['created'] += 1

    def _ensure_schedule(self, department, ministry, roster, stats) -> Schedule:
        existing = Schedule.objects.filter(
            legacy_roster=roster, department=department,
        ).first()
        if existing:
            stats['schedules']['existing'] += 1
            return existing

        activity = ScheduleActivity.objects.create(
            department=department,
            title=roster.theme or f'Culto {roster.date:%d/%m/%Y}',
            start_at=self._aware_start(roster.date, roster.time),
            notes=roster.notes or '',
        )
        schedule = Schedule.objects.create(
            church_id=roster.church_id,
            department=department,
            activity=activity,
            period_start=roster.date,
            period_end=roster.date,
            status=(
                Schedule.Status.PUBLISHED
                if roster.is_published
                else Schedule.Status.DRAFT
            ),
            published_at=(
                roster.updated_at or roster.created_at
                if roster.is_published
                else None
            ),
            published_by=roster.created_by if roster.is_published else None,
            notes=roster.notes or '',
            legacy_roster=roster,
            created_by=roster.created_by,
        )
        stats['schedules']['created'] += 1
        return schedule

    def _migrate_assignment(
        self, schedule, department, ministry, assignment, Member, stats, skipped,
    ):
        member = Member.objects.filter(user_id=assignment.user_id).first()
        if member is None:
            stats['allocations']['skipped'] += 1
            skipped.append({
                'scope': 'assignment',
                'church_id': department.church_id,
                'roster_id': assignment.roster_id,
                'roster_date': str(assignment.roster.date),
                'assignment_id': assignment.pk,
                'user_id': assignment.user_id,
                'reason': 'no_member',
            })
            return
        if member.church_id != department.church_id:
            stats['allocations']['skipped'] += 1
            skipped.append({
                'scope': 'assignment',
                'church_id': department.church_id,
                'roster_id': assignment.roster_id,
                'roster_date': str(assignment.roster.date),
                'assignment_id': assignment.pk,
                'user_id': assignment.user_id,
                'member_id': member.pk,
                'reason': 'cross_church',
            })
            return

        level = (
            DepartmentMember.Level.LEADER
            if ministry.leader_id == assignment.user_id
            else DepartmentMember.Level.COLLABORATOR
        )
        department_member, created = DepartmentMember.objects.get_or_create(
            department=department,
            member=member,
            defaults={
                'level': level,
                'status': DepartmentMember.Status.ACTIVE,
            },
        )
        stats['department_members']['created' if created else 'existing'] += 1
        if (
            not created
            and level == DepartmentMember.Level.LEADER
            and department_member.level != DepartmentMember.Level.LEADER
        ):
            department_member.level = DepartmentMember.Level.LEADER
            department_member.save(update_fields=['level', 'updated_at'])

        role = ScheduleRole.objects.filter(legacy_role=assignment.role).first()
        if role is None:
            role = ScheduleRole.objects.filter(
                department=department, name=assignment.role.name,
            ).first()
        if role is None:
            role = ScheduleRole.objects.create(
                department=department,
                name=assignment.role.name,
                legacy_role=assignment.role,
            )
            stats['roles']['created'] += 1

        if ScheduleAllocation.objects.filter(
            legacy_assignment=assignment,
        ).exists():
            stats['allocations']['existing'] += 1
            return

        ScheduleAllocation.objects.create(
            schedule=schedule,
            department_member=department_member,
            role=role,
            confirmation_status=CONFIRMATION_MAP.get(
                assignment.status,
                ScheduleAllocation.ConfirmationStatus.PENDING,
            ),
            notes=assignment.notes or '',
            legacy_assignment=assignment,
        )
        stats['allocations']['created'] += 1

    @staticmethod
    def _aware_start(date, time_value):
        combined = datetime.combine(date, time_value or dtime.min)
        if timezone.is_naive(combined):
            return timezone.make_aware(combined, timezone.get_current_timezone())
        return combined

    def _print_report(self, report):
        stats = report['stats']
        prefix = '[DRY-RUN] ' if report['dry_run'] else ''
        self.stdout.write(f'{prefix}Departamentos: {stats["departments"]}')
        self.stdout.write(f'{prefix}Funções: {stats["roles"]}')
        self.stdout.write(f'{prefix}Colaboradores: {stats["department_members"]}')
        self.stdout.write(f'{prefix}Escalas: {stats["schedules"]}')
        self.stdout.write(f'{prefix}Alocações: {stats["allocations"]}')

        skipped = report['skipped']
        if skipped:
            self.stdout.write(self.style.WARNING(
                f'{len(skipped)} item(ns) não migrado(s):'
            ))
            for item in skipped:
                self.stdout.write(
                    f'  - {item.get("scope")} church={item.get("church_id")} '
                    f'user={item.get("user_id")} reason={item.get("reason")}'
                )
        else:
            self.stdout.write(self.style.SUCCESS('Nenhum item ignorado.'))
