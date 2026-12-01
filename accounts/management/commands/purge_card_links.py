"""Expurgo manual dos metadados de links de carteirinha em estado terminal."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from accounts.models import CardAccessLink


class Command(BaseCommand):
    help = (
        'Remove links/sessões em estado terminal além da retenção. '
        'Comando operacional manual; não é cron de expiração.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            default=None,
            help='Dias de retenção (padrão: CARD_LINK_RETENTION_DAYS).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Apenas informa quantos registros seriam removidos.',
        )

    def handle(self, *args, **options):
        days = options['days']
        if days is None:
            days = int(getattr(settings, 'CARD_LINK_RETENTION_DAYS', 90))
        cutoff = timezone.now() - timedelta(days=days)
        queryset = CardAccessLink.objects.filter(
            state__in=CardAccessLink.TERMINAL_STATES,
        ).filter(
            Q(revoked_at__lt=cutoff)
            | Q(consumed_at__lt=cutoff)
            | Q(blocked_at__lt=cutoff)
            | Q(expires_at__lt=cutoff)
        )
        total = queryset.count()
        if options['dry_run']:
            self.stdout.write(
                f'{total} link(s) seriam removidos (retenção de {days} dias).'
            )
            return
        deleted, _ = queryset.delete()
        self.stdout.write(
            f'{deleted} registro(s) removido(s) (retenção de {days} dias).'
        )
