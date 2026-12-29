"""Modelos do módulo CFO (Curso de Formação de Obreiros).

O CFO é uma camada acadêmica paralela aos papéis eclesiásticos: um usuário
pode ser SECRETARIA na igreja e, ao mesmo tempo, PROFESSOR_CFO. Por isso os
papéis do CFO vivem em `CFOMembership`, separados de `ChurchMembership`.
"""

import secrets
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from accounts.models import Church, Member
from core.storage import church_upload_to, media_storage, raw_storage


class CFOMembership(models.Model):
    """Vínculo de um usuário/membro com o CFO da igreja (perfil overlay)."""

    class Role(models.TextChoices):
        DIRETOR_CFO = 'DIRETOR_CFO', 'Diretor(a) do CFO'
        LIDER_CFO = 'LIDER_CFO', 'Líder do CFO'
        PROFESSOR_CFO = 'PROFESSOR_CFO', 'Professor(a) do CFO'
        ALUNO_CFO = 'ALUNO_CFO', 'Aluno(a) do CFO'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_memberships',
        verbose_name='Igreja',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='cfo_memberships',
        verbose_name='Usuário',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='cfo_memberships',
        verbose_name='Membro',
    )
    role = models.CharField(
        'Papel no CFO',
        max_length=20,
        choices=Role.choices,
        default=Role.ALUNO_CFO,
    )
    scope_polos = models.ManyToManyField(
        'cfo.PoloCFO',
        blank=True,
        related_name='staff_memberships',
        verbose_name='Polos sob responsabilidade',
    )
    scope_turmas = models.ManyToManyField(
        'cfo.TurmaCFO',
        blank=True,
        related_name='staff_memberships',
        verbose_name='Turmas sob responsabilidade',
    )
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Vínculo CFO'
        verbose_name_plural = 'Vínculos CFO'
        ordering = ['role', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'user', 'role'],
                condition=models.Q(user__isnull=False),
                name='unique_cfo_user_role',
            ),
            models.UniqueConstraint(
                fields=['church', 'member', 'role'],
                condition=models.Q(member__isnull=False),
                name='unique_cfo_member_role',
            ),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.user_id is None and self.member_id is None:
            raise ValidationError('Informe um usuário ou um membro para o vínculo CFO.')
        if self.user_id and self.member_id:
            if self.member.church_id != self.church_id:
                raise ValidationError('O membro precisa pertencer à mesma igreja.')
        if self.user_id and self.member_id is None:
            profile = getattr(self.user, 'member_profile', None)
            if (
                profile is not None
                and profile.church_id == self.church_id
                and not profile.is_sentinel
            ):
                self.member = profile

    def save(self, *args, **kwargs):
        if self.member_id is None and self.user_id is not None:
            profile = getattr(self.user, 'member_profile', None)
            if (
                profile is not None
                and profile.church_id == self.church_id
                and not profile.is_sentinel
            ):
                self.member = profile
        super().save(*args, **kwargs)

    def __str__(self):
        person = self.member.name if self.member_id else (self.user.email if self.user_id else '—')
        return f'{self.get_role_display()} · {person}'


class PoloCFO(models.Model):
    """Polo físico onde as turmas do CFO se reúnem."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_polos',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome do polo', max_length=120)
    cep = models.CharField('CEP', max_length=9, blank=True, default='')
    street = models.CharField('Logradouro', max_length=200, blank=True, default='')
    number = models.CharField('Número', max_length=20, blank=True, default='')
    neighborhood = models.CharField('Bairro', max_length=100, blank=True, default='')
    city = models.CharField('Cidade', max_length=100, blank=True, default='')
    state = models.CharField('UF', max_length=2, blank=True, default='')
    phone = models.CharField('Telefone', max_length=25, blank=True, default='')
    notes = models.TextField('Observações', blank=True, default='')
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Polo do CFO'
        verbose_name_plural = 'Polos do CFO'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'], name='unique_cfo_polo_name'
            ),
        ]

    def __str__(self):
        return self.name


class CursoCFO(models.Model):
    """Curso oferecido pelo CFO (Básico, Educação Cristã, Ministério...)."""

    class Level(models.TextChoices):
        BASICO = 'BASICO', 'Básico'
        EDUCACAO_CRISTA = 'EDUCACAO_CRISTA', 'Educação Cristã'
        MINISTERIO_CRISTAO = 'MINISTERIO_CRISTAO', 'Ministério Cristão'
        GRADUACAO_LIVRE = 'GRADUACAO_LIVRE', 'Graduação Livre'
        OUTRO = 'OUTRO', 'Outro'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_cursos',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome do curso', max_length=150)
    level = models.CharField(
        'Nível', max_length=30, choices=Level.choices, default=Level.BASICO
    )
    description = models.TextField('Descrição', blank=True, default='')
    duration_months = models.PositiveIntegerField(
        'Duração (meses)', null=True, blank=True
    )
    workload_hours = models.PositiveIntegerField(
        'Carga horária (horas)', null=True, blank=True
    )
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Curso do CFO'
        verbose_name_plural = 'Cursos do CFO'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'], name='unique_cfo_curso_name'
            ),
        ]

    def __str__(self):
        return self.name


class DisciplinaCFO(models.Model):
    """Disciplina pertencente a um curso do CFO."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_disciplinas',
        verbose_name='Igreja',
    )
    curso = models.ForeignKey(
        CursoCFO,
        on_delete=models.PROTECT,
        related_name='disciplinas',
        verbose_name='Curso',
    )
    name = models.CharField('Nome da disciplina', max_length=150)
    description = models.TextField('Descrição', blank=True, default='')
    workload_hours = models.PositiveIntegerField(
        'Carga horária (horas)', null=True, blank=True
    )
    is_active = models.BooleanField('Ativa', default=True)
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Disciplina do CFO'
        verbose_name_plural = 'Disciplinas do CFO'
        ordering = ['curso__name', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['curso', 'name'], name='unique_cfo_disciplina_course_name'
            ),
        ]

    def __str__(self):
        return f'{self.curso.name} · {self.name}'


class TurmaCFO(models.Model):
    """Turma de um curso, em um polo, com dias e horários das aulas."""

    class Status(models.TextChoices):
        PLANEJADA = 'PLANEJADA', 'Planejada'
        ABERTA = 'ABERTA', 'Inscrições abertas'
        EM_ANDAMENTO = 'EM_ANDAMENTO', 'Em andamento'
        CONCLUIDA = 'CONCLUIDA', 'Concluída'
        CANCELADA = 'CANCELADA', 'Cancelada'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_turmas',
        verbose_name='Igreja',
    )
    polo = models.ForeignKey(
        PoloCFO,
        on_delete=models.PROTECT,
        related_name='turmas',
        verbose_name='Polo',
    )
    curso = models.ForeignKey(
        CursoCFO,
        on_delete=models.PROTECT,
        related_name='turmas',
        verbose_name='Curso',
    )
    name = models.CharField('Nome da turma', max_length=150)
    start_date = models.DateField('Início', null=True, blank=True)
    end_date = models.DateField('Término', null=True, blank=True)
    weekdays = models.JSONField(
        'Dias da semana',
        default=list,
        blank=True,
        help_text='Lista de dias (0=segunda ... 6=domingo).',
    )
    start_time = models.TimeField('Horário de início', null=True, blank=True)
    end_time = models.TimeField('Horário de término', null=True, blank=True)
    min_attendance_percent = models.PositiveIntegerField(
        'Frequência mínima (%)',
        default=75,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.PLANEJADA
    )
    notes = models.TextField('Observações', blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Turma do CFO'
        verbose_name_plural = 'Turmas do CFO'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'polo', 'curso', 'name'],
                name='unique_cfo_turma_name',
            ),
        ]

    def __str__(self):
        return f'{self.name} · {self.curso.name}'

    @property
    def schedule_label(self):
        labels = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom']
        days = [labels[d] for d in (self.weekdays or []) if 0 <= int(d) <= 6]
        if self.start_time and self.end_time:
            return f'{" / ".join(days)} · {self.start_time:%H:%M}–{self.end_time:%H:%M}'
        return ' / '.join(days)


class CFOEnrollment(models.Model):
    """Matrícula de um aluno no CFO, com os dados do formulário SEID/IDB."""

    class Status(models.TextChoices):
        PENDENTE = 'PENDENTE', 'Pendente'
        DEFERIDO = 'DEFERIDO', 'Deferido'
        INDEFERIDO = 'INDEFERIDO', 'Indeferido'
        TRANCADO = 'TRANCADO', 'Trancado'
        CONCLUIDO = 'CONCLUIDO', 'Concluído'
        CANCELADO = 'CANCELADO', 'Cancelado'

    class StudentChurch(models.TextChoices):
        MALVINAS = 'MALVINAS', 'IDB Malvinas'
        ALUIZIO_CAMPOS = 'ALUIZIO_CAMPOS', 'IDB Aluizio Campos'
        BODOCONGO_3 = 'BODOCONGO_3', 'IDB Bodocongó 3'
        QUEIMADAS = 'QUEIMADAS', 'IDB Queimadas'
        MULUNGU = 'MULUNGU', 'IDB Mulungu'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_enrollments',
        verbose_name='Igreja',
    )
    user = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cfo_enrollments',
        verbose_name='Conta do aluno',
    )
    turma = models.ForeignKey(
        TurmaCFO,
        on_delete=models.CASCADE,
        related_name='enrollments',
        verbose_name='Turma',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cfo_enrollments',
        verbose_name='Membro vinculado',
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.PENDENTE
    )
    full_name = models.CharField('Nome completo', max_length=200)
    photo = models.FileField(
        'Foto do aluno',
        upload_to=church_upload_to('cfo/enrollment_photos'),
        storage=media_storage,
        max_length=255,
        null=True,
        blank=True,
    )
    cpf = models.CharField('CPF', max_length=14, blank=False, default='')
    rg = models.CharField('RG', max_length=20, blank=True, default='')
    birth_date = models.DateField('Data de nascimento', null=True, blank=True)
    marital_status = models.CharField('Estado civil', max_length=20, blank=True, default='')
    education_level = models.CharField('Escolaridade', max_length=30, blank=True, default='')
    profession = models.CharField('Profissão', max_length=120, blank=True, default='')
    phone = models.CharField('Telefone / WhatsApp', max_length=25, blank=True, default='')
    email = models.EmailField('E-mail', blank=False, default='')
    student_church = models.CharField(
        'Igreja do aluno',
        max_length=20,
        choices=StudentChurch.choices,
        blank=False,
        default='',
    )
    father_name = models.CharField('Nome do pai', max_length=150, blank=True, default='')
    mother_name = models.CharField('Nome da mãe', max_length=150, blank=True, default='')
    born_in_city = models.CharField('Naturalidade (cidade)', max_length=100, blank=True, default='')
    born_in_state = models.CharField('Naturalidade (UF)', max_length=2, blank=True, default='')
    cep = models.CharField('CEP', max_length=9, blank=True, default='')
    street = models.CharField('Logradouro', max_length=200, blank=True, default='')
    number = models.CharField('Número', max_length=20, blank=True, default='')
    neighborhood = models.CharField('Bairro', max_length=100, blank=True, default='')
    city = models.CharField('Cidade', max_length=100, blank=True, default='')
    state = models.CharField('UF', max_length=2, blank=True, default='')
    conversion_date = models.DateField('Data de conversão', null=True, blank=True)
    baptism_date = models.DateField('Data de batismo', null=True, blank=True)
    holy_spirit_baptism = models.BooleanField('Batizado no Espírito Santo', default=False)
    previous_cfo = models.BooleanField('Já cursou o CFO', default=False)
    previous_cfo_course = models.CharField(
        'Curso anterior do CFO', max_length=150, blank=True, default=''
    )
    church_roles = models.TextField('Cargos/funções na igreja', blank=True, default='')
    ministry = models.TextField('Ministério / chamada', blank=True, default='')
    testimony = models.TextField('Testemunho / chamada', blank=True, default='')
    documents = models.JSONField('Checklist de documentos', default=dict, blank=True)
    notes = models.TextField('Parecer / observações', blank=True, default='')
    status_reason = models.TextField('Motivo do indeferimento', blank=True, default='')
    enrolled_at = models.DateField('Matriculado em', default=timezone.localdate)
    approved_at = models.DateTimeField('Deferido em', null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Deferido por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Matrícula do CFO'
        verbose_name_plural = 'Matrículas do CFO'
        ordering = ['full_name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'turma', 'member'],
                condition=models.Q(member__isnull=False),
                name='unique_cfo_enrollment_member',
            ),
        ]

    def __str__(self):
        return f'{self.full_name} · {self.turma.name}'

    @property
    def total_lessons(self):
        return self.turma.lessons.count()

    @property
    def present_count(self):
        return self.attendances.filter(
            status__in=[
                CFOAttendance.Status.PRESENTE,
                CFOAttendance.Status.ATRASO,
                CFOAttendance.Status.FALTA_JUSTIFICADA,
            ]
        ).count()

    @property
    def attendance_percent(self):
        total = self.total_lessons
        if not total:
            return 0
        return round((self.present_count / total) * 100, 1)

    @property
    def is_eligible_for_certificate(self):
        return self.status == self.Status.CONCLUIDO or (
            self.status == self.Status.DEFERIDO
            and self.attendance_percent >= self.turma.min_attendance_percent
            and self.total_lessons > 0
        )


class CFOEnrollmentLink(models.Model):
    church = models.OneToOneField(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_enrollment_link',
        verbose_name='Igreja',
    )
    token = models.CharField('Token', max_length=44, unique=True, editable=False)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Link público de matrícula do CFO'
        verbose_name_plural = 'Links públicos de matrícula do CFO'

    def __str__(self):
        return f'{self.church_id} - {self.token[:8]}'

    @classmethod
    def for_church(cls, church):
        link = cls.objects.filter(church=church).first()
        if link is not None:
            return link
        link, _ = cls.objects.get_or_create(
            church=church,
            defaults={'token': secrets.token_urlsafe(32)},
        )
        return link


class CFOEnrollmentDocument(models.Model):
    class DocType(models.TextChoices):
        RG = 'rg', 'RG'
        CPF = 'cpf', 'CPF'
        PHOTO = 'photo', 'Foto'
        ADDRESS = 'address', 'Comprovante de endereço'
        BAPTISM = 'baptism', 'Certidão de batismo'
        RECOMMENDATION = 'recommendation', 'Carta de recomendação'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_enrollment_documents',
        verbose_name='Igreja',
    )
    enrollment = models.ForeignKey(
        CFOEnrollment,
        on_delete=models.CASCADE,
        related_name='attachments',
        verbose_name='Matrícula',
    )
    doc_type = models.CharField(
        'Tipo de documento', max_length=20, choices=DocType.choices
    )
    file = models.FileField(
        'Arquivo',
        upload_to=church_upload_to('cfo/enrollment_documents'),
        storage=raw_storage,
        max_length=255,
    )
    original_name = models.CharField('Nome original', max_length=255, blank=True, default='')
    mime_type = models.CharField('Tipo MIME', max_length=100, blank=True, default='')
    size = models.PositiveBigIntegerField('Tamanho (bytes)', default=0)
    created_at = models.DateTimeField('Enviado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Documento da matrícula do CFO'
        verbose_name_plural = 'Documentos das matrículas do CFO'
        ordering = ['doc_type', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['enrollment', 'doc_type'],
                name='unique_cfo_enrollment_document',
            ),
        ]

    def __str__(self):
        return f'{self.enrollment_id} - {self.get_doc_type_display()}'


class CFOLesson(models.Model):
    """Aula registrada em uma turma (diário de classe)."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_lessons',
        verbose_name='Igreja',
    )
    turma = models.ForeignKey(
        TurmaCFO,
        on_delete=models.CASCADE,
        related_name='lessons',
        verbose_name='Turma',
    )
    title = models.CharField('Título da aula', max_length=200)
    topic = models.CharField('Tema', max_length=200, blank=True, default='')
    description = models.TextField('Conteúdo / observações', blank=True, default='')
    date = models.DateField('Data da aula')
    start_time = models.TimeField('Início', null=True, blank=True)
    end_time = models.TimeField('Término', null=True, blank=True)
    teacher = models.ForeignKey(
        CFOMembership,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lessons_taught',
        verbose_name='Professor',
    )
    is_cancelled = models.BooleanField('Aula cancelada', default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Aula do CFO'
        verbose_name_plural = 'Aulas do CFO'
        ordering = ['-date', '-start_time', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['turma', 'date', 'start_time'],
                name='unique_cfo_lesson_slot',
            ),
        ]

    def __str__(self):
        return f'{self.date:%d/%m/%Y} · {self.title}'


class CFOAttendance(models.Model):
    """Presença de um aluno em uma aula (chamada)."""

    class Status(models.TextChoices):
        PRESENTE = 'PRESENTE', 'Presente'
        FALTA = 'FALTA', 'Falta'
        FALTA_JUSTIFICADA = 'FALTA_JUSTIFICADA', 'Falta justificada'
        ATRASO = 'ATRASO', 'Atraso'

    lesson = models.ForeignKey(
        CFOLesson,
        on_delete=models.CASCADE,
        related_name='attendances',
        verbose_name='Aula',
    )
    enrollment = models.ForeignKey(
        CFOEnrollment,
        on_delete=models.CASCADE,
        related_name='attendances',
        verbose_name='Matrícula',
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.PRESENTE
    )
    justification = models.CharField('Justificativa', max_length=255, blank=True, default='')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Presença do CFO'
        verbose_name_plural = 'Presenças do CFO'
        ordering = ['enrollment__full_name']
        constraints = [
            models.UniqueConstraint(
                fields=['lesson', 'enrollment'], name='unique_cfo_attendance'
            ),
        ]

    def __str__(self):
        return f'{self.enrollment.full_name} · {self.get_status_display()}'


class TurmaDisciplinaCFO(models.Model):
    """Oferta de uma disciplina em uma turma, com professor responsável."""

    class CalculationMethod(models.TextChoices):
        MEDIA_SIMPLES = 'MEDIA_SIMPLES', 'Média simples'
        MEDIA_PONDERADA = 'MEDIA_PONDERADA', 'Média ponderada'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_turma_disciplinas',
        verbose_name='Igreja',
    )
    turma = models.ForeignKey(
        TurmaCFO,
        on_delete=models.CASCADE,
        related_name='disciplinas_ofertadas',
        verbose_name='Turma',
    )
    disciplina = models.ForeignKey(
        DisciplinaCFO,
        on_delete=models.PROTECT,
        related_name='ofertas',
        verbose_name='Disciplina',
    )
    professor = models.ForeignKey(
        CFOMembership,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='disciplinas_ministradas',
        verbose_name='Professor responsável',
    )
    calculation_method = models.CharField(
        'Método de cálculo',
        max_length=20,
        choices=CalculationMethod.choices,
        default=CalculationMethod.MEDIA_SIMPLES,
    )
    passing_grade = models.DecimalField(
        'Nota mínima',
        max_digits=4,
        decimal_places=2,
        default=Decimal('6.00'),
        validators=[MinValueValidator(0), MaxValueValidator(10)],
    )
    is_active = models.BooleanField('Ativa', default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Oferta de disciplina do CFO'
        verbose_name_plural = 'Ofertas de disciplinas do CFO'
        ordering = ['turma__name', 'disciplina__name']
        constraints = [
            models.UniqueConstraint(
                fields=['turma', 'disciplina'], name='unique_cfo_turma_disciplina'
            ),
        ]

    def __str__(self):
        return f'{self.turma.name} · {self.disciplina.name}'


class AvaliacaoCFO(models.Model):
    """Avaliação de uma oferta de disciplina em uma turma."""

    class Type(models.TextChoices):
        PROVA = 'PROVA', 'Prova'
        TRABALHO = 'TRABALHO', 'Trabalho'
        SEMINARIO = 'SEMINARIO', 'Seminário'
        PARTICIPACAO = 'PARTICIPACAO', 'Participação'
        OUTRO = 'OUTRO', 'Outro'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_avaliacoes',
        verbose_name='Igreja',
    )
    turma_disciplina = models.ForeignKey(
        TurmaDisciplinaCFO,
        on_delete=models.CASCADE,
        related_name='avaliacoes',
        verbose_name='Disciplina ofertada',
    )
    title = models.CharField('Título', max_length=150)
    type = models.CharField(
        'Tipo', max_length=20, choices=Type.choices, default=Type.PROVA
    )
    date = models.DateField('Data', null=True, blank=True)
    weight = models.DecimalField(
        'Peso',
        max_digits=5,
        decimal_places=2,
        default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    is_published = models.BooleanField('Publicada para alunos', default=False)
    published_at = models.DateTimeField('Publicada em', null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Avaliação do CFO'
        verbose_name_plural = 'Avaliações do CFO'
        ordering = ['date', 'id']

    def __str__(self):
        return f'{self.turma_disciplina} · {self.title}'


class NotaCFO(models.Model):
    """Nota de um aluno em uma avaliação do CFO."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_notas',
        verbose_name='Igreja',
    )
    avaliacao = models.ForeignKey(
        AvaliacaoCFO,
        on_delete=models.CASCADE,
        related_name='notas',
        verbose_name='Avaliação',
    )
    enrollment = models.ForeignKey(
        CFOEnrollment,
        on_delete=models.CASCADE,
        related_name='notas',
        verbose_name='Matrícula',
    )
    value = models.DecimalField(
        'Nota',
        max_digits=4,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(10)],
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Lançada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Nota do CFO'
        verbose_name_plural = 'Notas do CFO'
        ordering = ['enrollment__full_name', 'avaliacao__id']
        constraints = [
            models.UniqueConstraint(
                fields=['avaliacao', 'enrollment'], name='unique_cfo_nota'
            ),
        ]

    def __str__(self):
        return f'{self.enrollment.full_name} · {self.value}'


class CFOMaterial(models.Model):
    """Material de apoio em PDF (≤ 20 MB), vinculado ao CFO."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_materials',
        verbose_name='Igreja',
    )
    curso = models.ForeignKey(
        CursoCFO,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='materials',
        verbose_name='Curso',
    )
    turma = models.ForeignKey(
        TurmaCFO,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='materials',
        verbose_name='Turma',
    )
    lesson = models.ForeignKey(
        CFOLesson,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='materials',
        verbose_name='Aula',
    )
    title = models.CharField('Título', max_length=200)
    description = models.TextField('Descrição', blank=True, default='')
    file = models.FileField(
        'Arquivo PDF',
        upload_to=church_upload_to('cfo/materials'),
        storage=raw_storage,
        max_length=255,
    )
    file_size = models.PositiveBigIntegerField('Tamanho (bytes)', default=0)
    mime_type = models.CharField('Tipo MIME', max_length=100, blank=True, default='')
    is_published = models.BooleanField('Publicado para alunos', default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Enviado por',
    )
    created_at = models.DateTimeField('Enviado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Material do CFO'
        verbose_name_plural = 'Materiais do CFO'
        ordering = ['-created_at']

    def __str__(self):
        return self.title


class CFONotice(models.Model):
    """Aviso do CFO, segmentado por público."""

    class Audience(models.TextChoices):
        GERAL = 'GERAL', 'Todos'
        POLO = 'POLO', 'Polo'
        TURMA = 'TURMA', 'Turma'
        EQUIPE = 'EQUIPE', 'Equipe'

    class Priority(models.TextChoices):
        NORMAL = 'NORMAL', 'Normal'
        IMPORTANTE = 'IMPORTANTE', 'Importante'
        URGENTE = 'URGENTE', 'Urgente'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_notices',
        verbose_name='Igreja',
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Autor',
    )
    title = models.CharField('Título', max_length=200)
    body = models.TextField('Mensagem')
    audience = models.CharField(
        'Público', max_length=20, choices=Audience.choices, default=Audience.GERAL
    )
    priority = models.CharField(
        'Prioridade', max_length=20, choices=Priority.choices, default=Priority.NORMAL
    )
    polo = models.ForeignKey(
        PoloCFO,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notices',
        verbose_name='Polo',
    )
    turma = models.ForeignKey(
        TurmaCFO,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notices',
        verbose_name='Turma',
    )
    is_pinned = models.BooleanField('Fixado', default=False)
    published_at = models.DateTimeField('Publicado em', default=timezone.now)
    expires_at = models.DateTimeField('Expira em', null=True, blank=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Aviso do CFO'
        verbose_name_plural = 'Avisos do CFO'
        ordering = ['-is_pinned', '-published_at']

    def __str__(self):
        return self.title

    @property
    def is_expired(self):
        return self.expires_at is not None and self.expires_at < timezone.now()


class CFONoticeRead(models.Model):
    """Ciência de um usuário sobre um aviso do CFO."""

    notice = models.ForeignKey(
        CFONotice,
        on_delete=models.CASCADE,
        related_name='reads',
        verbose_name='Aviso',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='cfo_notice_reads',
        verbose_name='Usuário',
    )
    read_at = models.DateTimeField('Lido em', default=timezone.now)

    class Meta:
        verbose_name = 'Leitura de aviso CFO'
        verbose_name_plural = 'Leituras de avisos CFO'
        ordering = ['-read_at']
        constraints = [
            models.UniqueConstraint(
                fields=['notice', 'user'], name='unique_cfo_notice_read'
            ),
        ]

    def __str__(self):
        return f'{self.notice.title} · {self.user_id}'


class CFOCertificateTemplate(models.Model):
    """Modelo de certificado do CFO (imagem de fundo + layout de campos)."""

    class Orientation(models.TextChoices):
        LANDSCAPE = 'LANDSCAPE', 'Paisagem'
        PORTRAIT = 'PORTRAIT', 'Retrato'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_certificate_templates',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome do modelo', max_length=120)
    orientation = models.CharField(
        'Orientação', max_length=20, choices=Orientation.choices, default=Orientation.LANDSCAPE
    )
    background_image = models.ImageField(
        'Imagem de fundo',
        upload_to=church_upload_to('cfo/certificate_templates'),
        storage=media_storage,
        max_length=255,
        null=True,
        blank=True,
    )
    fields_layout = models.JSONField('Layout dos campos', default=dict, blank=True)
    default_verse = models.TextField('Versículo padrão', blank=True, default='')
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Modelo de Certificado CFO'
        verbose_name_plural = 'Modelos de Certificado CFO'
        ordering = ['-created_at']

    def __str__(self):
        return self.name


def generate_cfo_validation_code():
    return secrets.token_urlsafe(12).replace('-', '').replace('_', '')[:16].upper()


class CFOCertificate(models.Model):
    """Certificado de conclusão do CFO emitido para uma matrícula."""

    class Status(models.TextChoices):
        EMITIDO = 'EMITIDO', 'Emitido'
        CANCELADO = 'CANCELADO', 'Cancelado'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='cfo_certificates',
        verbose_name='Igreja',
    )
    template = models.ForeignKey(
        CFOCertificateTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_certificates',
        verbose_name='Modelo utilizado',
    )
    enrollment = models.ForeignKey(
        CFOEnrollment,
        on_delete=models.CASCADE,
        related_name='certificates',
        verbose_name='Matrícula',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cfo_certificates',
        verbose_name='Membro',
    )
    student_name = models.CharField('Nome do aluno', max_length=200)
    cpf = models.CharField('CPF', max_length=14, blank=True, default='')
    course_name = models.CharField('Curso', max_length=150)
    polo_name = models.CharField('Polo', max_length=120, blank=True, default='')
    workload_hours = models.PositiveIntegerField('Carga horária (horas)', null=True, blank=True)
    period = models.CharField('Período', max_length=100, blank=True, default='')
    completion_date = models.DateField('Data de conclusão', default=timezone.localdate)
    attendance_percent = models.DecimalField(
        'Frequência (%)', max_digits=5, decimal_places=1, default=0
    )
    verse = models.TextField('Versículo', blank=True, default='')
    director_name = models.CharField('Diretor(a) do CFO', max_length=150, blank=True, default='')
    validation_code = models.CharField(
        'Código de validação',
        max_length=32,
        unique=True,
        default=generate_cfo_validation_code,
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.EMITIDO
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Emitido por',
    )
    issued_at = models.DateTimeField('Emitido em', auto_now_add=True)

    class Meta:
        verbose_name = 'Certificado CFO'
        verbose_name_plural = 'Certificados CFO'
        ordering = ['-issued_at']

    def __str__(self):
        return f'{self.student_name} · {self.course_name}'

    @property
    def is_valid(self):
        return self.status == self.Status.EMITIDO
