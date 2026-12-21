"""Cálculo derivado de situação, cobertura e atenção da visão mensal.

Nada aqui é persistido: "tudo pronto", vagas abertas e confirmações pendentes
são sempre calculados a partir das atividades, vagas e participações. A regra
central da US1 (FR-005) é que "tudo pronto" só existe quando todas as vagas
exigidas estão preenchidas e, quando o departamento exige confirmação, todas
as confirmações estão resolvidas.

O módulo é tolerante a igrejas sem departamentos, sem escalas e sem
configuração: nesses casos a lista fica vazia ou a atividade sem vagas é
tratada como "nada pendente", nunca como incompleta.
"""
from collections import defaultdict
from datetime import timezone as datetime_timezone

from django.utils import timezone

from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Department,
    GroupAssignment,
    Participation,
    Scale,
)
from scheduling.services.calendar import month_range, sync_month

STATUS_LABELS = {
    'READY': 'Tudo pronto',
    'OPEN_SLOTS': 'Faltam pessoas',
    'PENDING_CONFIRMATION': 'Aguardando confirmação',
    'NO_SCALE': 'Não precisa de escala',
    'CANCELLED': 'Cancelada',
}

PARTICIPATION_STATUS_LABELS = {
    Participation.Status.PENDING: 'Aguardando confirmação',
    Participation.Status.CONFIRMED: 'Confirmada',
    Participation.Status.DECLINED: 'Não poderá ir',
    Participation.Status.ABSENCE_NOTICED: 'Ausência avisada',
    Participation.Status.SUBSTITUTED: 'Substituída',
}

# Somente pessoas atribuídas e ainda não afastadas ocupam a vaga. PENDING
# aguarda confirmação; CONFIRMED já respondeu. Ausência avisada, recusa e
# substituição liberam a vaga para a coordenação.
ACTIVE_PARTICIPATION_STATUSES = frozenset({
    Participation.Status.PENDING,
    Participation.Status.CONFIRMED,
})

READY = 'READY'
OPEN_SLOTS = 'OPEN_SLOTS'
PENDING_CONFIRMATION = 'PENDING_CONFIRMATION'
NO_SCALE = 'NO_SCALE'
CANCELLED = 'CANCELLED'

ATTENTION_STATUSES = frozenset({OPEN_SLOTS, PENDING_CONFIRMATION})

# Estado de uma posição (função) na atividade. É a leitura principal da
# interface e do material exportado: "vaga aberta", "escalada" (pessoa
# definida em departamento que não exige confirmação), "aguardando
# confirmação" ou "confirmada". As quantidades continuam no cálculo interno.
POSITION_OPEN = 'OPEN'
POSITION_ASSIGNED = 'ASSIGNED'
POSITION_PENDING = 'PENDING'
POSITION_CONFIRMED = 'CONFIRMED'
POSITION_STATE_LABELS = {
    POSITION_OPEN: 'vaga aberta',
    POSITION_ASSIGNED: 'escalada',
    POSITION_PENDING: 'aguardando confirmação',
    POSITION_CONFIRMED: 'confirmada',
}
# Rótulo de atenção/export quando a posição tem gente mas ainda falta vaga.
# Na interface, a falta é mostrada por placeholders de "Vaga aberta".
POSITION_OPEN_PARTIAL_LABEL = 'vaga em aberto'

# Estado exibível de um grupo escalado como unidade. O grupo é masculino
# ("confirmado") e não tem pessoas nominais nem quantidade.
GROUP_STATE_LABELS = {
    POSITION_CONFIRMED: 'confirmado',
    POSITION_ASSIGNED: 'escalado',
    POSITION_PENDING: 'aguardando confirmação',
    POSITION_OPEN: 'ausência avisada',
}


def group_assignment_state(status, confirmation_required):
    """Estado do grupo-unidade; ausência avisada o deixa em aberto."""
    if status == GroupAssignment.Status.CONFIRMED:
        return POSITION_CONFIRMED
    if status == GroupAssignment.Status.PENDING:
        return (
            POSITION_PENDING if confirmation_required
            else POSITION_ASSIGNED
        )
    return POSITION_OPEN


def position_person_state(status, confirmation_required):
    """Estado exibível de uma pessoa na posição, sem inventar confirmação."""
    if status == Participation.Status.CONFIRMED:
        return POSITION_CONFIRMED
    if status == Participation.Status.PENDING:
        return (
            POSITION_PENDING if confirmation_required
            else POSITION_ASSIGNED
        )
    return ''


def position_state(required_count, active_entries, confirmation_required):
    """Estado agregado da posição a partir das pessoas ativas na vaga."""
    if len(active_entries) < required_count:
        return POSITION_OPEN
    person_states = {
        position_person_state(entry.status, confirmation_required)
        for entry in active_entries
    }
    if POSITION_PENDING in person_states:
        return POSITION_PENDING
    if POSITION_ASSIGNED in person_states:
        return POSITION_ASSIGNED
    return POSITION_CONFIRMED


def iso_utc(value):
    """ISO-8601 em UTC com sufixo `Z` (mesmo formato do contrato)."""
    if value is None:
        return None
    if timezone.is_naive(value):
        value = value.replace(tzinfo=datetime_timezone.utc)
    return (
        value.astimezone(datetime_timezone.utc)
        .isoformat()
        .replace('+00:00', 'Z')
    )


def person_label(collaborator):
    """Nome exibível de um colaborador, sem telefone nem outro contato."""
    if collaborator is None:
        return ''
    if collaborator.member_id:
        return collaborator.member.name
    return collaborator.manual_name


def service_role_label(service_role):
    """Pessoa, equipe ou departamento que exerce uma função de culto.

    No modo departamento, a pessoa assignada para estar à frente é opcional e
    aparece entre parênteses para não esconder que a unidade é o departamento.
    """
    if service_role.department_id:
        label = f'Departamento · {service_role.department.name}'
        if service_role.assigned_member_id:
            label += f' ({service_role.assigned_member.name})'
        return label
    if service_role.member_id:
        return service_role.member.name
    if service_role.team_id:
        return service_role.team.name
    if service_role.team_name:
        return service_role.team_name
    return service_role.manual_name


def service_role_target_type(service_role):
    if service_role.member_id:
        return 'MEMBER'
    if service_role.team_id or service_role.team_name:
        return 'TEAM'
    if service_role.department_id:
        return 'DEPARTMENT'
    return 'MANUAL'


def service_role_has_responsible(service_role):
    """Função de culto com pessoa, grupo, departamento ou nome responsável.

    Grupo e departamento são responsáveis válidos (escala por unidade); a
    função só fica pendente quando nenhum alvo foi definido.
    """
    return bool(
        service_role.member_id
        or service_role.team_id
        or service_role.team_name
        or service_role.department_id
        or (service_role.manual_name or '').strip()
    )


def photo_url_for(collaborator, request=None):
    """Foto do membro para o detalhe interno; iniciais ficam no frontend.

    Cadastro manual ou membro sem foto retornam None. A URL é absolutizada
    quando há request para funcionar também no armazenamento local de dev.
    """
    if collaborator is None or not collaborator.member_id:
        return None
    member = collaborator.member
    if not member.photo:
        return None
    try:
        url = member.photo.url
    except Exception:  # noqa: BLE001 - storage indisponível
        return None
    if url.startswith(('http://', 'https://', 'data:')):
        return url
    if not url.startswith('/'):
        url = '/' + url
    if request is not None:
        return request.build_absolute_uri(url)
    return url


def _person_row(entry, confirmation_required, request=None, user=None):
    display_state = position_person_state(
        entry.status, confirmation_required,
    )
    can_update_status = False
    if user is not None and getattr(user, 'is_authenticated', False):
        from scheduling.permissions import can_manage_participation
        can_update_status = can_manage_participation(user, entry)
    person_name = (
        person_label(entry.collaborator)
        if entry.collaborator_id
        else (entry.collaborator_name or 'Pessoa removida')
    )
    return {
        'participation': entry.id,
        'name': person_name,
        'photo_url': photo_url_for(
            entry.collaborator if entry.collaborator_id else None,
            request,
        ),
        'status': entry.status,
        'status_label': PARTICIPATION_STATUS_LABELS[entry.status],
        'display_state': display_state,
        'display_state_label': POSITION_STATE_LABELS.get(display_state, ''),
        'source': entry.source,
        'can_update_status': can_update_status,
    }


def _group_assignment_row(
    assignment, confirmation_required, request=None, user=None,
):
    state = group_assignment_state(assignment.status, confirmation_required)
    can_update_status = False
    if user is not None and getattr(user, 'is_authenticated', False):
        from scheduling.permissions import can_manage_group_assignment
        can_update_status = can_manage_group_assignment(user, assignment)
    return {
        'id': assignment.id,
        'team': assignment.team_id,
        'team_name': (
            assignment.team.name if assignment.team_id
            else assignment.team_name
        ),
        'status': assignment.status,
        'status_label': assignment.get_status_display(),
        'state': state,
        'state_label': GROUP_STATE_LABELS[state],
        'source': assignment.source,
        'can_update_status': can_update_status,
    }


def _group_assignment_attention(department_name, rows):
    attention = []
    for row in rows:
        label = f'Grupo {row["team_name"]}'
        if row['state'] == POSITION_OPEN:
            attention.append(
                f'{department_name}: {label} — ausência avisada.',
            )
        elif row['state'] == POSITION_PENDING:
            attention.append(
                f'{department_name}: {label} — aguardando confirmação.',
            )
    return attention


def _position_label(position):
    if position['team']:
        return f'{position["function"]} ({position["team"]})'
    return position['function']


def _position_attention(department_name, position_rows):
    """Pendências por posição, sem contagens de cobertura.

    A ausência avisada entra como causa da vaga aberta, sem expor motivo nem
    transformar a linha em uma segunda pendência.
    """
    attention = []
    for position in position_rows:
        label = _position_label(position)
        if position['state'] == POSITION_OPEN:
            has_absence = any(
                person['status'] == Participation.Status.ABSENCE_NOTICED
                for person in position['people']
            )
            suffix = ' (ausência avisada)' if has_absence else ''
            gap = (
                POSITION_OPEN_PARTIAL_LABEL
                if position['filled'] > 0
                else POSITION_STATE_LABELS[POSITION_OPEN]
            )
            attention.append(
                f'{department_name}: {label} — {gap}{suffix}.',
            )
        elif position['state'] == POSITION_PENDING:
            attention.append(
                f'{department_name}: {label} — aguardando confirmação.',
            )
    return attention


def _participations_by_position(participations):
    grouped = defaultdict(list)
    for participation in participations:
        grouped[participation.position_id].append(participation)
    return grouped


def _department_row(
    department, positions, participations_by_position,
    group_assignments=(), request=None,
):
    """Situação e cobertura de um departamento em uma atividade."""
    user = getattr(request, 'user', None) if request is not None else None
    required = 0
    filled = 0
    confirmed = 0
    pending = 0
    position_rows = []

    for position in positions:
        required += position.required_count
        entries = participations_by_position.get(position.id, [])
        assigned = [
            entry for entry in entries
            if entry.status in ACTIVE_PARTICIPATION_STATUSES
        ]
        filled_here = min(len(assigned), position.required_count)
        confirmed_here = min(
            sum(1 for entry in assigned
                if entry.status == Participation.Status.CONFIRMED),
            position.required_count,
        )
        pending_here = min(
            sum(1 for entry in assigned
                if entry.status == Participation.Status.PENDING),
            position.required_count,
        )
        filled += filled_here
        confirmed += confirmed_here
        if department.confirmation_required:
            pending += pending_here

        state = position_state(
            position.required_count, assigned,
            department.confirmation_required,
        )
        position_rows.append({
            'id': position.id,
            'function': (
                position.function.name
                if position.function_id else position.function_name
            ),
            'team': (
                position.team.name if position.team_id
                else position.team_name
            ),
            'required': position.required_count,
            'filled': filled_here,
            'confirmed': confirmed_here,
            'state': state,
            'state_label': POSITION_STATE_LABELS[state],
            'people': [
                _person_row(
                    entry, department.confirmation_required,
                    request=request, user=user,
                )
                for entry in entries
            ],
        })

    group_assignment_rows = []
    for assignment in group_assignments:
        # Cada grupo-unidade conta como uma unidade interna para o status
        # derivado; a interface e o export não exibem contadores.
        required += 1
        if assignment.status in (
            GroupAssignment.Status.PENDING,
            GroupAssignment.Status.CONFIRMED,
        ):
            filled += 1
        if assignment.status == GroupAssignment.Status.CONFIRMED:
            confirmed += 1
        if (
            department.confirmation_required
            and assignment.status == GroupAssignment.Status.PENDING
        ):
            pending += 1
        group_assignment_rows.append(_group_assignment_row(
            assignment, department.confirmation_required,
            request=request, user=user,
        ))

    if required > filled:
        status = OPEN_SLOTS
    elif pending > 0:
        status = PENDING_CONFIRMATION
    else:
        status = READY

    attention = (
        _position_attention(department.name, position_rows)
        + _group_assignment_attention(
            department.name, group_assignment_rows,
        )
    )

    attention_details = [
        message[len(department.name) + 2:]
        if message.startswith(f'{department.name}: ') else message
        for message in attention
    ]

    return {
        'id': department.id,
        'name': department.name,
        'required': required,
        'filled': filled,
        'confirmed': confirmed,
        'pending_confirmation': pending,
        'status': status,
        'status_label': STATUS_LABELS[status],
        'attention': attention,
        'attention_details': attention_details,
        'positions': position_rows,
        'group_assignments': group_assignment_rows,
    }


def _load_context(activities):
    """Carrega escalas, vagas, participações e funções de culto em lote."""
    activities = list(activities)
    activity_ids = [activity.id for activity in activities]
    scales = {
        scale.activity_id: scale
        for scale in Scale.objects.filter(activity_id__in=activity_ids)
    }
    scale_ids = [scale.id for scale in scales.values()]
    participations = Participation.objects.filter(
        scale_id__in=scale_ids,
    ).select_related(
        'collaborator__member',
        'position__function',
        'position__department',
        'position__team',
        'scale_section__department',
    ).order_by('id')
    positions = ActivityPosition.objects.filter(
        activity_id__in=activity_ids,
    ).select_related('department', 'function', 'team').order_by(
        'sort_order', 'id',
    )
    required_departments = ActivityDepartment.objects.filter(
        activity_id__in=activity_ids,
    ).select_related('department')
    service_roles = ActivityServiceRole.objects.filter(
        activity_id__in=activity_ids,
    ).select_related('member', 'team').order_by('sort_order', 'id')
    group_assignments = GroupAssignment.objects.filter(
        scale_id__in=scale_ids,
    ).select_related(
        'team', 'scale_section__department', 'scale__activity',
    ).order_by('id')

    positions_by_activity = defaultdict(list)
    for position in positions:
        positions_by_activity[position.activity_id].append(position)
    required_by_activity = defaultdict(list)
    for link in required_departments:
        required_by_activity[link.activity_id].append(link.department)
    service_roles_by_activity = defaultdict(list)
    for role in service_roles:
        service_roles_by_activity[role.activity_id].append(role)
    group_assignments_by_activity = defaultdict(list)
    for assignment in group_assignments:
        group_assignments_by_activity[
            assignment.scale.activity_id
        ].append(assignment)

    participations_by_position = _participations_by_position(participations)

    return {
        'scales': scales,
        'positions_by_activity': positions_by_activity,
        'required_by_activity': required_by_activity,
        'service_roles_by_activity': service_roles_by_activity,
        'group_assignments_by_activity': group_assignments_by_activity,
        'participations_by_position': participations_by_position,
    }


def _row_departments(activity, context):
    """Departamentos exigidos ou com vaga, sem repetição, em ordem de nome."""
    departments = {}
    for department in context['required_by_activity'].get(activity.id, []):
        departments[department.id] = department
    for position in context['positions_by_activity'].get(activity.id, []):
        departments[position.department_id] = position.department
    for assignment in context['group_assignments_by_activity'].get(
        activity.id, [],
    ):
        department = assignment.scale_section.department
        departments[department.id] = department
    return sorted(departments.values(), key=lambda department: department.name)


def _event_attention(activity, department_rows, service_roles):
    """Pendências do evento que não pertencem a um departamento.

    Atividade que exige escala sem nenhuma vaga definida ainda não está
    pronta; função de culto sem responsável também conta como pendência.
    """
    if activity.status == Activity.Status.CANCELLED or not activity.requires_scale:
        return []
    attention = []
    required = sum(row['required'] for row in department_rows)
    if required == 0:
        attention.append('Escala ainda não montada.')
    for role in service_roles:
        if not service_role_has_responsible(role):
            attention.append(
                f'Função de culto {role.name} ainda sem responsável.',
            )
    return attention


def _activity_status(activity, department_rows, event_attention):
    """Status global da atividade, considerando todos os departamentos."""
    if activity.status == Activity.Status.CANCELLED:
        return CANCELLED
    if not activity.requires_scale:
        return NO_SCALE
    if any(row['status'] == OPEN_SLOTS for row in department_rows):
        return OPEN_SLOTS
    if any(
        row['status'] == PENDING_CONFIRMATION for row in department_rows
    ):
        return PENDING_CONFIRMATION
    if event_attention:
        return OPEN_SLOTS
    return READY


def _build_row(activity, context, department_ids=None, request=None):
    """Constrói a linha rica de uma atividade, opcionalmente por escopo.

    O status de topo é sempre o global da atividade; `department_ids` limita
    apenas os departamentos devolvidos (e a atenção detalhada) ao escopo de
    quem lê, sem mudar a situação principal.
    """
    scale = context['scales'].get(activity.id)
    departments = _row_departments(activity, context)

    all_department_rows = []
    for department in departments:
        positions = [
            position for position in context['positions_by_activity'].get(
                activity.id, [],
            )
            if position.department_id == department.id
        ]
        department_group_assignments = [
            assignment for assignment in context[
                'group_assignments_by_activity'
            ].get(activity.id, [])
            if assignment.scale_section.department_id == department.id
        ]
        all_department_rows.append(_department_row(
            department, positions, context['participations_by_position'],
            group_assignments=department_group_assignments,
            request=request,
        ))

    service_roles = context['service_roles_by_activity'].get(activity.id, [])
    event_attention = _event_attention(
        activity, all_department_rows, service_roles,
    )
    status = _activity_status(activity, all_department_rows, event_attention)

    if department_ids is not None:
        visible_ids = set(department_ids)
        department_rows = [
            row for row in all_department_rows if row['id'] in visible_ids
        ]
    else:
        department_rows = all_department_rows

    attention = [
        message
        for row in department_rows
        for message in row['attention']
    ] + event_attention
    if status in (NO_SCALE, CANCELLED):
        attention = []

    coverage = {
        'required': sum(row['required'] for row in department_rows),
        'filled': sum(row['filled'] for row in department_rows),
        'confirmed': sum(row['confirmed'] for row in department_rows),
        'pending_confirmation': sum(
            row['pending_confirmation'] for row in department_rows
        ),
    }

    service_role_rows = [
        {
            'id': role.id,
            'name': role.name,
            'person': service_role_label(role),
            'target_type': service_role_target_type(role),
            'department_name': (
                role.department.name if role.department_id else ''
            ),
            'assigned_member_name': (
                role.assigned_member.name
                if role.assigned_member_id else ''
            ),
            'team': (
                role.team.name if role.team_id else role.team_name
            ),
            'team_name': role.team_name,
            'manual_name': role.manual_name,
            'member_id': role.member_id,
            'team_id': role.team_id,
            'department_id': role.department_id,
            'assigned_member_id': role.assigned_member_id,
            'notes': role.notes,
        }
        for role in service_roles
    ]

    updated_at = activity.updated_at
    if scale is not None and scale.updated_at > updated_at:
        updated_at = scale.updated_at

    return {
        'id': activity.id,
        'date': activity.occurrence_date.isoformat(),
        'start_time': (
            activity.start_time.strftime('%H:%M')
            if activity.start_time else None
        ),
        'end_time': (
            activity.end_time.strftime('%H:%M')
            if activity.end_time else None
        ),
        'title': activity.title,
        'category': activity.category,
        'location': activity.location,
        'description': activity.description,
        'requires_scale': activity.requires_scale,
        'source': activity.source,
        'lifecycle': activity.status,
        'status': status,
        'status_label': STATUS_LABELS[status],
        'coverage': coverage,
        'departments': department_rows,
        'service_roles': service_role_rows,
        'attention': attention,
        '_event_attention': event_attention,
        'scale': (
            {
                'id': scale.id,
                'status': scale.status,
                'status_label': scale.get_status_display(),
                'version': scale.version,
                'published_at': iso_utc(scale.published_at),
                'updated_at': iso_utc(scale.updated_at),
            }
            if scale is not None else None
        ),
        'updated_at': iso_utc(updated_at),
    }

def load_activity_rows(activities, department_ids=None, request=None):
    """Linhas ricas (com vagas e pessoas) para a visão, export e detalhe."""
    activities = list(activities)
    context = _load_context(activities)
    return [
        _build_row(
            activity, context, department_ids=department_ids, request=request,
        )
        for activity in activities
    ]


def build_activity_row(activity, department_ids=None, request=None):
    return load_activity_rows(
        [activity], department_ids=department_ids, request=request,
    )[0]


def _overview_position(position):
    """Posição na visão mensal: estado + pessoas ativas, sem contagens."""
    return {
        'id': position['id'],
        'function': position['function'],
        'team': position['team'],
        'required': position['required'],
        'filled': position['filled'],
        'state': position['state'],
        'state_label': position['state_label'],
        'people': [
            {
                'name': person['name'],
                'status': person['status'],
                'status_label': person['status_label'],
                'display_state': person['display_state'],
                'display_state_label': person['display_state_label'],
            }
            for person in position['people']
            if person['status'] in ACTIVE_PARTICIPATION_STATUSES
        ],
    }


def _overview_group_assignment(assignment):
    return {
        'id': assignment['id'],
        'team': assignment['team'],
        'team_name': assignment['team_name'],
        'status': assignment['status'],
        'status_label': assignment['status_label'],
        'state': assignment['state'],
        'state_label': assignment['state_label'],
    }


def _overview_activity(row):
    return {
        'id': row['id'],
        'date': row['date'],
        'start_time': row['start_time'],
        'end_time': row['end_time'],
        'title': row['title'],
        'category': row['category'],
        'requires_scale': row['requires_scale'],
        'source': row['source'],
        'lifecycle': row['lifecycle'],
        'status': row['status'],
        'status_label': row['status_label'],
        'coverage': row['coverage'],
        'departments': [
            {
                'id': department['id'],
                'name': department['name'],
                'required': department['required'],
                'filled': department['filled'],
                'confirmed': department['confirmed'],
                'pending_confirmation': department['pending_confirmation'],
                'status': department['status'],
                'status_label': department.get(
                    'status_label', STATUS_LABELS[department['status']],
                ),
                'attention_details': department['attention_details'],
                'positions': [
                    _overview_position(position)
                    for position in department['positions']
                ],
                'group_assignments': [
                    _overview_group_assignment(assignment)
                    for assignment in department.get(
                        'group_assignments', [],
                    )
                ],
            }
            for department in row['departments']
        ],
        'service_roles': [
            {
                'id': role['id'],
                'name': role['name'],
                'person': role['person'],
                'target_type': role['target_type'],
                'department_name': role['department_name'],
                'assigned_member_name': role['assigned_member_name'],
                'member_id': role.get('member_id'),
                'team_id': role.get('team_id'),
                'department_id': role.get('department_id'),
                'assigned_member_id': role.get('assigned_member_id'),
                'manual_name': role.get('manual_name', ''),
                'notes': role.get('notes', ''),
            }
            for role in row['service_roles']
        ],
        'attention': row['attention'],
        'location': row['location'],
        'description': row['description'],
        'updated_at': row['updated_at'],
    }


def _visible_for_scope(row, visible_department_ids):
    """Regra de leitura por escopo da seção de permissões do contrato."""
    department_ids = {department['id'] for department in row['departments']}
    if department_ids & visible_department_ids:
        return True
    # A programação sem escala e sem vínculo departamental é da igreja; a
    # liderança de departamento continua enxergando o calendário geral.
    return not row['requires_scale'] and not department_ids


def build_overview(
    church,
    month_start,
    *,
    visible_department_ids=None,
    department_id=None,
    sync=True,
):
    """Visão mensal da igreja ou de um escopo de departamento."""
    first, last = month_range(month_start)
    if sync:
        sync_month(church, first)

    activities = list(
        Activity.objects.filter(
            church=church,
            occurrence_date__range=(first, last),
        ).order_by('occurrence_date', 'start_time', 'id'),
    )
    rows = load_activity_rows(activities)

    if department_id is not None:
        department_id = int(department_id)
        rows = [
            _build_row_from_existing(row, department_id)
            for row in rows
            if any(
                department['id'] == department_id
                for department in row['departments']
            )
        ]
    elif visible_department_ids is not None:
        visible = set(visible_department_ids)
        rows = [
            _build_row_from_existing(row, visible)
            for row in rows
            if _visible_for_scope(row, visible)
        ]

    version = max(
        [1] + [
            row['scale']['version']
            for row in rows
            if row['scale'] is not None
        ],
    )
    updated_at = max(
        (row['updated_at'] for row in rows if row['updated_at']),
        default=None,
    )
    summary = {
        'activities': len(rows),
        'attention': sum(
            1 for row in rows if row['status'] in ATTENTION_STATUSES
        ),
        'ready': sum(1 for row in rows if row['status'] == READY),
    }

    # A liderança de um único departamento recebe o escopo efetivo, não
    # "church": o frontend usa isso para pedir exportação e links no escopo
    # certo. Vários departamentos continuam como igreja até a seleção de
    # escopo da US2.
    effective_department_id = department_id
    if effective_department_id is None and visible_department_ids is not None:
        if len(visible_department_ids) == 1:
            effective_department_id = next(iter(visible_department_ids))
    department_name = None
    if effective_department_id is not None:
        department_name = Department.objects.filter(
            id=effective_department_id, church=church,
        ).values_list('name', flat=True).first()

    return {
        'month': f'{first.year:04d}-{first.month:02d}',
        'scope': {
            'type': (
                'department'
                if effective_department_id is not None
                else 'church'
            ),
            'department': effective_department_id,
            'department_name': department_name,
        },
        'version': version,
        'updated_at': updated_at,
        'summary': summary,
        'activities': [_overview_activity(row) for row in rows],
    }


def _build_row_from_existing(row, department_scope):
    """Reescopa departamentos sem mudar o status global da atividade."""
    department_ids = (
        {department_scope} if isinstance(department_scope, int)
        else set(department_scope)
    )
    departments = [
        department for department in row['departments']
        if department['id'] in department_ids
    ]
    attention = [
        message for department in departments
        for message in department['attention']
    ] + list(row.get('_event_attention', []))
    if row['status'] in (NO_SCALE, CANCELLED):
        attention = []
    coverage = {
        'required': sum(department['required'] for department in departments),
        'filled': sum(department['filled'] for department in departments),
        'confirmed': sum(department['confirmed'] for department in departments),
        'pending_confirmation': sum(
            department['pending_confirmation'] for department in departments
        ),
    }
    return {
        **row,
        'departments': departments,
        'coverage': coverage,
        'attention': attention,
    }

def build_activity_detail(activity, department_ids=None, request=None):
    """Detalhe somente leitura de uma atividade para a página do frontend.

    `department_ids` limita o payload ao escopo de leitura de quem não é
    liderança da igreja; nenhuma função/pessoa de outro departamento vaza.
    """
    row = build_activity_row(
        activity, department_ids=department_ids, request=request,
    )
    return {
        'id': row['id'],
        'date': row['date'],
        'start_time': row['start_time'],
        'end_time': row['end_time'],
        'title': row['title'],
        'category': row['category'],
        'location': row['location'],
        'description': row['description'],
        'requires_scale': row['requires_scale'],
        'source': row['source'],
        'lifecycle': row['lifecycle'],
        'status': row['status'],
        'status_label': row['status_label'],
        'coverage': row['coverage'],
        'departments': row['departments'],
        'service_roles': [
            {
                'id': role['id'],
                'name': role['name'],
                'person': role['person'],
                'target_type': role['target_type'],
                'department_name': role['department_name'],
                'assigned_member_name': role['assigned_member_name'],
                'member_id': role.get('member_id'),
                'team_id': role.get('team_id'),
                'department_id': role.get('department_id'),
                'assigned_member_id': role.get('assigned_member_id'),
                'manual_name': role.get('manual_name', ''),
                'notes': role.get('notes', ''),
            }
            for role in row['service_roles']
        ],
        'scale': row['scale'],
        'attention': row['attention'],
        'updated_at': row['updated_at'],
    }
