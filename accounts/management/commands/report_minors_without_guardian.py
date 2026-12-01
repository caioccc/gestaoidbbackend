"""Relatório operacional de menores ativos sem responsável utilizável."""
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import Member


def _minor_cutoff(today):
    try:
        return today.replace(year=today.year - 18)
    except ValueError:  # 29 de fevereiro
        return today.replace(year=today.year - 18, month=2, day=28)


class Command(BaseCommand):
    help = (
        'Lista menores ativos sem MemberRelative is_guardian com telefone e '
        'data de nascimento. Comando operacional manual; não é cron.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--church-id',
            type=int,
            default=None,
            help='Limita o relatório a uma igreja.',
        )

    def handle(self, *args, **options):
        cutoff = _minor_cutoff(timezone.localdate())
        queryset = Member.objects.filter(
            status=Member.Status.ACTIVE,
            is_sentinel=False,
            birth_date__isnull=False,
            birth_date__gt=cutoff,
        )
        church_id = options['church_id']
        if church_id is not None:
            queryset = queryset.filter(church_id=church_id)
        queryset = (
            queryset.exclude(
                relatives__is_guardian=True,
                relatives__phone__gt='',
                relatives__birth_date__isnull=False,
            )
            .select_related('church')
            .order_by('church__name', 'name')
        )
        total = 0
        for member in queryset.iterator():
            total += 1
            self.stdout.write(f'{member.church.name}\t{member.name}')
        if total == 0:
            self.stdout.write('Nenhum menor sem responsável encontrado.')
