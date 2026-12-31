"""Permissões baseadas em papéis e hierarquia eclesiástica."""
from rest_framework import permissions

from .models import Church, ChurchMembership

MEMBER_OPS_ROLES = (
    ChurchMembership.Role.PASTOR,
    ChurchMembership.Role.ADMIN_TECNICO,
    ChurchMembership.Role.SECRETARIA,
    ChurchMembership.Role.TESOUREIRO,
    ChurchMembership.Role.INTERCESSAO,
    ChurchMembership.Role.LIDER,
)


def is_admin(user) -> bool:
    """Superadmin nacional (staff/superuser)."""
    return bool(
        user and user.is_authenticated and (user.is_staff or user.is_superuser)
    )


def can_edit_member_coordinates(user, church=None) -> bool:
    """ADMIN, PASTOR, ADMIN_TECNICO e TESOUREIRO definem coordenadas."""
    if is_admin(user):
        return True
    if user is None or not user.is_authenticated or church is None:
        return False
    return user.get_role_for(church) in (
        ChurchMembership.Role.PASTOR,
        ChurchMembership.Role.ADMIN_TECNICO,
        ChurchMembership.Role.TESOUREIRO,
    )


def can_edit_member_card_delivery(user, church=None) -> bool:
    """ADMIN, PASTOR, ADMIN_TECNICO, SECRETARIA e TESOUREIRO registram entrega."""
    if is_admin(user):
        return True
    if user is None or not user.is_authenticated or church is None:
        return False
    return user.get_role_for(church) in (
        ChurchMembership.Role.PASTOR,
        ChurchMembership.Role.ADMIN_TECNICO,
        ChurchMembership.Role.SECRETARIA,
        ChurchMembership.Role.TESOUREIRO,
    )


def can_view_all_members(user, church=None) -> bool:
    """Se o usuário enxerga o diretório inteiro da igreja.

    A equipe de operação (pastor, secretaria, tesoureiro e intercessão) vê
    todos os membros. O `MEMBRO` — fiel com conta, sem cargo — enxerga
    apenas os visitantes sob sua responsabilidade; o filtro é aplicado no
    queryset, não aqui.
    """
    if is_admin(user):
        return True
    if user is None or user.church is None:
        return False
    return user.get_role_for(user.church) in MEMBER_OPS_ROLES


def resolve_own_member(user):
    """`Member` correspondente à conta logada, ou None.

    Ponte entre identidade e diretório: `User` -> `member_profile` -> `Member`.
    """
    if not (user and user.is_authenticated):
        return None
    profile = getattr(user, 'member_profile', None)
    if profile is None:
        return None
    return profile


def is_own_member(user, member) -> bool:
    """Se `member` é um visitante atribuído a este usuário."""
    if member is None:
        return False
    own = resolve_own_member(user)
    if own is None:
        return False
    return member.discipler_id == own.id


def is_active_admin_tecnico(user) -> bool:
    """Se o papel do usuário na igreja ativa é Administrador(a) Técnico(a)."""
    return (
        user is not None
        and user.church is not None
        and user.get_role_for(user.church) == ChurchMembership.Role.ADMIN_TECNICO
    )


def is_sede_admin_tecnico(user) -> bool:
    """Se o usuário é Admin Técnico de alguma Sede (opera a rede de filhas)."""
    if user is None or not user.is_authenticated:
        return False
    return user.church_memberships.filter(
        church__church_type=Church.ChurchType.INDEPENDENT,
        role=ChurchMembership.Role.ADMIN_TECNICO,
    ).exists()


def is_strict_local_admin_tecnico(user) -> bool:
    """Admin Técnico restrito à própria igreja.

    Vale para quem foi vinculado a uma congregação e não possui vínculo de
    Admin Técnico em Sede alguma. O Admin Técnico de Sede opera as filhas.
    """
    return is_active_admin_tecnico(user) and not is_sede_admin_tecnico(user)


def can_manage_church(user, church) -> bool:
    """Se o usuário pode operar a igreja informada.

    Regras:
    - ADMIN (staff/superuser) opera qualquer igreja.
    - Admin Técnico vinculado a uma congregação opera apenas igrejas em que
      possui vínculo local; não enxerga a Sede governante nem as irmãs.
    - Admin Técnico vinculado a uma Sede opera a Sede e as congregações
      aprovadas, como o Pastor de Sede, mas sem governança de Sede.
    - A igreja ativa (user.church) é sempre operável.
    - Pastor de Sede opera suas congregações aprovadas.
    - Congregação ativa: opera a própria congregação e a sua Sede; sendo
      Pastor ou Admin Técnico da Sede, também as demais congregações
      aprovadas da mesma Sede, podendo trocar diretamente entre elas.
    """
    if is_admin(user):
        return True
    if user is None or user.church is None:
        return False
    if is_strict_local_admin_tecnico(user):
        return user.church_memberships.filter(church=church).exists()
    active = user.church
    if church.id == active.id:
        return True
    if active.is_sede():
        return (
            church.church_type == Church.ChurchType.CONGREGATION
            and church.parent_church_id == active.id
            and church.is_approved
        )
    # Congregação ativa.
    parent = active.parent_church
    if parent is None or not parent.is_sede():
        return False
    if church.id == parent.id:
        return True
    return (
        user.get_role_for(parent) in (
            ChurchMembership.Role.PASTOR,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        and church.church_type == Church.ChurchType.CONGREGATION
        and church.parent_church_id == parent.id
        and church.is_approved
    )


def accessible_churches(user):
    """Queryset de igrejas acessíveis pelo usuário (ADMIN: todas).

    Espelha can_manage_church: além da igreja ativa, cobre a Sede e as
    congregações aprovadas no contexto em que o usuário opera.
    """
    qs = Church.objects.all()
    if is_admin(user):
        return qs
    if user.church is None:
        return qs.none()
    if is_strict_local_admin_tecnico(user):
        # Estritamente local: só igrejas com vínculo do próprio usuário.
        return Church.objects.filter(members__user=user).distinct()
    if user.church.is_sede():
        children = Church.objects.filter(parent_church=user.church)
        if is_sede_admin_tecnico(user):
            # O Admin Técnico opera apenas congregações aprovadas; a fila de
            # aprovação continua sendo governança do Pastor de Sede.
            children = children.filter(is_approved=True)
        return children | Church.objects.filter(pk=user.church.pk)
    # Congregação ativa: a própria congregação e a Sede governante; o Pastor
    # ou Admin Técnico da Sede também enxerga as demais congregações
    # aprovadas dessa Sede.
    qs = Church.objects.filter(pk=user.church.pk)
    parent_id = user.church.parent_church_id
    if parent_id:
        qs = qs | Church.objects.filter(pk=parent_id)
        if user.get_role_for(user.church.parent_church) in (
            ChurchMembership.Role.PASTOR,
            ChurchMembership.Role.ADMIN_TECNICO,
        ):
            qs = qs | Church.objects.filter(
                parent_church_id=parent_id,
                church_type=Church.ChurchType.CONGREGATION,
                is_approved=True,
            )
    return qs


def IsChurchRole(*roles) -> permissions.BasePermission:
    """Fábrica: ADMIN sempre passa; demais usuários precisam do papel na igreja ativa."""

    class _ChurchRolePermission(permissions.BasePermission):
        def has_permission(self, request, view):
            user = request.user
            if not (user and user.is_authenticated):
                return False
            if is_admin(user):
                return True
            if user.church is None:
                return False
            role = user.get_role_for(user.church)
            if role in roles:
                return True
            # Paridade local: o Administrador(a) Técnico(a) satisfaz as
            # checagens que exigem o Pastor na igreja ativa. A lógica de Sede
            # permanece exclusiva de PASTOR (ver herança abaixo).
            if (
                role == ChurchMembership.Role.ADMIN_TECNICO
                and ChurchMembership.Role.PASTOR in roles
            ):
                return True
            # Pastor de Sede operando a congregação como igreja ativa herda o
            # papel requerido (equivale a gerenciar a própria congregação).
            parent = user.church.parent_church
            if (
                parent is not None
                and parent.is_sede()
                and user.get_role_for(parent) == ChurchMembership.Role.PASTOR
                and 'PASTOR' in roles
            ):
                return True
            return False

    return _ChurchRolePermission


IsStaffPermission = type(
    'IsStaffPermission',
    (permissions.BasePermission,),
    {
        'message': 'Acesso restrito a administradores.',
        'has_permission': lambda self, request, view: is_admin(request.user),
        '__doc__': 'Permite acesso apenas a usuários staff/superuser.',
    },
)


class CanAccessTargetChurch(permissions.BasePermission):
    """Acessa a igreja da rota (church_pk ou pk) se ADMIN/manager da sede ou ativa."""

    message = 'Acesso restrito à sua igreja ou às suas congregações.'

    def has_permission(self, request, view):
        pk = view.kwargs.get('church_pk') or view.kwargs.get('pk')
        if not pk:
            return False
        church = Church.objects.filter(pk=pk).first()
        if church is None:
            return False
        return can_manage_church(request.user, church)


class IsSedeManager(permissions.BasePermission):
    """ADMIN ou Pastor da sua igreja Independente (Sede)."""

    message = 'Acesso restrito a Pastores de Igreja Independente.'

    def has_permission(self, request, view):
        user = request.user
        if is_admin(user):
            return True
        if not (user and user.is_authenticated and user.church):
            return False
        return (
            user.church.is_sede()
            and user.get_role_for(user.church) == ChurchMembership.Role.PASTOR
        )


class GrowthGroupPermission(permissions.BasePermission):
    """Permissões do módulo de Grupos de Crescimento (GCs).

    - Leitura: qualquer autenticado com igreja ativa (inclui LIDER_GC).
    - Criar/Editar/Excluir gestão completa: PASTOR, ADMIN_TECNICO, SECRETARIA, LIDER_GERAL_GC.
    - TESOUREIRO: cria/edita, mas NÃO exclui.
    - LIDER_GC (líder de GC específico): leitura; pode editar APENAS o(s) GC(s)
      em que é líder (obj.leader vinculado ao seu Member); NÃO pode excluir nada.
    ADMIN (staff/superuser) sempre passa.
    """

    MANAGE_ROLES = ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER_GERAL_GC')
    DELETE_ROLES = ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC')
    OWN_EDIT_ROLES = ('LIDER_GC',)

    message = 'Ação não permitida para o seu perfil.'

    def _role(self, request) -> str | None:
        user = request.user
        if not (user and user.is_authenticated):
            return None
        if user.church is None:
            return None
        role = user.get_role_for(user.church)
        parent = user.church.parent_church
        if (
            role in (None, 'TESOUREIRO', 'SECRETARIA', 'LIDER_GC')
            and parent is not None
            and parent.is_sede()
            and user.get_role_for(parent) == ChurchMembership.Role.PASTOR
        ):
            return 'PASTOR'
        return role

    def _is_own_group_leader(self, request, obj) -> bool:
        own = resolve_own_member(request.user)
        if own is None:
            return False
        leader_id = getattr(obj, 'leader_id', None)
        return leader_id is not None and leader_id == own.id

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if is_admin(user):
            return True
        if request.method in permissions.SAFE_METHODS:
            return user.church is not None
        role = self._role(request)
        if request.method == 'DELETE':
            if role in self.DELETE_ROLES:
                return True
            if role in self.OWN_EDIT_ROLES:
                return view.action == 'manage_guest'
            return False
        if role in self.MANAGE_ROLES:
            return True
        if role in self.OWN_EDIT_ROLES:
            return view.action in (
                'update', 'partial_update', 'members', 'sync_members', 'add_guest', 'manage_guest',
                'leave_member', 'mine', 'member_groups', 'join', 'leave',
            )
        return False

    def has_object_permission(self, request, view, obj):
        user = request.user
        if is_admin(user):
            return True
        if user.church is None or obj.church_id != user.church.id:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        role = self._role(request)
        if request.method == 'DELETE':
            return role in self.DELETE_ROLES or (role in self.OWN_EDIT_ROLES and self._is_own_group_leader(request, obj))
        if role in self.MANAGE_ROLES:
            return True
        if role in self.OWN_EDIT_ROLES:
            return self._is_own_group_leader(request, obj)
        return False


class GrowthGroupMaterialPermission(permissions.BasePermission):
    """Materiais de GC: gestão por PASTOR/ADMIN_TECNICO/SECRETARIA/LIDER_GERAL_GC; líder de GC só lê."""

    MANAGE_ROLES = ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC')
    message = 'Ação não permitida para o seu perfil.'

    def _role(self, request):
        user = request.user
        if not (user and user.is_authenticated) or user.church is None:
            return None
        role = user.get_role_for(user.church)
        parent = user.church.parent_church
        if role in (None, 'TESOUREIRO', 'SECRETARIA', 'LIDER_GC') and parent and parent.is_sede() and user.get_role_for(parent) == ChurchMembership.Role.PASTOR:
            return 'PASTOR'
        return role

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if is_admin(user):
            return True
        if request.method in permissions.SAFE_METHODS:
            return user.church is not None
        return self._role(request) in self.MANAGE_ROLES

    def has_object_permission(self, request, view, obj):
        user = request.user
        if is_admin(user):
            return True
        if user.church is None or obj.church_id != user.church.id:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        return self._role(request) in self.MANAGE_ROLES


class GrowthGroupNoticePermission(permissions.BasePermission):
    """Mural de avisos: gestão por PASTOR/ADMIN_TECNICO/SECRETARIA/LIDER_GERAL_GC; líderes só leem/confirmam."""

    MANAGE_ROLES = ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC')
    message = 'Ação não permitida para o seu perfil.'

    def _role(self, request):
        user = request.user
        if not (user and user.is_authenticated) or user.church is None:
            return None
        role = user.get_role_for(user.church)
        parent = user.church.parent_church
        if role in (None, 'TESOUREIRO', 'SECRETARIA', 'LIDER_GC') and parent and parent.is_sede() and user.get_role_for(parent) == ChurchMembership.Role.PASTOR:
            return 'PASTOR'
        return role

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if is_admin(user):
            return True
        if request.method in permissions.SAFE_METHODS:
            return user.church is not None
        if getattr(view, 'action', None) in ('ack', 'reads'):
            return user.church is not None
        return self._role(request) in self.MANAGE_ROLES

    def has_object_permission(self, request, view, obj):
        user = request.user
        if is_admin(user):
            return True
        if user.church is None or obj.church_id != user.church.id:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        if getattr(view, 'action', None) == 'ack':
            return True
        if getattr(view, 'action', None) == 'reads':
            return self._role(request) in self.MANAGE_ROLES
        return self._role(request) in self.MANAGE_ROLES


class GrowthGroupMeetingReportPermission(permissions.BasePermission):
    """Check-in semanal: lider de GC cria/edita so do proprio GC; gestao geral ve todos.
    Exclusao permitida apenas para Lider Geral de GCs (e admin do sistema)."""

    MANAGE_ROLES = ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC')
    DELETE_ROLES = ('LIDER_GERAL_GC',)
    message = 'Acao nao permitida para o seu perfil.'

    def _role(self, request):
        user = request.user
        if not (user and user.is_authenticated) or user.church is None:
            return None
        role = user.get_role_for(user.church)
        parent = user.church.parent_church
        if role in (None, 'TESOUREIRO', 'SECRETARIA', 'LIDER_GC') and parent and parent.is_sede() and user.get_role_for(parent) == ChurchMembership.Role.PASTOR:
            return 'PASTOR'
        return role

    def _is_own_group_leader(self, request, group) -> bool:
        own = resolve_own_member(request.user)
        return bool(own and group and getattr(group, 'leader_id', None) == own.id)

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if is_admin(user):
            return True
        if request.method == 'DELETE':
            return self._role(request) in self.DELETE_ROLES
        if request.method in permissions.SAFE_METHODS:
            return user.church is not None
        role = self._role(request)
        if role in self.MANAGE_ROLES:
            return True
        if role == 'LIDER_GC':
            return view.action in ('create', 'update', 'partial_update', 'list', 'retrieve')
        return False

    def has_object_permission(self, request, view, obj):
        user = request.user
        if is_admin(user):
            return True
        if user.church is None or obj.church_id != user.church.id:
            return False
        role = self._role(request)
        if request.method == 'DELETE':
            return role in self.DELETE_ROLES
        if request.method in permissions.SAFE_METHODS:
            return True
        if role in self.MANAGE_ROLES:
            return True
        if role == 'LIDER_GC':
            return self._is_own_group_leader(request, obj.group)
        return False
