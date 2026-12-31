"""Permissões e escopos do módulo de escalas.

Regra central: o papel da igreja lê a visão ampla; editar/publicar exige um
escopo ativo de departamento ou de setor. ADMIN (staff/superuser) passa.
Nenhuma consulta cruza igrejas: o escopo é sempre resolvido na igreja ativa.
"""
from django.db.models import Q

from accounts.models import AuditEvent, ChurchMembership
from accounts.permissions import is_admin

from scheduling.exceptions import ReasonForbidden, ScopeDenied
from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Department,
    DepartmentAssignment,
    DepartmentRole,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
    SectorRole,
    Team,
    TeamRole,
)
from scheduling.services import audit
from scheduling.services.audit import record_scope_denied

CHURCH_READ_ROLES = frozenset({
    ChurchMembership.Role.PASTOR,
    ChurchMembership.Role.ADMIN_TECNICO,
    ChurchMembership.Role.SECRETARIA,
})

# Manter a programação da igreja (criar/editar/cancelar atividade) é papel da
# secretaria/pastorado e do Admin Técnico, além do ADMIN. Liderança de
# departamento só opera atividades dos seus próprios departamentos.
CHURCH_ACTIVITY_MANAGER_ROLES = frozenset({
    ChurchMembership.Role.PASTOR,
    ChurchMembership.Role.ADMIN_TECNICO,
    ChurchMembership.Role.SECRETARIA,
})


def _active_church(user, church=None):
    if church is not None:
        return church
    return getattr(user, 'church', None)


def _scope_filter(user, church):
    """Filtro de departamentos por escopo direto ou por setor, na igreja ativa."""
    direct = DepartmentRole.objects.filter(
        user=user,
        is_active=True,
        department__church=church,
        department__deleted_at__isnull=True,
    ).values_list('department_id', flat=True)
    sector_ids = SectorRole.objects.filter(
        user=user, is_active=True, sector__church=church,
    ).values_list('sector_id', flat=True)
    by_sector = Department.objects.filter(
        church=church,
        sector_id__in=sector_ids,
        deleted_at__isnull=True,
    ).values_list('id', flat=True)
    return Q(id__in=direct) | Q(id__in=by_sector)


def get_visible_departments(user, church=None):
    """Departamentos que o usuário pode ler na igreja ativa."""
    church = _active_church(user, church)
    if church is None or user is None or not user.is_authenticated:
        return Department.objects.none()

    departments = Department.objects.filter(
        church=church, deleted_at__isnull=True,
    )
    if is_admin(user):
        return departments
    if user.get_role_for(church) in CHURCH_READ_ROLES:
        return departments
    team_dept_ids = TeamRole.objects.filter(
        user=user, is_active=True, team__department__church=church,
    ).values_list('team__department_id', flat=True)
    return departments.filter(
        _scope_filter(user, church) | Q(id__in=team_dept_ids),
    ).distinct()


def get_manageable_departments(user, church=None):
    """Departamentos que o usuário pode editar/publicar na igreja ativa.

    ADMIN e a gestão da igreja (Pastor, Admin Técnico, Secretaria) gerenciam
    todos os departamentos da igreja; liderança/setor/grupo fica no escopo.
    """
    church = _active_church(user, church)
    if church is None or user is None or not user.is_authenticated:
        return Department.objects.none()

    departments = Department.objects.filter(
        church=church, deleted_at__isnull=True,
    )
    if is_admin(user) or can_manage_church_activities(user, church):
        return departments
    return departments.filter(_scope_filter(user, church)).distinct()


def get_team_manage_scope(user, church=None):
    """Mapa departamento -> None (gestão plena) ou conjunto de grupos.

    O líder de grupo gerencia apenas os grupos indicados dentro do
    departamento; quem tem escopo de departamento ou setor (ou ADMIN) gerencia
    o departamento inteiro.
    """
    church = _active_church(user, church)
    if (
        church is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return {}
    departments = Department.objects.filter(
        church=church, deleted_at__isnull=True,
    )
    if is_admin(user) or can_manage_church_activities(user, church):
        return {
            dept_id: None
            for dept_id in departments.values_list('id', flat=True)
        }
    scope = {
        dept_id: None
        for dept_id in departments.filter(
            _scope_filter(user, church),
        ).values_list('id', flat=True)
    }
    team_roles = TeamRole.objects.filter(
        user=user, is_active=True, team__department__church=church,
    ).values_list('team_id', 'team__department_id')
    for team_id, dept_id in team_roles:
        if scope.get(dept_id, set()) is None:
            continue
        scope.setdefault(dept_id, set()).add(team_id)
    return scope


def get_managed_teams(user, church=None):
    """Grupos que o usuário pode editar (departamento inteiro ou grupo)."""
    church = _active_church(user, church)
    if (
        church is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return Team.objects.none()
    queryset = Team.objects.filter(
        department__church=church,
        department__deleted_at__isnull=True,
    )
    if is_admin(user):
        return queryset
    full_departments = get_manageable_departments(user, church).values_list(
        'id', flat=True,
    )
    team_ids = TeamRole.objects.filter(
        user=user, is_active=True, team__department__church=church,
    ).values_list('team_id', flat=True)
    return queryset.filter(
        Q(department_id__in=full_departments) | Q(id__in=team_ids),
    ).distinct()


def get_managed_team_ids(user, church=None):
    return set(
        get_managed_teams(user, church).values_list('id', flat=True),
    )


def can_manage_team(user, team):
    if team is None or user is None:
        return False
    church = team.department.church
    return get_managed_teams(user, church).filter(pk=team.pk).exists()


def require_team_manage(user, team, request=None):
    """Autoriza editar um grupo específico; nega e audita fora do escopo."""
    if not can_manage_team(user, team):
        if team is not None:
            record_scope_denied(
                actor=user, department=team.department, request=request,
            )
        raise ScopeDenied()
    return True


def can_manage_department_people(user, department):
    """Gerencia o departamento inteiro ou pelo menos um grupo dele."""
    if department is None or user is None:
        return False
    if can_manage_schedule(user, department):
        return True
    active_church = _active_church(user)
    if active_church is None or department.church_id != active_church.id:
        return False
    return TeamRole.objects.filter(
        user=user, is_active=True, team__department=department,
    ).exists()


def require_department_scope(user, department, *, manage=False, request=None):
    """Valida o acesso ao departamento; audita e levanta 403 fora do escopo."""
    active_church = _active_church(user)
    allowed = (
        user is not None
        and department is not None
        and active_church is not None
        and department.church_id == active_church.id
    )
    if allowed:
        queryset = (
            get_manageable_departments(user, active_church)
            if manage
            else get_visible_departments(user, active_church)
        )
        allowed = queryset.filter(pk=department.pk).exists()

    if not allowed:
        if department is not None:
            record_scope_denied(
                actor=user, department=department, request=request,
            )
        raise ScopeDenied()
    return True


def can_manage_schedule(user, department):
    """Se o usuário pode montar/publicar a escala daquele departamento."""
    if user is None or department is None:
        return False
    active_church = _active_church(user)
    if active_church is None or department.church_id != active_church.id:
        return False
    return get_manageable_departments(user, active_church).filter(
        pk=department.pk,
    ).exists()


def get_scale_coordinator_department_ids(user, church=None):
    """Departamentos gerenciados pelo usuário designados em funções de culto.

    Qualquer função de culto de uma atividade cujo alvo seja um departamento
    torna a liderança desse departamento coordenadora da escala da atividade.
    """
    church = _active_church(user, church)
    if (
        church is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return set()
    manageable = set(
        get_manageable_departments(user, church).values_list('id', flat=True),
    )
    if not manageable:
        return set()
    return set(
        ActivityServiceRole.objects.filter(
            activity__church=church,
            department_id__in=manageable,
        ).values_list('department_id', flat=True),
    )


def is_scale_coordinator_in_church(user, church=None):
    return bool(get_scale_coordinator_department_ids(user, church))


def is_activity_scale_coordinator(user, activity):
    if (
        activity is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return False
    active_church = _active_church(user)
    if active_church is None or activity.church_id != active_church.id:
        return False
    # Secretaria, Admin Técnico e Pastor gerenciam a atividade inteira
    # (inclusive escala, funções de culto e confirmações).
    if can_manage_church_activities(user, active_church):
        return True
    target_ids = ActivityServiceRole.objects.filter(
        activity=activity,
        department__isnull=False,
    ).values_list('department_id', flat=True)
    for department in Department.objects.filter(
        church=activity.church,
        id__in=target_ids,
        deleted_at__isnull=True,
    ):
        if can_manage_schedule(user, department):
            return True
    return False


def get_activity_scale_scope(user, activity):
    """Escopo de departamentos para a escala de uma atividade.

    Departamento designado em função de culto coordena a escala inteira;
    os demais mantêm o escopo normal (departamento/setor/grupo).
    """
    if is_activity_scale_coordinator(user, activity):
        return {
            dept_id: None
            for dept_id in Department.objects.filter(
                church=activity.church,
                deleted_at__isnull=True,
            ).values_list('id', flat=True)
        }
    return get_team_manage_scope(user, activity.church)


def can_manage_scale(user, activity):
    """Se o usuário pode montar/publicar a escala desta atividade.

    ADMIN, Secretaria, Admin Técnico, Pastor, coordenação da atividade e
    liderança de departamento/setor/grupo (no próprio escopo) montam a
    escala. Quando a escala ainda não tem seções, os departamentos exigidos
    pela atividade servem de ponto de partida. Liderança de grupo só edita
    as vagas do seu grupo.
    """
    if activity is None:
        return False
    active_church = _active_church(user)
    if active_church is None or activity.church_id != active_church.id:
        return False
    if is_admin(user):
        return True
    if is_activity_scale_coordinator(user, activity):
        return True

    scope = get_team_manage_scope(user, active_church)
    if not scope:
        return False
    full_departments = {
        dept_id for dept_id, teams in scope.items() if teams is None
    }
    team_ids = set()
    for teams in scope.values():
        if teams:
            team_ids.update(teams)
    partial_departments = {
        dept_id for dept_id, teams in scope.items() if teams is not None
    }

    scale = Scale.objects.filter(activity=activity).first()
    if scale is not None and scale.sections.exists():
        if full_departments and (
            scale.sections.filter(
                department_id__in=full_departments,
            ).exists()
            or scale.participations.filter(
                position__department_id__in=full_departments,
            ).exists()
        ):
            return True
        if partial_departments:
            if scale.sections.filter(
                department_id__in=partial_departments,
            ).exists():
                return True
            if activity.positions.filter(
                Q(team_id__in=team_ids)
                | Q(team__isnull=True, function__team_id__in=team_ids),
            ).exists():
                return True
        return False
    if full_departments and activity.departments.filter(
        department_id__in=full_departments,
    ).exists():
        return True
    if partial_departments and (
        activity.positions.filter(
            Q(team_id__in=team_ids)
            | Q(team__isnull=True, function__team_id__in=team_ids),
        ).exists()
        or activity.departments.filter(
            department_id__in=partial_departments,
        ).exists()
    ):
        return True
    return False


def require_scale_manage(user, activity, department_ids=None, request=None):
    """Autoriza editar/publicar a escala; audita e nega fora do escopo.

    `department_ids` é o conjunto de departamentos que a requisição pretende
    alterar. Todos precisam estar no escopo de gestão do usuário (pleno ou de
    grupo). Lista vazia é aceita para quem tem escopo de escala (remover os
    departamentos do próprio escopo); a remoção só desmonta a escala quando
    nada mais resta (ver `save_scale`). A validação fina de cada vaga/grupo é
    feita no serviço de escala.
    """
    allowed = can_manage_scale(user, activity)
    active_church = _active_church(user)
    if is_activity_scale_coordinator(user, activity):
        if department_ids is None:
            allowed = True
        else:
            church_departments = set(
                Department.objects.filter(
                    church=activity.church,
                    deleted_at__isnull=True,
                ).values_list('id', flat=True),
            )
            allowed = set(department_ids).issubset(church_departments)
    elif department_ids is not None and active_church is not None:
        scope = get_team_manage_scope(user, active_church)
        requested = set(department_ids)
        allowed = (
            (bool(requested) or can_manage_scale(user, activity))
            and requested.issubset(set(scope.keys()))
        )
    if not allowed:
        _record_activity_denied(user, activity, request)
        raise ScopeDenied()
    return True


def get_department_team_scope(user, department):
    """Escopo de gestão do usuário no departamento.

    Retorna ``None`` quando gerencia o departamento inteiro (gestão plena,
    setor, coordenação ou ADMIN), o conjunto de ids dos grupos que gerencia
    (liderança de grupo) ou ``set()`` quando não tem escopo no departamento.
    """
    if user is None or department is None:
        return set()
    active_church = _active_church(user)
    if (
        active_church is None
        or department.church_id != active_church.id
        or not getattr(user, 'is_authenticated', False)
    ):
        return set()
    scope = get_team_manage_scope(user, active_church)
    if department.id not in scope:
        return set()
    return scope[department.id]


def _position_team_id(position):
    """Grupo da vaga: o explícito ou, se ausente, o grupo da função."""
    if position.team_id:
        return position.team_id
    if position.function_id:
        function = position.function
        if function is not None:
            return function.team_id
    return None


def can_manage_participation(user, participation):
    """Se o usuário pode confirmar/registrar ausência desta participação.

    Decisão de 2026-12-27: confirmam/ausentam a gestão plena do departamento
    (incluindo a coordenação da atividade designada em função de culto), o
    ADMIN e a liderança do grupo responsável pela vaga (vaga do próprio
    grupo ou função do próprio grupo quando a vaga não tem grupo explícito).
    Liderança de outro grupo e voluntário não têm essa ação.
    """
    if participation is None or user is None:
        return False
    position = participation.position
    if can_manage_schedule(user, position.department):
        return True
    if is_activity_scale_coordinator(user, position.activity):
        return True
    scope = get_department_team_scope(user, position.department)
    if scope is None:
        return True
    if not scope:
        return False
    team_id = _position_team_id(position)
    return bool(team_id and team_id in scope)


def can_manage_group_assignment(user, assignment):
    """Se o usuário pode confirmar/registrar ausência de um grupo-unidade.

    Mesma regra das participações (2026-12-27): gestão plena do departamento,
    coordenação da atividade designada em função de culto, ADMIN ou liderança
    do próprio grupo-unidade; liderança de outro grupo e voluntário não têm
    essa ação.
    """
    if assignment is None or user is None:
        return False
    department = assignment.scale_section.department
    if can_manage_schedule(user, department):
        return True
    if is_activity_scale_coordinator(user, assignment.scale.activity):
        return True
    scope = get_department_team_scope(user, department)
    if scope is None:
        return True
    if not scope:
        return False
    return bool(assignment.team_id and assignment.team_id in scope)


def can_manage_department_assignment(user, assignment):
    """Confirmação/ausência de um departamento responsável (unidade).

    A unidade é do departamento inteiro, não de um grupo: seguem apenas a
    gestão plena do departamento, a coordenação da atividade designada em
    função de culto e o ADMIN; liderança de grupo e voluntário não têm essa
    ação.
    """
    if assignment is None or user is None:
        return False
    department = assignment.scale_section.department
    if can_manage_schedule(user, department):
        return True
    return is_activity_scale_coordinator(user, assignment.scale.activity)


def can_manage_absence_notice(user, absence_notice):
    """Quem gerencia o escopo da vaga/unidade de um aviso de ausência."""
    if (
        user is None
        or absence_notice is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return False
    if absence_notice.participation_id:
        return can_manage_participation(
            user, absence_notice.participation,
        )
    if absence_notice.group_assignment_id:
        return can_manage_group_assignment(
            user, absence_notice.group_assignment,
        )
    if absence_notice.department_assignment_id:
        return can_manage_department_assignment(
            user, absence_notice.department_assignment,
        )
    return False


def _position_has_pending(position, department):
    entries = list(
        Participation.objects.filter(position=position).only('status'),
    )
    active = [
        entry for entry in entries
        if entry.status in (
            Participation.Status.PENDING,
            Participation.Status.CONFIRMED,
        )
    ]
    if len(active) < position.required_count:
        return True
    if department.confirmation_required and any(
        entry.status == Participation.Status.PENDING for entry in active
    ):
        return True
    return False


def _team_has_pending(activity, department, team_scope):
    positions = ActivityPosition.objects.filter(
        activity=activity, department=department,
    ).select_related('function')
    for position in positions:
        team_id = _position_team_id(position)
        if team_id in team_scope and _position_has_pending(
            position, department,
        ):
            return True
    groups = GroupAssignment.objects.filter(
        scale_section__scale__activity=activity,
        scale_section__department=department,
        team_id__in=team_scope,
    )
    for assignment in groups:
        if assignment.status == GroupAssignment.Status.ABSENCE_NOTICED:
            return True
        if (
            department.confirmation_required
            and assignment.status == GroupAssignment.Status.PENDING
        ):
            return True
    return False


def can_manage_pending_acknowledgment(user, activity):
    """Quem pode registrar/desfazer a ciência de pendências da atividade.

    ADMIN, gestão da igreja, coordenação da atividade e gestão plena do
    departamento atuam na atividade; a liderança de grupo somente quando há
    pendência real no próprio grupo dentro da atividade.
    """
    if (
        activity is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return False
    active_church = _active_church(user)
    if active_church is None or activity.church_id != active_church.id:
        return False
    if (
        is_admin(user)
        or can_manage_church_activities(user, active_church)
        or is_activity_scale_coordinator(user, activity)
    ):
        return True
    department_ids = set(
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
    if not department_ids:
        return False
    departments = Department.objects.filter(
        id__in=department_ids,
        church=active_church,
        deleted_at__isnull=True,
    )
    for department in departments:
        if can_manage_schedule(user, department):
            return True
        team_scope = get_department_team_scope(user, department)
        if team_scope is None:
            return True
        if team_scope and _team_has_pending(
            activity, department, team_scope,
        ):
            return True
    return False


def can_reorder_activity_groups(user, activity):
    """Quem pode reordenar a apresentação dos grupos de uma atividade.

    Decisão de 2026-12-21: quem dirige o culto (pessoa designada na função
    de culto Dirigente ou coordenação do departamento/grupo designado nessa
    função), o pastor ou a gestão da igreja. Demais lideranças veem a ordem
    apenas em leitura.
    """
    if (
        activity is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return False
    active_church = _active_church(user)
    if active_church is None or activity.church_id != active_church.id:
        return False
    if is_admin(user) or can_manage_church_activities(user, active_church):
        return True
    roles = ActivityServiceRole.objects.filter(
        Q(name__iexact='Dirigente') | Q(name__iexact='Dirigente do culto'),
        activity=activity,
    ).select_related('member', 'department', 'team')
    for role in roles:
        if role.member_id and role.member.user_id == user.id:
            return True
        if role.people.filter(member__user_id=user.id).exists():
            return True
        if role.department_id and can_manage_schedule(user, role.department):
            return True
        if role.team_id and can_manage_team(user, role.team):
            return True
    return False


def _activity_linked_department_ids(activity):
    """Departamentos ligados à atividade (vínculo, vaga, seção ou função)."""
    return (
        set(
            ActivityDepartment.objects.filter(activity=activity).values_list(
                'department_id', flat=True,
            )
        )
        | set(
            ActivityPosition.objects.filter(activity=activity).values_list(
                'department_id', flat=True,
            )
        )
        | set(
            ScaleSection.objects.filter(scale__activity=activity).values_list(
                'department_id', flat=True,
            )
        )
        | set(
            ActivityServiceRole.objects.filter(
                activity=activity, department__isnull=False,
            ).values_list('department_id', flat=True)
        )
    )


def can_edit_activity_service_roles(user, activity):
    """Quem pode editar as funções de culto de uma atividade (D3).

    Gestão da igreja (ADMIN, Secretaria, Admin Técnico, Pastor), coordenação
    da atividade, quem dirige o culto (Dirigente/Dirigente do culto
    designado) e a liderança plena de departamento ligado à atividade. A
    liderança de grupo fica de fora.
    """
    if (
        activity is None
        or user is None
        or not getattr(user, 'is_authenticated', False)
    ):
        return False
    active_church = _active_church(user)
    if active_church is None or activity.church_id != active_church.id:
        return False
    if (
        is_admin(user)
        or can_manage_church_activities(user, active_church)
        or is_activity_scale_coordinator(user, activity)
        or can_reorder_activity_groups(user, activity)
    ):
        return True
    department_ids = _activity_linked_department_ids(activity)
    if not department_ids:
        return False
    departments = Department.objects.filter(
        id__in=department_ids,
        church=active_church,
        deleted_at__isnull=True,
    )
    return any(
        can_manage_schedule(user, department)
        for department in departments
    )


def can_view_reason(user, absence_notice):
    """Quem pode ler o motivo: quem gerencia o escopo da vaga/unidade.

    Revisão de 2026-12-27: inclui a gestão da igreja (ADMIN, Secretaria,
    Admin Técnico e Pastor), sem flag nem autorização especial por perfil.
    """
    return can_manage_absence_notice(user, absence_notice)


def require_reason_access(user, absence_notice, request=None):
    """Autoriza a leitura do motivo e audita leitura ou negativa.

    Leitura permitida gera `SCHEDULE_REASON_VIEWED`; negada gera
    `SCHEDULE_ACCESS_DENIED` (resultado DENIED) e levanta `ReasonForbidden`.
    Nenhum evento recebe o texto do motivo.
    """
    if not can_view_reason(user, absence_notice):
        audit.record_reason_denied(
            actor=user, absence_notice=absence_notice, request=request,
        )
        raise ReasonForbidden()
    audit.record_reason_viewed(
        actor=user, absence_notice=absence_notice, request=request,
    )
    return True


def can_read_church(user, church=None):
    """Leitura da visão ampla da igreja (lista e export da igreja inteira)."""
    church = _active_church(user, church)
    if church is None or user is None or not user.is_authenticated:
        return False
    if is_admin(user):
        return True
    return user.get_role_for(church) in CHURCH_READ_ROLES


def can_manage_church_activities(user, church=None):
    """Quem pode criar/editar/cancelar a programação da igreja."""
    church = _active_church(user, church)
    if church is None or user is None or not user.is_authenticated:
        return False
    if is_admin(user):
        return True
    return user.get_role_for(church) in CHURCH_ACTIVITY_MANAGER_ROLES


def get_visible_activity_queryset(user, church, queryset=None):
    """Atividades legíveis: igreja inteira para papéis de leitura; escopo
    departamental para a liderança; programação sem escala sem vínculo é da
    igreja e continua visível para quem lê o calendário."""
    queryset = queryset if queryset is not None else Activity.objects.all()
    queryset = queryset.filter(church=church)
    if can_read_church(user, church):
        return queryset
    departments = get_visible_departments(user, church)
    if not departments.exists():
        # Sem papel de igreja e sem escopo departamental não há leitura da
        # programação, nem mesmo das atividades sem escala.
        return queryset.none()
    return queryset.filter(
        Q(departments__department__in=departments)
        | Q(positions__department__in=departments)
        | Q(
            scale__group_assignments__scale_section__department__in=(
                departments
            ),
        )
        | Q(
            scale__department_assignments__scale_section__department__in=(
                departments
            ),
        )
        | Q(
            departments__isnull=True,
            positions__isnull=True,
            requires_scale=False,
        )
    ).distinct()


def _record_activity_denied(user, activity, request=None):
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=user,
        church=activity.church if activity is not None else None,
        entity_type=AuditEvent.EntityType.ACTIVITY,
        entity_id=getattr(activity, 'pk', None),
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


def require_activity_read(user, activity, request=None):
    """Leitura de uma atividade específica; 403 auditado fora do escopo."""
    if activity is None:
        raise ScopeDenied()
    active_church = _active_church(user)
    allowed = (
        active_church is not None
        and activity.church_id == active_church.id
        and get_visible_activity_queryset(
            user, active_church, Activity.objects.filter(pk=activity.pk),
        ).exists()
    )
    if not allowed:
        _record_activity_denied(user, activity, request)
        raise ScopeDenied()
    return True


def require_activity_manage(user, activity, request=None):
    """Edição/cancelamento de uma atividade; exige papel da igreja ou escopo."""
    if activity is None:
        raise ScopeDenied()
    active_church = _active_church(user)
    allowed = (
        active_church is not None
        and activity.church_id == active_church.id
        and can_manage_church_activities(user, active_church)
    )
    if not allowed and active_church is not None:
        manageable = get_manageable_departments(user, active_church)
        allowed = (
            activity.departments.filter(
                department__in=manageable,
            ).exists()
            or activity.positions.filter(
                department__in=manageable,
            ).exists()
        )
    if not allowed:
        _record_activity_denied(user, activity, request)
        raise ScopeDenied()
    return True


def require_create_activity(user, church, departments=(), request=None):
    """Permissão de criação; liderança só cria dentro do próprio escopo."""
    if can_manage_church_activities(user, church):
        return True
    departments = list(departments or [])
    manageable = get_manageable_departments(user, church)
    allowed = bool(departments) and all(
        department.church_id == church.id
        and manageable.filter(pk=department.pk).exists()
        for department in departments
    )
    if not allowed:
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            result=AuditEvent.Result.DENIED,
            actor=user,
            church=church,
            entity_type=AuditEvent.EntityType.ACTIVITY,
            metadata={'reason_code': 'scope_denied'},
            request=request,
        )
        raise ScopeDenied()
    return True
