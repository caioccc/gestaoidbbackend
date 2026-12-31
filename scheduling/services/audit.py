"""Fachada de auditoria do módulo de escalas.

A trilha é append-only e nunca recebe corpo de requisição, motivo de ausência,
telefone, CPF, e-mail ou token. Apenas chaves operacionais pré-aprovadas são
repassadas para `accounts.services.record_audit_event`.
"""
import logging

from accounts.models import AuditEvent
from accounts.services import record_audit_event

logger = logging.getLogger(__name__)

# Subconjunto das chaves já aprovadas em `accounts.services`. Mantido pequeno
# de propósito: qualquer metadado novo exige revisão de privacidade.
ALLOWED_METADATA_KEYS = frozenset({
    'source',
    'reason_code',
    'channel',
    'count',
    'scope_type',
    # Reuso de escala: apenas IDs internos, contagens e booleano, sem PII.
    'source_activity_id',
    'include_people',
    'skipped_count',
})

FORBIDDEN_METADATA_KEYS = frozenset({
    'reason_text',
    'reason',
    'phone',
    'phone_number',
    'manual_phone',
    'cpf',
    'email',
    'token',
    'request_body',
    'password',
})


def _safe_metadata(metadata):
    """Descarta qualquer chave não aprovada ou potencialmente pessoal."""
    if not isinstance(metadata, dict):
        return {}
    return {
        key: value
        for key, value in metadata.items()
        if key in ALLOWED_METADATA_KEYS and key not in FORBIDDEN_METADATA_KEYS
    }


def record_event(
    *,
    action,
    result=AuditEvent.Result.SUCCESS,
    actor=None,
    church=None,
    entity_type=AuditEvent.EntityType.NONE,
    entity_id=None,
    metadata=None,
    request=None,
):
    """Registra um evento de escala sem interromper a ação original."""
    try:
        return record_audit_event(
            action=action,
            result=result,
            actor=actor,
            church=church,
            entity_type=entity_type,
            entity_id=entity_id,
            metadata=_safe_metadata(metadata),
            request=request,
        )
    except Exception:  # noqa: BLE001
        logger.exception('Falha ao registrar auditoria de escalas.')
        return None


def record_scope_denied(*, actor, department, request=None):
    """Audita a tentativa de operar fora do escopo do departamento."""
    return record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=actor,
        church=department.church,
        entity_type=AuditEvent.EntityType.DEPARTMENT,
        entity_id=department.pk,
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


def _absence_church(absence_notice):
    if absence_notice is None:
        return None
    if absence_notice.participation_id:
        return absence_notice.participation.scale.activity.church
    if absence_notice.group_assignment_id:
        return absence_notice.group_assignment.scale.activity.church
    if absence_notice.department_assignment_id:
        return absence_notice.department_assignment.scale.activity.church
    return None


def record_reason_viewed(*, actor, absence_notice, request=None):
    """Audita a leitura autorizada do motivo, sem o conteúdo do motivo."""
    return record_event(
        action=AuditEvent.Action.SCHEDULE_REASON_VIEWED,
        actor=actor,
        church=_absence_church(absence_notice),
        entity_type=AuditEvent.EntityType.ABSENCE,
        entity_id=getattr(absence_notice, 'pk', None),
        metadata={},
        request=request,
    )


def record_reason_denied(*, actor, absence_notice, request=None):
    """Audita a negativa de leitura do motivo, sem o conteúdo do motivo."""
    return record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=actor,
        church=_absence_church(absence_notice),
        entity_type=AuditEvent.EntityType.ABSENCE,
        entity_id=getattr(absence_notice, 'pk', None),
        metadata={'reason_code': 'reason_forbidden'},
        request=request,
    )
