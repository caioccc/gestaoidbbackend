"""Catálogo único dos campos que aparecem na carteirinha.

Ao adicionar/remover um campo no payload ou na arte da carteirinha, registre
aqui. O snapshot de entrega usa este catálogo para detectar mudanças mesmo
quando o campo é novo ou deixou de existir em uma versão posterior.
"""
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

CARD_SCHEMA_VERSION = 3

POLICY_RESEND = 'resend'
POLICY_INFORMATIONAL = 'informational'
POLICY_IGNORE = 'ignore'


@dataclass(frozen=True)
class CardField:
    key: str
    source: str
    attr: str
    policy: str = POLICY_RESEND

    def value(self, member) -> Any:
        source = member if self.source == 'member' else member.church
        value = getattr(source, self.attr, '')
        return value() if callable(value) else value


CARD_FIELDS = (
    CardField('member.name', 'member', 'name'),
    CardField('member.photo', 'member', 'photo'),
    CardField('member.photo_position_x', 'member', 'photo_position_x'),
    CardField('member.photo_position_y', 'member', 'photo_position_y'),
    CardField('member.birth_date', 'member', 'birth_date'),
    CardField('member.baptism_date', 'member', 'baptism_date'),
    CardField('member.cpf', 'member', 'cpf'),
    CardField('member.marital_status', 'member', 'marital_status'),
    CardField(
        'member.marital_status_display', 'member', 'get_marital_status_display',
    ),
    CardField('member.card_number', 'member', 'card_number'),
    CardField('member.phone', 'member', 'phone'),
    CardField('member.street', 'member', 'street'),
    CardField('member.number', 'member', 'number'),
    CardField('member.neighborhood', 'member', 'neighborhood'),
    CardField('member.city', 'member', 'city'),
    CardField('member.state', 'member', 'state'),
    CardField('member.qr_hash', 'member', 'qr_hash'),
    CardField('church.name', 'church', 'name'),
    CardField('church.city', 'church', 'city'),
    CardField('church.state', 'church', 'state'),
    CardField('church.phone', 'church', 'phone'),
    CardField('church.cnpj', 'church', 'cnpj'),
    CardField('church.street', 'church', 'street'),
    CardField('church.number', 'church', 'number'),
    CardField('church.neighborhood', 'church', 'neighborhood'),
    CardField('church.card_valid_until', 'church', 'card_valid_until'),
    CardField(
        'church.card_primary_color', 'church', 'card_primary_color',
        POLICY_INFORMATIONAL,
    ),
    CardField(
        'church.card_secondary_color', 'church', 'card_secondary_color',
        POLICY_INFORMATIONAL,
    ),
    CardField(
        'church.card_front_phrase', 'church', 'card_front_phrase',
        POLICY_INFORMATIONAL,
    ),
    CardField(
        'church.card_back_phrase', 'church', 'card_back_phrase',
        POLICY_INFORMATIONAL,
    ),
    CardField(
        'church.card_theme', 'church', 'card_theme',
        POLICY_INFORMATIONAL,
    ),
)
CARD_FIELD_MAP = {field.key: field for field in CARD_FIELDS}
CARD_KEYS = tuple(field.key for field in CARD_FIELDS)
CARD_CHURCH_KEYS = tuple(
    field.key for field in CARD_FIELDS if field.source == 'church'
)
CARD_MEMBER_KEYS = tuple(
    field.key for field in CARD_FIELDS if field.source == 'member'
)
CARD_VISUAL_KEYS = tuple(
    field.key for field in CARD_FIELDS if field.policy == POLICY_INFORMATIONAL
)
CARD_CHURCH_ATTRS = tuple(
    field.attr for field in CARD_FIELDS if field.source == 'church'
)


def _normalize(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, 'name'):
        return value.name or ''
    return str(value)


def build_card_snapshot(member) -> dict:
    """Fotografa o cartão no momento do envio/abertura."""
    values = {}
    for field in CARD_FIELDS:
        values[field.key] = _normalize(field.value(member))
    return {
        'schema_version': CARD_SCHEMA_VERSION,
        'values': values,
        'policies': {field.key: field.policy for field in CARD_FIELDS},
    }


def snapshot_values(snapshot: dict | None) -> dict:
    if not snapshot:
        return {}
    values = snapshot.get('values')
    return values if isinstance(values, dict) else {}


def snapshot_policies(snapshot: dict | None) -> dict:
    if not snapshot:
        return {}
    policies = snapshot.get('policies')
    return policies if isinstance(policies, dict) else {}


def _policy_for(key: str, old_policies: dict, current_policies: dict) -> str:
    # Campo removido: respeita a política da versão que foi entregue.
    return (
        current_policies.get(key)
        or old_policies.get(key)
        or CARD_FIELD_MAP.get(key, CardField(key, 'member', key)).policy
    )


def diff_card_snapshot(snapshot: dict | None, current: dict) -> list[dict]:
    """Compara a versão entregue com a atual, incluindo campos novos/removidos."""
    old_values = dict(snapshot_values(snapshot))
    if snapshot and snapshot.get('schema_version', 1) < 2:
        old_values.setdefault('member.photo_position_x', '50')
        old_values.setdefault('member.photo_position_y', '50')
    if snapshot and snapshot.get('schema_version', 1) < 3:
        old_values.setdefault('church.cnpj', '')
    current_values = current.get('values', {})
    old_policies = snapshot_policies(snapshot)
    current_policies = current.get('policies', {})
    changes = []
    for key in sorted(set(old_values) | set(current_values)):
        if key not in old_values:
            change = 'added'
        elif key not in current_values:
            change = 'removed'
        elif old_values[key] != current_values[key]:
            change = 'changed'
        else:
            continue
        changes.append({
            'key': key,
            'change': change,
            'policy': _policy_for(key, old_policies, current_policies),
        })
    return changes


def resend_fields(changes: list[dict]) -> list[str]:
    return [
        change['key']
        for change in changes
        if change['policy'] == POLICY_RESEND
    ]


def informational_fields(changes: list[dict]) -> list[str]:
    return [
        change['key']
        for change in changes
        if change['policy'] == POLICY_INFORMATIONAL
    ]

CARD_CHURCH_KEY_BY_ATTR = {
    field.attr: field.key for field in CARD_FIELDS if field.source == 'church'
}
