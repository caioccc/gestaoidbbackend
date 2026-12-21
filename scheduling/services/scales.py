"""Serviços de montagem, publicação e cópia de escala (US2).

Regras centrais:
- a vaga nasce da função; a equipe é opcional;
- apenas departamentos no escopo de gestão do ator são alterados;
- pessoa repetida na mesma atividade é bloqueada;
- conflito de horário gera erro claro;
- publicar com pendências é permitido, mas nunca apresentado como “tudo pronto”.
"""
from collections import defaultdict
from datetime import timezone as datetime_timezone

from django.conf import settings as django_settings
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import AuditEvent

from scheduling.exceptions import (
    PositionConflict,
    ScaleNotPublished,
    ScopeDenied,
    TimeConflict,
)
from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
)
from scheduling.permissions import (
    get_activity_scale_scope,
    get_manageable_departments,
    get_team_manage_scope,
)
from scheduling.services import audit
from scheduling.services.alerts import (
    build_activity_detail,
    photo_url_for,
)

ACTIVE_PARTICIPATION_STATUSES = (
    Participation.Status.PENDING,
    Participation.Status.CONFIRMED,
)


# --------------------------------------------------------------------------- #
# Payload de leitura
# --------------------------------------------------------------------------- #
def build_scale_payload(
    activity,
    scale,
    *,
    visible_department_ids=None,
    team_scope=None,
    can_manage=False,
    request=None,
):
    """Payload da escala para o editor, filtrado pelo escopo de leitura.

    `team_scope` restringe o payload ao que a liderança de grupo pode editar:
    departamento -> None (departamento inteiro) ou conjunto de IDs de grupo.
    """
    if scale is None:
        return {
            'id': None,
            'activity': activity.id,
            'status': Scale.Status.DRAFT,
            'status_label': Scale.Status.DRAFT.label,
            'version': 0,
            'published_at': None,
            'updated_at': None,
            'exists': False,
            'notes': '',
            'sections': [],
            'service_roles': [],
            'can_manage': can_manage,
        }

    sections = scale.sections.select_related(
        'department',
    ).prefetch_related(
        'participations__collaborator__member',
        'group_assignments__team',
    ).order_by('department__name', 'id')
    if team_scope is not None:
        sections = sections.filter(department_id__in=list(team_scope.keys()))
    elif visible_department_ids is not None:
        sections = sections.filter(
            department_id__in=visible_department_ids,
        )

    section_rows = []
    for section in sections:
        # Vagas cuja função foi excluída definitivamente permanecem no
        # histórico (detalhe/exportação), mas não são editáveis aqui.
        position_queryset = ActivityPosition.objects.filter(
            activity=activity,
            department_id=section.department_id,
            function__isnull=False,
        ).select_related('function', 'team').order_by('sort_order', 'id')
        allowed_team_ids = (
            team_scope.get(section.department_id)
            if team_scope is not None else None
        )
        if allowed_team_ids is not None:
            position_queryset = position_queryset.filter(
                Q(team_id__in=allowed_team_ids)
                | Q(team__isnull=True, function__team_id__in=allowed_team_ids),
            )
        positions = list(position_queryset)
        participations_by_position = defaultdict(list)
        for participation in section.participations.select_related(
            'collaborator__member',
        ).order_by('id'):
            if participation.collaborator_id is None:
                # Pessoa excluída definitivamente: o histórico fica no
                # detalhe/exportação, mas não volta para o editor.
                continue
            participations_by_position[participation.position_id].append(
                participation,
            )
        position_rows = []
        for position in positions:
            entries = participations_by_position.get(position.id, [])
            position_rows.append({
                'id': position.id,
                'function': position.function_id,
                'function_name': (
                    position.function.name
                    if position.function_id else position.function_name
                ),
                'team': position.team_id,
                'team_name': (
                    position.team.name if position.team_id
                    else position.team_name
                ),
                'required_count': position.required_count,
                'sort_order': position.sort_order,
                'notes': position.notes,
                'participations': [
                    _participation_row(entry, request=request)
                    for entry in entries
                ],
            })
        group_assignment_query = section.group_assignments.filter(
            team__isnull=False,
        ).select_related('team').order_by('id')
        if allowed_team_ids is not None:
            group_assignment_query = group_assignment_query.filter(
                team_id__in=allowed_team_ids,
            )
        group_assignment_rows = [
            {
                'id': assignment.id,
                'team': assignment.team_id,
                'team_name': (
                    assignment.team.name
                    if assignment.team_id else assignment.team_name
                ),
                'status': assignment.status,
                'status_label': assignment.get_status_display(),
                'source': assignment.source,
            }
            for assignment in group_assignment_query
        ]
        section_rows.append({
            'id': section.id,
            'department': section.department_id,
            'department_name': section.department.name,
            'notes': section.notes,
            'positions': position_rows,
            'group_assignments': group_assignment_rows,
        })

    service_roles = activity.service_roles.select_related(
        'member', 'team', 'department', 'assigned_member',
    ).order_by('sort_order', 'id')
    return {
        'id': scale.id,
        'activity': activity.id,
        'status': scale.status,
        'status_label': scale.get_status_display(),
        'version': scale.version,
        'published_at': _iso(scale.published_at),
        'updated_at': _iso(scale.updated_at),
        'exists': True,
        'notes': scale.notes,
        'sections': section_rows,
        'service_roles': [
            _service_role_row(role) for role in service_roles
        ],
        'can_manage': can_manage,
    }


def _participation_row(entry, request=None):
    collaborator = entry.collaborator if entry.collaborator_id else None
    return {
        'id': entry.id,
        'collaborator': entry.collaborator_id,
        'collaborator_name': _participation_name(entry),
        'collaborator_photo': photo_url_for(
            collaborator, request=request,
        ),
        'status': entry.status,
        'status_label': entry.get_status_display(),
        'source': entry.source,
    }


def _participation_name(entry):
    collaborator = entry.collaborator if entry.collaborator_id else None
    if collaborator is None:
        return entry.collaborator_name
    return _collaborator_name(collaborator)


def _collaborator_name(collaborator):
    if collaborator.member_id:
        return collaborator.member.name
    return collaborator.manual_name


def _service_role_row(role):
    return {
        'id': role.id,
        'name': role.name,
        'sort_order': role.sort_order,
        'member': role.member_id,
        'member_name': role.member.name if role.member_id else '',
        'team': role.team_id,
        'team_name': (
            role.team.name if role.team_id else role.team_name
        ),
        'department': role.department_id,
        'department_name': (
            role.department.name if role.department_id else ''
        ),
        'assigned_member': role.assigned_member_id,
        'assigned_member_name': (
            role.assigned_member.name if role.assigned_member_id else ''
        ),
        'manual_name': role.manual_name,
        'notes': role.notes,
    }


def _iso(value):
    if value is None:
        return None
    if timezone.is_naive(value):
        value = value.replace(tzinfo=datetime_timezone.utc)
    return (
        value.astimezone(datetime_timezone.utc)
        .isoformat()
        .replace('+00:00', 'Z')
    )


# --------------------------------------------------------------------------- #
# Gravação
# --------------------------------------------------------------------------- #
def save_scale(
    activity, data, actor, request=None, visible_department_ids=None,
    team_scope=None, partial=False,
):
    """Cria/atualiza a escala com validação de escopo e conflitos."""
    if not activity.requires_scale:
        raise ValidationError({
            'detail': 'Esta atividade não precisa de escala.',
        })

    departments_payload = data.get('departments') or []
    if not departments_payload:
        raise ValidationError({
            'departments': 'Informe ao menos um departamento na escala.',
        })

    department_ids = [item['department'].id for item in departments_payload]
    if len(set(department_ids)) != len(department_ids):
        raise ValidationError({
            'departments': 'Cada departamento deve aparecer uma vez.',
        })

    scope = get_activity_scale_scope(actor, activity)
    blocked = set(department_ids) - set(scope.keys())
    if blocked:
        raise ScopeDenied()

    _validate_structure(departments_payload, scope, activity=activity)
    _validate_service_roles(activity.church, data.get('service_roles') or [])

    collaborators = _collect_collaborators(departments_payload)
    _check_time_conflicts(activity, collaborators)
    _check_duplicate_people(departments_payload)

    with transaction.atomic():
        scale = Scale.objects.filter(activity=activity).first()
        created = scale is None
        if created:
            scale = Scale.objects.create(
                activity=activity,
                created_by=actor,
                updated_by=actor,
            )
        else:
            if scale.status == Scale.Status.PUBLISHED:
                scale.version += 1
            scale.updated_by = actor
        if not partial or 'notes' in data:
            scale.notes = data.get('notes', '')
        scale.save()

        processed_sections = _sync_sections(
            scale, activity, departments_payload, scope,
        )
        for department_payload in departments_payload:
            ActivityDepartment.objects.get_or_create(
                activity=activity,
                department=department_payload['department'],
            )
        if not partial:
            _remove_sections_outside_payload(
                scale, scope, processed_sections,
            )
        if 'service_roles' in data:
            _sync_service_roles(
                activity, data.get('service_roles') or [],
            )

    metadata = {
        'source': 'app',
        'count': sum(
            len(item['positions']) for item in departments_payload
        ),
    }
    audit.record_event(
        action=(
            AuditEvent.Action.SCHEDULE_CREATED
            if created else AuditEvent.Action.SCHEDULE_UPDATED
        ),
        actor=actor,
        church=activity.church,
        entity_type=AuditEvent.EntityType.SCHEDULE,
        entity_id=scale.id,
        metadata=metadata,
        request=request,
    )
    payload_scope = (
        team_scope if team_scope is not None
        else get_activity_scale_scope(actor, activity)
    )
    return build_scale_payload(
        activity,
        scale,
        visible_department_ids=visible_department_ids,
        team_scope=payload_scope or None,
        can_manage=True,
        request=request,
    )


def _validate_structure(departments_payload, scope=None, activity=None):
    for department_payload in departments_payload:
        department = department_payload['department']
        team_scope = None
        if scope is not None:
            team_scope = scope.get(department.id)
        existing_group_team_ids = set()
        if activity is not None:
            existing_group_team_ids = set(
                GroupAssignment.objects.filter(
                    scale__activity=activity,
                    scale_section__department=department,
                    team__isnull=False,
                ).values_list('team_id', flat=True),
            )
        seen_group_teams = set()
        for group_payload in department_payload.get('group_assignments') or []:
            team = group_payload['team']
            if team.department_id != department.id:
                raise ValidationError({
                    'group_assignments': (
                        f'O grupo "{team.name}" não pertence ao '
                        f'departamento "{department.name}".'
                    ),
                })
            if team.id in seen_group_teams:
                raise ValidationError({
                    'group_assignments': (
                        f'O grupo "{team.name}" aparece mais de uma vez '
                        'nesta seção.'
                    ),
                })
            seen_group_teams.add(team.id)
            if team_scope is not None and team.id not in team_scope:
                raise ScopeDenied()
            if not team.is_active and team.id not in existing_group_team_ids:
                raise ValidationError({
                    'group_assignments': (
                        f'O grupo "{team.name}" está inativo e não pode ser '
                        'adicionado à escala.'
                    ),
                })
        seen_functions = set()
        for position in department_payload.get('positions') or []:
            function = position['function']
            if function.department_id != department.id:
                raise ValidationError({
                    'positions': (
                        f'A função "{function.name}" não pertence ao '
                        f'departamento "{department.name}".'
                    ),
                })
            if function.id in seen_functions:
                raise ValidationError({
                    'positions': (
                        f'A função "{function.name}" aparece mais de uma '
                        'vez neste departamento.'
                    ),
                })
            seen_functions.add(function.id)

            team = position.get('team')
            if team is not None and team.department_id != department.id:
                raise ValidationError({
                    'positions': (
                        f'A equipe "{team.name}" não pertence ao '
                        f'departamento "{department.name}".'
                    ),
                })
            if team_scope is not None:
                if team is not None and team.id not in team_scope:
                    raise ScopeDenied()
                if team is None and function.team_id not in team_scope:
                    raise ScopeDenied()
                if function.team_id not in team_scope:
                    raise ScopeDenied()

            collaborators = position.get('collaborators') or []
            if len(collaborators) > position['required_count']:
                raise ValidationError({
                    'positions': (
                        'A quantidade de vagas não pode ser menor que o '
                        'número de pessoas escaladas.'
                    ),
                })
            for collaborator in collaborators:
                if collaborator.department_id != department.id:
                    raise ValidationError({
                        'positions': (
                            f'A pessoa "{_collaborator_name(collaborator)}" '
                            'não pertence a este departamento.'
                        ),
                    })
                if not collaborator.is_active:
                    raise ValidationError({
                        'positions': (
                            f'A pessoa "{_collaborator_name(collaborator)}" '
                            'está inativa neste departamento.'
                        ),
                    })
                if (
                    team_scope is not None
                    and collaborator.team_id not in team_scope
                ):
                    raise ValidationError({
                        'positions': (
                            f'A pessoa "{_collaborator_name(collaborator)}" '
                            'não pertence a este grupo.'
                        ),
                    })


def _validate_service_roles(church, service_roles):
    seen_names = set()
    for role in service_roles:
        name = (role.get('name') or '').strip()
        if not name:
            raise ValidationError({
                'service_roles': 'Informe o nome da função de culto.',
            })
        if name in seen_names:
            raise ValidationError({
                'service_roles': (
                    f'A função de culto "{name}" aparece mais de uma vez.'
                ),
            })
        seen_names.add(name)

        targets = [
            target for target in (
                role.get('member'),
                role.get('team'),
                role.get('department'),
                role.get('manual_name'),
            ) if target
        ]
        if len(targets) != 1:
            raise ValidationError({
                'service_roles': (
                    'Cada função de culto deve ter uma pessoa, equipe, '
                    'departamento ou nome manual — nunca mais de um.'
                ),
            })
        member = role.get('member')
        if member is not None and member.church_id != church.id:
            raise ValidationError({
                'service_roles': 'A pessoa não pertence à igreja ativa.',
            })
        team = role.get('team')
        if team is not None and team.department.church_id != church.id:
            raise ValidationError({
                'service_roles': 'A equipe não pertence à igreja ativa.',
            })
        department = role.get('department')
        if department is not None and department.church_id != church.id:
            raise ValidationError({
                'service_roles': 'O departamento não pertence à igreja ativa.',
            })
        assigned_member = role.get('assigned_member')
        if assigned_member is not None:
            if department is None:
                raise ValidationError({
                    'service_roles': (
                        'A pessoa à frente só pode ser indicada quando a '
                        'função é exercida por um departamento.'
                    ),
                })
            if assigned_member.church_id != church.id:
                raise ValidationError({
                    'service_roles': 'A pessoa à frente não pertence à igreja.',
                })


def _collect_collaborators(departments_payload):
    collected = []
    for department_payload in departments_payload:
        for position in department_payload.get('positions') or []:
            for collaborator in position.get('collaborators') or []:
                collected.append((collaborator, position['function']))
    return collected


def _check_duplicate_people(departments_payload):
    seen_collaborators = set()
    seen_members = set()
    for department_payload in departments_payload:
        for position in department_payload.get('positions') or []:
            for collaborator in position.get('collaborators') or []:
                if collaborator.id in seen_collaborators:
                    raise PositionConflict()
                seen_collaborators.add(collaborator.id)
                if collaborator.member_id:
                    if collaborator.member_id in seen_members:
                        raise PositionConflict()
                    seen_members.add(collaborator.member_id)


def _check_time_conflicts(activity, collaborators):
    if activity.start_time is None or activity.end_time is None:
        return
    member_ids = {
        collaborator.member_id for collaborator, _ in collaborators
        if collaborator.member_id
    }
    collaborator_ids = {
        collaborator.id for collaborator, _ in collaborators
        if not collaborator.member_id
    }
    if not member_ids and not collaborator_ids:
        return

    identity_filter = Q(pk__in=[])
    if member_ids:
        identity_filter |= Q(collaborator__member_id__in=member_ids)
    if collaborator_ids:
        identity_filter |= Q(collaborator_id__in=collaborator_ids)

    conflicting = Participation.objects.filter(
        identity_filter,
        scale__activity__church=activity.church,
        scale__activity__occurrence_date=activity.occurrence_date,
        scale__activity__status=Activity.Status.ACTIVE,
        status__in=ACTIVE_PARTICIPATION_STATUSES,
    ).exclude(
        scale__activity_id=activity.id,
    ).select_related('scale__activity').first()
    if conflicting is None:
        return
    other = conflicting.scale.activity
    if not _times_overlap(activity, other):
        return
    raise TimeConflict(
        detail=(
            f'Há conflito de horário com a atividade "{other.title}" '
            f'({other.occurrence_date:%d/%m/%Y}, '
            f'{other.start_time:%H:%M}–{other.end_time:%H:%M}).'
        ),
    )


def _times_overlap(activity, other):
    if (
        activity.start_time is None or activity.end_time is None
        or other.start_time is None or other.end_time is None
    ):
        return False
    return (
        activity.start_time < other.end_time
        and other.start_time < activity.end_time
    )


# --------------------------------------------------------------------------- #
# Sincronização da estrutura
# --------------------------------------------------------------------------- #
def _sync_sections(scale, activity, departments_payload, scope=None):
    processed = set()
    for order, department_payload in enumerate(departments_payload):
        department = department_payload['department']
        section, _ = ScaleSection.objects.get_or_create(
            scale=scale, department=department,
        )
        team_scope = scope.get(department.id) if scope is not None else None
        if team_scope is None:
            section.notes = department_payload.get('notes', '')
            section.save(update_fields=['notes', 'updated_at'])
        processed.add(section.id)
        _sync_positions(
            scale, activity, section, department_payload.get('positions') or [],
            allowed_team_ids=team_scope,
        )
        _sync_group_assignments(
            scale, section, department_payload.get('group_assignments') or [],
            allowed_team_ids=team_scope,
        )
    return processed


def _sync_group_assignments(
    scale, section, group_assignments_payload, allowed_team_ids=None,
):
    """Sincroniza grupos-unidade da seção preservando respostas existentes."""
    existing_query = GroupAssignment.objects.filter(
        scale=scale, scale_section=section, team__isnull=False,
    )
    if allowed_team_ids is not None:
        existing_query = existing_query.filter(team_id__in=allowed_team_ids)
    existing = {
        assignment.team_id: assignment
        for assignment in existing_query
    }
    desired_ids = set()
    for item in group_assignments_payload:
        team_id = item['team'].id
        desired_ids.add(team_id)
        if team_id in existing:
            continue
        existing[team_id] = GroupAssignment.objects.create(
            scale=scale,
            scale_section=section,
            team_id=team_id,
            status=GroupAssignment.Status.PENDING,
        )
    for team_id, assignment in existing.items():
        if team_id in desired_ids:
            continue
        _delete_group_assignment(assignment)


def _delete_group_assignment(assignment):
    if assignment.status != GroupAssignment.Status.PENDING:
        raise ValidationError({
            'group_assignments': (
                'Este grupo tem uma resposta registrada e não pode ser '
                'removido pela montagem. Preserve o histórico.'
            ),
        })
    assignment.delete()


def _sync_positions(
    scale, activity, section, positions_payload, allowed_team_ids=None,
):
    desired_positions = set()
    existing_query = ActivityPosition.objects.filter(
        activity=activity,
        department_id=section.department_id,
        function__isnull=False,
    ).select_related('function')
    if allowed_team_ids is not None:
        existing_query = existing_query.filter(
            Q(team_id__in=allowed_team_ids)
            | Q(team__isnull=True, function__team_id__in=allowed_team_ids),
        )
    existing_positions = {
        position.id: position
        for position in existing_query
    }
    by_function = {
        position.function_id: position
        for position in existing_positions.values()
    }
    for order, position_payload in enumerate(positions_payload):
        position = _resolve_position(
            activity, section, position_payload,
            existing_positions, by_function,
        )
        position.function = position_payload['function']
        resolved_team = position_payload.get('team')
        if (
            resolved_team is None
            and allowed_team_ids is not None
            and position.function.team_id in allowed_team_ids
        ):
            resolved_team = position.function.team
        position.team = resolved_team
        position.required_count = position_payload['required_count']
        position.sort_order = position_payload.get('sort_order', order)
        position.notes = position_payload.get('notes', '')
        position.save()
        desired_positions.add(position.id)
        _sync_participations(
            scale, section, position,
            position_payload.get('collaborators') or [],
        )

    for position_id, position in existing_positions.items():
        if position_id in desired_positions:
            continue
        _delete_position(position)


def _resolve_position(
    activity, section, position_payload, existing_positions, by_function,
):
    position_id = position_payload.get('id')
    if position_id:
        position = existing_positions.get(position_id)
        if (
            position is None
            or position.activity_id != activity.id
            or position.department_id != section.department_id
        ):
            raise ValidationError({
                'positions': 'A vaga informada não pertence a esta escala.',
            })
        return position
    position = by_function.get(position_payload['function'].id)
    if position is not None:
        return position
    return ActivityPosition(
        activity=activity,
        department=section.department,
    )


def _sync_participations(scale, section, position, collaborators):
    existing = {
        participation.collaborator_id: participation
        for participation in position.participations.all()
        if participation.collaborator_id is not None
    }
    collaborator_ids = [
        collaborator.id for collaborator in collaborators
    ]
    desired_ids = set(collaborator_ids)
    for collaborator_id in collaborator_ids:
        if collaborator_id in existing:
            continue
        Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator_id=collaborator_id,
            status=Participation.Status.PENDING,
        )
    for collaborator_id, participation in existing.items():
        if collaborator_id in desired_ids:
            continue
        _delete_participation(participation)


def _delete_participation(participation):
    if participation.status != Participation.Status.PENDING:
        raise ValidationError({
            'positions': (
                'Esta vaga tem uma resposta registrada e não pode ser '
                'removida pela montagem. Preserve o histórico.'
            ),
        })
    participation.delete()


def _delete_position(position):
    for participation in position.participations.all():
        _delete_participation(participation)
    position.delete()


def _remove_sections_outside_payload(scale, scope, processed_sections):
    sections = list(
        scale.sections.filter(department_id__in=list(scope.keys())),
    )
    for section in sections:
        if section.id in processed_sections:
            continue
        team_scope = scope.get(section.department_id)
        positions = ActivityPosition.objects.filter(
            activity=scale.activity,
            department_id=section.department_id,
        )
        if team_scope is not None:
            positions = positions.filter(
                Q(team_id__in=team_scope)
                | Q(team__isnull=True, function__team_id__in=team_scope),
            )
        for position in list(positions):
            _delete_position(position)
        group_assignments = GroupAssignment.objects.filter(
            scale=scale,
            scale_section=section,
            team__isnull=False,
        )
        if team_scope is not None:
            group_assignments = group_assignments.filter(
                team_id__in=team_scope,
            )
        for assignment in list(group_assignments):
            _delete_group_assignment(assignment)
        if team_scope is not None and (
            ActivityPosition.objects.filter(
                activity=scale.activity,
                department_id=section.department_id,
            ).exists()
            or GroupAssignment.objects.filter(
                scale=scale,
                scale_section=section,
                team__isnull=False,
            ).exists()
        ):
            # Outros grupos ainda usam a seção; preserva o departamento.
            continue
        section.delete()


def _sync_service_roles(activity, service_roles):
    activity.service_roles.all().delete()
    for order, role in enumerate(service_roles):
        ActivityServiceRole.objects.create(
            activity=activity,
            name=role['name'].strip(),
            sort_order=role.get('sort_order', order),
            member=role.get('member'),
            team=role.get('team'),
            department=role.get('department'),
            assigned_member=role.get('assigned_member'),
            manual_name=(role.get('manual_name') or '').strip(),
            notes=role.get('notes', ''),
        )


# --------------------------------------------------------------------------- #
# Publicação e cópia
# --------------------------------------------------------------------------- #
def publish_scale(
    activity, actor, request=None, visible_department_ids=None,
    team_scope=None,
):
    """Publica a escala; pendências são avisadas, nunca escondidas."""
    scale = Scale.objects.filter(activity=activity).first()
    if scale is None:
        raise Http404
    if scale.status != Scale.Status.PUBLISHED:
        scale.status = Scale.Status.PUBLISHED
        scale.version = max(scale.version + 1, 1)
        scale.published_at = timezone.now()
        scale.updated_by = actor
        scale.save(update_fields=[
            'status', 'version', 'published_at', 'updated_by', 'updated_at',
        ])
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_PUBLISHED,
            actor=actor,
            church=activity.church,
            entity_type=AuditEvent.EntityType.SCHEDULE,
            entity_id=scale.id,
            metadata={'source': 'app', 'count': scale.version},
            request=request,
        )

    manage_scope = get_activity_scale_scope(actor, activity)
    manageable_ids = set(manage_scope.keys())
    detail = build_activity_detail(
        activity, department_ids=manageable_ids, request=request,
    )
    payload = build_scale_payload(
        activity,
        scale,
        visible_department_ids=visible_department_ids,
        team_scope=team_scope,
        can_manage=True,
        request=request,
    )
    payload['warnings'] = detail['attention']
    payload['official_url'] = (
        django_settings.FRONTEND_URL.rstrip('/') + '/escalas'
    )
    return payload


def copy_scale(
    target_activity, source_activity, actor, request=None,
    visible_department_ids=None, team_scope=None,
):
    """Copia a escala de outra atividade como rascunho revisável."""
    source_scale = Scale.objects.filter(
        activity=source_activity,
    ).prefetch_related('sections').first()
    if source_scale is None:
        raise ScaleNotPublished(
            detail='A atividade de origem ainda não tem escala para copiar.',
        )
    if Scale.objects.filter(activity=target_activity).exists():
        raise ValidationError({
            'detail': 'A atividade de destino já tem escala montada.',
        })

    scope = get_activity_scale_scope(actor, target_activity)
    source_sections = [
        section for section in source_scale.sections.all()
        if section.department_id in scope
    ]
    if not source_sections:
        raise ScopeDenied()

    with transaction.atomic():
        scale = Scale.objects.create(
            activity=target_activity,
            created_by=actor,
            updated_by=actor,
        )
        copied_positions = 0
        for source_section in source_sections:
            ActivityDepartment.objects.get_or_create(
                activity=target_activity,
                department=source_section.department,
            )
            section = ScaleSection.objects.create(
                scale=scale,
                department=source_section.department,
                notes=source_section.notes,
            )
            position_query = ActivityPosition.objects.filter(
                activity=source_activity,
                department_id=source_section.department_id,
            )
            team_ids = scope.get(source_section.department_id)
            if team_ids is not None:
                position_query = position_query.filter(
                    Q(team_id__in=team_ids)
                    | Q(team__isnull=True, function__team_id__in=team_ids),
                )
            for source_position in position_query.order_by(
                'sort_order', 'id',
            ):
                position = ActivityPosition.objects.create(
                    activity=target_activity,
                    department=source_section.department,
                    function=source_position.function,
                    team=source_position.team,
                    required_count=source_position.required_count,
                    sort_order=source_position.sort_order,
                    notes=source_position.notes,
                )
                copied_positions += 1
                for source_participation in source_position.participations.all():
                    if source_participation.status not in (
                        Participation.Status.PENDING,
                        Participation.Status.CONFIRMED,
                    ):
                        continue
                    Participation.objects.create(
                        scale=scale,
                        scale_section=section,
                        position=position,
                        collaborator=source_participation.collaborator,
                        status=Participation.Status.PENDING,
                    )
            source_assignments = GroupAssignment.objects.filter(
                scale=source_scale,
                scale_section=source_section,
                team__isnull=False,
            ).select_related('team')
            if team_ids is not None:
                source_assignments = source_assignments.filter(
                    team_id__in=team_ids,
                )
            for source_assignment in source_assignments:
                GroupAssignment.objects.create(
                    scale=scale,
                    scale_section=section,
                    team=source_assignment.team,
                    status=GroupAssignment.Status.PENDING,
                )
        for role in source_activity.service_roles.all():
            ActivityServiceRole.objects.create(
                activity=target_activity,
                name=role.name,
                sort_order=role.sort_order,
                member=role.member,
                team=role.team,
                department=role.department,
                assigned_member=role.assigned_member,
                manual_name=role.manual_name,
                notes=role.notes,
            )

    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_CREATED,
        actor=actor,
        church=target_activity.church,
        entity_type=AuditEvent.EntityType.SCHEDULE,
        entity_id=scale.id,
        metadata={'source': 'app', 'count': copied_positions},
        request=request,
    )
    return build_scale_payload(
        target_activity,
        scale,
        visible_department_ids=visible_department_ids,
        team_scope=team_scope,
        can_manage=True,
        request=request,
    )


# --------------------------------------------------------------------------- #
# Detalhe com capacidade de edição (usado pela página da atividade)
# --------------------------------------------------------------------------- #
def activity_can_manage(user, activity):
    from scheduling.permissions import can_manage_scale
    return can_manage_scale(user, activity)
