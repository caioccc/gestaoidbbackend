"""Exportação mensal: prévia, texto para WhatsApp e PDF oficial.

A exportação é uma fotografia da mesma fonte usada pela visão mensal. Ela
carrega versão e data de atualização para que uma cópia antiga seja
identificável, aponta para a rota autenticada `/escalas` no link/QR e nunca
inclui telefone pessoal, CPF, motivo de ausência ou outro dado além de nome e
função dos membros ativos (FR-058).

O PDF é gerado no backend com xhtml2pdf; o QR usa segno. Os arquivos não são
persistidos: apenas o `ExportSnapshot` (versão, escopo, autor e data) fica
para auditoria e detecção de material desatualizado.
"""
import base64
import mimetypes
from collections import defaultdict
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import segno
from django.conf import settings as django_settings
from django.template.loader import render_to_string
from django.utils import timezone
from xhtml2pdf import pisa

from accounts.models import AuditEvent

from scheduling.exceptions import ExportFailed
from scheduling.models import Activity, ExportSnapshot, SchedulingSettings
from scheduling.services import audit
from scheduling.services.alerts import (
    ACTIVE_PARTICIPATION_STATUSES,
    POSITION_ASSIGNED,
    POSITION_CONFIRMED,
    POSITION_OPEN,
    POSITION_OPEN_PARTIAL_LABEL,
    POSITION_PENDING,
    POSITION_STATE_LABELS,
    iso_utc,
    load_activity_rows,
)
from scheduling.services.calendar import month_range, sync_month

MONTH_NAMES_PT = (
    'Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
    'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro',
)
WEEKDAYS_PT = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')

DEFAULT_COLUMNS = (
    ('date', 'Data'),
    ('time', 'Horário'),
    ('activity', 'Atividade'),
    ('departments', 'Departamentos e funções'),
    ('service_roles', 'Funções de culto'),
)
KNOWN_COLUMN_LABELS = dict(DEFAULT_COLUMNS) | {'status': 'Situação'}


def _default_columns():
    return [
        {'key': key, 'label': label, 'visible': True, 'order': index}
        for index, (key, label) in enumerate(DEFAULT_COLUMNS)
    ]


def pdf_columns(scheduling_settings):
    """Colunas configuradas ou o conjunto padrão seguro, na ordem pedida."""
    configured = scheduling_settings.pdf_columns or []
    normalized = []
    for index, item in enumerate(configured):
        if not isinstance(item, dict):
            continue
        key = item.get('key')
        if key not in KNOWN_COLUMN_LABELS:
            continue
        normalized.append({
            'key': key,
            'label': item.get('label') or KNOWN_COLUMN_LABELS[key],
            'visible': item.get('visible', True) is not False,
            'order': item.get('order', index),
        })
    if not normalized or not any(item['visible'] for item in normalized):
        return _default_columns()
    normalized.sort(key=lambda item: (item['order'], item['key']))
    return normalized


def make_qr_data_uri(url):
    """QR em PNG (data URI) para o link oficial vivo."""
    return segno.make(url, error='m').png_data_uri(scale=5, border=2)


def _local_logo_path(church):
    name = getattr(church.logo, 'name', '') or ''
    if not name:
        return None
    try:
        path = Path(django_settings.MEDIA_ROOT) / name
    except Exception:  # noqa: BLE001 - configuração ausente
        return None
    return path if path.is_file() else None


def _logo_bytes(church):
    """Lê a logo pelo storage e, se falhar, pelo arquivo local disponível."""
    if not church.logo:
        return None
    try:
        church.logo.open('rb')
        try:
            return church.logo.read()
        finally:
            church.logo.close()
    except Exception:  # noqa: BLE001 - storage remoto/arquivo ausente
        local_path = _local_logo_path(church)
        if local_path is None:
            return None
        try:
            return local_path.read_bytes()
        except Exception:  # noqa: BLE001 - arquivo ilegível
            return None


def logo_url_for(church, request=None):
    """URL absoluta da logo da igreja, sem inventar imagem quando não há.

    Em desenvolvimento, se o arquivo local existe (ex.: mídia de demonstração
    que não subiu ao Cloudinary), usa o `/media/` servido pelo Django; em
    produção mantém a URL do storage.
    """
    if not church.logo:
        return None
    local_path = _local_logo_path(church)
    if django_settings.DEBUG and local_path is not None:
        url = django_settings.MEDIA_URL.rstrip('/')
        if not url.startswith('/'):
            url = '/' + url
        url = f'{url}/{church.logo.name}'
        if request is not None:
            return request.build_absolute_uri(url)
        return url
    try:
        url = church.logo.url
    except Exception:  # noqa: BLE001 - armazenamento indisponível
        return None
    if url.startswith(('http://', 'https://', 'data:')):
        return url
    if not url.startswith('/'):
        url = '/' + url
    if request is not None:
        return request.build_absolute_uri(url)
    return url


def _logo_data_uri(church):
    """Logo embutida no PDF, evitando rede; vazio quando não há arquivo."""
    payload = _logo_bytes(church)
    if not payload:
        return ''
    mime = mimetypes.guess_type(church.logo.name)[0] or 'image/png'
    return f'data:{mime};base64,{base64.b64encode(payload).decode("ascii")}'


def church_initials(name):
    """Monograma neutro quando a igreja ainda não enviou a logo."""
    small_words = {'de', 'da', 'do', 'das', 'dos', 'e', 'a', 'o'}
    words = [
        word for word in (name or '').split()
        if len(word) > 1 and word.lower() not in small_words
    ][:3]
    initials = ''.join(word[0] for word in words).upper()
    return initials or (name or '')[:2].upper()


def _date_label(value):
    return f'{WEEKDAYS_PT[value.weekday()]} {value:%d/%m}'


EXPORT_PERSON_FIELDS = (
    'name', 'status', 'status_label', 'display_state', 'display_state_label',
)


def _active_people(position_row):
    """Pessoas que ocupam a vaga; ausência/recusa não entram no material."""
    return [
        {field: person[field] for field in EXPORT_PERSON_FIELDS}
        for person in position_row['people']
        if person['status'] in ACTIVE_PARTICIPATION_STATUSES
    ]


def _position_label(position):
    if position['team']:
        return f'{position["function"]} ({position["team"]})'
    return position['function']


def position_line(position):
    """Linha state-first compartilhada pela prévia, texto e PDF.

    Pessoas primeiro, depois o que falta: "Pessoa 6 aguardando confirmação;
    vaga em aberto" em vez de "vaga aberta" sozinho ao lado de uma pessoa já
    escalada.
    """
    people_by_state = {}
    for person in position['people']:
        state = person['display_state']
        if state:
            people_by_state.setdefault(state, []).append(person['name'])

    segments = []
    for state in (POSITION_CONFIRMED, POSITION_ASSIGNED, POSITION_PENDING):
        names = people_by_state.get(state, [])
        if names:
            segments.append(
                f'{POSITION_STATE_LABELS[state]} ({", ".join(names)})',
            )

    if position['state'] == POSITION_OPEN:
        if segments:
            segments.append(POSITION_OPEN_PARTIAL_LABEL)
        else:
            segments.append(POSITION_STATE_LABELS[POSITION_OPEN])
    elif not segments:
        segments.append(POSITION_STATE_LABELS[position['state']])
    return f'{_position_label(position)} — ' + '; '.join(segments)


def group_assignment_line(assignment):
    """Linha de um grupo-unidade: sem nomes, sem quantidade e sem contador."""
    return f'Grupo {assignment["team_name"]} — {assignment["state_label"]}'


def department_assignment_line(assignment):
    """Linha de uma unidade de departamento, sem contadores nem nomes."""
    return (
        f'{assignment["department_name"]} — {assignment["state_label"]}'
    )


def _normalize_role_name(name):
    return (name or '').strip().lower()


def _is_leadership_role(role):
    return _normalize_role_name(role.get('name')) in (
        'dirigente', 'dirigente do culto',
    )


def _without_group_units_for_positions(positions, assignments):
    if not positions or not assignments:
        return list(assignments)
    team_ids = {
        position.get('team_id')
        for position in positions
        if position.get('team_id') is not None
    }
    team_names = {
        (position.get('team') or '').strip()
        for position in positions
        if (position.get('team') or '').strip()
    }
    filtered = []
    for assignment in assignments:
        team_id = assignment.get('team_id')
        if team_id is not None and team_id in team_ids:
            continue
        name = (assignment.get('team_name') or '').strip()
        if name and name in team_names:
            continue
        filtered.append(assignment)
    return filtered


def build_worship_sequence(departments, service_roles, order_items):
    """Sequência única de momentos do culto (grupos e funções intercalados).

    Replica a mesma regra do detalhe/cartão: liderança fora da ordem,
    momentos na ordem persistida e departamentos de apoio restantes.
    """
    blocks_by_key = {}
    all_blocks = []
    blocks_by_department = defaultdict(list)
    unplaced_positions = defaultdict(list)
    unplaced_groups = defaultdict(list)

    def add_block(key, team_id, name, department):
        block = {
            'key': key,
            'team_id': team_id,
            'name': name,
            'department': department,
            'positions': [],
            'group_assignments': [],
        }
        blocks_by_key[key] = block
        all_blocks.append(block)
        blocks_by_department[department['id']].append(block)
        return block

    for department in departments:
        for position in department.get('positions', []):
            team_id = position.get('team_id')
            team_name = (position.get('team') or '').strip()
            if team_id is None and not team_name:
                unplaced_positions[department['id']].append(position)
                continue
            key = (
                f'id:{team_id}' if team_id is not None
                else f"name:{department['id']}:{team_name}"
            )
            block = blocks_by_key.get(key)
            if block is None:
                block = add_block(
                    key, team_id, team_name, department,
                )
            elif not block['name'] and team_name:
                block['name'] = team_name
            block['positions'].append(position)

        for assignment in department.get('group_assignments', []):
            team_id = assignment.get('team_id')
            team_name = (assignment.get('team_name') or '').strip()
            if team_id is None and not team_name:
                unplaced_groups[department['id']].append(assignment)
                continue
            block = None
            if team_id is not None:
                block = blocks_by_key.get(f'id:{team_id}')
            if block is None and team_name:
                block = blocks_by_key.get(
                    f"name:{department['id']}:{team_name}",
                )
            if block is None:
                key = (
                    f'id:{team_id}' if team_id is not None
                    else f"name:{department['id']}:{team_name}"
                )
                block = add_block(key, team_id, team_name, department)
            elif team_id is not None and block['team_id'] is None:
                block['team_id'] = team_id
                block['key'] = f'id:{team_id}'
                blocks_by_key[block['key']] = block
                if not block['name'] and team_name:
                    block['name'] = team_name
            block['group_assignments'].append(assignment)

    roles_by_id = {
        role['id']: role for role in service_roles
    }
    moments = []
    used_block_keys = set()
    used_role_ids = set()

    def block_moment(block, order, name=None):
        department = block['department']
        return {
            'kind': 'TEAM',
            'key': (
                f"TEAM:{block['team_id'] or block['name']}:"
                f"{department['id']}"
            ),
            'order': order,
            'team_id': block['team_id'],
            'name': name if name else block['name'],
            'department': {
                'id': department['id'],
                'name': department['name'],
                'color': department.get('color', ''),
            },
            'positions': block['positions'],
            'group_assignments': _without_group_units_for_positions(
                block['positions'], block['group_assignments'],
            ),
        }

    def role_moment(role, order):
        return {
            'kind': 'SERVICE_ROLE',
            'key': f"SERVICE_ROLE:{role['id']}",
            'order': order,
            'role': role,
        }

    if not order_items:
        for block in all_blocks:
            used_block_keys.add(block['key'])
            moments.append(block_moment(block, None))
        for role in service_roles:
            if role.get('in_worship_order', True) is not False:
                used_role_ids.add(role['id'])
                moments.append(
                    role_moment(role, role.get('presentation_order')),
                )
    else:
        for item in order_items:
            if item.get('kind') == 'TEAM':
                block = None
                if item.get('team') is not None:
                    block = blocks_by_key.get(f"id:{item['team']}")
                if block is None:
                    block = next(
                        (
                            candidate for candidate in all_blocks
                            if candidate['name'] == item.get('name')
                        ),
                        None,
                    )
                if block is None or block['key'] in used_block_keys:
                    continue
                used_block_keys.add(block['key'])
                name = block['name'] or item.get('name') or ''
                moments.append(block_moment(
                    block, item.get('order'), name,
                ))
            elif (
                item.get('kind') == 'SERVICE_ROLE'
                and item.get('service_role') is not None
            ):
                role = roles_by_id.get(item['service_role'])
                if role is None or role['id'] in used_role_ids:
                    continue
                used_role_ids.add(role['id'])
                moments.append(role_moment(role, item.get('order')))

    out_of_order = [
        role for role in service_roles
        if role.get('in_worship_order', True) is False
    ]
    leadership_roles = [
        role for role in out_of_order if _is_leadership_role(role)
    ]
    other_out_of_order_roles = [
        role for role in out_of_order if not _is_leadership_role(role)
    ]

    fallback_departments = []
    for department in departments:
        department_blocks = blocks_by_department.get(department['id'], [])
        ordered_blocks = [
            block for block in department_blocks
            if block['key'] in used_block_keys
        ]
        leftover_blocks = [
            block for block in department_blocks
            if block['key'] not in used_block_keys
        ]
        positions = [
            position
            for block in leftover_blocks
            for position in block['positions']
        ] + list(unplaced_positions.get(department['id'], []))
        group_assignments = [
            assignment
            for block in leftover_blocks
            for assignment in block['group_assignments']
        ] + list(unplaced_groups.get(department['id'], []))
        department_assignments = department.get(
            'department_assignments', [],
        )
        if (
            ordered_blocks
            and not positions
            and not group_assignments
            and not department_assignments
        ):
            continue
        fallback_departments.append({
            'department': {
                'id': department['id'],
                'name': department['name'],
                'color': department.get('color', ''),
            },
            'positions': positions,
            'group_assignments': group_assignments,
            'department_assignments': department_assignments,
        })

    return {
        'leadership_roles': leadership_roles,
        'other_out_of_order_roles': other_out_of_order_roles,
        'moments': moments,
        'fallback_departments': fallback_departments,
    }


def _export_activity(row):
    departments = [
        {
            'id': department['id'],
            'name': department['name'],
            'color': department.get('color', ''),
            'status': department.get('status', ''),
            'status_label': department.get('status_label', ''),
            'positions': [
                {
                    'id': position.get('id'),
                    'function': position['function'],
                    'team': position['team'],
                    'team_id': position.get('team_id'),
                    'state': position['state'],
                    'state_label': position['state_label'],
                    'presentation_order': position.get(
                        'presentation_order',
                    ),
                    'line': position_line(position),
                    'people': _active_people(position),
                    'open_count': max(
                        position['required'] - position['filled'], 0,
                    ),
                }
                for position in department['positions']
            ],
            'group_assignments': [
                {
                    'id': assignment.get('id'),
                    'team': assignment['team_name'],
                    'team_id': assignment.get('team'),
                    'team_name': assignment['team_name'],
                    'status': assignment['status'],
                    'state': assignment['state'],
                    'state_label': assignment['state_label'],
                    'presentation_order': assignment.get(
                        'presentation_order',
                    ),
                    'line': group_assignment_line(assignment),
                }
                for assignment in department.get(
                    'group_assignments', [],
                )
            ],
            'department_assignments': [
                {
                    'id': assignment.get('id'),
                    'department': assignment['department'],
                    'department_name': assignment['department_name'],
                    'status': assignment['status'],
                    'state': assignment['state'],
                    'state_label': assignment['state_label'],
                    'line': department_assignment_line(assignment),
                }
                for assignment in department.get(
                    'department_assignments', [],
                )
            ],
            'group_order': department.get('group_order', []),
        }
        for department in row['departments']
    ]
    service_roles = [
        {
            'id': role['id'],
            'name': role['name'],
            'person': role['person'],
            'has_responsible': role.get('has_responsible', bool(role['person'])),
            'is_visitor': role.get('is_visitor', False),
            'in_worship_order': role.get('in_worship_order', True),
            'member_photo_url': role.get('member_photo_url'),
            'assigned_member_photo_url': role.get(
                'assigned_member_photo_url',
            ),
            'department_color': role.get('department_color', ''),
            'target_type': role['target_type'],
            'department_name': role['department_name'],
            'team_id': role.get('team_id'),
            'team_name': role.get('team') or role.get('team_name', ''),
            'department_id': role.get('department_id'),
            'assigned_member_name': role['assigned_member_name'],
            'assigned_manual_name': role.get(
                'assigned_manual_name', '',
            ),
            'people': role.get('people', []),
            'notes': role.get('notes', ''),
            'presentation_order': role.get('presentation_order'),
        }
        for role in row['service_roles']
    ]
    order_items = row.get('order_items', [])
    return {
        'id': row['id'],
        'date': row['date'],
        'date_label': _date_label(date.fromisoformat(row['date'])),
        'time_label': row['start_time'] or 'A confirmar',
        'title': row['title'],
        'category': row['category'],
        'requires_scale': row['requires_scale'],
        'has_occurred': row.get('has_occurred', False),
        'status': row['status'],
        'status_label': row['status_label'],
        'order_items': order_items,
        'pending_acknowledgment': row.get('pending_acknowledgment'),
        'departments': departments,
        'service_roles': service_roles,
        'worship': build_worship_sequence(
            departments, service_roles, order_items,
        ),
    }


def _scoped_activities(church, first, last, department):
    activities = list(
        Activity.objects.filter(
            church=church,
            occurrence_date__range=(first, last),
        ).order_by('occurrence_date', 'start_time', 'id'),
    )
    if department is None:
        return activities
    activity_ids = set(
        Activity.objects.filter(
            church=church,
            occurrence_date__range=(first, last),
        ).filter(departments__department=department).values_list(
            'id', flat=True,
        ),
    )
    activity_ids |= set(
        Activity.objects.filter(
            church=church,
            occurrence_date__range=(first, last),
        ).filter(positions__department=department).values_list(
            'id', flat=True,
        ),
    )
    activity_ids |= set(
        Activity.objects.filter(
            church=church,
            occurrence_date__range=(first, last),
        ).filter(
            scale__group_assignments__scale_section__department=department,
        ).values_list('id', flat=True),
    )
    activity_ids |= set(
        Activity.objects.filter(
            church=church,
            occurrence_date__range=(first, last),
        ).filter(
            scale__department_assignments__scale_section__department=(
                department
            ),
        ).values_list('id', flat=True),
    )
    return [activity for activity in activities if activity.id in activity_ids]


def build_export(
    church,
    month_start,
    *,
    scope_type='CHURCH',
    department=None,
    request=None,
    sync=True,
):
    """Monta todos os dados da prévia/PDF/texto em uma única fotografia."""
    first, last = month_range(month_start)
    if sync:
        sync_month(church, first)

    activities = _scoped_activities(church, first, last, department)
    department_ids = {department.id} if department is not None else None
    rows = load_activity_rows(activities, department_ids=department_ids)
    export_activities = [_export_activity(row) for row in rows]

    scheduling_settings = SchedulingSettings.for_church(church)
    columns = pdf_columns(scheduling_settings)
    official_url = django_settings.FRONTEND_URL.rstrip('/') + '/escalas'
    qr_url = make_qr_data_uri(official_url)
    updated_at = max(
        (row['updated_at'] for row in rows if row['updated_at']),
        default=None,
    )
    updated_at_dt = (
        timezone.now() if updated_at is None
        else datetime.fromisoformat(updated_at.replace('Z', '+00:00'))
    )
    version = max(
        [1] + [
            row['scale']['version']
            for row in rows
            if row['scale'] is not None
        ],
    )

    return {
        'month': f'{first.year:04d}-{first.month:02d}',
        'month_start': first,
        'month_label': f'{MONTH_NAMES_PT[first.month - 1]} de {first.year}',
        'scope_type': scope_type,
        'department': (
            {'id': department.id, 'name': department.name}
            if department is not None else None
        ),
        'scope': {
            'type': 'department' if department is not None else 'church',
            'department': department.id if department is not None else None,
            'department_name': (
                department.name if department is not None else None
            ),
        },
        'version': version,
        'updated_at': iso_utc(updated_at_dt),
        'updated_at_label': timezone.localtime(updated_at_dt).strftime(
            '%d/%m/%Y às %H:%M',
        ),
        'columns': columns,
        'visible_columns': [
            column['key'] for column in columns if column['visible']
        ],
        'logo_url': logo_url_for(church, request),
        'logo_src': _logo_data_uri(church),
        'church_initials': church_initials(church.name),
        'verse': scheduling_settings.verse,
        'verse_reference': scheduling_settings.verse_reference,
        'verse_translation': scheduling_settings.verse_translation,
        'footer_message': scheduling_settings.footer_message,
        'contact_text': scheduling_settings.contact_text,
        'official_url': official_url,
        'qr_url': qr_url,
        'activities': export_activities,
        'church': church,
    }


def build_preview_payload(data):
    """Recorte JSON da prévia, sem modelos nem conteúdo interno do PDF."""
    return {
        'month': data['month'],
        'scope': data['scope'],
        'version': data['version'],
        'updated_at': data['updated_at'],
        'columns': data['columns'],
        'logo_url': data['logo_url'],
        'church_name': data['church'].name,
        'verse': data['verse'],
        'verse_reference': data['verse_reference'],
        'verse_translation': data['verse_translation'],
        'footer_message': data['footer_message'],
        'contact_text': data['contact_text'],
        'official_url': data['official_url'],
        'qr_url': data['qr_url'],
        'activities': data['activities'],
    }


def _role_text_label(role):
    label = (role.get('person') or '').strip()
    names = _role_people_names(role)
    if role.get('target_type') == 'TEAM' and names:
        joined = ', '.join(names)
        label = f'{label} ({joined})' if label else joined
    elif not label and names:
        label = ', '.join(names)
    return label


def _role_text_line(role, prefix=''):
    label = _role_text_label(role)
    if label:
        return f'{prefix}{role["name"]}: {label}'
    return f'{prefix}{role["name"]}'


def _worship_for(activity):
    worship = activity.get('worship')
    if worship:
        return worship
    return build_worship_sequence(
        activity.get('departments', []),
        activity.get('service_roles', []),
        activity.get('order_items', []),
    )


def build_text(data):
    """Texto curto e respeitoso para WhatsApp, com link e versão."""
    scope_label = (
        f'Departamento {data["department"]["name"]}'
        if data['department'] is not None else 'Igreja inteira'
    )
    lines = [
        f'*ESCALA DE SERVIÇOS · {data["month_label"].upper()}*',
        f'{scope_label} · Versão {data["version"]}',
        f'Atualizado em {data["updated_at_label"]}',
        '',
    ]
    for activity in data['activities']:
        title = (
            f'{activity["date_label"]}, {activity["time_label"]} — '
            f'{activity["title"]}'
        )
        lines.append(f'*{title}*')
        if not activity['requires_scale']:
            lines.append('Não precisa de escala.')
        else:
            worship = _worship_for(activity)
            for role in worship.get('leadership_roles', []):
                lines.append(_role_text_line(role))
            for moment in worship.get('moments', []):
                order = moment.get('order')
                prefix = f'{order}º ' if order is not None else ''
                if moment['kind'] == 'SERVICE_ROLE':
                    lines.append(_role_text_line(
                        moment['role'], prefix=prefix,
                    ))
                    continue
                department = moment.get('department') or {}
                department_name = department.get('name', '')
                parts = [
                    position['line']
                    for position in moment.get('positions', [])
                ] + [
                    assignment['line']
                    for assignment in moment.get(
                        'group_assignments', [],
                    )
                ]
                if parts:
                    name = moment.get('name', '')
                    heading = (
                        f'{prefix}{name} ({department_name}): '
                        if department_name else f'{prefix}{name}: '
                    )
                    lines.append(heading + '; '.join(parts))
            for entry in worship.get('fallback_departments', []):
                department = entry.get('department') or {}
                parts = [
                    position['line']
                    for position in entry.get('positions', [])
                ] + [
                    assignment['line']
                    for assignment in entry.get(
                        'group_assignments', [],
                    )
                ] + [
                    assignment['line']
                    for assignment in entry.get(
                        'department_assignments', [],
                    )
                ]
                if parts:
                    lines.append(
                        f'{department.get("name", "")}: ' + '; '.join(parts),
                    )
            for role in worship.get('other_out_of_order_roles', []):
                lines.append(_role_text_line(role))
        lines.append('')

    if data['verse']:
        verse = f'"{data["verse"]}"'
        if data['verse_reference']:
            verse += f' {data["verse_reference"]}'
        if data['verse_translation']:
            verse += f' ({data["verse_translation"]})'
        lines.extend([verse, ''])
    if data['footer_message']:
        lines.append(data['footer_message'])
    if data['contact_text']:
        lines.append(data['contact_text'])
    if data['footer_message'] or data['contact_text']:
        lines.append('')
    lines.append(f'Versão oficial: {data["official_url"]}')
    lines.append(f'Atualizado em {data["updated_at_label"]}')
    return '\n'.join(lines)




EXPORT_STATUS_LABELS = {
    'READY': 'Escala completa',
    'OPEN_SLOTS': 'Falta 1 pessoa',
    'PENDING_CONFIRMATION': 'Falta 1 confirmação',
    'NO_SCALE': 'Não precisa de escala',
    'CANCELLED': 'Cancelada',
}
ROLE_EXPORT_LABELS = (
    ('Dirigente do culto', 'Dirigente'),
    ('Preletor', 'Preletor'),
    ('Ofertório', 'Ofertório'),
)


def _export_status(activity):
    status = activity.get('status') or 'READY'
    return {
        'key': status.lower(),
        'label': (
            activity.get('status_label')
            or EXPORT_STATUS_LABELS.get(status, '')
        ),
        'special': activity.get('category') == 'event',
    }


def _role_people_names(role):
    names = []
    for person in role.get('people') or []:
        name = (
            person.get('name')
            or person.get('member_name')
            or person.get('manual_name')
            or ''
        ).strip()
        if name:
            names.append(name)
    return names


def _role_export_people(role):
    target_type = role.get('target_type') or 'MANUAL'
    people = []
    for person in role.get('people') or []:
        name = (
            person.get('name')
            or person.get('member_name')
            or person.get('manual_name')
            or ''
        ).strip()
        if name:
            people.append({
                'name': name,
                'is_visitor': bool(person.get('is_visitor')),
            })
    if people:
        return people
    if target_type in ('MEMBER', 'MANUAL'):
        name = (
            role.get('person') or role.get('manual_name') or ''
        ).strip()
        if name:
            return [{
                'name': name,
                'is_visitor': bool(role.get('is_visitor')),
            }]
    elif target_type == 'DEPARTMENT':
        name = (
            role.get('assigned_member_name')
            or role.get('assigned_manual_name')
            or ''
        ).strip()
        if name:
            return [{
                'name': name,
                'is_visitor': bool(
                    role.get('assigned_manual_name')
                    and not role.get('assigned_member_name')
                ),
            }]
    return []


def _role_target_label(role):
    target_type = role.get('target_type') or 'MANUAL'
    if target_type == 'DEPARTMENT':
        return (role.get('department_name') or '').strip()
    if target_type == 'TEAM':
        return (
            role.get('team_name') or role.get('person') or ''
        ).strip()
    return ''


def _pdf_role_context(role, order=None):
    target_type = role.get('target_type') or 'MANUAL'
    return {
        'label': role.get('name') or '',
        'name': role.get('name') or '',
        'order': (
            order if order is not None
            else role.get('presentation_order')
        ),
        'target_type': target_type,
        'department': (
            _role_target_label(role)
            if target_type == 'DEPARTMENT' else ''
        ),
        'team': (
            _role_target_label(role)
            if target_type == 'TEAM' else ''
        ),
        'people': _role_export_people(role),
        'notes': (role.get('notes') or '').strip(),
        'is_visitor': bool(role.get('is_visitor')),
    }


PERSON_STATE_PDF = {
    'CONFIRMED': ('good', 'Confirmada'),
    'PENDING': ('warn', 'Aguardando confirmação'),
    'ASSIGNED': ('neutral', 'Escalado'),
}


def _pdf_person_context(person):
    state = person.get('display_state') or person.get('status') or ''
    tone, label = PERSON_STATE_PDF.get(
        state,
        ('neutral', person.get('status_label') or state),
    )
    return {
        'name': person.get('name') or '',
        'tone': tone,
        'status_label': label,
    }


def _pdf_position_context(position):
    open_count = position.get('open_count')
    if open_count is None:
        open_count = 0
    return {
        'function': position.get('function') or '',
        'team': position.get('team') or '',
        'people': [
            _pdf_person_context(person)
            for person in position.get('people', [])
        ],
        'open_count': int(open_count or 0),
        'open_range': range(int(open_count or 0)),
    }


def _unit_pdf_status(status, state, state_label):
    if status == 'ABSENCE_NOTICED':
        return 'warn', 'Ausência avisada'
    if state == 'CONFIRMED':
        return 'good', 'Confirmado'
    if state == 'PENDING':
        return 'warn', 'Aguardando confirmação'
    if state == 'ASSIGNED':
        return 'neutral', 'Escalado'
    label = (state_label or 'Vaga aberta').strip()
    if label:
        label = label[0].upper() + label[1:]
    return 'neutral', label or 'Vaga aberta'


def _pdf_group_unit(assignment):
    tone, label = _unit_pdf_status(
        assignment.get('status'),
        assignment.get('state'),
        assignment.get('state_label'),
    )
    return {
        'name': assignment.get('team_name') or '',
        'order': assignment.get('presentation_order'),
        'tone': tone,
        'status_label': label,
        'state': assignment.get('state') or '',
    }


def _pdf_department_unit(assignment):
    tone, label = _unit_pdf_status(
        assignment.get('status'),
        assignment.get('state'),
        assignment.get('state_label'),
    )
    return {
        'name': assignment.get('department_name') or '',
        'tone': tone,
        'status_label': label,
    }


def _position_groups(positions):
    groups = []
    index = {}
    for position in positions:
        team_name = (position.get('team') or '').strip()
        key = team_name or '__sem_grupo__'
        if key not in index:
            index[key] = len(groups)
            groups.append({
                'team_name': team_name,
                'order': None,
                'positions': [],
            })
        group = groups[index[key]]
        if (
            group['order'] is None
            and position.get('presentation_order') is not None
        ):
            group['order'] = position.get('presentation_order')
        group['positions'].append(_pdf_position_context(position))
    return groups


def _worship_pdf_context(activity):
    worship = _worship_for(activity)
    leadership_roles = [
        _pdf_role_context(role)
        for role in worship.get('leadership_roles', [])
    ]
    other_out_of_order_roles = [
        _pdf_role_context(role)
        for role in worship.get('other_out_of_order_roles', [])
    ]
    moments = []
    for moment in worship.get('moments', []):
        if moment.get('kind') == 'SERVICE_ROLE':
            moments.append({
                'kind': 'SERVICE_ROLE',
                'order': moment.get('order'),
                'role': _pdf_role_context(
                    moment['role'], order=moment.get('order'),
                ),
            })
            continue
        department = moment.get('department') or {}
        moments.append({
            'kind': 'TEAM',
            'order': moment.get('order'),
            'name': moment.get('name') or '',
            'department': {
                'id': department.get('id'),
                'name': department.get('name') or '',
                'color': department.get('color') or '',
            },
            'positions': [
                _pdf_position_context(position)
                for position in moment.get('positions', [])
            ],
            'group_assignments': [
                _pdf_group_unit(assignment)
                for assignment in moment.get('group_assignments', [])
            ],
        })
    fallback_departments = []
    for entry in worship.get('fallback_departments', []):
        department = entry.get('department') or {}
        fallback_departments.append({
            'name': department.get('name') or '',
            'color': department.get('color') or '',
            'position_groups': _position_groups(
                entry.get('positions', []),
            ),
            'group_assignments': [
                _pdf_group_unit(assignment)
                for assignment in entry.get('group_assignments', [])
            ],
            'department_assignments': [
                _pdf_department_unit(assignment)
                for assignment in entry.get(
                    'department_assignments', [],
                )
            ],
        })
    return {
        'leadership_roles': leadership_roles,
        'other_out_of_order_roles': other_out_of_order_roles,
        'moments': moments,
        'fallback_departments': fallback_departments,
    }


def _ordered_pdf_roles(activity):
    worship = _worship_for(activity)
    roles = []
    for role in (
        worship.get('leadership_roles', [])
        + worship.get('other_out_of_order_roles', [])
    ):
        roles.append(_pdf_role_context(role))
    for moment in worship.get('moments', []):
        if moment.get('kind') == 'SERVICE_ROLE':
            roles.append(_pdf_role_context(
                moment['role'], order=moment.get('order'),
            ))
    return roles


def _card_context(activity):
    return {
        'activity': activity,
        'status': _export_status(activity),
        **_worship_pdf_context(activity),
    }


def _week_groups(activities, month_start):
    import calendar

    last_day = calendar.monthrange(month_start.year, month_start.month)[1]
    groups = {}
    for activity in activities:
        value = date.fromisoformat(activity['date'])
        groups.setdefault((value.day - 1) // 7, []).append(activity)
    weeks = []
    for index in sorted(groups):
        start = index * 7 + 1
        end = min(start + 6, last_day)
        weeks.append({
            'label': f'Semana {index + 1}',
            'dates': f'{start:02d}–{end:02d}',
            'activities': groups[index],
        })
    return weeks


def _build_cards_pages(activities, month_start):
    pages = []
    for week in _week_groups(activities, month_start):
        program = [
            activity for activity in week['activities']
            if not activity['requires_scale']
        ]
        scaled = [
            activity for activity in week['activities']
            if activity['requires_scale']
        ]
        chunks = [
            scaled[index:index + 2]
            for index in range(0, len(scaled), 2)
        ] or [[]]
        for index, chunk in enumerate(chunks):
            pages.append({
                'week_label': week['label'],
                'week_dates': week['dates'],
                'continuation': index > 0,
                'program': program if index == 0 else [],
                'cards': [_card_context(activity) for activity in chunk],
            })
    if not pages:
        pages.append({
            'week_label': '',
            'week_dates': '',
            'continuation': False,
            'program': [],
            'cards': [],
        })
    total = len(pages)
    for number, page in enumerate(pages, 1):
        page['number'] = number
        page['total'] = total
    return pages


def _matrix_departments(activities):
    names = []
    for activity in activities:
        for department in activity.get('departments', []):
            if department['name'] not in names:
                names.append(department['name'])
    return names


def _matrix_row(activity, departments):
    department_map = {
        department['name']: department
        for department in activity.get('departments', [])
    }
    cells = []
    for name in departments:
        department = department_map.get(name)
        cells.append({
            'name': name,
            'position_groups': (
                _position_groups(department['positions'])
                if department is not None else []
            ),
            'group_assignments': (
                [
                    _pdf_group_unit(assignment)
                    for assignment in department.get('group_assignments', [])
                ]
                if department is not None else []
            ),
        })
    return {
        'type': 'activity',
        'activity': activity,
        'status': _export_status(activity),
        'roles': _ordered_pdf_roles(activity),
        'cells': cells,
    }


def _build_matrix_pages(
    activities, departments, month_start, max_rows=6,
):
    pages = []
    rows = []
    count = 0
    current_week = ''

    def flush():
        nonlocal rows, count
        if rows:
            pages.append({
                'rows': rows,
                'departments': departments,
                'colspan': 4 + len(departments),
                'colspan_no_scale': 1 + len(departments),
            })
            rows = []
            count = 0

    for week in _week_groups(activities, month_start):
        week_row = {
            'type': 'week',
            'label': week['label'],
            'dates': week['dates'],
        }
        for activity in week['activities']:
            if count >= max_rows:
                flush()
                label = (
                    week['label']
                    if current_week != week['label']
                    else f'{week["label"]} (continuação)'
                )
                rows.append({
                    'type': 'week',
                    'label': label,
                    'dates': week['dates'],
                })
            elif not rows:
                rows.append(week_row)
            elif current_week != week['label']:
                rows.append(week_row)
            current_week = week['label']
            if activity['requires_scale']:
                rows.append(_matrix_row(activity, departments))
            else:
                rows.append({'type': 'no_scale', 'activity': activity})
            count += 1
    flush()
    if not pages:
        pages.append({
            'rows': [],
            'departments': departments,
            'colspan': 4 + len(departments),
            'colspan_no_scale': 1 + len(departments),
        })
    total = len(pages)
    for number, page in enumerate(pages, 1):
        page['number'] = number
        page['total'] = total
    return pages


def _matrix_column_width(department_count):
    if not department_count:
        return 189
    return round(189 / department_count, 2)


def build_pdf(data, fmt='cards'):
    """Renderiza o PDF oficial no formato escolhido (cards ou matrix)."""
    if fmt == 'matrix':
        departments = _matrix_departments(data['activities'])
        pages = _build_matrix_pages(
            data['activities'], departments, data['month_start'],
        )
        context = {
            **data,
            'pages': pages,
            'matrix_departments': departments,
            'dept_width': _matrix_column_width(len(departments)),
        }
        template = 'scheduling/monthly_scale_matrix.html'
    else:
        pages = _build_cards_pages(data['activities'], data['month_start'])
        context = {**data, 'pages': pages}
        template = 'scheduling/monthly_scale_cards.html'
    html = render_to_string(template, context)
    output = BytesIO()
    result = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if result.err:
        raise ExportFailed()
    return output.getvalue()


def record_export(
    *,
    church,
    month_start,
    scope_type,
    department,
    version,
    actor,
    request=None,
    source,
):
    """Registra metadados da exportação e o evento de auditoria, sem PII."""
    snapshot = ExportSnapshot.objects.create(
        church=church,
        scope_type=scope_type,
        scope_department=department,
        month=month_start,
        version=version,
        generated_by=actor,
    )
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_EXPORTED,
        actor=actor,
        church=church,
        entity_type=AuditEvent.EntityType.EXPORT,
        entity_id=snapshot.id,
        metadata={
            'source': source,
            'scope_type': 'department' if department is not None else 'church',
            'channel': 'download' if source == 'pdf' else 'whatsapp',
        },
        request=request,
    )
    return snapshot


def my_schedule_rows(user, church):
    """Participações publicadas da própria pessoa, em todos os departamentos."""
    from accounts.models import Member
    from scheduling.models import Participation, Scale

    member_ids = Member.objects.filter(
        user=user, church=church,
    ).values_list('id', flat=True)
    participations = (
        Participation.objects.filter(
            scale__activity__church=church,
            scale__status=Scale.Status.PUBLISHED,
            scale__activity__status=Activity.Status.ACTIVE,
            collaborator__member_id__in=member_ids,
            collaborator__is_active=True,
        )
        .select_related(
            'scale__activity',
            'scale',
            'position__department',
            'position__function',
            'position__team',
            'confirmed_by',
        )
        .order_by(
            'scale__activity__occurrence_date',
            'scale__activity__start_time',
            'id',
        )
    )
    rows = []
    scales = []
    for participation in participations:
        activity = participation.scale.activity
        position = participation.position
        scales.append(participation.scale)
        rows.append({
            'participation': participation.id,
            'status': participation.status,
            'status_label': participation.get_status_display(),
            'source': participation.source,
            'confirmed_at': iso_utc(participation.confirmed_at),
            'activity': activity.id,
            'activity_title': activity.title,
            'date': activity.occurrence_date.isoformat(),
            'start_time': (
                activity.start_time.strftime('%H:%M')
                if activity.start_time else None
            ),
            'end_time': (
                activity.end_time.strftime('%H:%M')
                if activity.end_time else None
            ),
            'location': activity.location,
            'department_name': position.department.name,
            'function_name': (
                position.function.name
                if position.function_id else position.function_name
            ),
            'team_name': (
                position.team.name if position.team_id
                else position.team_name
            ),
        })
    return rows, scales


def _my_schedule_date_label(row):
    raw_date = date.fromisoformat(row['date'])
    label = f'{WEEKDAYS_PT[raw_date.weekday()]}, {raw_date:%d/%m}'
    if row['start_time']:
        label += f' · {row["start_time"]}'
    return label


def build_my_schedule_text(data):
    """Texto curto e respeitoso da própria escala, sem PII de terceiros."""
    lines = [
        '*MINHA ESCALA*',
        f'Versão {data["version"]}',
        f'Atualizado em {data["updated_at_label"]}',
        '',
    ]
    if not data['participations']:
        lines.extend(['Você ainda não tem escalas publicadas.', ''])
    for row in data['participations']:
        lines.append(f'*{_my_schedule_date_label(row)} — {row["activity_title"]}*')
        role = f'{row["department_name"]} · {row["function_name"]}'
        if row['team_name']:
            role += f' · {row["team_name"]}'
        lines.append(role)
        lines.append(f'Situação: {row["status_label"]}')
        if row['location']:
            lines.append(f'Onde: {row["location"]}')
        lines.append('')
    lines.append(f'Versão oficial: {data["official_url"]}')
    lines.append(f'Atualizado em {data["updated_at_label"]}')
    return '\n'.join(lines)


def build_my_schedule_export(church, user, request=None):
    """Dados, texto e identidade da exportação pessoal (US7)."""
    rows, scales = my_schedule_rows(user, church)
    updated_at = max(
        (scale.updated_at for scale in scales if scale.updated_at),
        default=None,
    )
    updated_at_dt = (
        timezone.now() if updated_at is None else updated_at
    )
    version = max([1] + [scale.version for scale in scales])
    official_url = django_settings.FRONTEND_URL.rstrip('/') + '/escalas'
    data = {
        'version': version,
        'updated_at': iso_utc(updated_at_dt),
        'updated_at_label': timezone.localtime(updated_at_dt).strftime(
            '%d/%m/%Y às %H:%M',
        ),
        'official_url': official_url,
        'church_name': church.name,
        'logo_url': logo_url_for(church, request),
        'participations': rows,
    }
    data['text'] = build_my_schedule_text(data)
    return data
