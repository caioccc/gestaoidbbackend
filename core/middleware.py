"""Middleware de correlação de requisições e auditoria de ações.

`RequestContextMiddleware` lê/gera `X-Request-ID` e `traceparent` (W3C),
publica os identificadores em contextvars e ecoa os cabeçalhos na resposta.

`AuditMiddleware` registra, para todos os papéis, uma linha por requisição
auditada: escritas (`ACTION_PERFORMED`) e leituras sensíveis da allowlist
(`SENSITIVE_READ`). Gestão de usuários tem eventos detalhados emitidos pelos
próprios viewsets; negações na camada de permissão são registradas aqui.
"""
import logging
import re
import secrets
import uuid

from django.conf import settings

from core.logging import request_id_var, span_id_var, trace_id_var

logger = logging.getLogger(__name__)

WRITE_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})
DENIED_STATUS_CODES = frozenset({401, 403})

_REQUEST_ID_PATTERN = re.compile(r'^[A-Za-z0-9._-]{8,64}$')
_TRACEPARENT_PATTERN = re.compile(
    r'^00-(?P<trace_id>[0-9a-f]{32})-(?P<span_id>[0-9a-f]{16})-[0-9a-f]{2}$'
)


def _request_id_from_header(request) -> str:
    candidate = (request.headers.get('X-Request-ID') or '').strip()
    if _REQUEST_ID_PATTERN.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


def _trace_context_from_header(request) -> tuple[str, str]:
    header = (request.headers.get('traceparent') or '').strip()
    match = _TRACEPARENT_PATTERN.fullmatch(header)
    if match:
        # Preserva a trace do cliente e abre um span próprio no servidor.
        return match.group('trace_id'), secrets.token_hex(8)
    return uuid.uuid4().hex, secrets.token_hex(8)


class RequestContextMiddleware:
    """Publica request_id/trace_id/span_id e ecoa os cabeçalhos de correlação."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = _request_id_from_header(request)
        trace_id, span_id = _trace_context_from_header(request)

        request.request_id = request_id
        request.trace_id = trace_id
        request.span_id = span_id

        # Os valores permanecem no contextvar até a próxima requisição: o
        # handler do Django registra respostas 4xx/5xx fora da cadeia de
        # middleware, depois deste retorno. Cada requisição sobrescreve os
        # valores no início, então não há vazamento entre requisições.
        request_id_var.set(request_id)
        trace_id_var.set(trace_id)
        span_id_var.set(span_id)

        response = self.get_response(request)

        response['X-Request-ID'] = request_id
        response['traceparent'] = f'00-{trace_id}-{span_id}-01'
        return response


def _audit_result(status_code: int):
    from accounts.models import AuditEvent

    if status_code < 400:
        return AuditEvent.Result.SUCCESS
    if status_code in DENIED_STATUS_CODES:
        return AuditEvent.Result.DENIED
    return AuditEvent.Result.ERROR


def _audited_actor(request):
    """Ator autenticado pela JWT, exposto pela autenticação customizada."""
    return getattr(request, 'audit_actor', None)


class AuditMiddleware:
    """Auditoria genérica de escritas e leituras sensíveis de todos os papéis."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            self._record_when_needed(request, response)
        except Exception:  # noqa: BLE001
            logger.exception('Falha ao registrar auditoria da requisição.')
        return response

    def _record_when_needed(self, request, response):
        if not request.path.startswith('/api/'):
            return

        route = self._route_name(request)
        detailed_routes = getattr(
            settings, 'AUDIT_DETAILED_USER_MANAGEMENT_ROUTES', frozenset(),
        )
        if route in detailed_routes:
            self._record_user_management_denial(request, response, route)
            return

        action = self._action_for(request, route)
        if action is None:
            return

        from accounts.models import AuditEvent
        from accounts.services import record_audit_event

        record_audit_event(
            action=action,
            result=_audit_result(response.status_code),
            actor=_audited_actor(request),
            church=self._church(request),
            method=request.method,
            route=route,
            status_code=response.status_code,
            request=request,
        )

    def _record_user_management_denial(self, request, response, route):
        """Negação na camada de permissão não chega ao viewset: audita aqui."""
        if response.status_code not in DENIED_STATUS_CODES:
            return
        if getattr(request, 'audit_event_recorded', False):
            return

        from accounts.models import AuditEvent
        from accounts.services import record_audit_event

        record_audit_event(
            action=AuditEvent.Action.USER_MANAGEMENT_DENIED,
            result=AuditEvent.Result.DENIED,
            actor=_audited_actor(request),
            church=self._church(request),
            entity_type=AuditEvent.EntityType.MEMBERSHIP,
            entity_id=request.resolver_match.kwargs.get('membership_pk')
            if request.resolver_match
            else None,
            method=request.method,
            route=route,
            status_code=response.status_code,
            metadata={'reason_code': 'permission_denied'},
            request=request,
        )

    def _action_for(self, request, route):
        from accounts.models import AuditEvent

        skip_routes = getattr(
            settings, 'AUDIT_GENERIC_SKIP_ROUTES', frozenset(),
        )
        if route in skip_routes:
            return None
        if request.method in WRITE_METHODS:
            return AuditEvent.Action.ACTION_PERFORMED

        sensitive_reads = getattr(
            settings, 'AUDIT_SENSITIVE_READ_URL_NAMES', frozenset(),
        )
        if request.method == 'GET' and route in sensitive_reads:
            return AuditEvent.Action.SENSITIVE_READ
        return None

    def _route_name(self, request) -> str:
        match = request.resolver_match
        if match and match.url_name:
            return match.url_name
        return request.path

    def _church(self, request):
        actor = _audited_actor(request)
        return getattr(actor, 'church', None)
