"""Regras de acesso do módulo CFO.

O acesso administrativo pleno é concedido a PASTOR, ADMIN_TECNICO e SECRETARIA
(papéis da igreja) e a superadmins. Os papéis do CFO vêm de `CFOMembership`.
"""

from django.db.models import Q
from rest_framework.permissions import BasePermission

from accounts.models import ChurchMembership
from accounts.permissions import is_admin as is_global_admin
from accounts.permissions import resolve_own_member

from .models import CFOMembership, CFOEnrollment, TurmaCFO

CFO_ADMIN_CHURCH_ROLES = (
    ChurchMembership.Role.PASTOR,
    ChurchMembership.Role.ADMIN_TECNICO,
    ChurchMembership.Role.SECRETARIA,
)
CFO_MANAGER_ROLES = (
    CFOMembership.Role.DIRETOR_CFO,
    CFOMembership.Role.LIDER_CFO,
)
CFO_STAFF_ROLES = CFO_MANAGER_ROLES + (CFOMembership.Role.PROFESSOR_CFO,)


def get_active_church(user):
    return getattr(user, 'church', None)


def get_cfo_memberships(user, church=None):
    if user is None or not getattr(user, 'is_authenticated', False):
        return CFOMembership.objects.none()
    church = church or get_active_church(user)
    if church is None:
        return CFOMembership.objects.none()
    qs = CFOMembership.objects.filter(church=church, is_active=True).select_related(
        'user', 'member'
    )
    if user.is_staff or user.is_superuser:
        return qs
    return qs.filter(user=user)


def own_enrollments_q(user):
    """Matrículas do próprio aluno: pela conta ou pelo membro vinculado.

    Sem membro, filtrar `member=None` alcançaria matrículas de terceiros.
    """
    query = Q(user=user)
    profile = resolve_own_member(user)
    return query | Q(member=profile) if profile else query


def has_church_cfo_admin(user, church=None):
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    if is_global_admin(user):
        return True
    church = church or get_active_church(user)
    if church is None:
        return False
    return user.get_role_for(church) in CFO_ADMIN_CHURCH_ROLES


def get_cfo_roles(user, church=None):
    """Conjunto de papéis CFO efetivos do usuário na igreja ativa."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return set()
    if has_church_cfo_admin(user, church):
        return {choice for choice, _ in CFOMembership.Role.choices}
    roles = set(
        get_cfo_memberships(user, church).values_list('role', flat=True)
    )
    church = church or get_active_church(user)
    if church is not None:
        church_role = user.get_role_for(church)
        # Perfil de igreja concede acesso ao módulo CFO (overlay acadêmico).
        if church_role == ChurchMembership.Role.LIDER_CFO:
            roles.add(CFOMembership.Role.LIDER_CFO)
        elif church_role == ChurchMembership.Role.PROFESSOR_CFO:
            roles.add(CFOMembership.Role.PROFESSOR_CFO)
    if (
        church is not None
        and CFOEnrollment.objects.filter(
            own_enrollments_q(user),
            church=church,
            status__in=[
                CFOEnrollment.Status.PENDENTE,
                CFOEnrollment.Status.DEFERIDO,
                CFOEnrollment.Status.CONCLUIDO,
            ],
        ).exists()
    ):
        roles.add(CFOMembership.Role.ALUNO_CFO)
    return roles


def has_cfo_access(user, church=None):
    return bool(get_cfo_roles(user, church))


def is_cfo_staff(user, church=None):
    return bool(get_cfo_roles(user, church) & set(CFO_STAFF_ROLES))


def can_manage_cfo(user, church=None):
    if has_church_cfo_admin(user, church):
        return True
    return bool(get_cfo_roles(user, church) & set(CFO_MANAGER_ROLES))


def user_polos(user, church=None):
    from .models import PoloCFO

    church = church or get_active_church(user)
    if church is None:
        return PoloCFO.objects.none()
    if can_manage_cfo(user, church):
        return PoloCFO.objects.filter(church=church)
    allowed = get_cfo_memberships(user, church).values_list('scope_polos', flat=True)
    return PoloCFO.objects.filter(church=church, pk__in=allowed)


def user_turmas(user, church=None):
    from django.db.models import Q

    church = church or get_active_church(user)
    if church is None:
        return TurmaCFO.objects.none()
    if can_manage_cfo(user, church):
        return TurmaCFO.objects.filter(church=church)
    memberships = get_cfo_memberships(user, church).prefetch_related(
        'scope_polos', 'scope_turmas'
    )
    polo_ids = set()
    turma_ids = set()
    for membership in memberships:
        polo_ids.update(membership.scope_polos.values_list('pk', flat=True))
        turma_ids.update(membership.scope_turmas.values_list('pk', flat=True))
    return TurmaCFO.objects.filter(church=church).filter(
        Q(pk__in=turma_ids) | Q(polo_id__in=polo_ids)
    )


def can_access_turma(user, turma):
    if turma is None:
        return False
    if turma.church_id != getattr(get_active_church(user), 'id', None):
        return False
    if can_manage_cfo(user, turma.church):
        return True
    return user_turmas(user, turma.church).filter(pk=turma.pk).exists()


def is_offering_professor(user, offering):
    if offering is None or user is None or not getattr(user, 'is_authenticated', False):
        return False
    professor = getattr(offering, 'professor', None)
    if professor is None or not professor.is_active:
        return False
    return professor.user_id == user.id


def can_manage_offering(user, offering):
    if offering is None:
        return False
    if can_manage_cfo(user, offering.church):
        return True
    return is_offering_professor(user, offering)


def can_view_offering(user, offering):
    if offering is None:
        return False
    if can_manage_cfo(user, offering.church):
        return True
    return is_offering_professor(user, offering)


def is_cfo_student(user, church=None):
    return CFOMembership.Role.ALUNO_CFO in get_cfo_roles(user, church)


class IsCFOUser(BasePermission):
    """Exige vínculo CFO (qualquer papel) na igreja ativa."""

    message = 'Você não tem acesso ao módulo CFO nesta igreja.'

    def has_permission(self, request, view):
        return has_cfo_access(request.user, get_active_church(request.user))


class IsCFOStaff(BasePermission):
    """Exige papel de equipe do CFO (direção, liderança ou professor)."""

    message = 'Apenas a equipe do CFO pode executar esta ação.'

    def has_permission(self, request, view):
        return is_cfo_staff(request.user, get_active_church(request.user))
