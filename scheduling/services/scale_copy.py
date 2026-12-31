"""Reuso de escala entre atividades — "Repetir a última escala" (FR-020/FR-116).

A cópia só acrescenta o que falta no destino: nunca sobrescreve, nunca duplica
e nunca recria/reativa funções. Pessoas inativas/removidas ou em conflito,
funções inexistentes e grupos inativos são pulados com motivo; os nomes dos
pulados aparecem somente na resposta/UI, nunca em log ou auditoria.
"""
from collections import OrderedDict
from datetime import time

from django.db import transaction
from django.db.models import Q
from django.http import Http404

from accounts.models import AuditEvent

from scheduling.exceptions import (
    ActivityAlreadyOccurred,
    ActivityCancelled,
    ActivityNotRequiringScale,
    NothingToCopy,
    ScopeDenied,
    SourceHasNoScale,
    SourceNotPrevious,
)
from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    Department,
    DepartmentAssignment,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
    Team,
)
from scheduling.permissions import (
    can_edit_activity_service_roles,
    get_activity_scale_scope,
)
from scheduling.services import audit
from scheduling.services import pending as pending_service
from scheduling.services.activity_time import activity_has_occurred
from scheduling.services.order import compute_moment_order, persist_order_items
from scheduling.services.scales import (
    ACTIVE_PARTICIPATION_STATUSES,
    build_scale_payload,
)
from scheduling.services.service_roles import (
    replace_role_people,
    role_people_entries,
    role_person_names,
    service_role_has_responsible,
    service_role_target_type,
)


# --------------------------------------------------------------------------- #
# Validações e escopo
# --------------------------------------------------------------------------- #
def _validate_destination(activity):
    if activity.status == Activity.Status.CANCELLED:
        raise ActivityCancelled()
    if not activity.requires_scale:
        raise ActivityNotRequiringScale()
    if activity_has_occurred(activity):
        raise ActivityAlreadyOccurred()


def _resolve_scope(actor, target_activity):
    scope = get_activity_scale_scope(actor, target_activity)
    if not scope:
        raise ScopeDenied()
    return scope


def record_copy_denied(actor, activity, request=None):
    """Audita negativa de prévia/cópia sem PII."""
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=actor,
        church=activity.church,
        entity_type=AuditEvent.EntityType.ACTIVITY,
        entity_id=activity.id,
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


def _activity_key(activity):
    return (
        activity.occurrence_date,
        activity.start_time or time.min,
        activity.pk,
    )


def _is_previous(candidate, target):
    if candidate.occurrence_date != target.occurrence_date:
        return candidate.occurrence_date < target.occurrence_date
    candidate_time = candidate.start_time or time.min
    if target.start_time is None:
        return candidate.pk < target.pk
    if candidate_time != target.start_time:
        return candidate_time < target.start_time
    return candidate.pk < target.pk


def _activity_info(activity):
    if activity is None:
        return None
    return {
        'id': activity.id,
        'title': activity.title,
        'date': activity.occurrence_date.isoformat(),
        'start_time': (
            activity.start_time.strftime('%H:%M')
            if activity.start_time else None
        ),
    }


def _previous_activities(target_activity):
    candidates = list(
        Activity.objects.filter(
            church=target_activity.church,
            occurrence_date__lte=target_activity.occurrence_date,
            scale__isnull=False,
        )
        .exclude(pk=target_activity.pk)
        .exclude(status=Activity.Status.CANCELLED)
        .select_related('scale')
        .distinct()
    )
    candidates = [
        activity for activity in candidates
        if _is_previous(activity, target_activity)
    ]
    candidates.sort(key=_activity_key, reverse=True)
    return candidates


def _source_scale_for(source_activity, target_activity):
    if source_activity.status == Activity.Status.CANCELLED:
        raise ActivityCancelled()
    if not _is_previous(source_activity, target_activity):
        raise SourceNotPrevious()
    if not source_activity.requires_scale:
        raise SourceHasNoScale()
    scale = Scale.objects.filter(activity=source_activity).first()
    if scale is None:
        raise SourceHasNoScale()
    return scale


def _resolve_source(target_activity, source_ref):
    if source_ref in (None, '', 'latest'):
        return None
    try:
        source_id = int(source_ref)
    except (TypeError, ValueError) as exc:
        raise Http404 from exc
    source = Activity.objects.filter(
        pk=source_id, church=target_activity.church,
    ).first()
    if source is None:
        raise Http404
    return source


# --------------------------------------------------------------------------- #
# Origem no escopo do ator
# --------------------------------------------------------------------------- #
def _load_scope_sections(source_activity, source_scale, scope):
    rows = []
    sections = source_scale.sections.select_related('department').order_by(
        'department__name', 'department_id',
    )
    for section in sections:
        department = section.department
        if department.deleted_at is not None or department.id not in scope:
            continue
        team_scope = scope[department.id]
        position_query = ActivityPosition.objects.filter(
            activity=source_activity, department=department,
        ).select_related(
            'function', 'function__team', 'team',
        ).prefetch_related(
            'participations__collaborator__member',
        ).order_by('sort_order', 'id')
        if team_scope is not None:
            position_query = position_query.filter(
                Q(team_id__in=team_scope)
                | Q(team__isnull=True, function__team_id__in=team_scope),
            )
        positions = list(position_query)
        group_query = GroupAssignment.objects.filter(
            scale=source_scale, scale_section=section,
        ).select_related('team').order_by('id')
        if team_scope is not None:
            group_query = group_query.filter(team_id__in=team_scope)
        groups = list(group_query)
        department_assignments = []
        if team_scope is None:
            department_assignments = list(
                DepartmentAssignment.objects.filter(
                    scale=source_scale,
                    scale_section=section,
                    department__isnull=False,
                ).select_related('department'),
            )
        if positions or groups or department_assignments:
            rows.append({
                'section': section,
                'department': department,
                'positions': positions,
                'groups': groups,
                'department_assignments': department_assignments,
            })
    return rows


def _source_has_content(
    source_activity, source_scale, scope, can_manage_roles,
):
    rows = _load_scope_sections(source_activity, source_scale, scope)
    if any(
        row['positions'] or row['groups'] or row['department_assignments']
        for row in rows
    ):
        return True
    return bool(
        can_manage_roles
        and source_activity.service_roles.exists()
    )


def _latest_previous(target_activity, actor, scope, can_manage_roles):
    for candidate in _previous_activities(target_activity):
        if _source_has_content(
            candidate, candidate.scale, scope, can_manage_roles,
        ):
            return candidate
    return None


# --------------------------------------------------------------------------- #
# Estado do destino e conflitos
# --------------------------------------------------------------------------- #
def _destination_snapshot(target_activity):
    target_scale = Scale.objects.filter(activity=target_activity).first()
    sections = {}
    if target_scale is not None:
        sections = {
            section.department_id: section
            for section in target_scale.sections.all()
        }
    positions = list(
        ActivityPosition.objects.filter(activity=target_activity).values_list(
            'department_id', 'team_id', 'function_id',
        )
    )
    team_units = {
        (department_id, team_id)
        for department_id, team_id, _function_id in positions
        if team_id
    }
    unassigned = {
        department_id
        for department_id, team_id, _function_id in positions
        if team_id is None
    }
    function_positions = {
        (department_id, function_id)
        for department_id, _team_id, function_id in positions
        if function_id
    }
    department_assignments = set()
    if target_scale is not None:
        team_units.update(
            GroupAssignment.objects.filter(
                scale=target_scale, team__isnull=False,
            ).values_list('scale_section__department_id', 'team_id'),
        )
        department_assignments = set(
            DepartmentAssignment.objects.filter(
                scale=target_scale, department__isnull=False,
            ).values_list('scale_section__department_id', flat=True),
        )
    active_participations = Participation.objects.filter(
        scale__activity=target_activity,
        status__in=ACTIVE_PARTICIPATION_STATUSES,
        collaborator__isnull=False,
    ).select_related('collaborator')
    people_collaborators = set()
    people_members = set()
    for participation in active_participations:
        people_collaborators.add(participation.collaborator_id)
        if participation.collaborator.member_id:
            people_members.add(participation.collaborator.member_id)
    return {
        'scale': target_scale,
        'sections': sections,
        'team_units': team_units,
        'unassigned': unassigned,
        'department_assignments': department_assignments,
        'function_positions': function_positions,
        'roles': set(
            target_activity.service_roles.values_list('name', flat=True),
        ),
        'people_collaborators': people_collaborators,
        'people_members': people_members,
    }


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


def _external_conflicts(target_activity, rows):
    if target_activity.start_time is None or target_activity.end_time is None:
        return set(), set()
    collaborator_ids = set()
    member_ids = set()
    for row in rows:
        for position in row['positions']:
            for participation in position.participations.all():
                if participation.status not in ACTIVE_PARTICIPATION_STATUSES:
                    continue
                collaborator = participation.collaborator
                if collaborator is None:
                    continue
                if (
                    collaborator.is_active
                    and collaborator.department_id == row['department'].id
                ):
                    collaborator_ids.add(collaborator.id)
                    if collaborator.member_id:
                        member_ids.add(collaborator.member_id)
    if not collaborator_ids and not member_ids:
        return set(), set()
    identity = Q(pk__in=[])
    if collaborator_ids:
        identity |= Q(collaborator_id__in=collaborator_ids)
    if member_ids:
        identity |= Q(collaborator__member_id__in=member_ids)
    conflicting_rows = Participation.objects.filter(
        identity,
        scale__activity__church=target_activity.church,
        scale__activity__occurrence_date=target_activity.occurrence_date,
        scale__activity__status=Activity.Status.ACTIVE,
        status__in=ACTIVE_PARTICIPATION_STATUSES,
    ).exclude(
        scale__activity_id=target_activity.id,
    ).select_related('scale__activity', 'collaborator')
    conflict_collaborators = set()
    conflict_members = set()
    for participation in conflicting_rows:
        other = participation.scale.activity
        if not _times_overlap(target_activity, other):
            continue
        conflict_collaborators.add(participation.collaborator_id)
        if participation.collaborator and participation.collaborator.member_id:
            conflict_members.add(participation.collaborator.member_id)
    return conflict_collaborators, conflict_members


def _collaborator_name(collaborator):
    if collaborator is None:
        return ''
    if collaborator.member_id:
        return collaborator.member.name
    return collaborator.manual_name


# --------------------------------------------------------------------------- #
# Avaliação da origem (itens, “já está na escala” e pulados)
# --------------------------------------------------------------------------- #
def _skip_entry(skip_type, name, detail, reason_code, department_id=None):
    return {
        'type': skip_type,
        'name': name,
        'detail': detail,
        'reason_code': reason_code,
        'department': department_id,
    }


def _unit_label(unit):
    if unit['kind'] == 'team':
        return unit['name']
    if unit['kind'] == 'department_assignment':
        return 'Departamento responsável'
    return 'Sem grupo'


def _evaluate_source(
    source_activity, source_scale, target_activity, actor, scope,
    include_people,
):
    rows = _load_scope_sections(source_activity, source_scale, scope)
    dest = _destination_snapshot(target_activity)
    conflict_collaborators, conflict_members = _external_conflicts(
        target_activity, rows,
    )
    seen_collaborators = set()
    seen_members = set()
    units = []
    units_by_key = {}
    dept_extra_skips = {}

    def ensure_unit(row, kind, team=None, team_id=None):
        key = (
            f'team:{team_id}' if kind == 'team'
            else f'{kind}:{row["department"].id}'
        )
        if key in units_by_key:
            return units_by_key[key]
        name = team.name if team is not None else ''
        unit = {
            'key': key,
            'department': row['department'],
            'section': row['section'],
            'kind': kind,
            'team': team,
            'team_id': team_id,
            'name': name,
            'already_present': False,
            'positions': [],
            'group_assignment': None,
            'department_assignment': None,
            'skips': [],
        }
        units.append(unit)
        units_by_key[key] = unit
        return unit

    def add_skip(target_list, entry):
        target_list.append(entry)

    for row in rows:
        department = row['department']
        dept_extra_skips.setdefault(department.id, [])
        for position in row['positions']:
            if position.team_id:
                unit = ensure_unit(
                    row, 'team', team=position.team, team_id=position.team_id,
                )
            else:
                unit = ensure_unit(row, 'unassigned')
            function = position.function
            if function is None or not function.is_active:
                name = (
                    function.name if function is not None
                    else (position.function_name or 'Função')
                )
                add_skip(unit['skips'], _skip_entry(
                    'function_missing',
                    name,
                    'a função não existe mais no departamento',
                    'function_missing',
                    department.id,
                ))
                continue
            if (department.id, function.id) in dest['function_positions']:
                add_skip(unit['skips'], _skip_entry(
                    'already_present',
                    function.name,
                    'já está na escala',
                    'already_present',
                    department.id,
                ))
                continue
            eligible_people = []
            if include_people:
                participations = sorted(
                    position.participations.all(), key=lambda row: row.id,
                )
                for participation in participations:
                    if participation.status not in ACTIVE_PARTICIPATION_STATUSES:
                        continue
                    collaborator = participation.collaborator
                    if collaborator is None:
                        add_skip(unit['skips'], _skip_entry(
                            'person_inactive',
                            participation.collaborator_name or 'Pessoa',
                            'removida do departamento',
                            'removed',
                            department.id,
                        ))
                        continue
                    name = _collaborator_name(collaborator)
                    if (
                        not collaborator.is_active
                        or collaborator.department_id != department.id
                    ):
                        add_skip(unit['skips'], _skip_entry(
                            'person_inactive',
                            name,
                            'inativa no departamento',
                            'inactive',
                            department.id,
                        ))
                        continue
                    already_in_target = (
                        collaborator.id in dest['people_collaborators']
                        or (
                            collaborator.member_id
                            and collaborator.member_id
                            in dest['people_members']
                        )
                        or collaborator.id in seen_collaborators
                        or (
                            collaborator.member_id
                            and collaborator.member_id in seen_members
                        )
                    )
                    if already_in_target:
                        add_skip(unit['skips'], _skip_entry(
                            'person_conflict',
                            name,
                            'já está escalada nesta atividade',
                            'already_in_target',
                            department.id,
                        ))
                        continue
                    member_conflict = (
                        collaborator.id in conflict_collaborators
                        or (
                            collaborator.member_id
                            and collaborator.member_id in conflict_members
                        )
                    )
                    if member_conflict:
                        add_skip(unit['skips'], _skip_entry(
                            'person_conflict',
                            name,
                            'já escalada em outra atividade no mesmo horário',
                            'time_conflict',
                            department.id,
                        ))
                        continue
                    eligible_people.append(collaborator)
                    seen_collaborators.add(collaborator.id)
                    if collaborator.member_id:
                        seen_members.add(collaborator.member_id)
            unit['positions'].append({
                'source': position,
                'function': function,
                'function_name': function.name,
                'required_count': position.required_count,
                'notes': position.notes,
                'sort_order': position.sort_order,
                'people': eligible_people,
                'people_names': [
                    _collaborator_name(person) for person in eligible_people
                ],
            })

        for assignment in row['groups']:
            team = assignment.team
            if team is None or not team.is_active:
                name = (
                    team.name if team is not None
                    else (assignment.team_name or 'Grupo')
                )
                detail = (
                    'o grupo está inativo' if team is not None
                    else 'o grupo não existe mais'
                )
                code = (
                    'group_inactive' if team is not None else 'group_removed'
                )
                entry = _skip_entry(
                    'group_inactive', name, detail, code, department.id,
                )
                if assignment.team_id:
                    unit = ensure_unit(
                        row, 'team', team=team, team_id=assignment.team_id,
                    )
                    add_skip(unit['skips'], entry)
                else:
                    add_skip(dept_extra_skips[department.id], entry)
                continue
            unit = ensure_unit(
                row, 'team', team=team, team_id=team.id,
            )
            unit['group_assignment'] = assignment

        for assignment in row['department_assignments']:
            department_target = assignment.department
            if (
                department_target is None
                or department_target.deleted_at is not None
            ):
                add_skip(dept_extra_skips[department.id], _skip_entry(
                    'department_inactive',
                    assignment.department_name or 'Departamento',
                    'o departamento não existe mais',
                    'department_inactive',
                    department.id,
                ))
                continue
            unit = ensure_unit(row, 'department_assignment')
            unit['department_assignment'] = assignment

    for unit in units:
        department = unit['department']
        if unit['kind'] == 'team':
            unit['already_present'] = (
                department.id, unit['team_id'],
            ) in dest['team_units']
        elif unit['kind'] == 'unassigned':
            unit['already_present'] = department.id in dest['unassigned']
        else:
            unit['already_present'] = (
                department.id in dest['department_assignments']
            )

    can_manage_roles = can_edit_activity_service_roles(
        actor, target_activity,
    )
    service_roles = []
    service_role_skips = []
    if can_manage_roles:
        for role in source_activity.service_roles.select_related(
            'member', 'team', 'department', 'assigned_member',
        ).prefetch_related('people__member').order_by('sort_order', 'id'):
            row = _service_role_row(role, dest['roles'])
            if not row['available']:
                service_role_skips.append(_skip_entry(
                    'service_role_unavailable',
                    role.name,
                    row['unavailable_detail'],
                    'service_role_unavailable',
                ))
            elif not include_people and row['people_only']:
                service_role_skips.append(_skip_entry(
                    'service_role_people_only',
                    role.name,
                    'a função de culto depende de pessoas',
                    'people_only',
                ))
            service_roles.append(row)
    return {
        'rows': rows,
        'units': units,
        'dept_extra_skips': dept_extra_skips,
        'service_roles': service_roles,
        'service_role_skips': service_role_skips,
        'can_manage_service_roles': can_manage_roles,
    }


def _service_role_row(role, existing_names):
    target_type = service_role_target_type(role)
    unavailable_detail = ''
    if target_type == 'TEAM':
        team = role.team
        target_label = team.name if team is not None else role.team_name
    elif target_type == 'DEPARTMENT':
        department = role.department
        target_label = department.name if department is not None else ''
        if department is None or department.deleted_at is not None:
            unavailable_detail = (
                'o departamento da função de culto não existe mais'
            )
    else:
        names = role_person_names(role)
        target_label = ', '.join(names)
        if not service_role_has_responsible(role):
            unavailable_detail = (
                'a função de culto não tem alvo nem responsável'
            )
    people_only = target_type in ('MEMBER', 'MANUAL')
    available = not unavailable_detail
    return {
        'role': role,
        'name': role.name,
        'already_present': role.name in existing_names,
        'target_type': target_type,
        'target_label': target_label,
        'notes': role.notes,
        'people_only': people_only,
        'available': available,
        'unavailable_detail': unavailable_detail,
    }


# --------------------------------------------------------------------------- #
# Prévia e candidatas
# --------------------------------------------------------------------------- #
def _unit_is_copyable(unit):
    if unit['already_present']:
        return False
    if unit['positions']:
        return True
    if (
        unit['group_assignment'] is not None
        and unit['group_assignment'].team_id
        and unit['group_assignment'].team is not None
        and unit['group_assignment'].team.is_active
    ):
        return True
    assignment = unit['department_assignment']
    if (
        assignment is not None
        and assignment.department_id
        and assignment.department is not None
        and assignment.department.deleted_at is None
    ):
        return True
    return False


def _preview_counts(unit):
    positions = unit['positions']
    people_count = sum(len(position['people']) for position in positions)
    return len(positions), people_count


def _preview_departments(evaluation):
    departments = OrderedDict()
    for unit in evaluation['units']:
        department = unit['department']
        if department.id not in departments:
            departments[department.id] = {
                'id': department.id,
                'name': department.name,
                'color': department.color,
                'items': [],
                'positions_count': 0,
                'people_count': 0,
            }
        copyable = _unit_is_copyable(unit)
        if not unit['already_present'] and not copyable:
            continue
        positions_count, people_count = (
            _preview_counts(unit) if copyable else (0, 0)
        )
        entry = departments[department.id]
        entry['items'].append({
            'kind': unit['kind'],
            'team': unit['team_id'],
            'name': unit['name'],
            'already_present': unit['already_present'],
            'positions_count': positions_count,
            'people_count': people_count,
            'has_group_assignment': unit['group_assignment'] is not None,
            'positions': [
                {
                    'function': position['function'].id,
                    'function_name': position['function_name'],
                    'required_count': position['required_count'],
                    'people': position['people_names'],
                }
                for position in ([] if unit['already_present'] else unit[
                    'positions'
                ])
            ],
        })
        entry['positions_count'] += positions_count
        entry['people_count'] += people_count
    return [row for row in departments.values() if row['items']]


def _preview_skipped(evaluation):
    skipped = []
    for unit in evaluation['units']:
        if unit['already_present']:
            continue
        skipped.extend(unit['skips'])
    for entries in evaluation['dept_extra_skips'].values():
        skipped.extend(entries)
    skipped.extend(evaluation['service_role_skips'])
    return _dedupe_skips(skipped)


def _dedupe_skips(entries):
    seen = set()
    result = []
    for entry in entries:
        key = (
            entry['type'], entry['name'], entry['detail'],
            entry['reason_code'], entry.get('department'),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(entry)
    return result


def _preview_service_roles(evaluation):
    return [
        {
            'name': row['name'],
            'already_present': row['already_present'],
            'target_type': row['target_type'],
            'target_label': row['target_label'],
            'notes': row['notes'],
            'people_only': row['people_only'],
            'available': row['available'],
        }
        for row in evaluation['service_roles']
    ]


def _preview_has_copyable(evaluation, include_people):
    if any(_unit_is_copyable(unit) for unit in evaluation['units']):
        return True
    for row in evaluation['service_roles']:
        if (
            row['available']
            and not row['already_present']
            and (include_people or not row['people_only'])
        ):
            return True
    return False


def copy_preview(
    target_activity, actor, source_ref=None, include_people=True,
    request=None,
):
    _validate_destination(target_activity)
    scope = _resolve_scope(actor, target_activity)
    can_manage_roles = can_edit_activity_service_roles(
        actor, target_activity,
    )
    previous = _latest_previous(
        target_activity, actor, scope, can_manage_roles,
    )
    if source_ref in (None, '', 'latest'):
        source = previous
        if source is None:
            return {
                'code': 'no_previous_scale',
                'has_previous': False,
                'previous': None,
                'source': None,
                'can_manage_service_roles': can_manage_roles,
                'departments': [],
                'service_roles': [],
                'skipped': [],
                'has_copyable': False,
            }
    else:
        source = _resolve_source(target_activity, source_ref)
    source_scale = _source_scale_for(source, target_activity)
    evaluation = _evaluate_source(
        source, source_scale, target_activity, actor, scope, include_people,
    )
    if not evaluation['units'] and not evaluation['service_roles']:
        raise ScopeDenied()
    return {
        'code': '',
        'has_previous': previous is not None,
        'previous': _activity_info(previous),
        'source': _activity_info(source),
        'can_manage_service_roles': evaluation['can_manage_service_roles'],
        'departments': _preview_departments(evaluation),
        'service_roles': _preview_service_roles(evaluation),
        'skipped': _preview_skipped(evaluation),
        'has_copyable': _preview_has_copyable(evaluation, include_people),
    }


def _scope_totals(source_activity, source_scale, scope):
    rows = _load_scope_sections(source_activity, source_scale, scope)
    positions = 0
    people = 0
    for row in rows:
        for position in row['positions']:
            if position.function_id is None or not position.function.is_active:
                continue
            positions += 1
            for participation in position.participations.all():
                if participation.status not in ACTIVE_PARTICIPATION_STATUSES:
                    continue
                collaborator = participation.collaborator
                if (
                    collaborator is not None
                    and collaborator.is_active
                    and collaborator.department_id == row['department'].id
                ):
                    people += 1
    return positions, people


def copy_candidates(target_activity, actor, month=None):
    _validate_destination(target_activity)
    scope = _resolve_scope(actor, target_activity)
    can_manage_roles = can_edit_activity_service_roles(
        actor, target_activity,
    )
    latest = _latest_previous(
        target_activity, actor, scope, can_manage_roles,
    )
    results = []
    for activity in _previous_activities(target_activity):
        if month and activity.occurrence_date.strftime('%Y-%m') != month:
            continue
        if not _source_has_content(
            activity, activity.scale, scope, can_manage_roles,
        ):
            continue
        positions, people = _scope_totals(
            activity, activity.scale, scope,
        )
        results.append({
            'id': activity.id,
            'title': activity.title,
            'date': activity.occurrence_date.isoformat(),
            'start_time': (
                activity.start_time.strftime('%H:%M')
                if activity.start_time else None
            ),
            'positions': positions,
            'people': people,
            'is_latest': latest is not None and activity.id == latest.id,
        })
    return {
        'month': month,
        'latest_id': latest.id if latest is not None else None,
        'results': results,
    }


# --------------------------------------------------------------------------- #
# Seleção e cópia
# --------------------------------------------------------------------------- #
def _validate_selection_ids(selection, target_activity, scope, can_roles):
    team_ids = list(selection.get('team_ids') or [])
    unassigned_ids = list(selection.get('unassigned_department_ids') or [])
    assignment_ids = list(selection.get('department_assignment_ids') or [])
    role_names = list(selection.get('service_role_names') or [])
    for team_id in team_ids:
        team = Team.objects.filter(
            pk=team_id,
            department__church=target_activity.church,
            department__deleted_at__isnull=True,
        ).select_related('department').first()
        if team is None or team.department_id not in scope:
            raise ScopeDenied()
        managed = scope[team.department_id]
        if managed is not None and team.id not in managed:
            raise ScopeDenied()
    for department_id in unassigned_ids:
        if department_id not in scope:
            raise ScopeDenied()
        department = Department.objects.filter(
            pk=department_id,
            church=target_activity.church,
            deleted_at__isnull=True,
        ).exists()
        if not department:
            raise ScopeDenied()
    for department_id in assignment_ids:
        if department_id not in scope or scope[department_id] is not None:
            raise ScopeDenied()
        department = Department.objects.filter(
            pk=department_id,
            church=target_activity.church,
            deleted_at__isnull=True,
        ).exists()
        if not department:
            raise ScopeDenied()
    if role_names and not can_roles:
        raise ScopeDenied()
    return {
        'team_ids': set(team_ids),
        'unassigned_ids': set(unassigned_ids),
        'assignment_ids': set(assignment_ids),
        'role_names': set(role_names),
    }


def _selection_keys(validated):
    keys = {f'team:{team_id}' for team_id in validated['team_ids']}
    keys.update(
        f'unassigned:{department_id}'
        for department_id in validated['unassigned_ids']
    )
    keys.update(
        f'department_assignment:{department_id}'
        for department_id in validated['assignment_ids']
    )
    return keys


def _role_action(target_activity, row, include_people):
    role = row['role']
    has_structure = bool(
        role.team_id or role.team_name or role.department_id
    )
    entries = role_people_entries(role) if include_people else []
    fields = {
        'activity': target_activity,
        'name': role.name,
        'sort_order': role.sort_order,
        'notes': role.notes,
        'in_worship_order': role.in_worship_order,
        'team': role.team,
        'team_name': role.team_name,
        'department': role.department,
        'member': None,
        'manual_name': '',
        'assigned_member': None,
        'assigned_manual_name': '',
        '_people': entries,
    }
    first = entries[0] if entries else None
    if first is not None:
        member = first.get('member')
        manual_name = (first.get('manual_name') or '').strip()
        if has_structure:
            if member is not None:
                fields['assigned_member'] = member
            else:
                fields['assigned_manual_name'] = manual_name
        elif member is not None:
            fields['member'] = member
        else:
            fields['manual_name'] = manual_name
    return fields


def _build_copy_plan(
    evaluation, selection, include_people, scope, can_roles,
    target_activity,
):
    validated = None
    if selection is not None:
        validated = _validate_selection_ids(
            selection, target_activity, scope, can_roles,
        )
    units = evaluation['units']
    if validated is None:
        selected_keys = {
            unit['key'] for unit in units if not unit['already_present']
        }
        selected_role_names = {
            row['name']
            for row in evaluation['service_roles']
            if row['available'] and not row['already_present']
        }
        explicit = False
    else:
        selected_keys = _selection_keys(validated)
        selected_role_names = validated['role_names']
        explicit = True

    skipped = []
    unit_actions = []
    dept_extra_selected = set()
    for unit in units:
        if unit['key'] not in selected_keys:
            continue
        department = unit['department']
        if unit['already_present']:
            if explicit:
                skipped.append(_skip_entry(
                    'already_present',
                    _unit_label(unit),
                    'já está na escala',
                    'already_present',
                    department.id,
                ))
            continue
        copyable = _unit_is_copyable(unit)
        if not copyable:
            skipped.extend(unit['skips'])
            if department.id not in dept_extra_selected:
                dept_extra_selected.add(department.id)
                skipped.extend(
                    evaluation['dept_extra_skips'].get(department.id, []),
                )
            continue
        skipped.extend(unit['skips'])
        if department.id not in dept_extra_selected:
            dept_extra_selected.add(department.id)
            skipped.extend(
                evaluation['dept_extra_skips'].get(department.id, []),
            )
        group_assignment = None
        if unit['group_assignment'] is not None:
            candidate = unit['group_assignment']
            if (
                candidate.team_id and candidate.team is not None
                and candidate.team.is_active
            ):
                group_assignment = candidate
        department_assignment = None
        if unit['department_assignment'] is not None:
            candidate = unit['department_assignment']
            if (
                candidate.department_id and candidate.department is not None
                and candidate.department.deleted_at is None
            ):
                department_assignment = candidate
        unit_actions.append({
            'department': department,
            'section': unit['section'],
            'positions': unit['positions'] if include_people else [
                {**position, 'people': [], 'people_names': []}
                for position in unit['positions']
            ],
            'group_assignment': group_assignment,
            'department_assignment': department_assignment,
        })

    role_actions = []
    roles_by_name = {
        row['name']: row for row in evaluation['service_roles']
    }
    for name in selected_role_names:
        row = roles_by_name.get(name)
        if row is None:
            continue
        if row['already_present']:
            if explicit:
                skipped.append(_skip_entry(
                    'already_present', name, 'já está na escala',
                    'already_present',
                ))
            continue
        if not row['available']:
            skipped.append(_skip_entry(
                'service_role_unavailable', name,
                row['unavailable_detail'], 'service_role_unavailable',
            ))
            continue
        if not include_people and row['people_only']:
            skipped.append(_skip_entry(
                'service_role_people_only', name,
                'a função de culto depende de pessoas',
                'people_only',
            ))
            continue
        role_actions.append(row)
    return unit_actions, role_actions, _dedupe_skips(skipped)


def _persist_order(
    source_activity, source_scale, target_activity, target_scale, created,
    existing_order_rows,
):
    source_positions = list(
        ActivityPosition.objects.filter(activity=source_activity).select_related(
            'team',
        )
    )
    source_groups = list(
        GroupAssignment.objects.filter(scale=source_scale).select_related('team')
    )
    source_roles = list(source_activity.service_roles.all())
    source_items = compute_moment_order(
        source_scale,
        positions=source_positions,
        group_assignments=source_groups,
        service_roles=source_roles,
    )
    target_positions = list(
        ActivityPosition.objects.filter(activity=target_activity).select_related(
            'team',
        )
    )
    target_groups = list(
        GroupAssignment.objects.filter(scale=target_scale).select_related('team')
    )
    target_roles = list(target_activity.service_roles.all())
    default_items = compute_moment_order(
        target_scale,
        positions=target_positions,
        group_assignments=target_groups,
        service_roles=target_roles,
        order_rows=None if created else existing_order_rows,
    )
    available_keys = {
        (
            'TEAM', item['team'],
        ) if item['kind'] == ActivityOrderItem.Kind.TEAM else (
            'SERVICE_ROLE', item['service_role'],
        )
        for item in default_items
    }
    target_role_by_name = {role.name: role for role in target_roles}
    source_role_by_id = {role.id: role for role in source_roles}
    name_by_key = {}
    for item in default_items:
        if item['kind'] == ActivityOrderItem.Kind.TEAM:
            name_by_key[('TEAM', item['team'])] = item['name']
        else:
            name_by_key[('SERVICE_ROLE', item['service_role'])] = item['name']
    copied = False
    if created and source_items:
        mapped = []
        valid = True
        for item in source_items:
            if item['kind'] == ActivityOrderItem.Kind.TEAM:
                key = ('TEAM', item['team'])
                if key not in available_keys:
                    valid = False
                    break
                mapped.append({
                    **item,
                    'name': name_by_key.get(key, item['name']),
                })
            else:
                source_role = source_role_by_id.get(item['service_role'])
                target_role = (
                    target_role_by_name.get(source_role.name)
                    if source_role is not None else None
                )
                if target_role is None:
                    valid = False
                    break
                key = ('SERVICE_ROLE', target_role.id)
                if key not in available_keys:
                    valid = False
                    break
                mapped.append({
                    **item,
                    'service_role': target_role.id,
                    'name': name_by_key.get(key, target_role.name),
                })
        if valid:
            persist_order_items(target_scale, mapped)
            copied = True
    if not copied:
        persist_order_items(target_scale, default_items)
    return copied


def copy_scale(
    target_activity, source_activity, actor, request=None,
    include_people=True, selection=None, visible_department_ids=None,
    team_scope=None,
):
    """Reusa a escala de uma atividade anterior acrescentando só o que falta."""
    _validate_destination(target_activity)
    scope = _resolve_scope(actor, target_activity)
    source_scale = _source_scale_for(source_activity, target_activity)
    can_manage_roles = can_edit_activity_service_roles(
        actor, target_activity,
    )
    evaluation = _evaluate_source(
        source_activity, source_scale, target_activity, actor, scope,
        include_people,
    )
    if not evaluation['units'] and not evaluation['service_roles']:
        raise ScopeDenied()
    unit_actions, role_actions, skipped = _build_copy_plan(
        evaluation, selection, include_people, scope, can_manage_roles,
        target_activity,
    )
    if not unit_actions and not role_actions:
        raise NothingToCopy()

    with transaction.atomic():
        existing_scale = Scale.objects.filter(activity=target_activity).first()
        created = existing_scale is None
        existing_order_rows = []
        if created:
            scale = Scale.objects.create(
                activity=target_activity,
                created_by=actor,
                updated_by=actor,
            )
        else:
            scale = existing_scale
            existing_order_rows = list(
                ActivityOrderItem.objects.filter(scale=scale).order_by(
                    'sort_order', 'id',
                )
            )
            if scale.status == Scale.Status.PUBLISHED:
                scale.version += 1
            scale.updated_by = actor
            scale.save()

        applied = {
            'created': created,
            'positions': 0,
            'people': 0,
            'group_assignments': 0,
            'department_assignments': 0,
            'service_roles': 0,
            'order_copied': False,
        }
        sections_by_department = {
            section.department_id: section
            for section in scale.sections.all()
        }
        touched_departments = set()
        for action in unit_actions:
            department = action['department']
            if department.id not in touched_departments:
                ActivityDepartment.objects.get_or_create(
                    activity=target_activity, department=department,
                )
                touched_departments.add(department.id)
            section = sections_by_department.get(department.id)
            if section is None:
                section = ScaleSection.objects.create(
                    scale=scale,
                    department=department,
                    notes=action['section'].notes,
                )
                sections_by_department[department.id] = section
            for position_data in action['positions']:
                source_position = position_data['source']
                position = ActivityPosition.objects.create(
                    activity=target_activity,
                    department=department,
                    function=position_data['function'],
                    team=source_position.team,
                    team_name=source_position.team_name,
                    required_count=source_position.required_count,
                    sort_order=source_position.sort_order,
                    notes=source_position.notes,
                )
                applied['positions'] += 1
                if include_people:
                    for collaborator in position_data['people']:
                        Participation.objects.create(
                            scale=scale,
                            scale_section=section,
                            position=position,
                            collaborator=collaborator,
                            status=Participation.Status.PENDING,
                        )
                        applied['people'] += 1
            if action['group_assignment'] is not None:
                GroupAssignment.objects.create(
                    scale=scale,
                    scale_section=section,
                    team=action['group_assignment'].team,
                    status=GroupAssignment.Status.PENDING,
                )
                applied['group_assignments'] += 1
            if action['department_assignment'] is not None:
                DepartmentAssignment.objects.create(
                    scale=scale,
                    scale_section=section,
                    department=action['department_assignment'].department,
                    status=DepartmentAssignment.Status.PENDING,
                )
                applied['department_assignments'] += 1
        for row in role_actions:
            fields = _role_action(target_activity, row, include_people)
            people = fields.pop('_people', [])
            created_role = ActivityServiceRole.objects.create(**fields)
            replace_role_people(created_role, people)
            applied['service_roles'] += 1
        applied['order_copied'] = _persist_order(
            source_activity,
            source_scale,
            target_activity,
            scale,
            created,
            existing_order_rows,
        )
        pending_service.refresh_pending_acknowledgment(
            target_activity, request=request,
        )

    audit.record_event(
        action=(
            AuditEvent.Action.SCHEDULE_CREATED
            if created else AuditEvent.Action.SCHEDULE_UPDATED
        ),
        actor=actor,
        church=target_activity.church,
        entity_type=AuditEvent.EntityType.SCHEDULE,
        entity_id=scale.id,
        metadata={
            'source': 'copy',
            'source_activity_id': source_activity.id,
            'count': applied['positions'],
            'include_people': bool(include_people),
            'skipped_count': len(skipped),
        },
        request=request,
    )
    payload = build_scale_payload(
        target_activity,
        scale,
        visible_department_ids=visible_department_ids,
        team_scope=team_scope,
        can_manage=True,
        request=request,
    )
    payload['source'] = _activity_info(source_activity)
    payload['applied'] = applied
    payload['skipped'] = skipped
    return payload
