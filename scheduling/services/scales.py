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
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    DepartmentAssignment,
    GroupAssignment,
    Participation,
    Scale,
    ScaleGroupOrder,
    ScaleSection,
    Team,
)
from scheduling.permissions import (
    can_reorder_activity_groups,
    get_activity_scale_scope,
    get_manageable_departments,
    get_team_manage_scope,
)
from scheduling.services import audit
from scheduling.services import pending as pending_service
from scheduling.services.alerts import (
    build_activity_detail,
    photo_url_for,
)
from scheduling.services.order import (
    compute_moment_order,
    order_maps,
    order_service_roles,
    persist_order_items,
)

ACTIVE_PARTICIPATION_STATUSES = (
    Participation.Status.PENDING,
    Participation.Status.CONFIRMED,
)


# --------------------------------------------------------------------------- #
# Payload de leitura
# --------------------------------------------------------------------------- #
def _scale_group_order_map(scale):
    return {
        order.team_id: order.sort_order
        for order in ScaleGroupOrder.objects.filter(
            scale=scale, team__isnull=False,
        ).order_by('sort_order', 'id')
        if order.team_id
    }


def _apply_section_group_order(
    scale, position_rows, group_assignment_rows, team_order_map=None,
):
    """Ordena vagas e grupos-unidade pela ordem única do culto (global)."""
    orders = team_order_map or {}
    group_order_by_team = {}
    for row in position_rows:
        team_id = row.get('team')
        if team_id and team_id not in group_order_by_team:
            group_order_by_team[team_id] = {
                'team': team_id,
                'team_name': row.get('team_name', ''),
                'order': orders.get(team_id),
            }
    for row in group_assignment_rows:
        team_id = row.get('team')
        if team_id and team_id not in group_order_by_team:
            group_order_by_team[team_id] = {
                'team': team_id,
                'team_name': row.get('team_name', ''),
                'order': orders.get(team_id),
            }
    group_order = [
        row for row in group_order_by_team.values()
        if row['order'] is not None
    ]
    group_order.sort(key=lambda row: row['order'])
    for row in position_rows:
        row['presentation_order'] = orders.get(row.get('team'))
    for row in group_assignment_rows:
        row['presentation_order'] = orders.get(row.get('team'))
    position_rows.sort(
        key=lambda row: (
            row['presentation_order'] is None,
            row['presentation_order'] or 0,
        ),
    )
    group_assignment_rows.sort(
        key=lambda row: (
            row['presentation_order'] is None,
            row['presentation_order'] or 0,
        ),
    )
    return position_rows, group_assignment_rows, group_order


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
            'order_items': [],
            'can_manage': can_manage,
            'can_reorder_groups': False,
        }

    all_positions_for_order = list(
        ActivityPosition.objects.filter(activity=activity).select_related(
            'team',
        )
    )
    all_groups_for_order = list(
        GroupAssignment.objects.filter(scale=scale).select_related('team'),
    )
    service_roles = list(
        activity.service_roles.select_related(
            'member', 'team', 'department', 'assigned_member',
        ).order_by('sort_order', 'id'),
    )
    order_items = compute_moment_order(
        scale,
        positions=all_positions_for_order,
        group_assignments=all_groups_for_order,
        service_roles=service_roles,
    )
    team_order_map, role_order_map = order_maps(order_items)

    sections = scale.sections.select_related(
        'department',
    ).prefetch_related(
        'participations__collaborator__member',
        'group_assignments__team',
        'department_assignments__department',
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
        ).prefetch_related(
            'substituted_originals__collaborator__member',
        ).order_by('id'):
            if participation.collaborator_id is None:
                # Pessoa excluída definitivamente: o histórico fica no
                # detalhe/exportação, mas não volta para o editor.
                continue
            if participation.status == Participation.Status.SUBSTITUTED:
                # Quem substituiu aparece com a nota "Substituindo <nome>";
                # o registro substituído fica preservado no banco.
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
        position_rows, group_assignment_rows, group_order_rows = (
            _apply_section_group_order(
                scale, position_rows, group_assignment_rows, team_order_map,
            )
        )
        department_assignment_rows = []
        if allowed_team_ids is None:
            for assignment in section.department_assignments.filter(
                department__isnull=False,
            ).select_related('department').order_by('id'):
                department_assignment_rows.append({
                    'id': assignment.id,
                    'department': assignment.department_id,
                    'department_name': assignment.department.name,
                    'status': assignment.status,
                    'status_label': assignment.get_status_display(),
                    'source': assignment.source,
                })
        section_rows.append({
            'id': section.id,
            'department': section.department_id,
            'department_name': section.department.name,
            'notes': section.notes,
            'positions': position_rows,
            'group_assignments': group_assignment_rows,
            'department_assignments': department_assignment_rows,
            'group_order': group_order_rows,
        })

    ordered_roles = order_service_roles(service_roles, order_items)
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
            _service_role_row(role, role_order_map.get(role.id))
            for role in ordered_roles
        ],
        'order_items': order_items,
        'can_manage': can_manage,
        'can_reorder_groups': False,
    }


def _participation_row(entry, request=None):
    collaborator = entry.collaborator if entry.collaborator_id else None
    originals = list(entry.substituted_originals.all())
    replaces_name = (
        _participation_name(originals[0]) if originals else ''
    )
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
        'substituted_by_name': entry.substituted_by_name or '',
        'replaces_name': replaces_name,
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


def _service_role_row(role, presentation_order=None):
    return {
        'id': role.id,
        'name': role.name,
        'sort_order': role.sort_order,
        'in_worship_order': role.in_worship_order,
        'presentation_order': presentation_order,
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

def _order_key(item):
    return (
        item['kind'],
        item['team'] if item['kind'] == 'TEAM' else item['service_role'],
    )


def _current_order_inputs(activity, scale):
    positions = list(
        ActivityPosition.objects.filter(activity=activity).select_related(
            'team',
        )
    )
    group_assignments = []
    if scale is not None:
        group_assignments = list(
            GroupAssignment.objects.filter(scale=scale).select_related(
                'team',
            )
        )
    service_roles = list(
        activity.service_roles.select_related(
            'member', 'team', 'department', 'assigned_member',
        ).order_by('sort_order', 'id'),
    )
    return positions, group_assignments, service_roles


def _ordered_items_from_keys(keys, available_items):
    by_key = {_order_key(item): item for item in available_items}
    ordered_keys = []
    seen = set()
    for key in keys:
        if key in by_key and key not in seen:
            seen.add(key)
            ordered_keys.append(key)
    for key in by_key:
        if key not in seen:
            seen.add(key)
            ordered_keys.append(key)
    return [
        {**by_key[key], 'order': index}
        for index, key in enumerate(ordered_keys, start=1)
    ]


def _sync_moment_order(
    activity, scale, actor, requested=None, pre_order_rows=None,
    pre_keys=None,
):
    """Persiste a ordem única após o save; preserva ordem sem permissão."""
    old_rows = pre_order_rows if pre_order_rows is not None else [
        row for row in ActivityOrderItem.objects.filter(scale=scale)
    ]
    positions, group_assignments, service_roles = _current_order_inputs(
        activity, scale,
    )
    auto_items = compute_moment_order(
        scale,
        positions=positions,
        group_assignments=group_assignments,
        service_roles=service_roles,
        order_rows=old_rows,
    )
    available_by_key = {_order_key(item): item for item in auto_items}
    if requested is not None:
        requested_keys = [
            (raw['kind'], raw['id']) for raw in requested
        ]
        before_common = [
            key for key in (pre_keys or [])
            if key in available_by_key
        ]
        requested_common = [
            key for key in requested_keys
            if key in before_common
        ]
        allowed = (
            before_common == requested_common
            or can_reorder_activity_groups(actor, activity)
        )
        if allowed:
            final_items = _ordered_items_from_keys(
                requested_keys, auto_items,
            )
        else:
            final_items = auto_items
    else:
        final_items = auto_items
    persist_order_items(scale, final_items)
    return final_items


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
        pre_order_rows = [] if created else list(
            ActivityOrderItem.objects.filter(scale=scale).order_by(
                'sort_order', 'id',
            )
        )
        pre_keys = []
        if not created:
            pre_positions, pre_groups, pre_roles = _current_order_inputs(
                activity, scale,
            )
            pre_items = compute_moment_order(
                scale,
                positions=pre_positions,
                group_assignments=pre_groups,
                service_roles=pre_roles,
                order_rows=pre_order_rows,
            )
            pre_keys = [_order_key(item) for item in pre_items]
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
            actor=actor, request=request,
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
            _remove_orphan_department_links(
                activity, scope, {item['department'].id for item in departments_payload},
            )
        if 'service_roles' in data:
            _sync_service_roles(
                activity, data.get('service_roles') or [],
            )
        _sync_moment_order(
            activity,
            scale,
            actor,
            requested=data.get('moment_order'),
            pre_order_rows=pre_order_rows,
            pre_keys=pre_keys,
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
    pending_service.refresh_pending_acknowledgment(
        activity, request=request,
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
        department_assignments = (
            department_payload.get('department_assignments') or []
        )
        seen_departments = set()
        for item in department_assignments:
            target = item['department']
            if target.id != department.id:
                raise ValidationError({
                    'department_assignments': (
                        'O departamento responsável deve ser o mesmo '
                        'departamento da seção.'
                    ),
                })
            if target.id in seen_departments:
                raise ValidationError({
                    'department_assignments': (
                        f'O departamento "{target.name}" aparece mais de '
                        'uma vez nesta seção.'
                    ),
                })
            seen_departments.add(target.id)
            if team_scope is not None:
                raise ScopeDenied()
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
            collaborator_ids = {collaborator.id for collaborator in collaborators}
            inactive_existing_ids = set()
            position_id = position.get('id')
            if position_id:
                inactive_existing_ids = set(
                    Participation.objects.filter(
                        position_id=position_id,
                        collaborator_id__isnull=False,
                        status__in=(
                            Participation.Status.ABSENCE_NOTICED,
                            Participation.Status.DECLINED,
                            Participation.Status.SUBSTITUTED,
                        ),
                    ).values_list('collaborator_id', flat=True),
                )
            substitute_ids = {
                substitution['substitute'].id
                for substitution in (position.get('substitutions') or [])
            }
            active_count = sum(
                1 for collaborator in collaborators
                if (
                    collaborator.id not in inactive_existing_ids
                    or collaborator.id in substitute_ids
                )
            )
            if active_count > position['required_count']:
                raise ValidationError({
                    'positions': (
                        'A quantidade de vagas não pode ser menor que o '
                        'número de pessoas escaladas.'
                    ),
                })
            for substitution in position.get('substitutions') or []:
                original = substitution['original']
                substitute = substitution['substitute']
                if original.id == substitute.id:
                    raise ValidationError({
                        'positions': (
                            'A pessoa substituta precisa ser diferente da '
                            'pessoa substituída.'
                        ),
                    })
                if substitute.id not in collaborator_ids:
                    raise ValidationError({
                        'positions': (
                            'A pessoa substituta precisa estar nesta vaga.'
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
def _sync_sections(
    scale, activity, departments_payload, scope=None,
    actor=None, request=None,
):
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
            actor=actor, request=request,
        )
        _sync_group_assignments(
            scale, section, department_payload.get('group_assignments') or [],
            allowed_team_ids=team_scope,
        )
        _sync_department_assignments(
            scale, section,
            department_payload.get('department_assignments') or [],
            allowed_team_ids=team_scope,
        )
    return processed


def _sync_group_assignments(
    scale, section, group_assignments_payload, allowed_team_ids=None,
):
    """Sincroniza grupos-unidade da seção (respostas não bloqueiam remoção)."""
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
    """Remove o grupo-unidade da montagem, preservando o histórico na auditoria."""
    assignment.delete()


def _sync_department_assignments(
    scale, section, department_assignments_payload, allowed_team_ids=None,
):
    """Sincroniza departamentos responsáveis (respostas não bloqueiam)."""
    if allowed_team_ids is not None:
        return
    existing = {
        assignment.department_id: assignment
        for assignment in DepartmentAssignment.objects.filter(
            scale=scale, scale_section=section, department__isnull=False,
        )
    }
    desired_ids = set()
    for item in department_assignments_payload:
        department_id = item['department'].id
        desired_ids.add(department_id)
        if department_id in existing:
            continue
        existing[department_id] = DepartmentAssignment.objects.create(
            scale=scale,
            scale_section=section,
            department_id=department_id,
            status=DepartmentAssignment.Status.PENDING,
        )
    for department_id, assignment in existing.items():
        if department_id in desired_ids:
            continue
        _delete_department_assignment(assignment)


def _delete_department_assignment(assignment):
    """Remove o departamento responsável, preservando o histórico na auditoria."""
    assignment.delete()


def _sync_positions(
    scale, activity, section, positions_payload, allowed_team_ids=None,
    actor=None, request=None,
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
            substitutions=position_payload.get('substitutions') or [],
            actor=actor, request=request,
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


def _sync_participations(
    scale, section, position, collaborators, substitutions=None,
    actor=None, request=None,
):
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
        existing[collaborator_id] = Participation.objects.create(
            scale=scale,
            scale_section=section,
            position=position,
            collaborator_id=collaborator_id,
            status=Participation.Status.PENDING,
        )
    for substitution in substitutions or []:
        original_id = substitution['original'].id
        substitute_id = substitution['substitute'].id
        original = existing.get(original_id)
        substitute = existing.get(substitute_id)
        if original is None or substitute is None or original.pk == substitute.pk:
            raise ValidationError({
                'positions': 'A substituição precisa referenciar pessoas desta vaga.',
            })
        if original.status not in (
            Participation.Status.ABSENCE_NOTICED,
            Participation.Status.DECLINED,
            Participation.Status.SUBSTITUTED,
        ):
            raise ValidationError({
                'positions': (
                    'Só é possível substituir pessoa ausente, que recusou ou '
                    'já substituída.'
                ),
            })
        if substitute.status not in (
            Participation.Status.PENDING,
            Participation.Status.CONFIRMED,
        ):
            if substitute.status in (
                Participation.Status.ABSENCE_NOTICED,
                Participation.Status.DECLINED,
                Participation.Status.SUBSTITUTED,
            ):
                # A pessoa já tinha passado pela vaga (ausência/recusa ou
                # substituição anterior): ao voltar como substituta, o
                # registro é reativado e o vínculo antigo é limpo para não
                # criar ciclo de substituições.
                substitute.status = Participation.Status.PENDING
                substitute.substituted_by = None
                substitute.substituted_by_name = ''
                substitute.save()
                pending_service.close_open_absence_notice_for_participation(
                    substitute,
                    actor=actor,
                    request=request,
                    reason_code='absence_closed_substitution',
                )
            else:
                raise ValidationError({
                    'positions': (
                        'A pessoa substituta precisa estar ativa na vaga.'
                    ),
                })
        substitute_collaborator = substitute.collaborator
        substitute_name = substitute.collaborator_name or (
            _collaborator_name(substitute_collaborator)
            if substitute_collaborator is not None else ''
        )
        original.status = Participation.Status.SUBSTITUTED
        original.substituted_by = substitute
        original.substituted_by_name = substitute_name
        original.save()
        pending_service.close_open_absence_notice_for_participation(
            original,
            actor=actor,
            request=request,
            reason_code='absence_closed_substitution',
        )
    for collaborator_id, participation in existing.items():
        if collaborator_id in desired_ids:
            continue
        if participation.status == Participation.Status.SUBSTITUTED:
            # Histórico de substituição preservado na vaga.
            continue
        _delete_participation(participation)


def _delete_participation(participation):
    """Remove a participação da montagem, mesmo com resposta registrada.

    A resposta registrada não bloqueia a edição da escala: a versão é
    incrementada (quando publicada) e a trilha append-only de auditoria
    (confirmações/ausências) permanece como histórico.
    """
    participation.delete()


def _delete_position(position):
    for participation in position.participations.all():
        _delete_participation(participation)
    position.delete()


def _remove_orphan_department_links(activity, scope, kept_department_ids):
    """Remove vínculos de departamento que saíram da escala."""
    for department_id, team_scope in scope.items():
        if (
            department_id in kept_department_ids
            or team_scope is not None
        ):
            continue
        if ActivityPosition.objects.filter(
            activity=activity, department_id=department_id,
        ).exists():
            continue
        if GroupAssignment.objects.filter(
            scale__activity=activity,
            scale_section__department_id=department_id,
        ).exists():
            continue
        if DepartmentAssignment.objects.filter(
            scale__activity=activity,
            scale_section__department_id=department_id,
        ).exists():
            continue
        if ScaleSection.objects.filter(
            scale__activity=activity, department_id=department_id,
        ).exists():
            continue
        ActivityDepartment.objects.filter(
            activity=activity, department_id=department_id,
        ).delete()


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
        if team_scope is None:
            for assignment in DepartmentAssignment.objects.filter(
                scale=scale, scale_section=section, department__isnull=False,
            ):
                _delete_department_assignment(assignment)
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
    existing = {
        role.id: role for role in activity.service_roles.all()
    }
    keep_ids = set()
    for order, role in enumerate(service_roles):
        role_id = role.get('id')
        target = existing.get(role_id) if role_id else None
        values = {
            'name': role['name'].strip(),
            'sort_order': role.get('sort_order', order),
            'member': role.get('member'),
            'team': role.get('team'),
            'department': role.get('department'),
            'assigned_member': role.get('assigned_member'),
            'manual_name': (role.get('manual_name') or '').strip(),
            'notes': role.get('notes', ''),
            'in_worship_order': role.get(
                'in_worship_order',
                target.in_worship_order if target is not None else True,
            ),
        }
        if target is not None:
            for field, value in values.items():
                setattr(target, field, value)
            target.save()
            keep_ids.add(target.id)
        else:
            created = ActivityServiceRole.objects.create(
                activity=activity, **values,
            )
            keep_ids.add(created.id)
    activity.service_roles.exclude(id__in=keep_ids).delete()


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
            if team_ids is None:
                for source_department_assignment in (
                    DepartmentAssignment.objects.filter(
                        scale=source_scale,
                        scale_section=source_section,
                        department__isnull=False,
                    )
                ):
                    DepartmentAssignment.objects.create(
                        scale=scale,
                        scale_section=section,
                        department=source_department_assignment.department,
                        status=DepartmentAssignment.Status.PENDING,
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
                in_worship_order=role.in_worship_order,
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
# Ordem de apresentação dos grupos (por atividade)
# --------------------------------------------------------------------------- #
def reorder_moments(activity, items, actor, request=None):
    """Grava a ordem única dos momentos (grupos + funções de culto)."""
    scale = Scale.objects.filter(activity=activity).first()
    if scale is None:
        raise ValidationError({
            'detail': 'A escala ainda não foi montada.',
        })
    positions, group_assignments, service_roles = _current_order_inputs(
        activity, scale,
    )
    available = compute_moment_order(
        scale,
        positions=positions,
        group_assignments=group_assignments,
        service_roles=service_roles,
    )
    available_by_key = {_order_key(item): item for item in available}
    requested = []
    for raw in items:
        key = (raw['kind'], raw['id'])
        if key in requested:
            raise ValidationError({
                'items': 'Cada momento deve aparecer uma vez.',
            })
        if key not in available_by_key:
            raise ValidationError({
                'items': 'Momento não pertence a esta escala.',
            })
        requested.append(key)
    if set(requested) != set(available_by_key):
        raise ValidationError({
            'items': (
                'Informe todos os momentos da escala na ordem desejada.'
            ),
        })
    final_items = [
        {**available_by_key[key], 'order': index}
        for index, key in enumerate(requested, start=1)
    ]
    with transaction.atomic():
        persist_order_items(scale, final_items)
        if scale.status == Scale.Status.PUBLISHED:
            scale.version += 1
            scale.updated_by = actor
            scale.save(update_fields=['version', 'updated_by', 'updated_at'])
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_UPDATED,
        actor=actor,
        church=activity.church,
        entity_type=AuditEvent.EntityType.SCHEDULE,
        entity_id=scale.id,
        metadata={
            'source': 'app',
            'reason_code': 'activity_order',
            'count': len(final_items),
        },
        request=request,
    )
    pending_service.refresh_pending_acknowledgment(
        activity, request=request,
    )
    return {
        'activity': activity.id,
        'version': scale.version,
        'order_items': final_items,
    }


def reorder_groups(activity, team_ids, actor, request=None):
    """Grava a ordem de apresentação dos grupos de uma atividade.

    A ordem é por atividade (escala). Exige a lista completa dos grupos da
    escala; incrementa a versão se a escala estiver publicada e audita sem
    PII. O frontend envia a nova ordem e recebe a ordem persistida.
    """
    scale = Scale.objects.filter(activity=activity).first()
    if scale is None:
        raise ValidationError({
            'detail': 'A escala ainda não foi montada.',
        })
    available_ids = set(
        ActivityPosition.objects.filter(
            activity=activity, team__isnull=False,
        ).values_list('team_id', flat=True),
    ) | set(
        GroupAssignment.objects.filter(
            scale=scale, team__isnull=False,
        ).values_list('team_id', flat=True),
    )
    requested = []
    for raw in team_ids:
        try:
            team_id = int(raw)
        except (TypeError, ValueError):
            raise ValidationError({'teams': 'Grupo inválido.'})
        if team_id in requested:
            raise ValidationError({
                'teams': 'Cada grupo deve aparecer uma vez.',
            })
        if team_id not in available_ids:
            raise ValidationError({
                'teams': 'Grupo não pertence a esta escala.',
            })
        requested.append(team_id)
    if not requested:
        raise ValidationError({
            'teams': 'Informe a ordem dos grupos da escala.',
        })
    if set(requested) != available_ids:
        raise ValidationError({
            'teams': 'Informe todos os grupos da escala na ordem desejada.',
        })
    teams = {
        team.id: team for team in Team.objects.filter(id__in=requested)
    }
    with transaction.atomic():
        for index, team_id in enumerate(requested):
            team = teams[team_id]
            ScaleGroupOrder.objects.update_or_create(
                scale=scale,
                team=team,
                defaults={'team_name': team.name, 'sort_order': index},
            )
        ScaleGroupOrder.objects.filter(scale=scale).exclude(
            team_id__in=requested,
        ).delete()
        positions_now, groups_now, roles_now = _current_order_inputs(
            activity, scale,
        )
        auto_items = compute_moment_order(
            scale,
            positions=positions_now,
            group_assignments=groups_now,
            service_roles=roles_now,
        )
        by_key = {_order_key(item): item for item in auto_items}
        team_keys = [
            ('TEAM', team_id) for team_id in requested
            if ('TEAM', team_id) in by_key
        ]
        role_keys = [
            key for key in (
                _order_key(item) for item in auto_items
                if item['kind'] == 'SERVICE_ROLE'
            )
        ]
        final_items = _ordered_items_from_keys(
            team_keys + role_keys, auto_items,
        )
        persist_order_items(scale, final_items)
        if scale.status == Scale.Status.PUBLISHED:
            scale.version += 1
            scale.updated_by = actor
            scale.save(update_fields=['version', 'updated_by', 'updated_at'])
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_UPDATED,
        actor=actor,
        church=activity.church,
        entity_type=AuditEvent.EntityType.SCHEDULE,
        entity_id=scale.id,
        metadata={
            'source': 'app',
            'reason_code': 'group_order',
            'count': len(requested),
        },
        request=request,
    )
    pending_service.refresh_pending_acknowledgment(
        activity, request=request,
    )
    return {
        'activity': activity.id,
        'version': scale.version,
        'group_order': [
            {
                'team': team_id,
                'team_name': teams[team_id].name,
                'order': index,
            }
            for index, team_id in enumerate(requested, start=1)
        ],
    }


# --------------------------------------------------------------------------- #
# Detalhe com capacidade de edição (usado pela página da atividade)
# --------------------------------------------------------------------------- #
def activity_can_manage(user, activity):
    from scheduling.permissions import can_manage_scale
    return can_manage_scale(user, activity)
