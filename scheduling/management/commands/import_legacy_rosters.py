"""Importa o histórico de escalas do módulo antigo (music) — somente leitura.

Idempotente por source_roster_id. O relatório de mapeamento mostra contagens
e IDs internos, nunca nomes de pessoas ou temas.

Uso:
    python manage.py import_legacy_rosters
    python manage.py import_legacy_rosters --church-id 1 --dry-run
"""
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Church
from scheduling.services.legacy import import_legacy_rosters


class Command(BaseCommand):
    help = (
        'Importa escalas legadas do módulo de música como histórico '
        'somente leitura, sem alterar as escalas originais.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--church-id',
            type=int,
            default=None,
            help='Importa apenas as escalas da igreja informada.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='Mostra o relatório sem gravar nada.',
        )

    def handle(self, *args, **options):
        church_id = options.get('church_id')
        dry_run = bool(options.get('dry_run'))
        if church_id is not None and not Church.objects.filter(
            pk=church_id,
        ).exists():
            raise CommandError('Igreja não encontrada.')

        report = import_legacy_rosters(
            church_id=church_id, dry_run=dry_run,
        )

        self.stdout.write('Relatório de mapeamento do legado:')
        if dry_run:
            self.stdout.write('Modo simulação (nada foi gravado).')
        self.stdout.write(f'Escalas encontradas: {report["rosters_found"]}')
        self.stdout.write(f'Importadas: {report["rosters_imported"]}')
        self.stdout.write(f'Já importadas: {report["rosters_skipped"]}')
        self.stdout.write(
            f'Atribuições importadas: {report["assignments_imported"]}',
        )
        for entry in report['entries']:
            target = (
                f'LegacyScale {entry["legacy_scale_id"]}'
                if entry['legacy_scale_id'] is not None
                else '(nova)'
            )
            self.stdout.write(
                f'Roster {entry["source_roster_id"]} -> {target} '
                f'({entry["status"]}, atribuições: {entry["assignments"]})',
            )
