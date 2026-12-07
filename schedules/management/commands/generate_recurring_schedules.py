"""Gera atividades e escalas recorrentes (rascunho) para um departamento.

Exemplo (todos os domingos, 10:00, 90 min, de 2026-01-01 a 2026-03-31)::

    python manage.py generate_recurring_schedules \
        --department 1 --title "Culto de domingo" \
        --from 2026-01-01 --to 2026-03-31 \
        --weekday 6 --start-time 10:00 --duration 90 --dry-run
"""
from __future__ import annotations

from datetime import datetime, time as dtime

from django.core.management.base import BaseCommand, CommandError

from schedules.models import Department
from schedules.recurrence import generate_recurring_schedules


class Command(BaseCommand):
    help = 'Gera escalas recorrentes (rascunho) a partir de um padrão semanal.'

    def add_arguments(self, parser):
        parser.add_argument('--department', type=int, required=True)
        parser.add_argument('--title', required=True)
        parser.add_argument('--from', dest='start_date', required=True)
        parser.add_argument('--to', dest='end_date', required=True)
        parser.add_argument(
            '--weekday',
            type=int,
            action='append',
            required=True,
            help='0=segunda ... 6=domingo (pode repetir).',
        )
        parser.add_argument('--start-time', default='10:00')
        parser.add_argument('--duration', type=int, default=0)
        parser.add_argument('--location', default='')
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--church', type=int, default=None)
        parser.add_argument('--actor', type=int, default=None)

    def handle(self, *args, **options):
        departments = Department.objects.filter(pk=options['department'])
        if options.get('church'):
            departments = departments.filter(church_id=options['church'])
        department = departments.first()
        if department is None:
            raise CommandError('Departamento não encontrado.')
        try:
            start_date = datetime.strptime(options['start_date'], '%Y-%m-%d').date()
            end_date = datetime.strptime(options['end_date'], '%Y-%m-%d').date()
            start_time = datetime.strptime(
                options['start_time'], '%H:%M',
            ).time()
        except ValueError as exc:
            raise CommandError(f'Data/hora inválida: {exc}')
        actor = None
        if options.get('actor'):
            from django.contrib.auth import get_user_model

            actor = get_user_model().objects.filter(pk=options['actor']).first()
        try:
            report = generate_recurring_schedules(
                department,
                title=options['title'],
                start_date=start_date,
                end_date=end_date,
                weekdays=options['weekday'],
                start_time=start_time,
                duration_minutes=options['duration'],
                location=options['location'],
                actor=actor,
                dry_run=options['dry_run'],
            )
        except ValueError as exc:
            raise CommandError(str(exc))
        prefix = '[DRY-RUN] ' if report['dry_run'] else ''
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}Departamento: {department.name} · "
                f"criadas: {report['created']} · existentes: {report['existing']}"
            ),
        )
        if report['dates']:
            self.stdout.write(f"{prefix}Datas: {', '.join(report['dates'])}")
