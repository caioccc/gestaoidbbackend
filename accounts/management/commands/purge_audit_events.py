"""Expurgo dos eventos de auditoria além da retenção configurada."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import AuditEvent


class Command(BaseCommand):
    help = (
        'Remove eventos de auditoria mais antigos que o período de retenção '
        '(padrão: AUDIT_RETENTION_DAYS, 365 dias).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--older-than-days',
            type=int,
            default=getattr(settings, 'AUDIT_RETENTION_DAYS', 365),
            help='Idade mínima dos eventos a remover (em dias).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Apenas informa quantos eventos seriam removidos.',
        )
        parser.add_argument(
            '--yes',
            action='store_true',
            help='Confirma a exclusão física dos eventos.',
        )

    def handle(self, *args, **options):
        days = options['older_than_days']
        if days < 1:
            raise CommandError('--older-than-days deve ser maior que zero.')

        cutoff = timezone.now() - timedelta(days=days)
        pending = AuditEvent.objects.filter(created_at__lt=cutoff).count()

        if options['dry_run']:
            self.stdout.write(
                f'{pending} evento(s) seriam removidos (corte {cutoff.isoformat()}).'
            )
            return

        if not options['yes']:
            raise CommandError(
                'Confirme o expurgo com --yes (ou use --dry-run para simular).'
            )

        deleted, _details = AuditEvent.objects.purge_older_than(cutoff)
        self.stdout.write(
            self.style.SUCCESS(
                f'{deleted} evento(s) de auditoria removido(s) '
                f'(corte {cutoff.isoformat()}).'
            )
        )
