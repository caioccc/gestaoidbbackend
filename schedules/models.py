"""Modelos da Central de Escalas.

Módulo configurável por departamento que generaliza as escalas de voluntários
do Louvor (``music``) e permite novas áreas (Mídia, Som, Recepção...).

Princípios:
- Isolamento por igreja: todo recurso referencia ``Church`` e deve ser
  consultado/gravado no contexto da igreja ativa.
- Histórico preservado: vínculos colaborador↔departamento usam ``status`` +
  ``joined_at``/``left_at``; escalas publicadas geram ``ScheduleRevision``.
- Confirmação ("vai comparecer?") é separada de presença ("compareceu?").
- Auditoria reutiliza ``accounts.AuditEvent`` (append-only) na camada de serviço.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


def default_conflict_policy() -> dict:
    """Política padrão de conflitos, configurável por departamento.

    Sobreposição bloqueia por padrão; os demais sinais apenas alertam. A
    severidade efetiva é lida por :meth:`Department.get_conflict_severity`.
    """
    return {
        'min_interval_minutes': 0,
        'severities': {
            'overlap': 'BLOCKING',
            'min_interval': 'WARNING',
            'unavailable': 'WARNING',
            'suspended': 'WARNING',
            'inactive': 'WARNING',
        },
    }


class Department(models.Model):
    """Departamento operacional de uma igreja (ex.: Louvor, Mídia, Som)."""

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='schedule_departments',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome', max_length=100)
    color = models.CharField(
        'Cor (hex)', max_length=7, default='#7c3aed',
        help_text='Usada nos quadros e exportações.',
    )
    is_active = models.BooleanField('Ativo', default=True)
    conflict_policy = models.JSONField(
        'Política de conflitos',
        default=default_conflict_policy,
        blank=True,
        help_text=(
            'Severidade por tipo de conflito (BLOCKING/WARNING) e intervalo '
            'mínimo entre escalas em minutos.'
        ),
    )
    legacy_ministry = models.OneToOneField(
        'music.Ministry',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Ministério de origem',
        help_text='Vínculo de migração com o Louvor legado.',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Departamento'
        verbose_name_plural = 'Departamentos'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'],
                name='unique_church_department_name',
            )
        ]

    def __str__(self):
        return f'{self.name} ({self.church_id})'

    def get_conflict_severity(self, kind: str) -> str:
        """Severidade configurada para um tipo de conflito.

        Retorna ``BLOCKING`` ou ``WARNING``. Tipos desconhecidos caem no
        padrão ``BLOCKING`` para não permitir conflitos silenciosos.
        """
        policy = self.conflict_policy or {}
        severities = policy.get('severities') or {}
        return severities.get(kind, 'BLOCKING')


class DepartmentTeam(models.Model):
    """Equipe dentro de um departamento (ex.: Louvor -> Banda principal)."""

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='teams',
        verbose_name='Departamento',
    )
    name = models.CharField('Nome', max_length=100)
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Equipe'
        verbose_name_plural = 'Equipes'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'name'],
                name='unique_department_team_name',
            )
        ]

    def __str__(self):
        return f'{self.department.name} — {self.name}'


class ScheduleRole(models.Model):
    """Função escalável dentro de um departamento (Vocal, Operador...)."""

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='roles',
        verbose_name='Departamento',
    )
    name = models.CharField('Função', max_length=100)
    is_active = models.BooleanField('Ativo', default=True)
    legacy_role = models.OneToOneField(
        'music.MinistryRole',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Função de origem',
        help_text='Vínculo de migração com o Louvor legado.',
    )

    class Meta:
        verbose_name = 'Função do Departamento'
        verbose_name_plural = 'Funções dos Departamentos'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'name'],
                name='unique_department_role_name',
            )
        ]

    def __str__(self):
        return f'{self.department.name} — {self.name}'


class DepartmentMember(models.Model):
    """Vínculo de um membro com um departamento.

    Preserva histórico: ao desativar, preenche ``left_at`` e muda ``status`` em
    vez de excluir. Um colaborador pode atuar em várias equipes do departamento
    (relação M2M) e em vários departamentos.
    """

    class Level(models.TextChoices):
        LEADER = 'LEADER', 'Líder'
        COORDINATOR = 'COORDINATOR', 'Coordenador(a)'
        COLLABORATOR = 'COLLABORATOR', 'Colaborador(a)'

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Ativo'
        INACTIVE = 'INACTIVE', 'Inativo'
        SUSPENDED = 'SUSPENDED', 'Suspenso'

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='members',
        verbose_name='Departamento',
    )
    member = models.ForeignKey(
        'accounts.Member',
        on_delete=models.CASCADE,
        related_name='schedule_memberships',
        verbose_name='Membro',
    )
    teams = models.ManyToManyField(
        DepartmentTeam,
        related_name='members',
        blank=True,
        verbose_name='Equipes',
    )
    level = models.CharField(
        'Nível', max_length=20, choices=Level.choices,
        default=Level.COLLABORATOR,
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices,
        default=Status.ACTIVE,
    )
    joined_at = models.DateTimeField('Vinculado em', auto_now_add=True)
    left_at = models.DateTimeField('Desvinculado em', null=True, blank=True)
    notes = models.TextField('Observações', blank=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Colaborador do Departamento'
        verbose_name_plural = 'Colaboradores dos Departamentos'
        ordering = ['department', 'member__name']
        constraints = [
            models.UniqueConstraint(
                fields=['department', 'member'],
                name='unique_department_member',
            )
        ]
        indexes = [
            models.Index(
                fields=['department', 'status'],
                name='sched_deptmember_status_idx',
            ),
            models.Index(
                fields=['member'],
                name='sched_deptmember_member_idx',
            ),
        ]

    def __str__(self):
        return f'{self.member.name} @ {self.department.name}'

    def deactivate(self):
        """Desativa o vínculo preservando o histórico."""
        self.status = self.Status.INACTIVE
        self.left_at = timezone.now()
        self.save(update_fields=['status', 'left_at', 'updated_at'])


class ScheduleActivity(models.Model):
    """Atividade/evento ao qual uma escala se refere.

    Usa ``start_at``/``end_at`` conscientes de fuso, permitindo atividades que
    atravessam a meia-noite. Pode referenciar um ``finance.CalendarEvent`` para
    compor a agenda única.
    """

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='activities',
        verbose_name='Departamento',
    )
    title = models.CharField('Título', max_length=200)
    start_at = models.DateTimeField('Início')
    end_at = models.DateTimeField('Término', null=True, blank=True)
    location = models.CharField('Local', max_length=200, blank=True)
    notes = models.TextField('Observações', blank=True)
    calendar_event = models.ForeignKey(
        'finance.CalendarEvent',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Evento da agenda',
    )
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Atividade'
        verbose_name_plural = 'Atividades'
        ordering = ['start_at', 'title']
        indexes = [
            models.Index(
                fields=['department', 'start_at'],
                name='sched_activity_dept_start_idx',
            ),
        ]

    def __str__(self):
        return f'{self.title} — {self.start_at:%Y-%m-%d %H:%M}'

    @property
    def duration(self):
        if not self.end_at:
            return None
        return self.end_at - self.start_at

    def clean(self):
        super().clean()
        if self.end_at and self.start_at and self.end_at < self.start_at:
            raise ValidationError(
                {'end_at': 'O término não pode ser anterior ao início.'}
            )


class Schedule(models.Model):
    """Escala de um departamento para uma atividade e período.

    Podem existir várias escalas no mesmo departamento/período. Cada
    publicação gera uma revisão imutável em :class:`ScheduleRevision`.
    """

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Rascunho'
        PUBLISHED = 'PUBLISHED', 'Publicada'
        ARCHIVED = 'ARCHIVED', 'Arquivada'

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='schedules',
        verbose_name='Igreja',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='schedules',
        verbose_name='Departamento',
    )
    activity = models.ForeignKey(
        ScheduleActivity,
        on_delete=models.CASCADE,
        related_name='schedules',
        verbose_name='Atividade',
    )
    period_start = models.DateField('Início do período')
    period_end = models.DateField('Fim do período')
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.DRAFT,
    )
    published_at = models.DateTimeField('Publicada em', null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Publicada por',
    )
    notes = models.TextField('Observações', blank=True)
    legacy_roster = models.ForeignKey(
        'music.VolunteerRoster',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Escala de origem',
        help_text=(
            'Vínculo de migração com o Louvor legado. Uma escala de origem '
            'pode gerar uma escala por departamento.'
        ),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criada por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Escala'
        verbose_name_plural = 'Escalas'
        ordering = ['-period_start', '-id']
        indexes = [
            models.Index(
                fields=['department', 'period_start'],
                name='sched_schedule_dept_period_idx',
            ),
            models.Index(
                fields=['church', 'status'],
                name='sched_sched_chr_status_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['legacy_roster', 'department'],
                condition=models.Q(legacy_roster__isnull=False),
                name='uniq_legacy_roster_dept',
            )
        ]

    def __str__(self):
        return f'{self.department.name} — {self.period_start:%Y-%m-%d}'

    def clean(self):
        super().clean()
        if self.period_end and self.period_start and self.period_end < self.period_start:
            raise ValidationError(
                {'period_end': 'O fim do período não pode ser anterior ao início.'}
            )


class ScheduleAllocation(models.Model):
    """Alocação de um colaborador em uma vaga da escala.

    Separa ``confirmation_status`` (vai comparecer?) de ``attendance_status``
    (compareceu?). Substituições mantêm a alocação original e apontam para ela
    via ``original_allocation``.
    """

    class ConfirmationStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pendente'
        CONFIRMED = 'CONFIRMED', 'Confirmado'
        DECLINED = 'DECLINED', 'Recusado'

    class AttendanceStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pendente'
        PRESENT = 'PRESENT', 'Presente'
        ABSENT = 'ABSENT', 'Ausente'
        EXCUSED = 'EXCUSED', 'Justificado'

    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='allocations',
        verbose_name='Escala',
    )
    department_member = models.ForeignKey(
        DepartmentMember,
        on_delete=models.PROTECT,
        related_name='allocations',
        verbose_name='Colaborador',
    )
    role = models.ForeignKey(
        ScheduleRole,
        on_delete=models.PROTECT,
        related_name='allocations',
        verbose_name='Função',
    )
    confirmation_status = models.CharField(
        'Confirmação', max_length=20,
        choices=ConfirmationStatus.choices, default=ConfirmationStatus.PENDING,
    )
    confirmation_updated_at = models.DateTimeField(
        'Confirmada em', null=True, blank=True,
    )
    confirmation_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Confirmada por',
    )
    attendance_status = models.CharField(
        'Presença', max_length=20,
        choices=AttendanceStatus.choices, default=AttendanceStatus.PENDING,
    )
    attendance_updated_at = models.DateTimeField(
        'Presença registrada em', null=True, blank=True,
    )
    attendance_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Presença registrada por',
    )
    is_substitute = models.BooleanField('É substituto(a)', default=False)
    original_allocation = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='substitutions',
        verbose_name='Alocação original',
        help_text='Alocação substituída por este colaborador.',
    )
    superseded_by = models.OneToOneField(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supersedes',
        verbose_name='Substituída por',
        help_text=(
            'Preenchido quando esta alocação é trocada. Preserva o histórico '
            'sem sobrescrever a alocação original.'
        ),
    )
    notes = models.TextField('Observações', blank=True)
    legacy_assignment = models.OneToOneField(
        'music.RosterAssignment',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Atribuição de origem',
        help_text='Vínculo de migração com o Louvor legado.',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Alocação de Escala'
        verbose_name_plural = 'Alocações de Escala'
        ordering = ['schedule', 'role__name']
        constraints = [
            models.UniqueConstraint(
                fields=['schedule', 'department_member', 'role'],
                name='unique_schedule_member_role',
            )
        ]
        indexes = [
            models.Index(
                fields=['schedule', 'confirmation_status'],
                name='sched_alloc_sched_confirm_idx',
            ),
            models.Index(
                fields=['department_member', 'schedule'],
                name='sched_alloc_member_sched_idx',
            ),
        ]

    def __str__(self):
        return f'{self.department_member} — {self.role.name}'

    def set_confirmation(self, status, actor=None):
        self.confirmation_status = status
        self.confirmation_updated_at = timezone.now()
        self.confirmation_updated_by = actor
        self.save(update_fields=[
            'confirmation_status',
            'confirmation_updated_at',
            'confirmation_updated_by',
            'updated_at',
        ])

    def set_attendance(self, status, actor=None):
        self.attendance_status = status
        self.attendance_updated_at = timezone.now()
        self.attendance_updated_by = actor
        self.save(update_fields=[
            'attendance_status',
            'attendance_updated_at',
            'attendance_updated_by',
            'updated_at',
        ])


class ScheduleSwap(models.Model):
    """Solicitação de troca de uma alocação.

    Fluxo auto-aprovado: ao aceitar, a troca é concluída se não houver conflito
    bloqueante. Havendo conflito, encaminha para aprovação do coordenador.
    """

    class State(models.TextChoices):
        PENDING = 'PENDING', 'Pendente'
        AWAITING_SUBSTITUTE = 'AWAITING_SUBSTITUTE', 'Aguardando aceite do substituto'
        AWAITING_APPROVAL = 'AWAITING_APPROVAL', 'Aguardando aprovação'
        APPROVED = 'APPROVED', 'Aprovada'
        DECLINED = 'DECLINED', 'Recusada'
        CANCELLED = 'CANCELLED', 'Cancelada'
        EXPIRED = 'EXPIRED', 'Expirada'

    allocation = models.ForeignKey(
        ScheduleAllocation,
        on_delete=models.CASCADE,
        related_name='swaps',
        verbose_name='Alocação',
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Solicitada por',
    )
    substitute = models.ForeignKey(
        DepartmentMember,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='swap_substitutions',
        verbose_name='Substituto(a)',
    )
    state = models.CharField(
        'Estado', max_length=24, choices=State.choices, default=State.PENDING,
    )
    reason = models.TextField('Motivo', blank=True)
    resolution_note = models.TextField('Nota de resolução', blank=True)
    requested_at = models.DateTimeField('Solicitada em', auto_now_add=True)
    resolved_at = models.DateTimeField('Resolvida em', null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Resolvida por',
    )

    class Meta:
        verbose_name = 'Troca de Escala'
        verbose_name_plural = 'Trocas de Escala'
        ordering = ['-requested_at']
        indexes = [
            models.Index(
                fields=['allocation', 'state'],
                name='sched_swap_alloc_state_idx',
            ),
            models.Index(fields=['state'], name='sched_swap_state_idx'),
        ]

    def __str__(self):
        return f'Troca #{self.pk} ({self.get_state_display()})'


class Unavailability(models.Model):
    """Indisponibilidade declarada por um colaborador do departamento."""

    department_member = models.ForeignKey(
        DepartmentMember,
        on_delete=models.CASCADE,
        related_name='unavailabilities',
        verbose_name='Colaborador',
    )
    start_at = models.DateTimeField('Início')
    end_at = models.DateTimeField('Término')
    reason = models.TextField('Motivo', blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrada por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Indisponibilidade'
        verbose_name_plural = 'Indisponibilidades'
        ordering = ['-start_at']
        indexes = [
            models.Index(
                fields=['department_member', 'start_at'],
                name='sched_unavail_member_start_idx',
            ),
        ]

    def __str__(self):
        return f'{self.department_member} {self.start_at:%Y-%m-%d %H:%M}'

    def clean(self):
        super().clean()
        if self.end_at and self.start_at and self.end_at < self.start_at:
            raise ValidationError(
                {'end_at': 'O término não pode ser anterior ao início.'}
            )


class ScheduleRevision(models.Model):
    """Snapshot imutável de uma escala publicada.

    Edições pós-publicação geram uma nova revisão; a revisão original é
    preservada. O snapshot permite reconstruir versões anteriores e serve de
    base para reconfirmação/notificação dos afetados.
    """

    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='revisions',
        verbose_name='Escala',
    )
    version = models.PositiveIntegerField('Versão')
    snapshot = models.JSONField('Snapshot', default=dict, blank=True)
    reason = models.TextField('Motivo', blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criada por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Revisão de Escala'
        verbose_name_plural = 'Revisões de Escala'
        ordering = ['-version']
        constraints = [
            models.UniqueConstraint(
                fields=['schedule', 'version'],
                name='unique_sched_revision_version',
            )
        ]

    def __str__(self):
        return f'Escala #{self.schedule_id} v{self.version}'


class ScheduleNotification(models.Model):
    """Notificação persistente relacionada a escalas (F2+).

    Modelo presente desde a fundação para evitar migração extra; nenhum
    comportamento é ativado antes da fase de notificações.
    """

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='schedule_notifications',
        verbose_name='Igreja',
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='schedule_notifications',
        verbose_name='Destinatário',
    )
    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
        verbose_name='Escala',
    )
    allocation = models.ForeignKey(
        ScheduleAllocation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
        verbose_name='Alocação',
    )
    notification_type = models.CharField('Tipo', max_length=40)
    payload = models.JSONField('Conteúdo', default=dict, blank=True)
    read_at = models.DateTimeField('Lida em', null=True, blank=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Notificação de Escala'
        verbose_name_plural = 'Notificações de Escala'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['recipient', 'read_at'],
                name='sched_notif_recipient_read_idx',
            ),
            models.Index(
                fields=['church', 'created_at'],
                name='sched_notif_church_created_idx',
            ),
        ]

    def __str__(self):
        return f'{self.notification_type} -> {self.recipient_id}'
