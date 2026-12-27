"""Ordem única dos momentos do culto (grupos + funções de culto)."""
from scheduling.models import (
    ActivityOrderItem,
    ScaleGroupOrder,
)


def compute_moment_order(
    scale,
    *,
    positions,
    group_assignments,
    service_roles,
    order_rows=None,
    legacy_group_orders=None,
):
    """Calcula a sequência única de grupos e funções de culto da atividade.

    Itens persistidos (ActivityOrderItem) vêm primeiro na ordem gravada;
    itens novos/legados entram ao final preservando a ordem anterior
    (ScaleGroupOrder legado + aparição nas vagas + sort_order das funções).
    Retorna uma lista de dicts com kind, team, service_role, name e order
    (1..n), sem ordenar no frontend.
    """
    team_names = {}
    ordered_team_ids = []
    for position in positions:
        team_id = getattr(position, 'team_id', None)
        if team_id and team_id not in team_names:
            team = getattr(position, 'team', None)
            team_names[team_id] = (
                team.name if team is not None
                else (getattr(position, 'team_name', '') or str(team_id))
            )
            ordered_team_ids.append(team_id)
    for assignment in group_assignments:
        team_id = getattr(assignment, 'team_id', None)
        if team_id and team_id not in team_names:
            team = getattr(assignment, 'team', None)
            team_names[team_id] = (
                team.name if team is not None
                else (getattr(assignment, 'team_name', '') or str(team_id))
            )
            ordered_team_ids.append(team_id)

    roles_sorted = sorted(
        list(service_roles), key=lambda role: (role.sort_order, role.id),
    )
    # Funções independentes da ordem (ex.: Dirigente) acompanham o culto,
    # mas não são momentos da liturgia e ficam fora de order_items.
    orderable_roles = [
        role for role in roles_sorted
        if getattr(role, 'in_worship_order', True)
    ]
    role_names = {role.id: role.name for role in orderable_roles}

    if order_rows is None and scale is not None:
        order_rows = list(
            ActivityOrderItem.objects.filter(scale=scale).order_by(
                'sort_order', 'id',
            )
        )
    if legacy_group_orders is None and scale is not None:
        legacy_group_orders = {
            row.team_id: row.sort_order
            for row in ScaleGroupOrder.objects.filter(
                scale=scale, team__isnull=False,
            )
            if row.team_id
        }
    legacy = legacy_group_orders or {}

    keys = []
    seen = set()
    for row in order_rows or []:
        if row.kind == ActivityOrderItem.Kind.TEAM:
            key = ('TEAM', row.team_id)
            if row.team_id in team_names and key not in seen:
                seen.add(key)
                keys.append(key)
        elif row.kind == ActivityOrderItem.Kind.SERVICE_ROLE:
            key = ('SERVICE_ROLE', row.service_role_id)
            if row.service_role_id in role_names and key not in seen:
                seen.add(key)
                keys.append(key)

    index_by_team = {
        team_id: index for index, team_id in enumerate(ordered_team_ids)
    }
    remaining_teams = sorted(
        (team_id for team_id in ordered_team_ids if ('TEAM', team_id) not in seen),
        key=lambda team_id: (legacy.get(team_id, 10 ** 9), index_by_team[team_id]),
    )
    for team_id in remaining_teams:
        keys.append(('TEAM', team_id))
        seen.add(('TEAM', team_id))
    for role in orderable_roles:
        key = ('SERVICE_ROLE', role.id)
        if key not in seen:
            keys.append(key)
            seen.add(key)

    items = []
    for index, key in enumerate(keys, start=1):
        if key[0] == 'TEAM':
            team_id = key[1]
            items.append({
                'kind': ActivityOrderItem.Kind.TEAM,
                'team': team_id,
                'service_role': None,
                'name': team_names[team_id],
                'order': index,
            })
        else:
            role_id = key[1]
            items.append({
                'kind': ActivityOrderItem.Kind.SERVICE_ROLE,
                'team': None,
                'service_role': role_id,
                'name': role_names[role_id],
                'order': index,
            })
    return items


def order_maps(items):
    """Mapas auxiliares: equipe -> ordem global e função -> ordem global."""
    team_order = {
        item['team']: item['order']
        for item in items
        if item['kind'] == ActivityOrderItem.Kind.TEAM and item.get('team')
    }
    role_order = {
        item['service_role']: item['order']
        for item in items
        if item['kind'] == ActivityOrderItem.Kind.SERVICE_ROLE
        and item.get('service_role')
    }
    return team_order, role_order


def order_service_roles(service_roles, items):
    """Devolve as funções de culto na ordem única recebida."""
    role_order, = (order_maps(items)[1],)
    indexed = list(enumerate(service_roles))
    indexed.sort(
        key=lambda pair: (
            0 if pair[1].id in role_order else 1,
            role_order.get(pair[1].id, 10 ** 9),
            pair[0],
        ),
    )
    return [role for _index, role in indexed]


def persist_order_items(scale, items):
    """Regrava a ordem única da escala a partir da lista calculada."""
    ActivityOrderItem.objects.filter(scale=scale).delete()
    rows = []
    for index, item in enumerate(items):
        rows.append(ActivityOrderItem(
            scale=scale,
            kind=item['kind'],
            team_id=item.get('team') if item['kind'] == 'TEAM' else None,
            service_role_id=(
                item.get('service_role')
                if item['kind'] == 'SERVICE_ROLE' else None
            ),
            label=item.get('name', ''),
            sort_order=index,
        ))
    if rows:
        ActivityOrderItem.objects.bulk_create(rows)
