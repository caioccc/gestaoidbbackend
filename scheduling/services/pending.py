"""Ciência de pendências conhecidas (US8) e encerramento de avisos (US4).

A ciência é um registro de governança: não preenche vaga, não confirma
ninguém, não altera a versão da escala e nunca esconde o estado real. Ela é
invalidada automaticamente quando a assinatura das pendências (ou a versão da
escala) muda. A assinatura usa apenas identificadores, contagens e estados —
sem nomes, motivos ou telefones.
"""
import hashlib
import json
from datetime import timezone as datetime_timezone

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import AuditEvent

from scheduling.exceptions import NoPendingToAcknowledge
from scheduling.models import (
    AbsenceNotice,
    ActivityDepartment,
    ActivityPosition,
    Department,
    PendingAcknowledgment,
    Scale,
    ScaleSection,
)
from scheduling.services import audit


# --------------------------------------------------------------------------- #
# Estado pendente real e assinatura
# --------------------------------------------------------------------------- #
def pending_summary_from_row(row):
    """Pendência real: vaga aberta ou confirmação pendente em escala publicada."""
    missing = 0
    pending_confirmations = 0
    scale = row.get('scale')
    eligible = (
        row.get('lifecycle') != 'CANCELLED'
        and bool(row.get('requires_scale'))
        and scale is not None
        and scale.get('status') == 'PUBLISHED'
    )
    if eligible:
        for department in row.get('departments', []):
            missing += max(
                (department.get('required', 0) or 0)
                - (department.get('filled', 0) or 0),
                0,
            )
            pending_confirmations += (
                department.get('pending_confirmation', 0) or 0
            )
    return {
        'has_pending': missing > 0 or pending_confirmations > 0,
        'missing': missing,
        'pending_confirmations': pending_confirmations,
    }


def pending_state_fingerprint(row):
    """Assinatura estável do estado pendente + versão para invalidação."""
    scale = row.get('scale') or {}
    payload = {
        'version': scale.get('version') or 0,
        'scale_status': scale.get('status') or '',
        'lifecycle': row.get('lifecycle') or '',
        'requires_scale': bool(row.get('requires_scale')),
        'departments': [
            {
                'id': department['id'],
                'required': department['required'],
                'filled': department['filled'],
                'confirmed': department['confirmed'],
                'pending_confirmation': department[
                    'pending_confirmation'
                ],
                'status': department['status'],
                'positions': [
                    {
                        'id': position['id'],
                        'required': position['required'],
                        'filled': position['filled'],
                        'state': position['state'],
                        'people': sorted(
                            person['status']
                            for person in position.get('people', [])
                        ),
                    }
                    for position in sorted(
                        department.get('positions', []),
                        key=lambda item: item['id'],
                    )
                ],
                'group_assignments': sorted(
                    (item['id'], item['status'])
                    for item in department.get('group_assignments', [])
                ),
                'department_assignments': sorted(
                    (item['id'], item['status'])
                    for item in department.get(
                        'department_assignments', [],
                    )
                ),
            }
            for department in sorted(
                row.get('departments', []),
                key=lambda item: item['id'],
            )
        ],
    }
    digest = hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(',', ':'),
        ).encode('utf-8'),
    ).hexdigest()
    return f'{scale.get("version") or 0}:{digest}'


def _invalidation_reason(active_record, fingerprint, summary):
    if not summary['has_pending']:
        return 'pending_resolved'
    stored_version = (active_record.state_fingerprint or '').split(':', 1)[0]
    current_version = fingerprint.split(':', 1)[0]
    if stored_version != current_version:
        return 'new_version'
    return 'state_changed'


def pending_acknowledgment_payload(record):
    """Resumo seguro da ciência; sem PII além do nome de quem registrou."""
    if record is None:
        return None
    acknowledged_by = (
        record.acknowledged_by if record.acknowledged_by_id else None
    )
    return {
        'id': record.id,
        'active': record.active,
        'acknowledged_by_name': (
            getattr(acknowledged_by, 'name', '') or ''
        ),
        'acknowledged_at': _iso(record.acknowledged_at),
        'reason_category': record.reason_category,
        'invalidated_at': _iso(record.invalidated_at),
        'invalidated_reason': record.invalidated_reason,
        'undone_at': _iso(record.undone_at),
        'scope_department': record.scope_department_id,
    }


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime_timezone.utc)
    return (
        value.astimezone(datetime_timezone.utc)
        .isoformat()
        .replace('+00:00', 'Z')
    )


# --------------------------------------------------------------------------- #
# Sincronização e invalidação
# --------------------------------------------------------------------------- #
def sync_pending_acknowledgment(
    activity, row, active_record, latest_record, *, actor=None, request=None,
):
    """Invalida a ciência ativa se o estado pendente ou a versão mudou."""
    summary = pending_summary_from_row(row)
    fingerprint = pending_state_fingerprint(row)
    if active_record is not None:
        stale = (
            not summary['has_pending']
            or active_record.state_fingerprint != fingerprint
        )
        if stale:
            reason = _invalidation_reason(
                active_record, fingerprint, summary,
            )
            active_record.active = False
            active_record.invalidated_at = timezone.now()
            active_record.invalidated_reason = reason
            active_record.invalidated_by = actor
            active_record.save(update_fields=[
                'active', 'invalidated_at', 'invalidated_reason',
                'invalidated_by', 'updated_at',
            ])
            audit.record_event(
                action=(
                    AuditEvent.Action
                    .SCHEDULE_PENDING_ACKNOWLEDGMENT_INVALIDATED
                ),
                actor=actor,
                church=activity.church,
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=activity.id,
                metadata={
                    'source': 'app',
                    'reason_code': reason,
                    'scope_type': (
                        'department'
                        if active_record.scope_department_id
                        else 'church'
                    ),
                },
                request=request,
            )
            latest_record = active_record
            active_record = None
    return active_record, latest_record, summary, fingerprint


def latest_pending_acknowledgment(activity):
    return (
        PendingAcknowledgment.objects.filter(activity=activity)
        .select_related('acknowledged_by')
        .order_by('-acknowledged_at', '-id')
        .first()
    )


def refresh_pending_acknowledgment(activity, request=None):
    """Reavalia a ciência após uma mudança de estado da atividade."""
    from scheduling.services.alerts import build_activity_row

    return build_activity_row(activity, request=request)


# --------------------------------------------------------------------------- #
# Registro, desfazer e encerramento de avisos
# --------------------------------------------------------------------------- #
def _absence_notice_church(notice):
    if notice.participation_id:
        return notice.participation.scale.activity.church
    if notice.group_assignment_id:
        return notice.group_assignment.scale.activity.church
    if notice.department_assignment_id:
        return notice.department_assignment.scale.activity.church
    return None


def close_absence_notice(
    notice, actor=None, request=None, reason_code='absence_closed',
):
    """Encerra um aviso OPEN preservando o motivo e auditando sem PII."""
    if notice is None or notice.status != AbsenceNotice.Status.OPEN:
        return notice
    notice.status = AbsenceNotice.Status.CLOSED
    notice.closed_at = timezone.now()
    notice.save(update_fields=['status', 'closed_at', 'updated_at'])
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_UPDATED,
        actor=actor,
        church=_absence_notice_church(notice),
        entity_type=AuditEvent.EntityType.ABSENCE,
        entity_id=notice.id,
        metadata={
            'source': 'leader' if actor is not None else 'app',
            'reason_code': reason_code,
        },
        request=request,
    )
    return notice


def close_open_absence_notices_for_activity(
    activity, actor=None, request=None,
    reason_code='absence_closed_acknowledgment',
):
    """Encerra os avisos abertos ligados à atividade (ciência da US8)."""
    notices = (
        AbsenceNotice.objects.filter(status=AbsenceNotice.Status.OPEN)
        .filter(
            Q(participation__scale__activity=activity)
            | Q(group_assignment__scale__activity=activity)
            | Q(department_assignment__scale__activity=activity)
        )
        .select_related(
            'participation__scale__activity__church',
            'group_assignment__scale__activity__church',
            'department_assignment__scale__activity__church',
        )
        .order_by('id')
    )
    for notice in notices:
        close_absence_notice(
            notice, actor=actor, request=request, reason_code=reason_code,
        )


def close_open_absence_notice_for_participation(
    participation, actor=None, request=None,
    reason_code='absence_closed_substitution',
):
    notice = (
        AbsenceNotice.objects.filter(
            participation=participation,
            status=AbsenceNotice.Status.OPEN,
        )
        .select_related('participation__scale__activity__church')
        .first()
    )
    if notice is not None:
        close_absence_notice(
            notice, actor=actor, request=request, reason_code=reason_code,
        )


def resolve_scope_department(actor, activity):
    """Departamento do escopo de quem registrou, quando inequívoco."""
    if actor is None:
        return None
    from accounts.permissions import is_admin
    from scheduling.permissions import (
        can_manage_church_activities,
        get_team_manage_scope,
        is_activity_scale_coordinator,
    )

    church = activity.church
    if (
        is_admin(actor)
        or can_manage_church_activities(actor, church)
        or is_activity_scale_coordinator(actor, activity)
    ):
        return None
    scope = get_team_manage_scope(actor, church)
    if not scope:
        return None
    activity_department_ids = set(
        ActivityDepartment.objects.filter(
            activity=activity,
        ).values_list('department_id', flat=True),
    ) | set(
        ActivityPosition.objects.filter(
            activity=activity,
        ).values_list('department_id', flat=True),
    ) | set(
        ScaleSection.objects.filter(
            scale__activity=activity,
        ).values_list('department_id', flat=True),
    )
    candidates = [
        department_id for department_id in scope
        if department_id in activity_department_ids
    ]
    if len(candidates) == 1:
        return Department.objects.filter(pk=candidates[0]).first()
    if len(scope) == 1:
        department_id = next(iter(scope))
        return Department.objects.filter(pk=department_id).first()
    return None


def record_pending_acknowledgment(
    activity, actor, *, reason_category='', undo=False, request=None,
):
    """Registra ou desfaz a ciência e devolve o payload seguro."""
    from scheduling.services.alerts import build_activity_row

    row = build_activity_row(activity, request=request)
    summary = pending_summary_from_row(row)
    fingerprint = pending_state_fingerprint(row)
    scale = Scale.objects.filter(activity=activity).first()
    version = scale.version if scale is not None else 0
    active = (
        PendingAcknowledgment.objects.filter(
            activity=activity, active=True,
        )
        .select_related('acknowledged_by')
        .first()
    )
    if undo:
        if active is None:
            latest = latest_pending_acknowledgment(activity)
            return {
                'pending_acknowledgment': pending_acknowledgment_payload(
                    latest,
                ),
                'version': version,
            }
        active.active = False
        active.undone_by = actor
        active.undone_at = timezone.now()
        active.save(update_fields=[
            'active', 'undone_by', 'undone_at', 'updated_at',
        ])
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGED,
            actor=actor,
            church=activity.church,
            entity_type=AuditEvent.EntityType.ACTIVITY,
            entity_id=activity.id,
            metadata={
                'source': 'app',
                'reason_code': 'undo',
                'scope_type': (
                    'department'
                    if active.scope_department_id else 'church'
                ),
            },
            request=request,
        )
        return {
            'pending_acknowledgment': pending_acknowledgment_payload(
                active,
            ),
            'version': version,
        }
    if active is not None:
        return {
            'pending_acknowledgment': pending_acknowledgment_payload(active),
            'version': version,
        }
    if not summary['has_pending']:
        raise NoPendingToAcknowledge()
    with transaction.atomic():
        close_open_absence_notices_for_activity(
            activity, actor=actor, request=request,
            reason_code='absence_closed_acknowledgment',
        )
        record = PendingAcknowledgment.objects.create(
            church=activity.church,
            activity=activity,
            scope_department=resolve_scope_department(actor, activity),
            acknowledged_by=actor,
            acknowledged_at=timezone.now(),
            reason_category=reason_category or '',
            state_fingerprint=fingerprint,
            active=True,
        )
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_PENDING_ACKNOWLEDGED,
        actor=actor,
        church=activity.church,
        entity_type=AuditEvent.EntityType.ACTIVITY,
        entity_id=activity.id,
        metadata={
            'source': 'app',
            'scope_type': (
                'department' if record.scope_department_id else 'church'
            ),
        },
        request=request,
    )
    return {
        'pending_acknowledgment': pending_acknowledgment_payload(record),
        'version': version,
    }
