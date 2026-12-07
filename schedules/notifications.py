"""Notificações persistentes da Central de Escalas (F2).

Centraliza a criação de ``ScheduleNotification`` a partir dos eventos de
negócio (publicação/revisão, trocas e recusas de confirmação). O destinatário
nunca recebe notificação da própria ação; apenas usuários ativos da igreja.
"""
from accounts.models import User

from .models import (
    DepartmentMember,
    ScheduleNotification,
    ScheduleSwap,
)
from .permissions import LEADER_LEVELS, MANAGER_ROLES


class NotificationType:
    SCHEDULE_PUBLISHED = 'SCHEDULE_PUBLISHED'
    SCHEDULE_UPDATED = 'SCHEDULE_UPDATED'
    SWAP_REQUESTED = 'SWAP_REQUESTED'
    SWAP_AWAITING_APPROVAL = 'SWAP_AWAITING_APPROVAL'
    SWAP_APPROVED = 'SWAP_APPROVED'
    SWAP_DECLINED = 'SWAP_DECLINED'
    SWAP_CANCELLED = 'SWAP_CANCELLED'
    CONFIRMATION_DECLINED = 'CONFIRMATION_DECLINED'


SWAP_CLOSED_TYPES = {
    ScheduleSwap.State.DECLINED: NotificationType.SWAP_DECLINED,
    ScheduleSwap.State.CANCELLED: NotificationType.SWAP_CANCELLED,
}


def _iso(value):
    return value.isoformat() if value is not None else None


def _user_for(department_member):
    member = getattr(department_member, 'member', None)
    return getattr(member, 'user', None)


def _base_payload(schedule, allocation=None):
    activity = schedule.activity
    payload = {
        'schedule_id': schedule.pk,
        'department_id': schedule.department_id,
        'department_name': schedule.department.name,
        'activity_id': activity.pk,
        'activity_title': activity.title,
        'activity_start_at': _iso(activity.start_at),
        'activity_end_at': _iso(activity.end_at),
        'activity_location': activity.location,
    }
    if allocation is not None:
        payload.update({
            'allocation_id': allocation.pk,
            'role_name': allocation.role.name,
        })
    return payload


def create_notification(
    recipient,
    notification_type,
    *,
    schedule,
    allocation=None,
    payload=None,
    actor=None,
):
    """Cria uma notificação, ignorando o próprio autor e usuários inativos."""
    if recipient is None or not getattr(recipient, 'is_active', False):
        return None
    if actor is not None and recipient.pk == actor.pk:
        return None
    return ScheduleNotification.objects.create(
        church=schedule.church,
        recipient=recipient,
        schedule=schedule,
        allocation=allocation,
        notification_type=notification_type,
        payload=payload or {},
    )


def department_managers(department):
    """Usuários que gerenciam o departamento (líderes, coordenadores e papéis)."""
    users = {}
    memberships = (
        DepartmentMember.objects.filter(
            department=department,
            status=DepartmentMember.Status.ACTIVE,
            level__in=LEADER_LEVELS,
        )
        .select_related('member__user')
    )
    for department_member in memberships:
        user = _user_for(department_member)
        if user is not None:
            users[user.pk] = user

    global_managers = User.objects.filter(
        is_active=True,
        church_memberships__church_id=department.church_id,
        church_memberships__role__in=MANAGER_ROLES,
    )
    for user in global_managers:
        users[user.pk] = user
    return list(users.values())


def notify_schedule_published(schedule, version, actor=None):
    """Notifica os escalados na publicação (ou na revisão) da escala."""
    notification_type = (
        NotificationType.SCHEDULE_PUBLISHED
        if version <= 1
        else NotificationType.SCHEDULE_UPDATED
    )
    allocations = (
        schedule.allocations.filter(superseded_by__isnull=True)
        .select_related('role', 'department_member__member__user')
        .order_by('role__name')
    )
    grouped = {}
    for allocation in allocations:
        user = _user_for(allocation.department_member)
        if user is None:
            continue
        bucket = grouped.setdefault(user.pk, {
            'user': user,
            'roles': [],
            'allocation_ids': [],
        })
        bucket['roles'].append(allocation.role.name)
        bucket['allocation_ids'].append(allocation.pk)

    created = []
    for bucket in grouped.values():
        payload = {
            **_base_payload(schedule),
            'version': version,
            'roles': bucket['roles'],
            'allocation_ids': bucket['allocation_ids'],
        }
        notification = create_notification(
            bucket['user'],
            notification_type,
            schedule=schedule,
            payload=payload,
            actor=actor,
        )
        if notification is not None:
            created.append(notification)
    return created


def _swap_payload(swap):
    allocation = swap.allocation
    payload = _base_payload(allocation.schedule, allocation)
    payload.update({
        'swap_id': swap.pk,
        'state': swap.state,
        'original_member_name': allocation.department_member.member.name,
        'substitute_name': (
            swap.substitute.member.name if swap.substitute is not None else ''
        ),
    })
    return payload


def _notify_swap_participants(swap, notification_type, actor=None):
    schedule = swap.allocation.schedule
    payload = _swap_payload(swap)
    recipients = []
    original_user = _user_for(swap.allocation.department_member)
    recipients.append(original_user)
    if swap.substitute is not None:
        recipients.append(_user_for(swap.substitute))

    seen = set()
    created = []
    for recipient in recipients:
        if recipient is None or recipient.pk in seen:
            continue
        seen.add(recipient.pk)
        notification = create_notification(
            recipient,
            notification_type,
            schedule=schedule,
            allocation=swap.allocation,
            payload=payload,
            actor=actor,
        )
        if notification is not None:
            created.append(notification)
    return created


def notify_swap_requested(swap, actor=None):
    """Avisa o substituto escolhido que existe uma troca aguardando aceite."""
    substitute_user = _user_for(swap.substitute) if swap.substitute else None
    if substitute_user is None:
        return []
    notification = create_notification(
        substitute_user,
        NotificationType.SWAP_REQUESTED,
        schedule=swap.allocation.schedule,
        allocation=swap.allocation,
        payload=_swap_payload(swap),
        actor=actor,
    )
    return [notification] if notification is not None else []


def notify_swap_awaiting_approval(swap, actor=None):
    """Avisa os gestores do departamento sobre troca com conflito bloqueante."""
    schedule = swap.allocation.schedule
    payload = _swap_payload(swap)
    created = []
    for user in department_managers(schedule.department):
        notification = create_notification(
            user,
            NotificationType.SWAP_AWAITING_APPROVAL,
            schedule=schedule,
            allocation=swap.allocation,
            payload=payload,
            actor=actor,
        )
        if notification is not None:
            created.append(notification)
    return created


def notify_swap_approved(swap, actor=None):
    """Avisa alocado original e substituto que a troca foi concluída."""
    return _notify_swap_participants(
        swap, NotificationType.SWAP_APPROVED, actor=actor,
    )


def notify_swap_closed(swap, state, actor=None):
    """Avisa os participantes quando a troca é recusada/cancelada."""
    notification_type = SWAP_CLOSED_TYPES.get(state)
    if notification_type is None:
        return []
    return _notify_swap_participants(swap, notification_type, actor=actor)


def notify_confirmation_declined(allocation, actor=None):
    """Avisa os gestores que o colaborador recusou a escala."""
    schedule = allocation.schedule
    payload = {
        **_base_payload(schedule, allocation),
        'original_member_name': allocation.department_member.member.name,
    }
    created = []
    for user in department_managers(schedule.department):
        notification = create_notification(
            user,
            NotificationType.CONFIRMATION_DECLINED,
            schedule=schedule,
            allocation=allocation,
            payload=payload,
            actor=actor,
        )
        if notification is not None:
            created.append(notification)
    return created
