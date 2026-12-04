"""Ciclo de entrega da carteirinha e detecção genérica de mudanças."""
from django.db.models import Q
from django.utils import timezone

from .card_fields import (
    CARD_SCHEMA_VERSION,
    build_card_snapshot,
    diff_card_snapshot,
    informational_fields,
    resend_fields,
)
from .models import Member


STATE_NEVER_SENT = 'NEVER_SENT'
STATE_AWAITING_SEND = 'AWAITING_SEND'
STATE_SENT = 'SENT'
STATE_RECEIVED = 'RECEIVED'
STATE_NEEDS_RESEND = 'NEEDS_RESEND'
STATE_BLOCKED = 'BLOCKED'

STATE_CHOICES = (
    STATE_NEVER_SENT,
    STATE_AWAITING_SEND,
    STATE_SENT,
    STATE_RECEIVED,
    STATE_NEEDS_RESEND,
    STATE_BLOCKED,
)


def card_state(member, *, blocked=False) -> str:
    """Estado atual do ciclo de entrega, com prioridade para o bloqueio."""
    if getattr(member, 'card_digital_needs_resend', False):
        return STATE_NEEDS_RESEND
    if getattr(member, 'card_digital_received', False):
        return STATE_RECEIVED
    if blocked:
        return STATE_BLOCKED
    if getattr(member, 'card_digital_sent', False):
        return STATE_SENT
    if getattr(member, 'card_digital_ever_sent', False):
        return STATE_AWAITING_SEND
    return STATE_NEVER_SENT


def reset_delivery_cycle(member_ids) -> None:
    """Inicia um novo ciclo ao gerar link, preservando o histórico."""
    member_ids = [member_id for member_id in member_ids if member_id]
    if not member_ids:
        return
    Member.objects.filter(pk__in=member_ids).update(
        card_digital_sent=False,
        card_digital_received=False,
        card_digital_needs_resend=False,
        card_digital_changed_fields=[],
        card_digital_info_fields=[],
        card_digital_needs_resend_at=None,
        card_digital_info_changed_at=None,
    )


def mark_delivery(member, *, received: bool, when=None) -> None:
    """Marca o ciclo atual como enviado (e opcionalmente recebido)."""
    if member is None or member.pk is None:
        return
    now = when or timezone.now()
    snapshot = build_card_snapshot(member)
    fields = {
        'card_digital_ever_sent': True,
        'card_digital_sent': True,
        'card_digital_received': bool(received),
        'card_digital_needs_resend': False,
        'card_digital_changed_fields': [],
        'card_digital_info_fields': [],
        'card_digital_needs_resend_at': None,
        'card_digital_info_changed_at': None,
        'card_digital_snapshot': snapshot,
    }
    Member.objects.filter(pk=member.pk).update(**fields)


def refresh_member_card_state(member) -> None:
    """Compara o cartão atual com o snapshot entregue e sinaliza a diferença.

    Só age em ciclos já enviados/recebidos. Antes disso, o próximo envio vai
    fotografar a versão atual e não há nada desatualizado.
    """
    if member is None or member.pk is None:
        return
    if not (
        getattr(member, 'card_digital_sent', False)
        or getattr(member, 'card_digital_received', False)
    ):
        return

    current = build_card_snapshot(member)
    snapshot = getattr(member, 'card_digital_snapshot', None) or {}
    if not snapshot:
        changes = [{'key': 'legacy', 'change': 'added', 'policy': 'resend'}]
    else:
        changes = diff_card_snapshot(snapshot, current)

    needs_resend = resend_fields(changes)
    info_fields = informational_fields(changes)
    now = timezone.now()
    Member.objects.filter(pk=member.pk).update(
        card_digital_needs_resend=bool(needs_resend),
        card_digital_changed_fields=list(dict.fromkeys(needs_resend)),
        card_digital_needs_resend_at=now if needs_resend else None,
        card_digital_info_fields=list(dict.fromkeys(info_fields)),
        card_digital_info_changed_at=now if info_fields else None,
    )


def refresh_church_card_state(church, changed_keys=None) -> None:
    """Reavalia os membros já entregues quando a configuração da igreja muda."""
    if church is None:
        return
    members = Member.objects.filter(church=church).filter(
        Q(card_digital_sent=True) | Q(card_digital_received=True)
    )
    for member in members.iterator():
        refresh_member_card_state(member)


def snapshot_is_current(member) -> bool:
    if not getattr(member, 'card_digital_snapshot', None):
        return False
    return not diff_card_snapshot(
        member.card_digital_snapshot,
        build_card_snapshot(member),
    )


__all__ = [
    'STATE_AWAITING_SEND',
    'STATE_BLOCKED',
    'STATE_CHOICES',
    'STATE_NEEDS_RESEND',
    'STATE_NEVER_SENT',
    'STATE_RECEIVED',
    'STATE_SENT',
    'build_card_snapshot',
    'card_state',
    'mark_delivery',
    'refresh_church_card_state',
    'refresh_member_card_state',
    'reset_delivery_cycle',
    'snapshot_is_current',
]
