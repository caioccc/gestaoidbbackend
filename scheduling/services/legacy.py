"""Importação do histórico legado de escalas do módulo antigo (`music`).

Os registros de origem (`music.VolunteerRoster`/`RosterAssignment`) são
somente leitura aqui: nunca são alterados nem excluídos. A importação é
idempotente por `source_roster_id` e devolve um relatório de mapeamento com
contagens e IDs internos — sem nomes, telefones ou temas.
"""
from django.db import transaction

from music.models import VolunteerRoster
from scheduling.models import LegacyAssignment, LegacyScale


@transaction.atomic
def import_legacy_rosters(*, church_id=None, dry_run=False):
    """Mapeia escalas antigas para LegacyScale/LegacyAssignment.

    Rodar novamente não duplica nem altera o que já foi importado.
    """
    rosters = (
        VolunteerRoster.objects.select_related('created_by')
        .prefetch_related(
            'assignments__ministry',
            'assignments__role',
            'assignments__user',
        )
        .order_by('id')
    )
    if church_id is not None:
        rosters = rosters.filter(church_id=church_id)

    report = {
        'rosters_found': 0,
        'rosters_imported': 0,
        'rosters_skipped': 0,
        'assignments_imported': 0,
        'entries': [],
    }
    for roster in rosters:
        report['rosters_found'] += 1
        existing = LegacyScale.objects.filter(
            source_roster_id=roster.id,
        ).first()
        if existing is not None:
            report['rosters_skipped'] += 1
            report['entries'].append({
                'source_roster_id': roster.id,
                'legacy_scale_id': existing.id,
                'status': 'skipped',
                'assignments': 0,
            })
            continue
        assignments = list(roster.assignments.all())
        if dry_run:
            report['entries'].append({
                'source_roster_id': roster.id,
                'legacy_scale_id': None,
                'status': 'dry_run',
                'assignments': len(assignments),
            })
            continue
        legacy = LegacyScale.objects.create(
            church_id=roster.church_id,
            source_roster_id=roster.id,
            date=roster.date,
            time=roster.time,
            theme=roster.theme or '',
            is_published=roster.is_published,
            created_by_name=(
                roster.created_by.name
                if roster.created_by_id and roster.created_by
                else ''
            ),
        )
        LegacyAssignment.objects.bulk_create([
            LegacyAssignment(
                legacy_scale=legacy,
                ministry_name=(
                    assignment.ministry.name
                    if assignment.ministry_id else ''
                ),
                role_name=(
                    assignment.role.name if assignment.role_id else ''
                ),
                user_name=(
                    assignment.user.name if assignment.user_id else ''
                ),
                status=assignment.status,
                notes=assignment.notes or '',
            )
            for assignment in assignments
        ])
        report['rosters_imported'] += 1
        report['assignments_imported'] += len(assignments)
        report['entries'].append({
            'source_roster_id': roster.id,
            'legacy_scale_id': legacy.id,
            'status': 'imported',
            'assignments': len(assignments),
        })
    return report
