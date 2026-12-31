"""Fixtures 100% anonimizadas do módulo de escalas.

Nenhum dado real de fiel: todos os nomes, telefones e e-mails abaixo são
fictícios e servem apenas a testes. Nunca importe dados de produção aqui.
"""
from datetime import date, time

from accounts.factories import (
    add_membership,
    make_church,
    make_member,
    make_user,
)
from accounts.models import ChurchMembership

from scheduling.models import (
    AbsenceNotice,
    Activity,
    ActivityPosition,
    Collaborator,
    Department,
    DepartmentFunction,
    DepartmentRole,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
    Sector,
    SectorRole,
    Team,
)

FICTIONAL_CHURCH_NAME = 'Igreja Escalas Fictícia'
FICTIONAL_DATE = date(2026, 12, 13)


def make_scheduling_church(name=FICTIONAL_CHURCH_NAME, **extra):
    """Igreja fictícia para os cenários de escala."""
    return make_church(name, **extra)


def make_settings(church, **fields):
    """Configuração de escala da igreja, criada sob demanda."""
    settings = SchedulingSettings.for_church(church)
    changed = []
    for field, value in fields.items():
        setattr(settings, field, value)
        changed.append(field)
    if changed:
        settings.save(update_fields=[*changed, 'updated_at'])
    return settings


def make_sector(church, name='Setor Fictício', **extra):
    return Sector.objects.create(church=church, name=name, **extra)


def make_department(church, name='Mídia Fictícia', **extra):
    return Department.objects.create(church=church, name=name, **extra)


def make_department_user(
    email,
    church,
    department,
    role=DepartmentRole.Role.LEADER,
    *,
    name='Pessoa Fictícia',
):
    """Usuário MEMBRO da igreja com escopo em um departamento."""
    user = make_user(email, name=name, church=church)
    add_membership(user, church, ChurchMembership.Role.MEMBRO)
    DepartmentRole.objects.create(department=department, user=user, role=role)
    return user


def make_sector_user(
    email,
    church,
    sector,
    role=SectorRole.Role.LEADER,
    *,
    name='Pessoa Fictícia',
):
    """Usuário MEMBRO da igreja com escopo em um setor."""
    user = make_user(email, name=name, church=church)
    add_membership(user, church, ChurchMembership.Role.MEMBRO)
    SectorRole.objects.create(sector=sector, user=user, role=role)
    return user


def make_team(department, name='Equipe Fictícia', **extra):
    return Team.objects.create(department=department, name=name, **extra)


def make_function(department, name='Função Fictícia', **extra):
    return DepartmentFunction.objects.create(
        department=department, name=name, **extra,
    )


def make_collaborator(department, member=None, manual_name='', **extra):
    """Vínculo de membro do diretório ou cadastro manual excepcional."""
    if member is None and not manual_name:
        manual_name = 'Colaborador Fictício'
    source = extra.pop(
        'source',
        Collaborator.Source.MEMBER if member is not None else Collaborator.Source.MANUAL,
    )
    return Collaborator.objects.create(
        department=department,
        member=member,
        manual_name=manual_name,
        source=source,
        **extra,
    )


def make_activity(
    church,
    occurrence_date=FICTIONAL_DATE,
    title='Atividade Fictícia',
    **extra,
):
    extra.setdefault('source', Activity.Source.AVULSA)
    extra.setdefault('requires_scale', True)
    extra.setdefault('start_time', time(18, 30))
    extra.setdefault('end_time', time(20, 30))
    return Activity.objects.create(
        church=church,
        occurrence_date=occurrence_date,
        title=title,
        **extra,
    )


def make_scale(activity, **extra):
    return Scale.objects.create(activity=activity, **extra)


def make_department_setup(department, activity, function_name='Fotografia'):
    """Seção, função, vaga e colaborador de um departamento em uma atividade."""
    function = make_function(department, name=function_name)
    section = ScaleSection.objects.create(
        scale=make_scale(activity), department=department,
    )
    position = ActivityPosition.objects.create(
        activity=activity, department=department, function=function,
    )
    collaborator = make_collaborator(department)
    return section, function, position, collaborator


def make_participation(
    scale,
    section,
    position,
    collaborator,
    **extra,
):
    return Participation.objects.create(
        scale=scale,
        scale_section=section,
        position=position,
        collaborator=collaborator,
        **extra,
    )


def make_absence_notice(participation, requested_by=None, **extra):
    return AbsenceNotice.objects.create(
        participation=participation,
        requested_by=requested_by,
        reason_text=extra.pop('reason_text', 'Compromisso pessoal fictício'),
        **extra,
    )
