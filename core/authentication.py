"""Autenticação JWT que expõe o ator para a auditoria da requisição."""
from rest_framework_simplejwt.authentication import JWTAuthentication


class CorrelationJWTAuthentication(JWTAuthentication):
    """Mantém o usuário autenticado acessível ao middleware de auditoria.

    O DRF autentica dentro da view; o middleware roda depois e não enxerga o
    usuário da JWT. Guardamos o ator na requisição HTTP subjacente para que a
    trilha registre quem executou a ação.
    """

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            request._request.audit_actor = result[0]
        return result
