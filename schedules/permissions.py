"""Permissões da Central de Escalas.

Reaproveita o modelo de papéis por igreja (`ChurchMembership`) e adiciona a
camada escopada por departamento (`DepartmentMember` nível Líder/Coordenador).
Toda leitura exige igreja ativa; escrita exige gestão do departamento.
"""
from rest_framework import permissions

from accounts.models import ChurchMembership
from accounts.permissions import is_admin

from .models import (
    Department,
    DepartmentMember,
    DepartmentTeam,
    Schedule,
    ScheduleActivity,
    ScheduleAllocation,
    ScheduleRole,
    ScheduleSwap,
    Unavailability,
)

MANAGER_ROLES = (
    ChurchMembership.Role.PASTOR,
    ChurchMembership.Role.ADMIN_TECNICO,
    ChurchMembership.Role.SECRETARIA,
    ChurchMembership.Role.LOUVOR,
)

LEADER_LEVELS = (
    DepartmentMember.Level.LEADER,
    DepartmentMember.Level.COORDINATOR,
)


def active_church(user):
    return getattr(user, 'church', None)


def member_profile(user):
    if not (user and user.is_authenticated):
        return None
    return getattr(user, 'member_profile', None)


def department_of(obj):
    """Resolve o departamento de qualquer recurso da Central de Escalas."""
    if isinstance(obj, Department):
        return obj
    if isinstance(obj, (DepartmentTeam, ScheduleRole, DepartmentMember, ScheduleActivity)):
        return obj.department
    if isinstance(obj, Schedule):
        return obj.department
    if isinstance(obj, ScheduleAllocation):
        return obj.schedule.department
    if isinstance(obj, Unavailability):
        return obj.department_member.department
    if isinstance(obj, ScheduleSwap):
        return obj.allocation.schedule.department
    return None


def is_manager(user, department=None) -> bool:
    """ADMIN, papéis de gestão da igreja ou líder/coordenador do departamento."""
    if is_admin(user):
        return True
    if not (user and user.is_authenticated):
        return False
    church = active_church(user)
    if church is None:
        return False
    if user.get_role_for(church) in MANAGER_ROLES:
        return True
    if department is None:
        return False
    if department.church_id != church.id:
        return False
    member = member_profile(user)
    if member is None:
        return False
    return DepartmentMember.objects.filter(
        department=department,
        member=member,
        status=DepartmentMember.Status.ACTIVE,
        level__in=LEADER_LEVELS,
    ).exists()


def is_collaborator(user, department) -> bool:
    """Colaborador ativo (qualquer nível) do departamento."""
    member = member_profile(user)
    if member is None or department is None:
        return False
    return DepartmentMember.objects.filter(
        department=department,
        member=member,
        status=DepartmentMember.Status.ACTIVE,
    ).exists()


def owns_allocation(user, allocation) -> bool:
    member = member_profile(user)
    return bool(
        member is not None
        and allocation.department_member.member_id == member.id
    )


class SchedulesAccessPermission(permissions.BasePermission):
    """Leitura para membros da igreja; escrita para gestores do departamento."""

    message = 'Você não tem permissão para gerenciar este departamento.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and active_church(user) is not None
        )

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return is_manager(request.user, department_of(obj))


class IsAllocationOwnerOrManager(permissions.BasePermission):
    """Confirmação: o próprio colaborador ou um gestor do departamento."""

    message = 'Apenas o colaborador escalado ou um gestor podem confirmar.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and active_church(user) is not None
        )

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        if is_manager(request.user, department_of(obj)):
            return True
        return owns_allocation(request.user, obj)


class IsUnavailabilityOwnerOrManager(permissions.BasePermission):
    """Indisponibilidade: o próprio colaborador ou um gestor do departamento."""

    message = 'Você só pode registrar a própria indisponibilidade.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and active_church(user) is not None
        )

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        if is_manager(request.user, department_of(obj)):
            return True
        member = member_profile(request.user)
        return bool(
            member is not None
            and obj.department_member.member_id == member.id
        )


class IsSwapParticipantOrManager(permissions.BasePermission):
    """Troca: solicitante, alocado, substituto ou gestor do departamento."""

    message = 'Você não participa desta troca.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and active_church(user) is not None
        )

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        if is_manager(request.user, department_of(obj)):
            return True
        member = member_profile(request.user)
        if member is None:
            return False
        if obj.requested_by_id == request.user.id:
            return True
        if obj.allocation.department_member.member_id == member.id:
            return True
        if obj.substitute is not None and obj.substitute.member_id == member.id:
            return True
        return False


class IsNotificationRecipient(permissions.BasePermission):
    """Notificação: cada usuário acessa apenas as próprias notificações."""

    message = 'Você só pode acessar suas próprias notificações.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and active_church(user) is not None
        )

    def has_object_permission(self, request, view, obj):
        return obj.recipient_id == request.user.id
