"""Importação assistida de membros e busca de candidatos (US2).

A área de atuação do diretório é sugestão, nunca vínculo automático: a prévia
não cria nada e o commit só acontece com a lista revisada pela coordenação.
Nenhum telefone, e-mail ou CPF é copiado para o módulo de escalas.
"""
from django.db import models, transaction
from rest_framework.exceptions import ValidationError

from accounts.models import AuditEvent, Member, MinistryArea

from scheduling.models import (
    Collaborator, CollaboratorFunction, DepartmentFunction,
)
from scheduling.services import audit

MAX_SUGGESTIONS = 20
MAX_DIRECTORY_RESULTS = 20


def eligible_members(church, include_inactive=False):
    """Membros ativos do diretório; visitantes ficam fora por padrão."""
    queryset = Member.objects.filter(church=church).prefetch_related(
        'ministry_areas',
    )
    if not include_inactive:
        queryset = queryset.filter(status=Member.Status.ACTIVE)
    return queryset.exclude(
        lifecycle_stage=Member.LifecycleStage.VISITOR,
    )


def _member_area(member):
    """Áreas de atuação do membro em texto curto (sugestão, não vínculo)."""
    return ', '.join(
        sorted(area.name for area in member.ministry_areas.all()),
    )


def _members_for_areas(church, ministry_area_ids, include_inactive=False):
    queryset = eligible_members(church, include_inactive=include_inactive)
    if ministry_area_ids:
        queryset = queryset.filter(
            ministry_areas__id__in=ministry_area_ids,
        ).distinct()
    return queryset


def _resolve_areas(department, ministry_area_ids):
    area_ids = list(ministry_area_ids or [])
    if area_ids:
        valid = set(
            MinistryArea.objects.filter(
                church=department.church, id__in=area_ids,
            ).values_list('id', flat=True),
        )
        if len(valid) != len(set(area_ids)):
            raise ValidationError({
                'ministry_areas': (
                    'Uma das áreas de atuação não pertence à igreja ativa.'
                ),
            })
        return area_ids
    return list(
        department.ministry_areas.values_list('id', flat=True),
    )


def _has_account(member):
    return member.user_id is not None


def _member_photo_url(member):
    """URL relativa da foto do membro (ou None); iniciais ficam no frontend."""
    if member is None or not getattr(member, 'photo', None):
        return None
    try:
        url = member.photo.url
    except Exception:  # noqa: BLE001 - storage indisponível
        return None
    if url.startswith(('http://', 'https://', 'data:')):
        return url
    return url if url.startswith('/') else '/' + url


def _suggested_function(department, member):
    """Sugestão simples: área de atuação com o mesmo nome de uma função."""
    function_ids = {
        function.name.strip().lower(): function.id
        for function in department.functions.filter(is_active=True)
    }
    for area_name in member.ministry_areas.values_list('name', flat=True):
        function_id = function_ids.get(area_name.strip().lower())
        if function_id is not None:
            return function_id
    return None


def preview_import(department, ministry_area_ids=None, include_inactive=False):
    """Contagens e amostra da importação; não cria vínculos."""
    area_ids = _resolve_areas(department, ministry_area_ids)
    members = _members_for_areas(
        department.church, area_ids, include_inactive=include_inactive,
    )
    linked_member_ids = set(
        Collaborator.objects.filter(
            department=department,
            member__isnull=False,
            is_active=True,
        ).values_list('member_id', flat=True),
    )
    member_rows = list(members.order_by('name'))
    with_account = sum(1 for member in member_rows if _has_account(member))
    without_account = len(member_rows) - with_account
    already_linked = sum(
        1 for member in member_rows if member.id in linked_member_ids
    )
    def row_for(member, linked):
        return {
            'member_id': member.id,
            'name': member.name,
            'has_account': _has_account(member),
            'area': _member_area(member),
            'already_linked': linked,
            'suggested_function': _suggested_function(department, member),
            'photo_url': _member_photo_url(member),
        }

    suggested = [
        row_for(member, False)
        for member in member_rows
        if member.id not in linked_member_ids
    ][:MAX_SUGGESTIONS]
    rows = [
        row_for(member, member.id in linked_member_ids)
        for member in member_rows[:MAX_SUGGESTIONS]
    ]
    return {
        'active_members': len(member_rows),
        'with_account': with_account,
        'without_account': without_account,
        'already_linked': already_linked,
        'suggested': suggested,
        'rows': rows,
    }


def _normalize_functions_by_member(functions_by_member):
    normalized = {}
    for key, value in (functions_by_member or {}).items():
        try:
            member_id = int(key)
        except (TypeError, ValueError) as exc:
            raise ValidationError({
                'functions_by_member': 'Use os IDs dos membros como chave.',
            }) from exc
        if isinstance(value, int):
            value = [value]
        normalized[member_id] = [int(function_id) for function_id in value]
    return normalized


def _validate_members(department, member_ids):
    members = {
        member.id: member
        for member in Member.objects.filter(
            church=department.church, id__in=member_ids,
        )
    }
    missing = set(member_ids) - set(members)
    if missing:
        raise ValidationError({
            'member_ids': (
                'Um dos membros não pertence à igreja ativa.'
            ),
        })
    return members


def _validate_functions(department, function_ids):
    valid_ids = set(
        department.functions.filter(
            id__in=function_ids,
        ).values_list('id', flat=True),
    )
    if len(valid_ids) != len(set(function_ids)):
        raise ValidationError({
            'functions_by_member': (
                'Uma das funções não pertence a este departamento.'
            ),
        })


def commit_import(
    department,
    member_ids,
    functions_by_member,
    actor,
    request=None,
    team=None,
):
    """Cria/reativa vínculos revisados; idempotente por membro.

    Quando `team` é informado, os vínculos novos/reativados passam a
    pertencer ao grupo (útil para a liderança de grupo importar para o seu
    próprio grupo).
    """
    member_ids = list(dict.fromkeys(member_ids or []))
    members = _validate_members(department, member_ids)
    normalized_functions = _normalize_functions_by_member(functions_by_member)
    all_function_ids = [
        function_id
        for function_ids in normalized_functions.values()
        for function_id in function_ids
    ]
    _validate_functions(department, all_function_ids)
    functions_by_id = {
        function.id: function
        for function in DepartmentFunction.objects.filter(
            id__in=all_function_ids,
        ).select_related('team')
    }

    created = 0
    skipped = 0
    with transaction.atomic():
        for member_id in member_ids:
            member = members[member_id]
            if not _member_is_eligible(member):
                skipped += 1
                continue
            member_function_ids = normalized_functions.get(member_id, [])
            resolved_team = team
            if resolved_team is None:
                group_ids = {
                    functions_by_id[function_id].team_id
                    for function_id in member_function_ids
                    if functions_by_id[function_id].team_id is not None
                }
                if len(group_ids) == 1:
                    resolved_team = functions_by_id[
                        member_function_ids[0]
                    ].team
            collaborator = Collaborator.objects.filter(
                department=department, member=member,
            ).first()
            if collaborator is not None and collaborator.is_active:
                skipped += 1
            elif collaborator is not None:
                collaborator.is_active = True
                collaborator.left_at = None
                collaborator.source = Collaborator.Source.MEMBER
                update_fields = [
                    'is_active', 'left_at', 'source', 'updated_at',
                ]
                if resolved_team is not None:
                    collaborator.team = resolved_team
                    update_fields.append('team')
                collaborator.save(update_fields=update_fields)
                created += 1
            else:
                collaborator = Collaborator.objects.create(
                    department=department,
                    member=member,
                    team=resolved_team,
                    source=Collaborator.Source.MEMBER,
                )
                created += 1

            for function_id in member_function_ids:
                CollaboratorFunction.objects.get_or_create(
                    collaborator=collaborator,
                    function_id=function_id,
                    defaults={'is_primary': False},
                )

    if created:
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            actor=actor,
            church=department.church,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=department.id,
            metadata={'source': 'app', 'count': created},
            request=request,
        )
    return {'created': created, 'skipped': skipped}


def _member_is_eligible(member):
    return (
        member.status == Member.Status.ACTIVE
        and member.lifecycle_stage != Member.LifecycleStage.VISITOR
    )


# --------------------------------------------------------------------------- #
# Busca de candidatos para o editor
# --------------------------------------------------------------------------- #
def _collaborator_row(collaborator):
    member = collaborator.member
    return {
        'id': collaborator.id,
        'department': collaborator.department_id,
        'member': collaborator.member_id,
        'name': member.name if member else collaborator.manual_name,
        'source': collaborator.source,
        'has_account': bool(member and member.user_id),
        'is_active': collaborator.is_active,
        'team': collaborator.team_id,
        'team_name': (
            collaborator.team.name if collaborator.team_id else ''
        ),
        'photo_url': _photo_url(collaborator),
        'functions': [
            {
                'function': link.function_id,
                'function_name': link.function.name,
                'is_primary': link.is_primary,
                'is_active': link.is_active,
            }
            for link in collaborator.functions.all()
        ],
    }


def _photo_url(collaborator):
    if collaborator is None or not collaborator.member_id:
        return None
    member = collaborator.member
    if not member.photo:
        return None
    try:
        return member.photo.url
    except Exception:  # noqa: BLE001 - storage indisponível
        return None


def search_candidates(department, search=''):
    """Colaboradores do departamento primeiro; diretório ativo em seguida."""
    term = (search or '').strip()
    collaborators = department.collaborators.select_related(
        'member', 'team',
    ).prefetch_related('functions__function')
    if term:
        collaborators = collaborators.filter(
            models.Q(member__name__icontains=term)
            | models.Q(manual_name__icontains=term),
        )
    collaborator_rows = [
        _collaborator_row(collaborator)
        for collaborator in collaborators.order_by(
            '-is_active', 'member__name', 'manual_name',
        )
    ]

    directory_rows = []
    if term:
        linked_member_ids = {
            row['member'] for row in collaborator_rows if row['member']
        }
        members = eligible_members(department.church).filter(
            name__icontains=term,
        ).exclude(id__in=linked_member_ids).order_by('name')[
            :MAX_DIRECTORY_RESULTS
        ]
        directory_rows = [
            {
                'member_id': member.id,
                'name': member.name,
                'has_account': _has_account(member),
                'status': member.status,
                'area': _member_area(member),
                'already_linked': False,
                'photo_url': _member_photo_url(member),
            }
            for member in members
        ]
    return {
        'collaborators': collaborator_rows,
        'directory': directory_rows,
    }
