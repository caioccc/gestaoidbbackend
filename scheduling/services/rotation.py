"""Rodízio de pessoas por função (FR-118).

Cálculo somente leitura: sugere as próximas pessoas para uma função conforme
o histórico de participações, sem gravar dados nem auditoria. Nunca expõe
telefone, e-mail ou foto.
"""
from datetime import date

from django.db.models import Count, Max

from scheduling.models import (
    Activity,
    Collaborator,
    CollaboratorFunction,
    Participation,
)
from scheduling.services.scales import ACTIVE_PARTICIPATION_STATUSES


def collaborator_name(collaborator):
    """Nome de exibição mínimo do colaborador (membro ou nome manual)."""
    if collaborator.member_id:
        return collaborator.member.name
    return collaborator.manual_name


def _times_overlap(activity, other):
    if (
        activity.start_time is None or activity.end_time is None
        or other.start_time is None or other.end_time is None
    ):
        return False
    return (
        activity.start_time < other.end_time
        and other.start_time < activity.end_time
    )


def _activity_participant_ids(activity):
    """Colaboradores e membros já presentes na atividade (qualquer estado)."""
    rows = Participation.objects.filter(
        scale__activity=activity,
        collaborator__isnull=False,
    ).values_list('collaborator_id', 'collaborator__member_id')
    collaborator_ids = set()
    member_ids = set()
    for collaborator_id, member_id in rows:
        collaborator_ids.add(collaborator_id)
        if member_id:
            member_ids.add(member_id)
    return collaborator_ids, member_ids


def _conflict_ids(activity):
    """Pessoas com conflito de horário em outra atividade da mesma igreja."""
    if activity.start_time is None or activity.end_time is None:
        return set(), set()
    rows = Participation.objects.filter(
        scale__activity__church_id=activity.church_id,
        scale__activity__occurrence_date=activity.occurrence_date,
        scale__activity__status=Activity.Status.ACTIVE,
        status__in=ACTIVE_PARTICIPATION_STATUSES,
        collaborator__isnull=False,
    ).exclude(
        scale__activity_id=activity.id,
    ).select_related('scale__activity', 'collaborator')
    collaborator_ids = set()
    member_ids = set()
    for participation in rows:
        other = participation.scale.activity
        if not _times_overlap(activity, other):
            continue
        collaborator_ids.add(participation.collaborator_id)
        if participation.collaborator.member_id:
            member_ids.add(participation.collaborator.member_id)
    return collaborator_ids, member_ids


def _member_ids_for_collaborators(collaborator_ids):
    if not collaborator_ids:
        return set()
    return set(
        Collaborator.objects.filter(
            pk__in=collaborator_ids, member__isnull=False,
        ).values_list('member_id', flat=True),
    )


def _function_history(activity, function):
    """Última data e total de participações ativas por colaborador na função."""
    rows = Participation.objects.filter(
        position__function=function,
        status__in=ACTIVE_PARTICIPATION_STATUSES,
        scale__activity__church_id=activity.church_id,
        scale__activity__status=Activity.Status.ACTIVE,
    ).exclude(
        scale__activity_id=activity.id,
    ).values(
        'collaborator_id',
    ).annotate(
        last_date=Max('scale__activity__occurrence_date'),
        total=Count('id'),
    )
    return {
        row['collaborator_id']: (row['last_date'], row['total'])
        for row in rows
        if row['collaborator_id']
    }


def suggest_rotation_candidates(
    activity,
    function,
    count,
    *,
    exclude_collaborator_ids=(),
    team_scope=None,
):
    """Próximas pessoas do rodízio da função, até ``count``.

    - Candidatos: vínculos ativos e marcados no rodízio, colaborador ativo do
      departamento da função (no escopo de grupos, quando houver).
    - Exclui quem já tem participação na atividade (qualquer estado), quem
      está no rascunho (``exclude_collaborator_ids`` e seus membros) e conflito
      de horário na mesma data.
    - Ordem: nunca escalados; depois a última participação ativa mais antiga;
      desempate por menos participações na função e id do colaborador.
    - Função com rodízio desligado devolve lista vazia.
    """
    if not function.rotation_enabled or count <= 0:
        return []
    links = CollaboratorFunction.objects.filter(
        function=function,
        is_active=True,
        in_rotation=True,
        collaborator__is_active=True,
        collaborator__department_id=function.department_id,
    ).select_related('collaborator', 'collaborator__member')
    if team_scope is not None:
        links = links.filter(collaborator__team_id__in=team_scope)
    candidates = {
        link.collaborator_id: link.collaborator for link in links
    }
    if not candidates:
        return []

    activity_collaborators, activity_members = _activity_participant_ids(
        activity,
    )
    conflict_collaborators, conflict_members = _conflict_ids(activity)
    excluded_collaborators = {
        pk for pk in (
            set(exclude_collaborator_ids)
            | activity_collaborators
            | conflict_collaborators
        ) if pk
    }
    excluded_members = (
        _member_ids_for_collaborators(excluded_collaborators)
        | activity_members
        | conflict_members
    )
    eligible = [
        collaborator
        for collaborator in candidates.values()
        if collaborator.id not in excluded_collaborators
        and not (
            collaborator.member_id
            and collaborator.member_id in excluded_members
        )
    ]
    history = _function_history(activity, function)

    def sort_key(collaborator):
        last_date, total = history.get(collaborator.id, (None, 0))
        return (
            0 if last_date is None else 1,
            last_date or date.min,
            total,
            collaborator.id,
        )

    eligible.sort(key=sort_key)
    return eligible[:count]
