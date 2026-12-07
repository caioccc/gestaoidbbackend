"""Regras de negócio da Central de Escalas.

Concentra o que precisa ser transacional/auditável: detecção de conflitos,
publicação com snapshot de revisão, confirmação/presença e o fluxo de trocas
com lock de linha (um substituto por vaga).
"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import AuditEvent
from accounts.services import record_audit_event

from . import notifications
from .models import (
    DepartmentMember,
    Schedule,
    ScheduleAllocation,
    ScheduleRevision,
    ScheduleSwap,
)


def _bounds(start, end):
    return start, (end or start)


def _overlaps(a_start, a_end, b_start, b_end) -> bool:
    a_start, a_end = _bounds(a_start, a_end)
    b_start, b_end = _bounds(b_start, b_end)
    return a_start < b_end and b_start < a_end


def _gap_minutes(a_start, a_end, b_start, b_end) -> float:
    a_start, a_end = _bounds(a_start, a_end)
    b_start, b_end = _bounds(b_start, b_end)
    if a_end <= b_start:
        delta = b_start - a_end
    elif b_end <= a_start:
        delta = a_start - b_end
    else:
        return 0
    return delta.total_seconds() / 60


def collect_conflicts(department_member, activity, exclude_allocation=None):
    """Lista conflitos do colaborador em relação à atividade.

    Cada item traz ``kind``, ``severity`` (conforme ``conflict_policy`` do
    departamento) e dados auxiliares. A severidade é decidida pelo departamento
    da atividade alvo.
    """
    from .models import ScheduleAllocation as Allocation

    department = activity.department
    policy = department.conflict_policy or {}
    min_interval = int(policy.get('min_interval_minutes') or 0)
    conflicts = []

    def add(kind, message, **extra):
        conflicts.append({
            'kind': kind,
            'severity': department.get_conflict_severity(kind),
            'message': message,
            **extra,
        })

    if department_member.status == DepartmentMember.Status.SUSPENDED:
        add('suspended', 'Colaborador suspenso no departamento.')
    elif department_member.status != DepartmentMember.Status.ACTIVE:
        add('inactive', 'Colaborador inativo no departamento.')

    qs = (
        Allocation.objects.filter(
            department_member=department_member,
            superseded_by__isnull=True,
        )
        .select_related('schedule__activity')
    )
    if exclude_allocation is not None:
        qs = qs.exclude(pk=exclude_allocation.pk)

    seen_activities = set()
    for alloc in qs:
        other = alloc.schedule.activity
        if other.pk == activity.pk or other.pk in seen_activities:
            continue
        seen_activities.add(other.pk)
        if _overlaps(activity.start_at, activity.end_at, other.start_at, other.end_at):
            add(
                'overlap',
                f'Conflito de horário com "{other.title}".',
                allocation_id=alloc.pk,
                schedule_id=alloc.schedule_id,
            )
        elif min_interval > 0:
            gap = _gap_minutes(
                activity.start_at, activity.end_at, other.start_at, other.end_at,
            )
            if 0 <= gap < min_interval:
                add(
                    'min_interval',
                    (
                        f'Intervalo de {gap:.0f} min com "{other.title}" '
                        f'(mínimo {min_interval} min).'
                    ),
                    allocation_id=alloc.pk,
                    schedule_id=alloc.schedule_id,
                )

    unavailabilities = getattr(department_member, 'unavailabilities').all()
    for unavailable in unavailabilities:
        if _overlaps(
            activity.start_at, activity.end_at,
            unavailable.start_at, unavailable.end_at,
        ):
            add(
                'unavailable',
                'Colaborador marcou indisponibilidade neste horário.',
                unavailability_id=unavailable.pk,
            )
            break

    return conflicts


def has_blocking(conflicts) -> bool:
    return any(item.get('severity') == 'BLOCKING' for item in conflicts)


def _iso(value):
    return value.isoformat() if value is not None else None


def build_snapshot(schedule):
    """Snapshot JSON-seguro da escala no momento da publicação."""
    activity = schedule.activity
    allocations = (
        schedule.allocations.select_related(
            'department_member__member', 'role',
        ).order_by('role__name', 'department_member__member__name')
    )
    return {
        'schedule': {
            'id': schedule.pk,
            'status': schedule.status,
            'period_start': _iso(schedule.period_start),
            'period_end': _iso(schedule.period_end),
            'notes': schedule.notes,
        },
        'department': {
            'id': schedule.department_id,
            'name': schedule.department.name,
        },
        'activity': {
            'id': activity.pk,
            'title': activity.title,
            'start_at': _iso(activity.start_at),
            'end_at': _iso(activity.end_at),
            'location': activity.location,
        },
        'allocations': [
            {
                'id': alloc.pk,
                'member_id': alloc.department_member.member_id,
                'member_name': alloc.department_member.member.name,
                'role': alloc.role.name,
                'confirmation_status': alloc.confirmation_status,
                'attendance_status': alloc.attendance_status,
                'is_substitute': alloc.is_substitute,
                'original_allocation': alloc.original_allocation_id,
            }
            for alloc in allocations
        ],
    }


def revise_published_schedule(
    schedule,
    actor,
    *,
    reason='',
    request=None,
    affected_allocation_ids=None,
):
    """Registra revisão pós-publicação e reseta confirmações afetadas.

    ``affected_allocation_ids=None`` significa "todas as alocações ativas".
    Retorna a revisão criada ou ``None`` quando a escala não está publicada.
    """
    with transaction.atomic():
        locked = Schedule.objects.select_for_update().get(pk=schedule.pk)
        if locked.status != Schedule.Status.PUBLISHED:
            return None
        current = (
            ScheduleRevision.objects.filter(schedule=locked)
            .aggregate(version=Max('version'))
            .get('version')
            or 0
        )
        version = current + 1
        snapshot = build_snapshot(locked)
        revision = ScheduleRevision.objects.create(
            schedule=locked,
            version=version,
            snapshot=snapshot,
            reason=reason or '',
            created_by=actor,
        )

        allocations = locked.allocations.filter(superseded_by__isnull=True)
        if affected_allocation_ids is not None:
            affected = allocations.filter(pk__in=affected_allocation_ids)
        else:
            affected = allocations
        affected_ids = list(affected.values_list('id', flat=True))
        if affected_ids:
            ScheduleAllocation.objects.filter(pk__in=affected_ids).update(
                confirmation_status=ScheduleAllocation.ConfirmationStatus.PENDING,
                confirmation_updated_at=None,
                confirmation_updated_by=None,
            )

        notifications.notify_schedule_published(locked, version, actor=actor)
    return revision


def publish_schedule(schedule, actor, reason='', request=None):
    """Publica a escala e grava uma revisão imutável (versão incrementada)."""
    with transaction.atomic():
        locked = Schedule.objects.select_for_update().get(pk=schedule.pk)
        current = (
            ScheduleRevision.objects.filter(schedule=locked)
            .aggregate(version=Max('version'))
            .get('version')
            or 0
        )
        version = current + 1
        snapshot = build_snapshot(locked)
        revision = ScheduleRevision.objects.create(
            schedule=locked,
            version=version,
            snapshot=snapshot,
            reason=reason or '',
            created_by=actor,
        )
        locked.status = Schedule.Status.PUBLISHED
        locked.published_at = timezone.now()
        locked.published_by = actor
        locked.save(update_fields=[
            'status', 'published_at', 'published_by', 'updated_at',
        ])
        notifications.notify_schedule_published(locked, version, actor=actor)
    record_audit_event(
        action=AuditEvent.Action.ACTION_PERFORMED,
        result=AuditEvent.Result.SUCCESS,
        actor=actor,
        church=locked.church,
        entity_type=AuditEvent.EntityType.NONE,
        entity_id=locked.pk,
        metadata={
            'source': 'schedules',
            'schedule_id': locked.pk,
            'department_id': locked.department_id,
            'version': version,
        },
        request=request,
    )
    return revision


def set_allocation_confirmation(allocation, status, actor, request=None):
    allocation.set_confirmation(status, actor=actor)
    if status == ScheduleAllocation.ConfirmationStatus.DECLINED:
        notifications.notify_confirmation_declined(allocation, actor=actor)
    record_audit_event(
        action=AuditEvent.Action.ACTION_PERFORMED,
        result=AuditEvent.Result.SUCCESS,
        actor=actor,
        church=allocation.schedule.church,
        entity_type=AuditEvent.EntityType.NONE,
        entity_id=allocation.pk,
        metadata={
            'source': 'schedules',
            'allocation_id': allocation.pk,
            'schedule_id': allocation.schedule_id,
            'reason_code': status,
        },
        request=request,
    )
    return allocation


def set_allocation_attendance(allocation, status, actor, request=None):
    allocation.set_attendance(status, actor=actor)
    record_audit_event(
        action=AuditEvent.Action.ACTION_PERFORMED,
        result=AuditEvent.Result.SUCCESS,
        actor=actor,
        church=allocation.schedule.church,
        entity_type=AuditEvent.EntityType.NONE,
        entity_id=allocation.pk,
        metadata={
            'source': 'schedules',
            'allocation_id': allocation.pk,
            'schedule_id': allocation.schedule_id,
            'reason_code': status,
        },
        request=request,
    )
    return allocation


def approve_swap(swap, actor, note='', request=None, force=False):
    """Conclui a troca criando a alocação substituta.

    Auto-aprova quando não há conflito bloqueante; havendo, apenas encaminha
    para aprovação do coordenador. Com ``force=True`` (gestor), o conflito é
    sobrescrito com registro em auditoria. O lock garante um único substituto
    por vaga.
    """
    with transaction.atomic():
        allocation = ScheduleAllocation.objects.select_for_update().get(
            pk=swap.allocation_id,
        )
        if allocation.superseded_by_id:
            raise ValidationError({
                'detail': 'Esta alocação já foi substituída.',
            })
        substitute = swap.substitute
        if substitute is None:
            raise ValidationError({'detail': 'Substituto não definido.'})
        if substitute.status != DepartmentMember.Status.ACTIVE:
            raise ValidationError({
                'detail': 'O substituto precisa estar ativo no departamento.',
            })

        conflicts = collect_conflicts(
            substitute, allocation.schedule.activity,
            exclude_allocation=allocation,
        )
        if has_blocking(conflicts) and not force:
            swap.state = ScheduleSwap.State.AWAITING_APPROVAL
            swap.resolution_note = note or swap.resolution_note
            swap.save(update_fields=['state', 'resolution_note'])
            notifications.notify_swap_awaiting_approval(swap, actor=actor)
            record_audit_event(
                action=AuditEvent.Action.ACTION_PERFORMED,
                result=AuditEvent.Result.SUCCESS,
                actor=actor,
                church=allocation.schedule.church,
                entity_type=AuditEvent.EntityType.NONE,
                entity_id=swap.pk,
                metadata={
                    'source': 'schedules',
                    'swap_id': swap.pk,
                    'allocation_id': allocation.pk,
                    'schedule_id': allocation.schedule_id,
                    'reason_code': 'FORCED_APPROVAL' if force else 'AWAITING_APPROVAL',
                },
                request=request,
            )
            return swap, conflicts

        try:
            new_allocation = ScheduleAllocation.objects.create(
                schedule=allocation.schedule,
                department_member=substitute,
                role=allocation.role,
                is_substitute=True,
                original_allocation=allocation,
                notes=f'Substituição de {allocation.department_member.member.name}',
            )
        except IntegrityError as exc:
            raise ValidationError({
                'detail': (
                    'O substituto já está escalado na mesma função desta escala.'
                ),
            }) from exc

        allocation.superseded_by = new_allocation
        allocation.save(update_fields=['superseded_by', 'updated_at'])

        swap.state = ScheduleSwap.State.APPROVED
        swap.resolved_at = timezone.now()
        swap.resolved_by = actor
        swap.resolution_note = note or swap.resolution_note
        swap.save(update_fields=[
            'state', 'resolved_at', 'resolved_by', 'resolution_note',
        ])
        notifications.notify_swap_approved(swap, actor=actor)

    record_audit_event(
        action=AuditEvent.Action.ACTION_PERFORMED,
        result=AuditEvent.Result.SUCCESS,
        actor=actor,
        church=allocation.schedule.church,
        entity_type=AuditEvent.EntityType.NONE,
        entity_id=swap.pk,
        metadata={
            'source': 'schedules',
            'swap_id': swap.pk,
            'allocation_id': allocation.pk,
            'schedule_id': allocation.schedule_id,
            'reason_code': 'FORCED_APPROVAL' if force else 'APPROVED',
        },
        request=request,
    )
    return swap, conflicts


def close_swap(swap, state, actor, note='', request=None):
    """Encerra uma troca (recusa/cancelamento) sem criar alocação."""
    swap.state = state
    swap.resolved_at = timezone.now()
    swap.resolved_by = actor
    if note:
        swap.resolution_note = note
    swap.save(update_fields=[
        'state', 'resolved_at', 'resolved_by', 'resolution_note',
    ])
    notifications.notify_swap_closed(swap, state, actor=actor)
    record_audit_event(
        action=AuditEvent.Action.ACTION_PERFORMED,
        result=AuditEvent.Result.SUCCESS,
        actor=actor,
        church=swap.allocation.schedule.church,
        entity_type=AuditEvent.EntityType.NONE,
        entity_id=swap.pk,
        metadata={
            'source': 'schedules',
            'swap_id': swap.pk,
            'reason_code': state,
        },
        request=request,
    )
    return swap
