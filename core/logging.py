"""Contexto de correlação e logging estruturado com redação.

Os identificadores `request_id`, `trace_id` e `span_id` vivem em contextvars
preenchidas pelo `RequestContextMiddleware` e são anexados a cada linha de log
pelo filtro `RequestContextLogFilter`. Nenhum dado pessoal deve aparecer em
logs; `redact_sensitive_data` é a última barreira contra PII acidental.
"""
import contextvars
import json
import logging
import re
from datetime import datetime, timezone

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    'request_id', default='',
)
trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    'trace_id', default='',
)
span_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    'span_id', default='',
)

_EMAIL_PATTERN = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')
_CPF_PATTERN = re.compile(r'\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b')
_SECRET_PATTERN = re.compile(
    r'(?i)\b(password|senha|token|authorization|secret|api_key)'
    r'\s*[=:]\s*\S+'
)
# Códigos de QR e hashes públicos aparecem no caminho de rotas de
# identidade. Eles são credenciais de acesso e não podem ir para logs.
_PUBLIC_TOKEN_PATH_PATTERN = re.compile(
    r'(/(?:api/accounts/public/qr|validar|cartao|perfil|formulario)/)'
    r'[A-Za-z0-9_%\-]{4,128}(?=/|[\s?#]|$)',
    re.IGNORECASE,
)


def redact_sensitive_data(value: str) -> str:
    """Mascara e-mails, CPFs e valores de credenciais em textos de log."""
    if not isinstance(value, str):
        return value
    value = _SECRET_PATTERN.sub(r'\1=***', value)
    value = _EMAIL_PATTERN.sub('***', value)
    value = _CPF_PATTERN.sub('***', value)
    value = _PUBLIC_TOKEN_PATH_PATTERN.sub(r'\1***', value)
    return value


class RequestContextLogFilter(logging.Filter):
    """Anexa os identificadores de correlação ao registro de log."""

    def filter(self, record):
        record.request_id = request_id_var.get()
        record.trace_id = trace_id_var.get()
        record.span_id = span_id_var.get()
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter texto legível (desenvolvimento) com redação de PII."""

    def format(self, record):
        return redact_sensitive_data(super().format(record))


class JsonLogFormatter(logging.Formatter):
    """Uma linha JSON por evento, com correlação e redação."""

    def format(self, record):
        payload = {
            'timestamp': datetime.fromtimestamp(
                record.created, tz=timezone.utc,
            ).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'message': redact_sensitive_data(record.getMessage()),
            'request_id': getattr(record, 'request_id', '')
            or request_id_var.get(),
            'trace_id': getattr(record, 'trace_id', '')
            or trace_id_var.get(),
            'span_id': getattr(record, 'span_id', '')
            or span_id_var.get(),
        }
        if record.exc_info:
            payload['exception'] = redact_sensitive_data(
                self.formatException(record.exc_info)
            )
        return json.dumps(payload, ensure_ascii=False)
