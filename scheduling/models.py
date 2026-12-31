"""Modelos do módulo de escalas.

A fonte funcional é `specs/005-gestao-escalas/spec.md`; o desenho técnico está
em `specs/005-gestao-escalas/data-model.md`. Todas as entidades operacionais
pertencem a uma igreja (direta ou indiretamente) e nunca devem ser consultadas
cruzando igrejas — o isolamento é aplicado nos viewsets e nas permissões.

Nenhum dado pessoal sensível é duplicado aqui: o diretório (`accounts.Member`)
continua sendo a fonte de nome/telefone. O cadastro manual é exceção.
"""
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class SchedulingSettings(models.Model):
    """Configuração da escala por igreja (1:1), criada sob demanda."""

    church = models.OneToOneField(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_settings',
        verbose_name='Igreja',
    )
    pdf_columns = models.JSONField(
        'Colunas do PDF', default=list, blank=True,
        help_text='Ordem e visibilidade das colunas do PDF mensal.',
    )
    verse = models.TextField('Versículo', blank=True, default='')
    verse_reference = models.CharField(
        'Referência do versículo', max_length=100, blank=True, default='',
    )
    verse_translation = models.CharField(
        'Tradução do versículo', max_length=50, blank=True, default='',
    )
    footer_message = models.TextField(
        'Mensagem do rodapé', blank=True, default='',
    )
    contact_text = models.CharField(
        'Contato institucional', max_length=255, blank=True, default='',
        help_text='Contato da igreja; nunca o telefone pessoal de um fiel.',
    )
    confirmation_required_default = models.BooleanField(
        'Confirmação obrigatória por padrão', default=True,
    )
    updated_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_settings_updated',
        verbose_name='Atualizado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Configuração de Escala'
        verbose_name_plural = 'Configurações de Escala'

    def __str__(self):
        return f'Configuração de escala — {self.church.name}'

    @classmethod
    def for_church(cls, church):
        """Cria (ou retorna) a configuração da igreja com defaults seguros."""
        if church is None:
            raise ValueError('SchedulingSettings exige uma igreja.')
        settings, _ = cls.objects.get_or_create(church=church)
        return settings


class Sector(models.Model):
    """Agrupamento opcional de departamentos."""

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_sectors',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome', max_length=120)
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Setor'
        verbose_name_plural = 'Setores'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'],
                name='sched_unique_sector_church_name',
            ),
        ]

    def __str__(self):
        return self.name


class Department(models.Model):
    """Departamento de atuação da igreja."""

    class PlanningPeriod(models.TextChoices):
        WEEK = 'WEEK', 'Semanal'
        FORTNIGHT = 'FORTNIGHT', 'Quinzenal'
        MONTH = 'MONTH', 'Mensal'

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_departments',
        verbose_name='Igreja',
    )
    sector = models.ForeignKey(
        Sector,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='departments',
        verbose_name='Setor',
    )
    name = models.CharField('Nome', max_length=120)
    color = models.CharField('Cor', max_length=20, blank=True, default='')
    is_active = models.BooleanField('Ativo', default=True)
    planning_period = models.CharField(
        'Período de planejamento',
        max_length=20,
        choices=PlanningPeriod.choices,
        default=PlanningPeriod.FORTNIGHT,
    )
    confirmation_required = models.BooleanField(
        'Exige confirmação', default=True,
        help_text='Padrão herdado da configuração da igreja ao criar o departamento.',
    )
    ministry_areas = models.ManyToManyField(
        'accounts.MinistryArea',
        blank=True,
        related_name='scheduling_departments',
        verbose_name='Áreas de atuação',
        help_text='Sugestão para importação assistida de membros.',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)
    deleted_at = models.DateTimeField(
        'Excluído definitivamente em', null=True, blank=True,
        db_index=True,
        help_text=(
            'Preenchido na exclusão definitiva: mantém o registro como '
            'âncora histórica das escalas, fora das listas e seleções.'
        ),
    )

    class Meta:
        verbose_name = 'Departamento'
        verbose_name_plural = 'Departamentos'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'],
                condition=models.Q(deleted_at__isnull=True),
                name='sched_unique_department_church_name_active',
            ),
        ]
        indexes = [
            models.Index(
                fields=['church', 'is_active'],
                name='sched_dept_church_active_idx',
            ),
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Permite herdar o padrão da igreja apenas quando o campo não foi
        # informado explicitamente na criação.
        self._explicit_confirmation_required = 'confirmation_required' in kwargs

    def save(self, *args, **kwargs):
        if self._state.adding and self.church_id:
            if not self._explicit_confirmation_required:
                settings = SchedulingSettings.for_church(self.church)
                self.confirmation_required = (
                    settings.confirmation_required_default
                )
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class DepartmentRole(models.Model):
    """Escopo de coordenação de um usuário em um departamento."""

    class Role(models.TextChoices):
        LEADER = 'LEADER', 'Líder'
        COORDINATOR = 'COORDINATOR', 'Coordenador(a)'
        SECRETARIAT = 'SECRETARIAT', 'Secretariado'

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='roles',
        verbose_name='Departamento',
    )
    user = models.ForeignKey(
        'accounts.User',
        on_delete=models.CASCADE,
        related_name='scheduling_department_roles',
        verbose_name='Usuário',
    )
    role = models.CharField('Papel', max_length=20, choices=Role.choices)
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Escopo de Departamento'
        verbose_name_plural = 'Escopos de Departamento'
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'user', 'role'],
                name='sched_unique_department_role',
            ),
        ]
        indexes = [
            models.Index(
                fields=['user', 'is_active'],
                name='sched_deptrole_user_active',
            ),
        ]

    def __str__(self):
        return f'{self.user} — {self.department} ({self.get_role_display()})'


class SectorRole(models.Model):
    """Escopo de coordenação de um usuário em um setor."""

    class Role(models.TextChoices):
        LEADER = 'LEADER', 'Líder'
        COORDINATOR = 'COORDINATOR', 'Coordenador(a)'
        SECRETARIAT = 'SECRETARIAT', 'Secretariado'

    sector = models.ForeignKey(
        Sector,
        on_delete=models.CASCADE,
        related_name='roles',
        verbose_name='Setor',
    )
    user = models.ForeignKey(
        'accounts.User',
        on_delete=models.CASCADE,
        related_name='scheduling_sector_roles',
        verbose_name='Usuário',
    )
    role = models.CharField('Papel', max_length=20, choices=Role.choices)
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Escopo de Setor'
        verbose_name_plural = 'Escopos de Setor'
        constraints = [
            models.UniqueConstraint(
                fields=['sector', 'user', 'role'],
                name='sched_unique_sector_role',
            ),
        ]
        indexes = [
            models.Index(
                fields=['user', 'is_active'],
                name='sched_sectorrole_user_active',
            ),
        ]

    def __str__(self):
        return f'{self.user} — {self.sector} ({self.get_role_display()})'


class Team(models.Model):
    """Equipe opcional dentro de um departamento."""

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='teams',
        verbose_name='Departamento',
    )
    name = models.CharField('Nome', max_length=120)
    is_active = models.BooleanField('Ativa', default=True)
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Equipe'
        verbose_name_plural = 'Equipes'
        ordering = ['sort_order', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'name'],
                name='sched_unique_team_department_name',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.department.name})'


class TeamRole(models.Model):
    """Liderança de um grupo (equipe) do departamento.

    Permite que cada grupo tenha liderança própria, inclusive quando o
    departamento não tem uma liderança única. O escopo do líder de grupo é
    restrito ao(s) seu(s) grupo(s): pessoas, funções e vagas do grupo,
    mantendo a leitura da escala geral do departamento.
    """

    class Role(models.TextChoices):
        LEADER = 'LEADER', 'Líder do grupo'
        COORDINATOR = 'COORDINATOR', 'Coordenação do grupo'

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name='roles',
        verbose_name='Equipe',
    )
    user = models.ForeignKey(
        'accounts.User',
        on_delete=models.CASCADE,
        related_name='scheduling_team_roles',
        verbose_name='Usuário',
    )
    role = models.CharField(
        'Papel', max_length=20, choices=Role.choices, default=Role.LEADER,
    )
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Liderança de Grupo'
        verbose_name_plural = 'Lideranças de Grupo'
        constraints = [
            models.UniqueConstraint(
                fields=['team', 'user', 'role'],
                name='sched_unique_team_role',
            ),
        ]
        indexes = [
            models.Index(
                fields=['user', 'is_active'],
                name='sched_teamrole_user_active',
            ),
        ]

    def __str__(self):
        return f'{self.user} — {self.team} ({self.get_role_display()})'


class DepartmentFunction(models.Model):
    """Função operacional de um departamento."""

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='functions',
        verbose_name='Departamento',
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='functions',
        verbose_name='Equipe',
    )
    name = models.CharField('Nome', max_length=120)
    is_active = models.BooleanField('Ativa', default=True)
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    used_in_activities = models.BooleanField(
        'Usada nos cultos', default=False,
        help_text=(
            'Ao adicionar o departamento a uma atividade, cria a vaga desta '
            'função com a quantidade padrão.'
        ),
    )
    default_required_count = models.PositiveSmallIntegerField(
        'Pessoas necessárias por culto', default=1,
        validators=[MinValueValidator(1), MaxValueValidator(99)],
    )
    rotation_enabled = models.BooleanField(
        'Rodízio de pessoas', default=True,
        help_text=(
            'Sugere no rascunho da escala quem está há mais tempo sem servir '
            'nesta função.'
        ),
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Função do Departamento'
        verbose_name_plural = 'Funções do Departamento'
        ordering = ['sort_order', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'team', 'name'],
                condition=models.Q(team__isnull=False),
                name='sched_unique_function_department_team_name',
            ),
            models.UniqueConstraint(
                fields=['department', 'name'],
                condition=models.Q(team__isnull=True),
                name='sched_unique_function_department_name_no_team',
            ),
            models.CheckConstraint(
                condition=Q(default_required_count__gte=1),
                name='sched_function_default_count_positive',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.department.name})'


class Collaborator(models.Model):
    """Vínculo operacional entre uma pessoa e um departamento."""

    class Source(models.TextChoices):
        MEMBER = 'MEMBER', 'Membro do diretório'
        MANUAL = 'MANUAL', 'Cadastro manual excepcional'

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='collaborators',
        verbose_name='Departamento',
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='collaborators',
        verbose_name='Equipe',
        help_text='Grupo do departamento; vazio fica no Geral sem função.',
    )
    member = models.ForeignKey(
        'accounts.Member',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='scheduling_collaborators',
        verbose_name='Membro',
    )
    manual_name = models.CharField(
        'Nome manual', max_length=150, blank=True, default='',
        help_text='Somente para cadastro manual excepcional.',
    )
    manual_phone = models.CharField(
        'Telefone manual', max_length=20, blank=True, default='',
        help_text='Somente para cadastro manual excepcional.',
    )
    source = models.CharField(
        'Origem', max_length=10, choices=Source.choices, default=Source.MEMBER,
    )
    is_active = models.BooleanField('Ativo', default=True)
    joined_at = models.DateField('Entrou em', null=True, blank=True)
    left_at = models.DateField('Saiu em', null=True, blank=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Colaborador'
        verbose_name_plural = 'Colaboradores'
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'member'],
                condition=Q(member__isnull=False),
                name='sched_unique_collaborator_member',
            ),
            models.CheckConstraint(
                condition=Q(member__isnull=False) | ~Q(manual_name=''),
                name='sched_collaborator_requires_person',
            ),
        ]
        indexes = [
            models.Index(
                fields=['department', 'is_active'],
                name='sched_collab_dept_active_idx',
            ),
            models.Index(fields=['member'], name='sched_collab_member_idx'),
        ]

    def __str__(self):
        return self.member.name if self.member_id else self.manual_name


class CollaboratorFunction(models.Model):
    """Competência/habilitação de um colaborador em uma função."""

    collaborator = models.ForeignKey(
        Collaborator,
        on_delete=models.CASCADE,
        related_name='functions',
        verbose_name='Colaborador',
    )
    function = models.ForeignKey(
        DepartmentFunction,
        on_delete=models.PROTECT,
        related_name='collaborator_functions',
        verbose_name='Função',
    )
    is_primary = models.BooleanField('Função principal', default=False)
    is_active = models.BooleanField('Ativa', default=True)
    in_rotation = models.BooleanField(
        'Participa do rodízio', default=True,
        help_text=(
            'Quando ligado, a pessoa pode ser sugerida pelo rodízio desta '
            'função.'
        ),
    )
    notes = models.TextField('Observações', blank=True, default='')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Competência do Colaborador'
        verbose_name_plural = 'Competências do Colaborador'
        constraints = [
            models.UniqueConstraint(
                fields=['collaborator', 'function'],
                name='sched_unique_collaborator_function',
            ),
        ]

    def __str__(self):
        return f'{self.collaborator} — {self.function.name}'


class Activity(models.Model):
    """Atividade/serviço da igreja (materializada do calendário ou avulsa)."""

    class Source(models.TextChoices):
        CALENDAR = 'CALENDAR', 'Calendário'
        AVULSA = 'AVULSA', 'Avulsa'

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Ativa'
        CANCELLED = 'CANCELLED', 'Cancelada'

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_activities',
        verbose_name='Igreja',
    )
    calendar_event = models.ForeignKey(
        'finance.CalendarEvent',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_activities',
        verbose_name='Evento do calendário',
        help_text='Preenchido quando a atividade vem do calendário da igreja.',
    )
    occurrence_date = models.DateField('Data da ocorrência')
    source = models.CharField(
        'Origem', max_length=10, choices=Source.choices, default=Source.AVULSA,
    )
    title = models.CharField('Título', max_length=200)
    category = models.CharField('Categoria', max_length=50, blank=True, default='')
    start_time = models.TimeField('Horário de início', null=True, blank=True)
    end_time = models.TimeField('Horário de fim', null=True, blank=True)
    location = models.CharField('Local', max_length=200, blank=True, default='')
    description = models.TextField('Descrição', blank=True, default='')
    requires_scale = models.BooleanField('Precisa de escala', default=False)
    status = models.CharField(
        'Situação', max_length=10, choices=Status.choices, default=Status.ACTIVE,
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Atividade'
        verbose_name_plural = 'Atividades'
        ordering = ['occurrence_date', 'start_time', 'title']
        constraints = [
            models.UniqueConstraint(
                fields=['calendar_event', 'occurrence_date'],
                condition=Q(calendar_event__isnull=False),
                name='sched_unique_calendar_occurrence',
            ),
            models.CheckConstraint(
                condition=~Q(source='CALENDAR') | Q(calendar_event__isnull=False),
                name='sched_calendar_activity_needs_event',
            ),
        ]
        indexes = [
            models.Index(
                fields=['church', 'occurrence_date'],
                name='sched_activity_church_date_idx',
            ),
            models.Index(
                fields=['calendar_event'],
                name='sched_activity_calendar_idx',
            ),
        ]

    def __str__(self):
        return f'{self.title} — {self.occurrence_date:%d/%m/%Y}'


class ActivityDepartment(models.Model):
    """Departamento exigido por uma atividade."""

    activity = models.ForeignKey(
        Activity,
        on_delete=models.CASCADE,
        related_name='departments',
        verbose_name='Atividade',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='activity_departments',
        verbose_name='Departamento',
    )
    notes = models.TextField('Observações', blank=True, default='')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Departamento da Atividade'
        verbose_name_plural = 'Departamentos da Atividade'
        constraints = [
            models.UniqueConstraint(
                fields=['activity', 'department'],
                name='sched_unique_activity_department',
            ),
        ]

    def __str__(self):
        return f'{self.activity.title} — {self.department.name}'


class ActivityPosition(models.Model):
    """Vaga de função de departamento em uma atividade."""

    activity = models.ForeignKey(
        Activity,
        on_delete=models.CASCADE,
        related_name='positions',
        verbose_name='Atividade',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='positions',
        verbose_name='Departamento',
    )
    function = models.ForeignKey(
        DepartmentFunction,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='positions',
        verbose_name='Função',
    )
    function_name = models.CharField(
        'Nome da função (histórico)', max_length=120, blank=True, default='',
        help_text='Cópia do nome para preservar escalas antigas após exclusão.',
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='positions',
        verbose_name='Equipe',
    )
    team_name = models.CharField(
        'Nome do grupo (histórico)', max_length=120, blank=True, default='',
        help_text='Cópia do nome do grupo para preservar o histórico.',
    )
    required_count = models.PositiveIntegerField(
        'Quantidade exigida', default=1,
        validators=[MinValueValidator(1)],
    )
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    notes = models.TextField('Observações', blank=True, default='')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Vaga da Atividade'
        verbose_name_plural = 'Vagas da Atividade'
        ordering = ['sort_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['activity', 'department', 'function'],
                name='sched_unique_activity_position',
            ),
            models.CheckConstraint(
                condition=Q(required_count__gte=1),
                name='sched_position_required_count_positive',
            ),
        ]
        indexes = [
            models.Index(fields=['activity'], name='sched_position_activity_idx'),
        ]

    def __str__(self):
        function_name = (
            self.function.name if self.function_id else self.function_name
        )
        return f'{self.activity.title} — {function_name}'


class ActivityServiceRole(models.Model):
    """Função de culto configurável (dirigente, ofertório, preletor etc.)."""

    activity = models.ForeignKey(
        Activity,
        on_delete=models.CASCADE,
        related_name='service_roles',
        verbose_name='Atividade',
    )
    name = models.CharField('Nome da função', max_length=100)
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    member = models.ForeignKey(
        'accounts.Member',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_service_roles',
        verbose_name='Membro',
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='service_roles',
        verbose_name='Equipe',
    )
    team_name = models.CharField(
        'Nome do grupo (histórico)', max_length=120, blank=True, default='',
        help_text='Cópia do nome do grupo quando ele é excluído.',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='service_roles',
        verbose_name='Departamento',
        help_text='Quando a função é exercida pelo departamento como unidade.',
    )
    assigned_member = models.ForeignKey(
        'accounts.Member',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_service_role_assignments',
        verbose_name='Pessoa à frente',
        help_text=(
            'Opcional quando a função é exercida por departamento; indica a '
            'pessoa assignada pelo departamento para estar à frente.'
        ),
    )
    manual_name = models.CharField(
        'Nome manual', max_length=150, blank=True, default='',
        help_text='Para pessoa sem cadastro no diretório.',
    )
    assigned_manual_name = models.CharField(
        'Nome manual da pessoa à frente', max_length=150, blank=True,
        default='',
        help_text=(
            'Opcional quando a função é exercida por departamento; pessoa '
            'sem cadastro no diretório indicada para estar à frente.'
        ),
    )
    notes = models.TextField('Observações', blank=True, default='')
    in_worship_order = models.BooleanField(
        'Participa da ordem do culto',
        default=True,
        help_text=(
            'Desmarque para funções que acompanham o culto sem ser um '
            'momento da liturgia (ex.: Dirigente).'
        ),
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Função de Culto'
        verbose_name_plural = 'Funções de Culto'
        ordering = ['sort_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['activity', 'name'],
                name='sched_unique_activity_service_role',
            ),
            models.CheckConstraint(
                condition=(
                    Q(member__isnull=False)
                    | Q(team__isnull=False)
                    | ~Q(team_name='')
                    | Q(department__isnull=False)
                    | ~Q(manual_name='')
                ),
                name='sched_service_role_requires_target',
            ),
        ]

    def __str__(self):
        return f'{self.name} — {self.activity.title}'


class ActivityServiceRolePerson(models.Model):
    """Pessoa de uma função de culto (uma ou várias por função).

    Para funções com alvo pessoa, são as pessoas que exercem a função. Para
    funções com alvo grupo/departamento, são as pessoas responsáveis
    opcionais. Os campos legados de pessoa em `ActivityServiceRole` guardam a
    primeira pessoa para compatibilidade.
    """

    role = models.ForeignKey(
        ActivityServiceRole,
        on_delete=models.CASCADE,
        related_name='people',
        verbose_name='Função de culto',
    )
    member = models.ForeignKey(
        'accounts.Member',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_service_role_people',
        verbose_name='Membro',
    )
    manual_name = models.CharField(
        'Nome manual', max_length=150, blank=True, default='',
        help_text='Para pessoa sem cadastro no diretório.',
    )
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Pessoa da Função de Culto'
        verbose_name_plural = 'Pessoas da Função de Culto'
        ordering = ['sort_order', 'id']
        constraints = [
            models.CheckConstraint(
                condition=Q(member__isnull=False) | ~Q(manual_name=''),
                name='sched_service_role_person_requires_target',
            ),
            models.UniqueConstraint(
                fields=['role', 'member'],
                condition=Q(member__isnull=False),
                name='sched_unique_service_role_person',
            ),
        ]

    def __str__(self):
        name = self.member.name if self.member_id else self.manual_name
        return f'{self.role.name} — {name}'


class Scale(models.Model):
    """Escala de uma atividade (1:1)."""

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Rascunho'
        PUBLISHED = 'PUBLISHED', 'Publicada'

    activity = models.OneToOneField(
        Activity,
        on_delete=models.CASCADE,
        related_name='scale',
        verbose_name='Atividade',
    )
    status = models.CharField(
        'Situação', max_length=10, choices=Status.choices, default=Status.DRAFT,
    )
    version = models.PositiveIntegerField('Versão', default=0)
    notes = models.TextField('Observações', blank=True, default='')
    published_at = models.DateTimeField('Publicada em', null=True, blank=True)
    created_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_scales_created',
        verbose_name='Criada por',
    )
    updated_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_scales_updated',
        verbose_name='Atualizada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Escala'
        verbose_name_plural = 'Escalas'
        constraints = [
            models.CheckConstraint(
                condition=Q(version__gte=0),
                name='sched_scale_version_non_negative',
            ),
        ]
        indexes = [
            models.Index(fields=['status'], name='sched_scale_status_idx'),
        ]

    def __str__(self):
        return f'Escala — {self.activity.title} (v{self.version})'


class ScaleSection(models.Model):
    """Seção da escala por departamento."""

    scale = models.ForeignKey(
        Scale,
        on_delete=models.CASCADE,
        related_name='sections',
        verbose_name='Escala',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='scale_sections',
        verbose_name='Departamento',
    )
    notes = models.TextField('Observações', blank=True, default='')
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Seção da Escala'
        verbose_name_plural = 'Seções da Escala'
        constraints = [
            models.UniqueConstraint(
                fields=['scale', 'department'],
                name='sched_unique_scale_section',
            ),
        ]

    def __str__(self):
        return f'{self.scale.activity.title} — {self.department.name}'


class GroupAssignment(models.Model):
    """Grupo (equipe) escalado como unidade em uma atividade.

    Representa "Louvor · Grupo Águia da Paz — confirmado": sem pessoas
    nominais nem quantidade. Coexiste com as vagas por função na mesma
    atividade. A confirmação é registrada pela liderança (grupo, departamento
    ou coordenação da atividade).
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Aguardando confirmação'
        CONFIRMED = 'CONFIRMED', 'Confirmado'
        ABSENCE_NOTICED = 'ABSENCE_NOTICED', 'Ausência avisada'

    class Source(models.TextChoices):
        APP = 'APP', 'Aplicativo'
        LEADER = 'LEADER', 'Registrada pelo líder'

    scale = models.ForeignKey(
        Scale,
        on_delete=models.CASCADE,
        related_name='group_assignments',
        verbose_name='Escala',
    )
    scale_section = models.ForeignKey(
        ScaleSection,
        on_delete=models.CASCADE,
        related_name='group_assignments',
        verbose_name='Seção',
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='group_assignments',
        verbose_name='Equipe',
    )
    team_name = models.CharField(
        'Nome do grupo (histórico)', max_length=120, blank=True, default='',
        help_text='Cópia do nome para preservar o histórico após exclusão.',
    )
    status = models.CharField(
        'Situação', max_length=20, choices=Status.choices,
        default=Status.PENDING,
    )
    source = models.CharField(
        'Origem da resposta', max_length=10, choices=Source.choices,
        default=Source.APP,
    )
    confirmed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_group_assignments_confirmed',
        verbose_name='Confirmado por',
    )
    confirmed_at = models.DateTimeField(
        'Confirmado em', null=True, blank=True,
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Grupo Escalado'
        verbose_name_plural = 'Grupos Escalados'
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(
                fields=['scale_section', 'team'],
                condition=Q(team__isnull=False),
                name='sched_unique_group_assignment_team',
            ),
            models.UniqueConstraint(
                fields=['scale_section', 'team_name'],
                condition=Q(team__isnull=True) & ~Q(team_name=''),
                name='sched_unique_group_assignment_team_name',
            ),
            models.CheckConstraint(
                condition=Q(team__isnull=False) | ~Q(team_name=''),
                name='sched_group_assignment_requires_team',
            ),
        ]
        indexes = [
            models.Index(
                fields=['scale', 'status'],
                name='sched_groupassign_scale_stat',
            ),
        ]

    def clean(self):
        """Garante que seção e escala descrevem a mesma atividade."""
        super().clean()
        if self.scale_id and self.scale_section_id:
            if self.scale_section.scale_id != self.scale_id:
                raise ValidationError({
                    'scale_section': 'A seção deve pertencer à mesma escala.',
                })

    def __str__(self):
        team = self.team.name if self.team_id else self.team_name
        return f'{team} — {self.scale.activity.title}'


class ScaleGroupOrder(models.Model):
    """Ordem de apresentação dos grupos em uma atividade (por escala).

    A ordem muda a cada culto: é persistida por escala/atividade e devolvida
    já ordenada nas listas (visão mensal, detalhe, exportação e editor). O
    frontend apenas exibe na ordem recebida e envia a nova ordem ao salvar.
    """

    scale = models.ForeignKey(
        Scale,
        on_delete=models.CASCADE,
        related_name='group_orders',
        verbose_name='Escala',
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='group_orders',
        verbose_name='Equipe',
    )
    team_name = models.CharField(
        'Nome do grupo (histórico)', max_length=120, blank=True, default='',
        help_text='Cópia do nome para preservar o histórico após exclusão.',
    )
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Ordem de Grupo na Escala'
        verbose_name_plural = 'Ordens de Grupo na Escala'
        ordering = ['sort_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['scale', 'team'],
                condition=Q(team__isnull=False),
                name='sched_unique_scale_group_order_team',
            ),
            models.UniqueConstraint(
                fields=['scale', 'team_name'],
                condition=Q(team__isnull=True) & ~Q(team_name=''),
                name='sched_unique_scale_group_order_team_name',
            ),
            models.CheckConstraint(
                condition=Q(team__isnull=False) | ~Q(team_name=''),
                name='sched_scale_group_order_requires_team',
            ),
        ]

    def __str__(self):
        team = self.team.name if self.team_id else self.team_name
        return f'{team} — {self.scale.activity.title} (#{self.sort_order})'


class ActivityOrderItem(models.Model):
    """Ordem única dos momentos do culto na atividade (grupos e funções).

    Intercala grupos/equipes escalados e funções de culto (ex.: 1º Grupo
    Águia da Paz, 2º Ofertório, 3º Preletor, 4º Grupo Siloé) em uma única
    sequência por escala/atividade.
    """

    class Kind(models.TextChoices):
        TEAM = 'TEAM', 'Grupo'
        SERVICE_ROLE = 'SERVICE_ROLE', 'Função de culto'

    scale = models.ForeignKey(
        Scale,
        on_delete=models.CASCADE,
        related_name='activity_order_items',
        verbose_name='Escala',
    )
    kind = models.CharField(
        'Tipo de momento', max_length=20, choices=Kind.choices,
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='activity_order_items',
        verbose_name='Equipe',
    )
    service_role = models.ForeignKey(
        ActivityServiceRole,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='order_items',
        verbose_name='Função de culto',
    )
    label = models.CharField(
        'Nome (histórico)', max_length=150, blank=True, default='',
    )
    sort_order = models.PositiveIntegerField('Ordem', default=0)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Item da Ordem do Culto'
        verbose_name_plural = 'Itens da Ordem do Culto'
        ordering = ['sort_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['scale', 'team'],
                condition=Q(kind='TEAM', team__isnull=False),
                name='sched_unique_order_item_team',
            ),
            models.UniqueConstraint(
                fields=['scale', 'service_role'],
                condition=Q(kind='SERVICE_ROLE', service_role__isnull=False),
                name='sched_unique_order_item_service_role',
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind='TEAM', team__isnull=False)
                    | Q(kind='TEAM', team__isnull=True) & ~Q(label='')
                    | Q(kind='SERVICE_ROLE', service_role__isnull=False)
                ),
                name='sched_order_item_target_matches_kind',
            ),
        ]

    def __str__(self):
        return f'{self.get_kind_display()}: {self.label} (#{self.sort_order})'


class DepartmentAssignment(models.Model):
    """Departamento responsável escalado como unidade (sem pessoas nomeadas).

    Representa "Departamento responsável · Recepção" com estado. Coexiste com
    vagas nominais e grupos-unidade na mesma atividade. A confirmação e a
    ausência seguem as mesmas regras da liderança da US3.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Aguardando confirmação'
        CONFIRMED = 'CONFIRMED', 'Confirmado'
        ABSENCE_NOTICED = 'ABSENCE_NOTICED', 'Ausência avisada'

    class Source(models.TextChoices):
        APP = 'APP', 'Aplicativo'
        LEADER = 'LEADER', 'Registrada pelo líder'

    scale = models.ForeignKey(
        Scale,
        on_delete=models.CASCADE,
        related_name='department_assignments',
        verbose_name='Escala',
    )
    scale_section = models.ForeignKey(
        ScaleSection,
        on_delete=models.CASCADE,
        related_name='department_assignments',
        verbose_name='Seção',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='department_assignments',
        verbose_name='Departamento',
    )
    department_name = models.CharField(
        'Nome do departamento (histórico)', max_length=120, blank=True,
        default='',
        help_text='Cópia do nome para preservar o histórico após exclusão.',
    )
    status = models.CharField(
        'Situação', max_length=20, choices=Status.choices,
        default=Status.PENDING,
    )
    source = models.CharField(
        'Origem da resposta', max_length=10, choices=Source.choices,
        default=Source.APP,
    )
    confirmed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_department_assignments_confirmed',
        verbose_name='Confirmado por',
    )
    confirmed_at = models.DateTimeField(
        'Confirmado em', null=True, blank=True,
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Departamento Escalado'
        verbose_name_plural = 'Departamentos Escalados'
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(
                fields=['scale_section', 'department'],
                condition=Q(department__isnull=False),
                name='sched_unique_department_assignment',
            ),
            models.UniqueConstraint(
                fields=['scale_section', 'department_name'],
                condition=Q(department__isnull=True) & ~Q(department_name=''),
                name='sched_unique_department_assignment_name',
            ),
            models.CheckConstraint(
                condition=Q(department__isnull=False) | ~Q(department_name=''),
                name='sched_department_assignment_requires_department',
            ),
        ]
        indexes = [
            models.Index(
                fields=['scale', 'status'],
                name='sched_deptassign_scale_stat',
            ),
        ]

    def clean(self):
        super().clean()
        if self.scale_id and self.scale_section_id:
            if self.scale_section.scale_id != self.scale_id:
                raise ValidationError({
                    'scale_section': 'A seção deve pertencer à mesma escala.',
                })

    def __str__(self):
        name = (
            self.department.name if self.department_id else self.department_name
        )
        return f'{name} — {self.scale.activity.title}'


class Participation(models.Model):
    """Participação de uma pessoa em uma função/atividade."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Aguardando confirmação'
        CONFIRMED = 'CONFIRMED', 'Confirmada'
        DECLINED = 'DECLINED', 'Recusada'
        ABSENCE_NOTICED = 'ABSENCE_NOTICED', 'Ausência avisada'
        SUBSTITUTED = 'SUBSTITUTED', 'Substituída'

    class Source(models.TextChoices):
        APP = 'APP', 'Aplicativo'
        LEADER = 'LEADER', 'Registrada pelo líder'

    scale = models.ForeignKey(
        Scale,
        on_delete=models.CASCADE,
        related_name='participations',
        verbose_name='Escala',
    )
    scale_section = models.ForeignKey(
        ScaleSection,
        on_delete=models.CASCADE,
        related_name='participations',
        verbose_name='Seção',
    )
    position = models.ForeignKey(
        ActivityPosition,
        on_delete=models.PROTECT,
        related_name='participations',
        verbose_name='Vaga',
    )
    collaborator = models.ForeignKey(
        Collaborator,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='participations',
        verbose_name='Colaborador',
    )
    collaborator_name = models.CharField(
        'Nome da pessoa (histórico)', max_length=150, blank=True, default='',
        help_text='Cópia do nome para preservar o histórico após exclusão.',
    )
    status = models.CharField(
        'Situação', max_length=20, choices=Status.choices,
        default=Status.PENDING,
    )
    source = models.CharField(
        'Origem da resposta', max_length=10, choices=Source.choices,
        default=Source.APP,
    )
    confirmed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_participations_confirmed',
        verbose_name='Confirmada por',
    )
    confirmed_at = models.DateTimeField('Confirmada em', null=True, blank=True)
    substituted_by = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='substituted_originals',
        verbose_name='Substituída por',
    )
    substituted_by_name = models.CharField(
        'Nome do substituto (histórico)',
        max_length=150,
        blank=True,
        default='',
        help_text='Cópia do nome de quem substituiu a pessoa.',
    )
    notes = models.TextField('Observações', blank=True, default='')
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Participação'
        verbose_name_plural = 'Participações'
        constraints = [
            models.UniqueConstraint(
                fields=['scale', 'collaborator'],
                name='sched_unique_participation_scale_collaborator',
            ),
            models.UniqueConstraint(
                fields=['scale_section', 'position', 'collaborator'],
                name='sched_unique_participation_section_position',
            ),
        ]
        indexes = [
            models.Index(
                fields=['scale', 'status'],
                name='sched_part_scale_status_idx',
            ),
            models.Index(
                fields=['collaborator', 'status'],
                name='sched_part_collab_status_idx',
            ),
        ]

    def clean(self):
        """Garante que seção, vaga e escala descrevem a mesma atividade."""
        super().clean()
        if not (self.scale_id and self.scale_section_id and self.position_id):
            return
        if self.scale_section.scale_id != self.scale_id:
            raise ValidationError({
                'scale_section': 'A seção deve pertencer à mesma escala.',
            })
        if self.position.activity_id != self.scale.activity_id:
            raise ValidationError({
                'position': 'A vaga deve pertencer à mesma atividade da escala.',
            })
        if self.scale_section.department_id != self.position.department_id:
            raise ValidationError({
                'position': 'A vaga deve ser do mesmo departamento da seção.',
            })

    def __str__(self):
        person = self.collaborator or self.collaborator_name
        return f'{person} — {self.scale.activity.title}'


class AbsenceNotice(models.Model):
    """Aviso de ausência do voluntário."""

    class ReasonVisibility(models.TextChoices):
        DEPARTMENT_PASTOR = 'DEPARTMENT_PASTOR', 'Coordenação e Pastor'
        DEPARTMENT_PASTOR_ADMIN = (
            'DEPARTMENT_PASTOR_ADMIN', 'Coordenação, Pastor e Admin Técnico'
        )

    class Status(models.TextChoices):
        OPEN = 'OPEN', 'Aberto'
        ACKNOWLEDGED = 'ACKNOWLEDGED', 'Reconhecido'
        CLOSED = 'CLOSED', 'Encerrado'

    participation = models.OneToOneField(
        Participation,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='absence_notice',
        verbose_name='Participação',
    )
    group_assignment = models.OneToOneField(
        GroupAssignment,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='absence_notice',
        verbose_name='Grupo escalado',
    )
    department_assignment = models.OneToOneField(
        DepartmentAssignment,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='absence_notice',
        verbose_name='Departamento escalado',
    )
    requested_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_absences_requested',
        verbose_name='Solicitado por',
    )
    reason_text = models.TextField(
        'Motivo', blank=True, default='',
        help_text='Opcional. Visível apenas a quem tem permissão; nunca em logs.',
    )
    reason_visibility = models.CharField(
        'Visibilidade do motivo',
        max_length=30,
        choices=ReasonVisibility.choices,
        default=ReasonVisibility.DEPARTMENT_PASTOR,
    )
    status = models.CharField(
        'Situação', max_length=20, choices=Status.choices,
        default=Status.OPEN,
    )
    owner = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_absences_owned',
        verbose_name='Responsável',
    )
    closed_at = models.DateTimeField('Encerrado em', null=True, blank=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Aviso de Ausência'
        verbose_name_plural = 'Avisos de Ausência'
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        participation__isnull=False,
                        group_assignment__isnull=True,
                        department_assignment__isnull=True,
                    )
                    | Q(
                        participation__isnull=True,
                        group_assignment__isnull=False,
                        department_assignment__isnull=True,
                    )
                    | Q(
                        participation__isnull=True,
                        group_assignment__isnull=True,
                        department_assignment__isnull=False,
                    )
                ),
                name='sched_absence_requires_one_target',
            ),
        ]
        indexes = [
            models.Index(
                fields=['owner', 'status'],
                name='sched_absence_owner_status_idx',
            ),
        ]

    def __str__(self):
        target = (
            self.participation
            or self.group_assignment
            or self.department_assignment
        )
        return f'Ausência — {target}'


class PendingAcknowledgment(models.Model):
    """Ciência de pendências conhecidas registrada pela liderança (US8).

    Não resolve a vaga nem confirma ninguém: registra quem decidiu seguir
    com a pendência, quando, em qual escopo e, opcionalmente, por qual
    categoria. É invalidada automaticamente quando o estado pendente mudar
    ou quando uma nova versão da escala for publicada.
    """

    class ReasonCategory(models.TextChoices):
        NO_SUBSTITUTE = 'NO_SUBSTITUTE', 'Sem substituto'
        TEAM_REORGANIZED = 'TEAM_REORGANIZED', 'Equipe reorganizada'

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_pending_acknowledgments',
        verbose_name='Igreja',
    )
    activity = models.ForeignKey(
        Activity,
        on_delete=models.CASCADE,
        related_name='pending_acknowledgments',
        verbose_name='Atividade',
    )
    scope_department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pending_acknowledgments',
        verbose_name='Departamento do escopo',
    )
    acknowledged_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_pending_acknowledgments',
        verbose_name='Registrada por',
    )
    acknowledged_at = models.DateTimeField(
        'Registrada em', default=timezone.now,
    )
    reason_category = models.CharField(
        'Motivo por categoria',
        max_length=30,
        choices=ReasonCategory.choices,
        blank=True,
        default='',
    )
    state_fingerprint = models.CharField(
        'Assinatura do estado pendente',
        max_length=128,
        blank=True,
        default='',
    )
    active = models.BooleanField('Ativa', default=True)
    invalidated_at = models.DateTimeField(
        'Invalidada em', null=True, blank=True,
    )
    invalidated_reason = models.CharField(
        'Motivo da invalidação', max_length=40, blank=True, default='',
    )
    invalidated_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_pending_invalidated',
        verbose_name='Invalidada por',
    )
    undone_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_pending_undone',
        verbose_name='Desfeita por',
    )
    undone_at = models.DateTimeField('Desfeita em', null=True, blank=True)
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Ciência de Pendência Conhecida'
        verbose_name_plural = 'Ciências de Pendências Conhecidas'
        ordering = ['-acknowledged_at', '-id']
        indexes = [
            models.Index(
                fields=['activity', 'active'],
                name='sched_pending_ack_act_idx',
            ),
        ]

    def __str__(self):
        state = 'ativa' if self.active else 'inativa'
        return f'Ciência — {self.activity} ({state})'


class LegacyScale(models.Model):
    """Escala histórica importada do módulo antigo (somente leitura)."""

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_legacy_scales',
        verbose_name='Igreja',
    )
    source_roster_id = models.PositiveBigIntegerField(
        'ID da escala de origem', unique=True,
    )
    date = models.DateField('Data')
    time = models.TimeField('Horário', null=True, blank=True)
    theme = models.CharField('Tema', max_length=200, blank=True, default='')
    is_published = models.BooleanField('Publicada', default=False)
    created_by_name = models.CharField(
        'Criada por (nome histórico)', max_length=150, blank=True, default='',
    )
    imported_at = models.DateTimeField('Importada em', auto_now_add=True)

    class Meta:
        verbose_name = 'Escala Legada'
        verbose_name_plural = 'Escalas Legadas'
        ordering = ['-date', '-id']

    def __str__(self):
        return f'{self.theme or "Escala legada"} — {self.date:%d/%m/%Y}'


class LegacyAssignment(models.Model):
    """Atribuição de uma escala legada (somente leitura)."""

    legacy_scale = models.ForeignKey(
        LegacyScale,
        on_delete=models.CASCADE,
        related_name='assignments',
        verbose_name='Escala legada',
    )
    ministry_name = models.CharField(
        'Ministério', max_length=120, blank=True, default='',
    )
    role_name = models.CharField('Função', max_length=120, blank=True, default='')
    user_name = models.CharField(
        'Pessoa (nome histórico)', max_length=150, blank=True, default='',
    )
    status = models.CharField('Situação', max_length=30, blank=True, default='')
    notes = models.TextField('Observações', blank=True, default='')

    class Meta:
        verbose_name = 'Atribuição Legada'
        verbose_name_plural = 'Atribuições Legadas'
        indexes = [
            models.Index(
                fields=['legacy_scale'], name='sched_legacy_assignment_idx',
            ),
        ]

    def __str__(self):
        return f'{self.user_name} — {self.role_name}'


class ExportSnapshot(models.Model):
    """Metadados de uma exportação para versão/auditoria."""

    class ScopeType(models.TextChoices):
        CHURCH = 'CHURCH', 'Igreja inteira'
        DEPARTMENT = 'DEPARTMENT', 'Departamento'

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='scheduling_exports',
        verbose_name='Igreja',
    )
    scope_type = models.CharField(
        'Escopo', max_length=20, choices=ScopeType.choices,
    )
    scope_department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='export_snapshots',
        verbose_name='Departamento do escopo',
    )
    month = models.DateField('Mês (primeiro dia)')
    version = models.PositiveIntegerField('Versão', default=1)
    generated_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduling_exports_generated',
        verbose_name='Gerada por',
    )
    generated_at = models.DateTimeField('Gerada em', auto_now_add=True)

    class Meta:
        verbose_name = 'Exportação de Escala'
        verbose_name_plural = 'Exportações de Escala'
        indexes = [
            models.Index(
                fields=['church', 'month', 'scope_type'],
                name='sched_export_church_month_idx',
            ),
        ]

    def __str__(self):
        return f'Exportação — {self.month:%m/%Y} (v{self.version})'
