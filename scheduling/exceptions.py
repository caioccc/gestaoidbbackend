"""Erros de negócio do módulo de escalas.

Todos os erros expõem um envelope estável `{"code": ..., "detail": ...}` com
mensagem calma e acionável, sem PII e sem detalhes internos (Princípio IV).
"""
from rest_framework import status
from rest_framework.exceptions import APIException, ErrorDetail


class SchedulingError(APIException):
    """Base dos erros de negócio; o código é estável para o frontend."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.error'
    default_message = 'Não foi possível concluir a operação.'

    def __init__(self, detail=None, code=None):
        self.code = code or type(self).code
        message = detail if detail is not None else self.default_message
        super().__init__(detail=message, code=self.code)
        # O handler padrão do DRF devolve dicts como estão; assim o cliente
        # recebe tanto o código de máquina quanto a mensagem humana.
        self.detail = {
            'code': self.code,
            'detail': ErrorDetail(message, code=self.code),
        }


class ScopeDenied(SchedulingError):
    status_code = status.HTTP_403_FORBIDDEN
    code = 'scheduling.scope_denied'
    default_message = 'Você não tem acesso a este departamento.'


class ActivityDuplicate(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.activity_duplicate'
    default_message = 'Já existe uma atividade para esta data.'


class PositionConflict(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.position_conflict'
    default_message = 'Esta pessoa já está escalada nesta atividade.'


class TimeConflict(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.time_conflict'
    default_message = 'Esta pessoa já tem outra escala no mesmo horário.'


class ScaleNotPublished(SchedulingError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.scale_not_published'
    default_message = 'A escala ainda não foi publicada.'


class ParticipationNotConfirmed(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.participation_not_confirmed'
    default_message = (
        'Esta participação não está confirmada para ser desfeita.'
    )


class GroupAssignmentNotConfirmed(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.group_assignment_not_confirmed'
    default_message = (
        'Este grupo não está confirmado para ser desfeito.'
    )



class DepartmentAssignmentNotConfirmed(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.department_assignment_not_confirmed'
    default_message = (
        'Este departamento não está confirmado para ser desfeito.'
    )

class AbsenceAlreadyOpen(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.absence_already_open'
    default_message = 'Já existe um aviso de ausência registrado.'


class NoPendingToAcknowledge(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.no_pending_to_acknowledge'
    default_message = (
        'Não há vaga aberta nem confirmação pendente para registrar a decisão.'
    )


class ActivityAlreadyOccurred(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.activity_already_occurred'
    default_message = (
        'Esta atividade já aconteceu e não aceita novos registros.'
    )


class ReasonForbidden(SchedulingError):
    status_code = status.HTTP_403_FORBIDDEN
    code = 'scheduling.reason_forbidden'
    default_message = 'Você não tem permissão para ver este motivo.'


class ExportStale(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.export_stale'
    default_message = 'A exportação está desatualizada. Gere novamente.'


class ExportFailed(SchedulingError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.export_failed'
    default_message = (
        'Não foi possível gerar a exportação agora. Tente novamente.'
    )


class ActiveChurchRequired(SchedulingError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = 'scheduling.active_church_required'
    default_message = 'Selecione uma igreja ativa antes de continuar.'


class FunctionMustBeInactive(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.function_must_be_inactive'
    default_message = (
        'Desative a função antes de excluí-la definitivamente.'
    )


class TeamMustBeInactive(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.team_must_be_inactive'
    default_message = 'Desative o grupo antes de excluí-lo definitivamente.'


class TeamFunctionNameConflict(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.team_function_name_conflict'
    default_message = (
        'Já existe uma função com este nome no departamento. '
        'Ajuste o nome antes de excluir o grupo.'
    )


class CollaboratorMustBeInactive(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.collaborator_must_be_inactive'
    default_message = (
        'Desative a pessoa antes de excluí-la definitivamente.'
    )


class DepartmentMustBeInactive(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.department_must_be_inactive'
    default_message = (
        'Desative o departamento antes de excluí-lo definitivamente.'
    )


class NoPreviousScale(SchedulingError):
    status_code = status.HTTP_200_OK
    code = 'scheduling.no_previous_scale'
    default_message = (
        'Ainda não há uma escala anterior deste departamento para repetir. '
        'Monte a primeira do zero.'
    )


class SourceHasNoScale(SchedulingError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.source_has_no_scale'
    default_message = (
        'A atividade de origem ainda não tem escala para copiar.'
    )


class SourceNotPrevious(SchedulingError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.source_not_previous'
    default_message = 'Escolha uma atividade anterior a esta para copiar.'


class NothingToCopy(SchedulingError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.nothing_to_copy'
    default_message = (
        'Não há nada para copiar com a seleção atual. '
        'Tudo o que foi escolhido já está na escala ou foi pulado.'
    )


class ActivityCancelled(SchedulingError):
    status_code = status.HTTP_409_CONFLICT
    code = 'scheduling.activity_cancelled'
    default_message = (
        'Esta atividade foi cancelada e não participa da cópia de escala.'
    )


class ActivityNotRequiringScale(SchedulingError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = 'scheduling.activity_not_requiring_scale'
    default_message = 'Esta atividade não precisa de escala.'
