"""Funções de culto: leitura, validação e gravação com várias pessoas.

Cada função de culto pode ter uma ou mais pessoas (`ActivityServiceRolePerson`):

- alvo pessoa (sem grupo/departamento): a lista são as pessoas que exercem a
  função (ex.: dois preletores ou dois dirigentes);
- alvo grupo/departamento: a lista são as pessoas responsáveis opcionais
  (ex.: Ofertório no grupo Diáconos com duas pessoas).

Os campos legados (`member`, `manual_name`, `assigned_member`,
`assigned_manual_name`) guardam a primeira pessoa para compatibilidade e serão
usados como fallback quando não houver linhas em `people` (ex.: registros
criados direto pelo ORM em seed/testes).
"""
from rest_framework.exceptions import ValidationError

from accounts.models import Member
from scheduling.models import (
    ActivityServiceRole,
    ActivityServiceRolePerson,
)


# --------------------------------------------------------------------------- #
# Leitura
# --------------------------------------------------------------------------- #
def _prefetched_people(role):
    cache = getattr(role, '_prefetched_objects_cache', {})
    if isinstance(cache, dict) and 'people' in cache:
        return list(cache['people'])
    return list(role.people.all())


def _legacy_structure_target(role):
    return bool(role.team_id or role.team_name or role.department_id)


def role_people_entries(role):
    """Pessoas da função como dicts `{id, member, manual_name}`.

    Usa as linhas de `ActivityServiceRolePerson`; sem linhas, deriva das
    colunas legadas (alvo pessoa: member/manual_name; alvo grupo/departamento:
    assigned_member/assigned_manual_name).
    """
    rows = _prefetched_people(role)
    if rows:
        return [
            {
                'id': row.id,
                'member': row.member if row.member_id else None,
                'manual_name': row.manual_name,
            }
            for row in rows
        ]
    if _legacy_structure_target(role):
        if role.assigned_member_id:
            return [{
                'id': None,
                'member': role.assigned_member,
                'manual_name': '',
            }]
        manual_name = (role.assigned_manual_name or '').strip()
        if manual_name:
            return [{'id': None, 'member': None, 'manual_name': manual_name}]
        return []
    if role.member_id:
        return [{'id': None, 'member': role.member, 'manual_name': ''}]
    manual_name = (role.manual_name or '').strip()
    if manual_name:
        return [{'id': None, 'member': None, 'manual_name': manual_name}]
    return []


def person_entry_name(entry):
    member = entry.get('member')
    if member is not None:
        return member.name
    return (entry.get('manual_name') or '').strip()


def person_entry_is_visitor(entry):
    member = entry.get('member')
    if member is not None:
        return (
            member.lifecycle_stage == Member.LifecycleStage.VISITOR
        )
    return bool((entry.get('manual_name') or '').strip())


def role_person_names(role):
    names = []
    for entry in role_people_entries(role):
        name = person_entry_name(entry)
        if name:
            names.append(name)
    return names


def service_role_label(service_role):
    """Pessoa(s), equipe ou departamento que exerce uma função de culto.

    No modo departamento, as pessoas responsáveis opcionais aparecem entre
    parênteses para não esconder que a unidade é o departamento.
    """
    if service_role.department_id:
        label = f'Departamento · {service_role.department.name}'
        names = role_person_names(service_role)
        if names:
            label += f' ({", ".join(names)})'
        return label
    if service_role.team_id:
        return service_role.team.name
    if service_role.team_name:
        return service_role.team_name
    names = role_person_names(service_role)
    if names:
        return ', '.join(names)
    if service_role.member_id:
        return service_role.member.name
    return service_role.manual_name


def service_role_target_type(service_role):
    if service_role.team_id or service_role.team_name:
        return 'TEAM'
    if service_role.department_id:
        return 'DEPARTMENT'
    entries = role_people_entries(service_role)
    if any(entry.get('member') is not None for entry in entries):
        return 'MEMBER'
    return 'MANUAL'


def service_role_is_visitor(service_role):
    """Alguma pessoa da função marcada como visitante (manual ou visitante)."""
    return any(
        person_entry_is_visitor(entry)
        for entry in role_people_entries(service_role)
    )


def service_role_has_responsible(service_role):
    """Função de culto com pessoa(s), grupo ou departamento responsável."""
    return bool(
        service_role.team_id
        or service_role.team_name
        or service_role.department_id
        or role_people_entries(service_role)
    )


def member_photo_url(member, request=None):
    """Foto de membro (ou None); iniciais ficam no frontend.

    A URL é absolutizada quando há request para funcionar também no
    armazenamento local de dev.
    """
    if member is None or not getattr(member, 'photo', None):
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


def service_role_people_payload(service_role, request=None):
    """Lista de pessoas da função para o contrato de leitura (sem PII extra)."""
    rows = []
    for entry in role_people_entries(service_role):
        member = entry.get('member')
        manual_name = (
            '' if member is not None
            else (entry.get('manual_name') or '').strip()
        )
        rows.append({
            'id': entry.get('id'),
            'member': member.id if member is not None else None,
            'member_name': member.name if member is not None else '',
            'manual_name': manual_name,
            'name': person_entry_name(entry),
            'is_visitor': person_entry_is_visitor(entry),
            'member_photo_url': (
                member_photo_url(member, request)
                if member is not None else None
            ),
        })
    return rows


# --------------------------------------------------------------------------- #
# Validação e gravação
# --------------------------------------------------------------------------- #
def _structure_error(message):
    return ValidationError({'service_roles': message})


def _validate_people_entries(church, raw_people):
    entries = []
    seen_member_ids = set()
    for raw in raw_people or []:
        member = raw.get('member')
        manual_name = (raw.get('manual_name') or '').strip()
        if bool(member) == bool(manual_name):
            raise _structure_error(
                'Cada pessoa da função de culto deve ter um membro ou um '
                'nome manual, não ambos.',
            )
        if member is not None:
            if member.church_id != church.id:
                raise _structure_error(
                    'A pessoa não pertence à igreja ativa.',
                )
            if member.id in seen_member_ids:
                raise _structure_error(
                    'A mesma pessoa não pode aparecer duas vezes na '
                    'função de culto.',
                )
            seen_member_ids.add(member.id)
        entries.append({'member': member, 'manual_name': manual_name})
    return entries


def _mirror_legacy_fields(has_structure, entries):
    """Espelha a primeira pessoa nos campos legados da função."""
    first = entries[0] if entries else None
    if has_structure:
        if first is None:
            return {
                'member': None,
                'manual_name': '',
                'assigned_member': None,
                'assigned_manual_name': '',
            }
        if first['member'] is not None:
            return {
                'member': None,
                'manual_name': '',
                'assigned_member': first['member'],
                'assigned_manual_name': '',
            }
        return {
            'member': None,
            'manual_name': '',
            'assigned_member': None,
            'assigned_manual_name': first['manual_name'],
        }
    if first is None:
        return {
            'member': None,
            'manual_name': '',
            'assigned_member': None,
            'assigned_manual_name': '',
        }
    if first['member'] is not None:
        return {
            'member': first['member'],
            'manual_name': '',
            'assigned_member': None,
            'assigned_manual_name': '',
        }
    return {
        'member': None,
        'manual_name': first['manual_name'],
        'assigned_member': None,
        'assigned_manual_name': '',
    }


def validate_service_roles(church, service_roles):
    """Valida e normaliza funções de culto (legado único ou `people`)."""
    seen_names = set()
    validated = []
    for role in service_roles:
        name = (role.get('name') or '').strip()
        if not name:
            raise _structure_error('Informe o nome da função de culto.')
        if name in seen_names:
            raise _structure_error(
                f'A função de culto "{name}" aparece mais de uma vez.',
            )
        seen_names.add(name)

        team = role.get('team')
        team_name = (role.get('team_name') or '').strip()
        if team is not None:
            team_name = ''
        department = role.get('department')
        legacy_member = role.get('member')
        legacy_manual_name = (role.get('manual_name') or '').strip()
        legacy_assigned_member = role.get('assigned_member')
        legacy_assigned_manual_name = (
            role.get('assigned_manual_name') or ''
        ).strip()

        if team is not None and team.department.church_id != church.id:
            raise _structure_error(
                'A equipe não pertence à igreja ativa.',
            )
        if department is not None and department.church_id != church.id:
            raise _structure_error(
                'O departamento não pertence à igreja ativa.',
            )
        has_structure = bool(team or team_name or department)
        structure_targets = [
            target for target in (team, team_name, department) if target
        ]
        if len(structure_targets) > 1:
            raise _structure_error(
                'A função de culto deve ter um grupo ou um departamento, '
                'não os dois.',
            )

        if 'people' in role:
            if (
                legacy_member is not None
                or legacy_manual_name
                or legacy_assigned_member is not None
                or legacy_assigned_manual_name
            ):
                raise _structure_error(
                    'Informe as pessoas em "people" ou nos campos únicos, '
                    'não os dois.',
                )
            entries = _validate_people_entries(
                church, role.get('people') or [],
            )
            if not has_structure and not entries:
                raise _structure_error(
                    'Cada função de culto deve ter uma pessoa, equipe, '
                    'departamento ou nome manual — nunca mais de um.',
                )
            mirror = _mirror_legacy_fields(has_structure, entries)
            normalized_people = entries
        else:
            targets = [
                target for target in (
                    legacy_member,
                    team,
                    team_name,
                    department,
                    legacy_manual_name,
                ) if target
            ]
            if len(targets) != 1:
                raise _structure_error(
                    'Cada função de culto deve ter uma pessoa, equipe, '
                    'departamento ou nome manual — nunca mais de um.',
                )
            if (
                legacy_member is not None
                and legacy_member.church_id != church.id
            ):
                raise _structure_error(
                    'A pessoa não pertence à igreja ativa.',
                )
            if (
                legacy_assigned_member is not None
                or legacy_assigned_manual_name
            ):
                if department is None:
                    raise _structure_error(
                        'A pessoa à frente só pode ser indicada quando a '
                        'função é exercida por um departamento.',
                    )
                if (
                    legacy_assigned_member is not None
                    and legacy_assigned_member.church_id != church.id
                ):
                    raise _structure_error(
                        'A pessoa à frente não pertence à igreja ativa.',
                    )
                if (
                    legacy_assigned_member is not None
                    and legacy_assigned_manual_name
                ):
                    raise _structure_error(
                        'Informe a pessoa à frente pelo cadastro ou pelo '
                        'nome, não os dois.',
                    )
            entries = []
            if has_structure:
                if legacy_assigned_member is not None:
                    entries = [{
                        'member': legacy_assigned_member,
                        'manual_name': '',
                    }]
                elif legacy_assigned_manual_name:
                    entries = [{
                        'member': None,
                        'manual_name': legacy_assigned_manual_name,
                    }]
            elif legacy_member is not None:
                entries = [{
                    'member': legacy_member,
                    'manual_name': '',
                }]
            elif legacy_manual_name:
                entries = [{
                    'member': None,
                    'manual_name': legacy_manual_name,
                }]
            mirror = {
                'member': legacy_member,
                'manual_name': legacy_manual_name,
                'assigned_member': legacy_assigned_member,
                'assigned_manual_name': legacy_assigned_manual_name,
            }
            normalized_people = entries

        validated.append({
            **role,
            'name': name,
            'team': team,
            'team_name': team_name,
            'department': department,
            'member': mirror['member'],
            'manual_name': mirror['manual_name'],
            'assigned_member': mirror['assigned_member'],
            'assigned_manual_name': mirror['assigned_manual_name'],
            'people': normalized_people,
            'notes': role.get('notes', ''),
            'in_worship_order': role.get('in_worship_order', True),
        })
    return validated


def replace_role_people(role, people):
    """Substitui as pessoas da função mantendo a ordem recebida."""
    role.people.all().delete()
    for index, entry in enumerate(people or []):
        ActivityServiceRolePerson.objects.create(
            role=role,
            member=entry.get('member'),
            manual_name=(entry.get('manual_name') or '').strip(),
            sort_order=index,
        )


def sync_service_roles(activity, service_roles):
    """Cria/atualiza as funções de culto da atividade e suas pessoas."""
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
            'team_name': role.get('team_name', '') or '',
            'department': role.get('department'),
            'assigned_member': role.get('assigned_member'),
            'assigned_manual_name': (
                role.get('assigned_manual_name') or ''
            ).strip(),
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
        else:
            target = ActivityServiceRole.objects.create(
                activity=activity, **values,
            )
        keep_ids.add(target.id)
        replace_role_people(target, role.get('people') or [])
    activity.service_roles.exclude(id__in=keep_ids).delete()
