"""Autenticação JWT que expõe o ator para a auditoria da requisição."""
from rest_framework.exceptions import PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication


def _restrict_external_student(request, user):
    from cfo.access import EXTERNAL_STUDENT_PATHS, is_external_student

    path = request._request.path_info
    if not path.startswith(EXTERNAL_STUDENT_PATHS) and is_external_student(user):
        raise PermissionDenied('Sua conta dá acesso somente à área do aluno do CFO.')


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
            _restrict_external_student(request, result[0])
        return result
