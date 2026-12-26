from django.core.validators import MaxValueValidator, MinValueValidator
from django.core.exceptions import ValidationError
from django.db import models
from decimal import Decimal
import re
import secrets
import uuid

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin, BaseUserManager
from django.utils import timezone
from django.utils.text import slugify

from core.storage import raw_storage, media_storage, church_upload_to, church_logo_upload_to


class MemberDocumentsStorage(FileSystemStorage):
    """DEPRECIADO — mantido apenas para compatibilidade de migrações.

    Desde a migração para o Cloudinary os documentos de membros usam
    `raw_storage` (RawMediaCloudinaryStorage). A classe continua importável
    porque a migração 0013_memberdocument a referencia.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault('location', settings.MEDIA_ROOT)
        kwargs.setdefault('base_url', settings.MEDIA_URL)
        super().__init__(**kwargs)

    def deconstruct(self):
        return (
            'accounts.models.MemberDocumentsStorage',
            [],
            {},
        )


member_doc_storage = MemberDocumentsStorage()

class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('O e-mail é obrigatório.')
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)
        return self.create_user(email, password, **extra_fields)

class Church(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Pendente de Aprovação'),
        ('ACTIVE', 'Ativa'),
        ('REJECTED', 'Rejeitada'),
    ]

    class ChurchType(models.TextChoices):
        INDEPENDENT = 'INDEPENDENT', 'Igreja Independente / Sede'
        CONGREGATION = 'CONGREGATION', 'Congregação'

    church_type = models.CharField(
        "Tipo de Igreja",
        max_length=20,
        choices=ChurchType.choices,
        default=ChurchType.CONGREGATION,
    )
    parent_church = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='congregations',
        verbose_name='Igreja Sede (Independente)',
    )
    is_approved = models.BooleanField(
        "Aprovada pela Sede",
        default=False,
        help_text='Congregações só são aprovadas após o fluxo de aprovação da Sede.',
    )
    accounting_category = models.CharField(
        "Categoria Contábil do Repasse",
        max_length=100,
        null=True,
        blank=True,
        help_text='Categoria à qual os repasses da congregação são atribuídos na Sede.',
    )

    name = models.CharField("Nome da Congregação", max_length=200)
    logo = models.FileField(
        'Logo',
        storage=media_storage,
        upload_to=church_logo_upload_to,
        max_length=255,
        null=True,
        blank=True,
    )
    card_theme = models.CharField(
        'Tema da Carteirinha',
        max_length=20,
        choices=[('CLASSIC', 'Clássico'), ('BLACK_PREMIUM', 'Black Premium')],
        default='CLASSIC',
    )
    pastor_name = models.CharField("Pastor Responsável", max_length=150, blank=True)
    treasurer_name = models.CharField("Tesoureiro Responsável", max_length=150, blank=True)
    cnpj = models.CharField("CNPJ", max_length=18, blank=True, default='')
    phone = models.CharField("Telefone / WhatsApp", max_length=20, blank=True)

    # Regras contábeis da congregação.
    pastoral_prebenda_percent = models.DecimalField(
        "Percentual da Prebenda Pastoral (%)",
        max_digits=5, decimal_places=2,
        default=Decimal('10.00'),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Percentual da prebenda sobre o total arrecadado no mês.',
    )

    # Endereço & Localização
    cep = models.CharField("CEP", max_length=9, blank=True)
    street = models.CharField("Logradouro", max_length=200, blank=True)
    number = models.CharField("Número", max_length=20, blank=True)
    neighborhood = models.CharField("Bairro", max_length=100, blank=True)
    city = models.CharField("Cidade", max_length=100)
    state = models.CharField("UF", max_length=2)
    latitude = models.FloatField("Latitude", null=True, blank=True)
    longitude = models.FloatField("Longitude", null=True, blank=True)

    # Configuração da Carteirinha de Membro.
    card_primary_color = models.CharField(
        "Cor Primária da Carteirinha", max_length=7, blank=True, default='#0f766e',
    )
    card_secondary_color = models.CharField(
        "Cor Secundária da Carteirinha", max_length=7, blank=True, default='#0ea5e9',
    )
    card_valid_until = models.DateField(
        "Carteirinha Válida até", null=True, blank=True,
    )
    card_front_phrase = models.CharField(
        "Frase da Frente da Carteirinha", max_length=200, blank=True,
    )
    card_back_phrase = models.TextField(
        "Frase do Verso da Carteirinha", blank=True,
    )

    calendar_public_hash = models.CharField(
        "Hash público do Calendário",
        max_length=32,
        unique=True,
        null=True,
        blank=True,
        help_text='Hash único usado na URL pública do calendário da igreja.',
    )
    member_form_hash = models.CharField(
        "Hash público do Formulário de Membros",
        max_length=44,
        unique=True,
        null=True,
        blank=True,
        help_text='Hash usado no link genérico de cadastro de candidatos.',
    )

    slug = models.SlugField(
        "Slug público",
        max_length=100,
        unique=True,
        null=True,
        blank=True,
        help_text='Identificador amigável da página pública de links (/p/{slug}).',
    )
    public_links_enabled = models.BooleanField(
        "Página pública de links habilitada",
        default=True,
    )
    theme_color = models.CharField(
        "Cor do Tema (página pública)",
        max_length=20,
        default='#1c7ed6',
        help_text='Cor primária usada na página pública de links.',
    )
    links_hash = models.CharField(
        "Hash público dos Links",
        max_length=64,
        blank=True,
        null=True,
        help_text='Hash alternativo para acessar a página pública (compartilhamento seguro).',
    )
    default_pix_key = models.CharField(
        "Chave PIX padrão",
        max_length=100,
        null=True,
        blank=True,
        help_text='Sugerida no cadastro de links do tipo PIX.',
    )
    default_pix_type = models.CharField(
        "Tipo da Chave PIX padrão",
        max_length=20,
        null=True,
        blank=True,
        help_text='CNPJ, CPF, Telefone, E-mail ou Chave Aleatória.',
    )

    status = models.CharField("Status", max_length=20, choices=STATUS_CHOICES, default='PENDING')
    created_at = models.DateTimeField("Cadastrado em", auto_now_add=True)
    updated_at = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        verbose_name = "Igreja"
        verbose_name_plural = "Igrejas"

    def ensure_public_hash(self) -> str:
        """Retorna (gerando se preciso) o hash público exclusivo do calendário."""
        if not self.calendar_public_hash:
            self.calendar_public_hash = uuid.uuid4().hex
        return self.calendar_public_hash

    def ensure_member_form_hash(self) -> str:
        """Retorna (gerando se preciso) o hash do formulário público de membros."""
        if not self.member_form_hash:
            self.member_form_hash = secrets.token_urlsafe(32)
        return self.member_form_hash

    def _unique_slug(self) -> str:
        """Gera um slug único a partir do nome (com sufixo incremental)."""
        base = slugify(self.name)[:100] or 'igreja'
        slug = base
        suffix = 2
        queryset = Church.objects.exclude(pk=self.pk)
        while queryset.filter(slug=slug).exists():
            tail = f'-{suffix}'
            slug = f'{base[:100 - len(tail)]}{tail}'
            suffix += 1
        return slug

    def ensure_links_hash(self) -> str:
        """Retorna (gerando se preciso) o hash alternativo da página de links."""
        if not self.links_hash:
            self.links_hash = secrets.token_urlsafe(32)
        return self.links_hash

    def save(self, *args, **kwargs):
        if not self.calendar_public_hash:
            self.calendar_public_hash = uuid.uuid4().hex
        if not self.member_form_hash:
            self.member_form_hash = secrets.token_urlsafe(32)
        if not self.slug:
            self.slug = self._unique_slug()
        if not self.links_hash:
            self.links_hash = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} - {self.city}/{self.state} ({self.get_status_display()})"

    def is_sede(self) -> bool:
        return self.church_type == self.ChurchType.INDEPENDENT

    def sede(self):
        """Sede que governa esta igreja (ela própria quando Independente)."""
        return self if self.is_sede() else self.parent_church

    @property
    def responsible_user(self):
        """Usuário responsável pela igreja (prioridade: Pastor(a) vinculado)."""
        pastor = (
            self.members
            .select_related('user')
            .filter(role=ChurchMembership.Role.PASTOR)
            .order_by('id')
            .first()
        )
        if pastor:
            return pastor.user
        return self.users.order_by('id').first()


class ChurchMembership(models.Model):
    """Vínculo de um usuário a uma igreja com um papel operacional.

    O ADMIN (superadmin nacional) é representado por is_staff/is_superuser e
    não possui linha aqui. Este vínculo autoriza PASTOR, ADMIN_TECNICO,
    SECRETARIA e TESOUREIRO a operar determinada igreja. `User.church` continua
    sendo a igreja ativa.
    """

    class Role(models.TextChoices):
        MEMBRO = 'MEMBRO', 'Membro / Discipulador'
        PASTOR = 'PASTOR', 'Pastor(a)'
        SECRETARIA = 'SECRETARIA', 'Secretário(a)'
        TESOUREIRO = 'TESOUREIRO', 'Tesoureiro(a)'
        INTERCESSAO = 'INTERCESSAO', 'Intercessão & Visitação'
        LOUVOR = 'LOUVOR', 'Líder de Louvor & Música'
        MUSICO = 'MUSICO', 'Músico / Voluntário'
        PROFESSOR_EBD = 'PROFESSOR_EBD', 'Professor(a) de EBD'
        ADMIN_TECNICO = 'ADMIN_TECNICO', 'Administrador(a) Técnico(a)'
        LIDER_GERAL_GC = 'LIDER_GERAL_GC', 'Líder Geral de GCs'
        LIDER_GC = 'LIDER_GC', 'Líder de GC Específico'

    user = models.ForeignKey(
        'User',
        on_delete=models.CASCADE,
        related_name='church_memberships',
        verbose_name='Usuário',
    )
    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='members',
        verbose_name='Igreja',
    )
    role = models.CharField(
        'Papel', max_length=20, choices=Role.choices,
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Vínculo de Usuário'
        verbose_name_plural = 'Vínculos de Usuários'
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'church'], name='unique_user_church_membership',
            )
        ]

    def __str__(self):
        return f'{self.user.email} => {self.church.name} ({self.get_role_display()})'


class AccountingCategory(models.Model):
    """Catálogo de categorias contábeis para o repasse de congregações.

    Reúne as categorias personalizadas criadas pela Sede no fluxo de aprovação
    ou na criação/edição de congregações. As categorias padrão do módulo
    financeiro (DepartmentCategory) permanecem em código e são mescladas a este
    catálogo na resposta da API — sem duplicação.
    """

    key = models.CharField(
        'Chave', max_length=60, unique=True,
        help_text='Chave normalizada (ex.: CONGREGACAO_ABC).',
    )
    label = models.CharField('Rótulo', max_length=100)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Categoria Contábil'
        verbose_name_plural = 'Categorias Contábeis'
        ordering = ['label']

    def __str__(self):
        return f'{self.key} ({self.label})'


class MinistryArea(models.Model):
    """Área de atuação/ministerial de um membro (por igreja).

    Ex.: Coral, Diaconia, Ensino, Liderança, Banda. Gerenciável pela
    Secretaria/Pastor (CRUD completo).
    """

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='ministry_areas',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome', max_length=100)
    image = models.FileField(
        'Imagem/Logo',
        storage=media_storage,
        upload_to=church_upload_to('ministry_areas'),
        max_length=255,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Área de Atuação'
        verbose_name_plural = 'Áreas de Atuação'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'], name='unique_church_ministry_area',
            )
        ]

    def __str__(self):
        return f'{self.name} - {self.church.name}'


class Member(models.Model):
    """Membro da igreja (diretório). Sem qualquer dado financeiro/dízimo.

    Utilizado pela Secretaria/Pastor para cadastro, edição e inativação.
    """

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Ativo'
        INACTIVE = 'INACTIVE', 'Inativo'

    class LifecycleStage(models.TextChoices):
        VISITOR = 'VISITOR', 'Visitante / Novo'
        INTEGRATION = 'INTEGRATION', 'Em Integração'
        ACTIVE = 'ACTIVE', 'Membro Ativo'
        ABSENT_CARE = 'ABSENT_CARE', 'Ausência / Cuidado Pastoral'
        TRANSITION = 'TRANSITION', 'Em Transição / Afastado'

    class ChurchEntry(models.TextChoices):
        ACLAMACAO = 'ACLAMACAO', 'Aclamação'
        BATISMO = 'BATISMO', 'Batismo'
        RECONCILIACAO = 'RECONCILIACAO', 'Reconciliação'
        TRANSFERENCIA = 'TRANSFERENCIA', 'Carta de Transferência'
        ECC = 'ECC', 'ECC'
        CONVITE = 'CONVITE', 'Convite'
        EJC = 'EJC', 'EJC'
        GC = 'GC', 'GC'
        OUTRO = 'OUTRO', 'Outro'

    class MaritalStatus(models.TextChoices):
        SOLTEIRO = 'SOLTEIRO', 'Solteiro(a)'
        CASADO = 'CASADO', 'Casado(a)'
        UNIAO_ESTAVEL = 'UNIAO_ESTAVEL', 'União Estável'
        SEPARADO = 'SEPARADO', 'Separado(a)'
        DIVORCIADO = 'DIVORCIADO', 'Divorciado(a)'
        VIUVO = 'VIUVO', 'Viúvo(a)'

    class EducationLevel(models.TextChoices):
        SEM_ESCOLARIDADE = 'SEM_ESCOLARIDADE', 'Sem Escolaridade'
        FUNDAMENTAL = 'FUNDAMENTAL', 'Ensino Fundamental'
        MEDIO_INCOMPLETO = 'MEDIO_INCOMPLETO', 'Ensino Médio Incompleto'
        MEDIO = 'MEDIO', 'Ensino Médio'
        SUPERIOR_INCOMPLETO = 'SUPERIOR_INCOMPLETO', 'Ensino Superior Incompleto'
        SUPERIOR = 'SUPERIOR', 'Ensino Superior'
        POS_GRADUACAO = 'POS_GRADUACAO', 'Pós-graduação'

    class Gender(models.TextChoices):
        MASCULINO = 'M', 'Masculino'
        FEMININO = 'F', 'Feminino'

    class MinisterialRole(models.TextChoices):
        MEMBRO = 'MEMBRO', 'Membro'
        AUXILIAR = 'AUXILIAR', 'Auxiliar'
        DIACONO = 'DIACONO', 'Diácono'
        DIACONISA = 'DIACONISA', 'Diaconisa'
        MISSIONARIO = 'MISSIONARIO', 'Missionário(a)'
        EVANGELISTA = 'EVANGELISTA', 'Evangelista'
        PASTOR = 'PASTOR', 'Pastor'
        PASTORA = 'PASTORA', 'Pastora'
        BISPO = 'BISPO', 'Bispo'

    class AdministrativeRole(models.TextChoices):
        PRESIDENTE = 'PRESIDENTE', 'Presidente'
        VICE_PRESIDENTE = 'VICE_PRESIDENTE', 'Vice Presidente'
        SECRETARIO = 'SECRETARIO', 'Secretário(a)'
        TESOUREIRO = 'TESOUREIRO', 'Tesoureiro(a)'
        CONSELHO_FISCAL = 'CONSELHO_FISCAL', 'Conselho Fiscal'
        CONSELHO_GERAL = 'CONSELHO_GERAL', 'Conselho Geral'
        SUPERINTENDENTE_NACIONAL = 'SUPERINTENDENTE_NACIONAL', 'Superintendente Nacional'
        SUPERVISOR_REGIONAL = 'SUPERVISOR_REGIONAL', 'Supervisor Regional'
        DIRETOR = 'DIRETOR', 'Diretor(a)'
        COORDENADOR = 'COORDENADOR', 'Coordenador(a)'

    class GeocodeStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pendente'
        FOUND = 'FOUND', 'Localizado'
        NOT_FOUND = 'NOT_FOUND', 'Não encontrado'
        ERROR = 'ERROR', 'Erro'

    class LocationSource(models.TextChoices):
        UNKNOWN = 'UNKNOWN', 'Desconhecido'
        MANUAL = 'MANUAL', 'Manual'
        GEOCODED = 'GEOCODED', 'Geolocalizado'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='members_directory',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome', max_length=150)
    phone = models.CharField('Telefone / WhatsApp', max_length=20, blank=True)
    whatsapp_public = models.BooleanField(
        'Exibir WhatsApp no perfil público', default=False,
    )
    email = models.EmailField('E-mail', blank=True)
    birth_date = models.DateField('Data de Nascimento', null=True, blank=True)
    baptism_date = models.DateField('Data de Batismo', null=True, blank=True)
    cpf = models.CharField('CPF', max_length=14, blank=True)
    rg = models.CharField('RG', max_length=20, blank=True)
    born_in_city = models.CharField(
        'Cidade de Nascimento (Naturalidade)', max_length=100, blank=True,
    )
    born_in_state = models.CharField(
        'UF de Nascimento', max_length=2, blank=True,
    )
    profession = models.CharField(
        'Profissão / Ocupação', max_length=100, blank=True,
    )
    gender = models.CharField(
        'Gênero',
        max_length=1,
        choices=Gender.choices,
        blank=True,
    )
    ministerial_role = models.CharField(
        'Cargo Ministerial',
        max_length=20,
        choices=MinisterialRole.choices,
        default=MinisterialRole.MEMBRO,
        blank=True,
    )
    administrative_role = models.CharField(
        'Cargo Administrativo',
        max_length=30,
        choices=AdministrativeRole.choices,
        blank=True,
    )
    is_leader = models.BooleanField('Líder de área/departamento', default=False)
    leader_area = models.ForeignKey(
        MinistryArea,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='leaders',
        verbose_name='Área de liderança',
    )
    leader_area_other = models.CharField(
        'Área de liderança (outra)', max_length=100, blank=True,
    )
    education_level = models.CharField(
        'Escolaridade',
        max_length=20,
        choices=EducationLevel.choices,
        blank=True,
    )
    marital_status = models.CharField(
        'Estado Civil',
        max_length=20,
        choices=MaritalStatus.choices,
        blank=True,
    )
    marriage_date = models.DateField('Data do Casamento', null=True, blank=True)
    father_name = models.CharField('Nome do Pai', max_length=150, blank=True)
    mother_name = models.CharField('Nome da Mãe', max_length=150, blank=True)
    card_number = models.CharField(
        'Matrícula / Número da Carteirinha',
        max_length=20,
        null=True,
        blank=True,
    )
    card_physical_received = models.BooleanField(
        'Carteirinha física recebida', default=False,
    )
    card_digital_sent = models.BooleanField(
        'Carteirinha digital enviada', default=False,
    )
    card_digital_received = models.BooleanField(
        'Carteirinha digital recebida', default=False,
    )
    card_digital_ever_sent = models.BooleanField(
        'Carteirinha digital já enviada alguma vez', default=False,
    )
    card_digital_needs_resend = models.BooleanField(
        'Carteirinha digital precisa ser reenviada',
        default=False,
        db_index=True,
    )
    card_digital_changed_fields = models.JSONField(
        'Campos da carteirinha alterados', default=list, blank=True,
    )
    card_digital_info_fields = models.JSONField(
        'Campos visuais da carteirinha alterados', default=list, blank=True,
    )
    card_digital_needs_resend_at = models.DateTimeField(
        'Carteirinha sinalizada para reenvio em', null=True, blank=True,
    )
    card_digital_info_changed_at = models.DateTimeField(
        'Carteirinha com alteração visual em', null=True, blank=True,
    )
    card_digital_snapshot = models.JSONField(
        'Snapshot da carteirinha entregue', default=dict, blank=True,
    )
    church_entry = models.CharField(
        'Forma de Entrada na Igreja',
        max_length=20,
        choices=ChurchEntry.choices,
        blank=True,
    )
    church_entry_other = models.CharField(
        'Forma de Entrada (outra)', max_length=120, blank=True,
    )
    ministry_areas = models.ManyToManyField(
        MinistryArea,
        related_name='members',
        blank=True,
        verbose_name='Áreas de Atuação',
    )
    photo = models.FileField(
        'Foto',
        storage=media_storage,
        upload_to=church_upload_to('members'),
        max_length=255,
        null=True,
        blank=True,
    )
    photo_position_x = models.PositiveSmallIntegerField(
        'Posição horizontal da foto',
        default=50,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    photo_position_y = models.PositiveSmallIntegerField(
        'Posição vertical da foto',
        default=50,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.ACTIVE,
    )
    lifecycle_stage = models.CharField(
        'Estágio do Membro',
        max_length=20,
        choices=LifecycleStage.choices,
        default=LifecycleStage.ACTIVE,
    )
    # Marca o início da etapa atual: é a base do SLA de acompanhamento do
    # visitante. Registros anteriores à Fase 2 ficam nulos e o serviço usa
    # `created_at` como referência, para não perder sinal retroativamente.
    stage_entered_at = models.DateTimeField(
        'Entrou na etapa em', null=True, blank=True,
    )
    last_contact_at = models.DateTimeField(
        'Último contato (WhatsApp)', null=True, blank=True,
    )
    notes = models.TextField('Observações', blank=True)
    public_hash = models.CharField(
        'Hash público do cartão', max_length=44, unique=True,
        editable=False, default=None, null=True,
        help_text='Usado na URL pública do cartão de membro.',
    )
    form_completion_hash = models.CharField(
        'Hash do link de conclusão do cadastro', max_length=44, unique=True,
        editable=False, default=None, null=True, blank=True,
        help_text='Usado na URL pública de conclusão do cadastro.',
    )
    qr_hash = models.CharField(
        'Código curto do QR', max_length=12, unique=True,
        editable=False, default=None, null=True, blank=True,
        help_text='Código curto usado no QR da carteirinha e na validação.',
    )

    # Cadastro público de visitante / acolhimento
    how_known = models.CharField('Como conheceu a igreja', max_length=120, blank=True)
    wants_visit = models.BooleanField('Deseja visita pastoral/contato', default=False)

    # Endereço residencial do membro
    street = models.CharField('Rua / Avenida', max_length=150, blank=True)
    number = models.CharField('Número', max_length=20, blank=True)
    complement = models.CharField('Complemento', max_length=100, blank=True)
    neighborhood = models.CharField('Bairro', max_length=100, blank=True)
    city = models.CharField('Cidade', max_length=100, blank=True)
    state = models.CharField('UF', max_length=2, blank=True)
    cep = models.CharField('CEP', max_length=9, blank=True)
    latitude = models.FloatField('Latitude do ponto no mapa', null=True, blank=True)
    longitude = models.FloatField('Longitude do ponto no mapa', null=True, blank=True)
    geocode_status = models.CharField(
        'Status da geolocalização',
        max_length=16,
        choices=GeocodeStatus.choices,
        default=GeocodeStatus.PENDING,
        blank=True,
    )
    geocoded_at = models.DateTimeField(
        'Geolocalizado em', null=True, blank=True,
    )
    location_source = models.CharField(
        'Origem do ponto',
        max_length=16,
        choices=LocationSource.choices,
        default=LocationSource.UNKNOWN,
        blank=True,
    )

    # Cuidado pastoral: quem responde por este membro no funil de visitantes.
    user = models.OneToOneField(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='member_profile',
        verbose_name='Conta de acesso',
        help_text='Conta logada que corresponde a este membro do diretório.',
    )
    discipler = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='disciplados',
        verbose_name='Discipulador / Responsável',
        help_text=(
            'Membro ativo da mesma igreja responsável pelo acompanhamento. '
            'Obrigatório para Visitante e Em Integração.'
        ),
    )
    discipler_assigned_at = models.DateTimeField(
        'Responsável definido em', null=True, blank=True,
    )
    discipler_assigned_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Responsável definido por',
    )
    source_hash = models.CharField(
        'Hash de origem (convite)', max_length=44, blank=True, default='',
        help_text='Convite público que originou o cadastro do visitante.',
    )
    is_sentinel = models.BooleanField(
        'Registro sentinela da igreja',
        default=False,
        editable=False,
        help_text='Responsável padrão usado quando o membro não tem atribuição.',
    )

    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Membro'
        verbose_name_plural = 'Membros'
        ordering = ['name']
        indexes = [
            models.Index(fields=['church', 'status'], name='acct_member_church_status_idx'),
            models.Index(fields=['church', 'created_at'], name='acct_member_church_created_idx'),
            models.Index(fields=['church', 'discipler'], name='acct_member_discipler_idx'),
            models.Index(
                fields=['church', 'lifecycle_stage', 'status'],
                name='acct_member_church_stage_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'card_number'],
                name='unique_church_member_card_number',
                condition=models.Q(card_number__isnull=False),
            ),
            models.UniqueConstraint(
                fields=['church'],
                name='unique_sentinel_per_church',
                condition=models.Q(is_sentinel=True),
            ),
        ]

    def __str__(self):
        return f'{self.name} - {self.church.name}'

    def save(self, *args, **kwargs):
        if not self.public_hash:
            self.public_hash = secrets.token_urlsafe(32)
        if not self.form_completion_hash:
            self.form_completion_hash = secrets.token_urlsafe(32)
        if not self.qr_hash:
            self.qr_hash = self.generate_qr_hash()
        if self._needs_sentinel():
            self.discipler = Member.get_church_sentinel(self.church, create=True)
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and 'discipler' not in update_fields:
                kwargs['update_fields'] = list(update_fields) + ['discipler']
        if self._stage_changed():
            # O relógio do SLA só corre a partir da criação ou da troca de etapa.
            from django.utils import timezone  # noqa: PLC0415

            self.stage_entered_at = timezone.now()
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and 'stage_entered_at' not in update_fields:
                kwargs['update_fields'] = list(update_fields) + ['stage_entered_at']
        super().save(*args, **kwargs)

    def _stage_changed(self) -> bool:
        """Se esta gravação deve (re)iniciar o relógio do SLA.

        Só quando a etapa realmente muda: edições de telefone, notas ou
        responsável não podem zerar a contagem de dias do visitante.
        """
        if not self.church_id:
            return False
        if self._state.adding:
            return self.stage_entered_at is None
        previous = (
            Member.objects.filter(pk=self.pk)
            .values_list('lifecycle_stage', flat=True)
            .first()
        )
        return previous is not None and previous != self.lifecycle_stage

    def _needs_sentinel(self) -> bool:
        """Se o cadastro deve nascer no sentinela da igreja.

        `discipler` é NOT NULL, mas o sentinela é o default semântico: um
        cadastro novo sem responsável explícito pertence à igreja. O próprio
        sentinela é ignorado para não se auto-atribuir (recursão).
        """
        if self.is_sentinel or self.discipler_id is not None or not self.church_id:
            return False
        return True

    def ensure_public_hash(self) -> str:
        """Retorna (gerando se preciso) o hash público do cartão."""
        if not self.public_hash:
            self.public_hash = secrets.token_urlsafe(32)
        return self.public_hash

    def regenerate_public_hash(self):
        self.public_hash = secrets.token_urlsafe(32)
        self.save(update_fields=['public_hash', 'updated_at'])

    def ensure_form_completion_hash(self) -> str:
        """Retorna (gerando se preciso) o hash do link de conclusão do cadastro."""
        if not self.form_completion_hash:
            self.form_completion_hash = secrets.token_urlsafe(32)
        return self.form_completion_hash

    def regenerate_form_completion_hash(self) -> str:
        self.form_completion_hash = secrets.token_urlsafe(32)
        self.save(update_fields=['form_completion_hash', 'updated_at'])
        return self.form_completion_hash

    QR_HASH_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

    @classmethod
    def generate_qr_hash(cls) -> str:
        return ''.join(
            secrets.choice(cls.QR_HASH_ALPHABET) for _ in range(8)
        )

    def ensure_qr_hash(self) -> str:
        if not self.qr_hash:
            self.qr_hash = self.generate_qr_hash()
        return self.qr_hash

    def regenerate_qr_hash(self) -> str:
        self.qr_hash = self.generate_qr_hash()
        self.save(update_fields=['qr_hash', 'updated_at'])
        return self.qr_hash

    SENTINEL_NAME = 'Responsável pela Igreja (sem atribuição)'

    @classmethod
    def get_church_sentinel(cls, church, create: bool = False):
        """Retorna o registro sentinela da igreja, criando-o quando `create`.

        O sentinela representa a "responsabilidade da igreja" e substitui o NULL
        em `discipler`, que é NOT NULL. Nunca aparece em listas, relatórios ou no
        seletor de responsáveis.
        """
        sentinel = cls.objects.filter(church=church, is_sentinel=True).first()
        if sentinel is None and create:
            sentinel = cls.objects.create(
                church=church,
                name=cls.SENTINEL_NAME,
                status=cls.Status.ACTIVE,
                lifecycle_stage=cls.LifecycleStage.ACTIVE,
                is_sentinel=True,
            )
        return sentinel

    def _check_discipler_link(self) -> dict:
        """Invariantes estruturais do vínculo. Devolve `{campo: erro}`."""
        errors = {}
        if self.discipler_id is None:
            return errors
        if self.pk and self.discipler_id == self.pk:
            errors['discipler'] = 'O membro não pode ser responsável por si mesmo.'
            return errors
        if self.discipler.church_id != self.church_id:
            errors['discipler'] = 'O responsável deve pertencer à mesma igreja.'
        return errors

    def clean(self):
        """Invariantes do vínculo válidas em qualquer salvamento.

        A elegibilidade do responsável (membro ativo) NÃO é verificada aqui:
        desativar um discipulador não pode falhar por causa dos visitantes já
        atribuídos a ele. Isso vive em `validate_discipler_assignment`.
        """
        super().clean()
        errors = self._check_discipler_link()
        if (self.latitude is None) != (self.longitude is None):
            errors['latitude'] = 'Informe latitude e longitude juntas.'
        if self.latitude is not None and not -90 <= self.latitude <= 90:
            errors['latitude'] = 'Latitude fora do intervalo válido.'
        if self.longitude is not None and not -180 <= self.longitude <= 180:
            errors['longitude'] = 'Longitude fora do intervalo válido.'
        if errors:
            raise ValidationError(errors)

    def validate_discipler_assignment(self):
        """Valida a atribuição de um responsável. Usado na criação/troca."""
        self.check_discipler_eligible(self.discipler, self.church)

    @classmethod
    def check_discipler_eligible(cls, discipler, church=None):
        """Valida se `discipler` pode assumir a responsabilidade em `church`.

        O sentinela é aceito como "responsabilidade da igreja" e pula a
        checagem de elegibilidade, por já ser um membro ativo da própria igreja.
        """
        if discipler is None:
            return
        if church is not None and discipler.church_id != church.id:
            raise ValidationError(
                {'discipler': 'O responsável deve pertencer à mesma igreja.'}
            )
        if discipler.is_sentinel:
            return
        if discipler.status != cls.Status.ACTIVE:
            raise ValidationError(
                {'discipler': 'O responsável precisa estar com status Ativo.'}
            )
        if discipler.lifecycle_stage != cls.LifecycleStage.ACTIVE:
            raise ValidationError(
                {'discipler': 'O responsável precisa estar no estágio "Membro Ativo".'}
            )

    def delete(self, *args, **kwargs):
        """Reaponta os discipulados para o sentinela antes de excluir.

        `discipler` é NOT NULL com `on_delete=PROTECT`; sem este reapontamento a
        exclusão seria bloqueada pelo banco e o visitante ficaria sem
        responsável. O sentinela em si é preservado.
        """
        from django.utils import timezone  # noqa: PLC0415

        if self.is_sentinel:
            raise ValidationError(
                'O registro sentinela da igreja não pode ser excluído.'
            )
        sentinel = Member.get_church_sentinel(self.church, create=True)
        Member.objects.filter(discipler_id=self.pk).exclude(pk=self.pk).update(
            discipler=sentinel,
            discipler_assigned_at=timezone.now(),
            updated_at=timezone.now(),
        )
        return super().delete(*args, **kwargs)


class SundaySchoolClass(models.Model):
    """Classe da Escola Bíblica Dominical (EBD) da igreja ativa."""

    class Category(models.TextChoices):
        CHILDREN = 'CHILDREN', 'Infantil'
        TEENS = 'TEENS', 'Adolescentes'
        YOUTH = 'YOUTH', 'Jovens'
        ADULTS = 'ADULTS', 'Adultos'
        COUPLES = 'COUPLES', 'Casais'
        DISCIPLESHIP = 'DISCIPLESHIP', 'Discipulado'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='sunday_school_classes',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome da classe', max_length=120)
    category = models.CharField(
        'Categoria / Faixa',
        max_length=20,
        choices=Category.choices,
        default=Category.ADULTS,
    )
    teacher_name = models.CharField('Professor(a)', max_length=150)
    co_teacher_name = models.CharField('Professor(a) auxiliar', max_length=150, blank=True, default='')
    room_location = models.CharField('Sala / Local', max_length=100, blank=True, default='')
    is_active = models.BooleanField('Ativa', default=True)
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Classe de EBD'
        verbose_name_plural = 'Classes de EBD'
        ordering = ['name']

    def __str__(self):
        return self.name


class SundaySchoolEnrollment(models.Model):
    """Matrícula de um aluno em uma classe de EBD da igreja ativa.

    O aluno pode estar vinculado a um membro do diretório ou ser avulso
    (`member` nulo com `student_name` preenchido).
    """

    sunday_school_class = models.ForeignKey(
        SundaySchoolClass,
        on_delete=models.CASCADE,
        related_name='enrollments',
        verbose_name='Classe',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        related_name='ebd_enrollments',
        null=True,
        blank=True,
        verbose_name='Membro vinculado',
    )
    student_name = models.CharField('Nome do aluno', max_length=150)
    phone = models.CharField('Telefone / WhatsApp', max_length=25, blank=True, default='')
    is_active = models.BooleanField('Ativa', default=True)
    joined_at = models.DateField('Matriculado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Matrícula de EBD'
        verbose_name_plural = 'Matrículas de EBD'
        ordering = ['student_name']

    def __str__(self):
        return f'{self.student_name} - {self.sunday_school_class.name}'


class SundaySchoolSession(models.Model):
    """Aula de EBD registrada (folha de chamada e consolidação da aula)."""

    sunday_school_class = models.ForeignKey(
        SundaySchoolClass,
        on_delete=models.CASCADE,
        related_name='sessions',
        verbose_name='Classe',
    )
    date = models.DateField('Data da aula')
    topic = models.CharField('Tema da aula', max_length=200, blank=True, default='')
    bibles_count = models.PositiveIntegerField('Bíblias presentes', default=0)
    magazines_count = models.PositiveIntegerField('Revistas trazidas', default=0)
    visitors_count = models.PositiveIntegerField('Visitantes', default=0)
    offering_amount = models.DecimalField(
        'Oferta', max_digits=10, decimal_places=2, default=Decimal('0.00'),
    )
    notes = models.TextField('Observações', blank=True, default='')
    registered_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrada por',
    )
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        verbose_name = 'Aula de EBD'
        verbose_name_plural = 'Aulas de EBD'
        ordering = ['-date', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['sunday_school_class', 'date'],
                name='unique_session_per_class_date',
            ),
        ]

    def __str__(self):
        return f'{self.sunday_school_class.name} - {self.date}'


class SundaySchoolAttendance(models.Model):
    """Presença individual em uma aula de EBD (folha de chamada)."""

    session = models.ForeignKey(
        SundaySchoolSession,
        on_delete=models.CASCADE,
        related_name='attendances',
        verbose_name='Aula',
    )
    enrollment = models.ForeignKey(
        SundaySchoolEnrollment,
        on_delete=models.CASCADE,
        related_name='attendances',
        verbose_name='Matrícula',
    )
    is_present = models.BooleanField('Presente', default=False)
    brought_bible = models.BooleanField('Trouxe Bíblia', default=False)
    brought_magazine = models.BooleanField('Trouxe Revista', default=False)

    class Meta:
        verbose_name = 'Presença de EBD'
        verbose_name_plural = 'Presenças de EBD'
        ordering = ['enrollment__student_name']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'enrollment'],
                name='unique_attendance_per_session_enrollment',
            ),
        ]

    def __str__(self):
        state = 'presente' if self.is_present else 'ausente'
        return f'{self.enrollment.student_name}: {state}'


class PastoralVisit(models.Model):
    """Visita pastoral planejada/realizada (mapa de visitação).

    Pertence a uma competência (ano/mês) e pode estar vinculada a um membro
    cadastrado ou a um ponto avulso. As coordenadas (latitude/longitude) são
    salvas apenas ao nível da visita — o modelo Member permanece intocado.
    """

    class VisitType(models.TextChoices):
        ROUTINE = 'ROUTINE', 'Rota / Rotina'
        ILLNESS = 'ILLNESS', 'Doença'
        BEREAVEMENT = 'BEREAVEMENT', 'Luto'
        NEW_CONVERT = 'NEW_CONVERT', 'Novo Convertido'
        SOCIAL_AID = 'SOCIAL_AID', 'Ação Social'
        SPECIAL = 'SPECIAL', 'Especial'

    class Status(models.TextChoices):
        PLANNED = 'PLANNED', 'Planejada'
        COMPLETED = 'COMPLETED', 'Realizada'
        CANCELLED = 'CANCELLED', 'Cancelada'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='pastoral_visits',
        verbose_name='Igreja',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        related_name='pastoral_visits',
        null=True,
        blank=True,
        verbose_name='Membro',
    )
    target_name = models.CharField(
        'Nome do visitado',
        max_length=150,
        blank=True,
        help_text='Usado quando a visita é a um ponto avulso (sem membro cadastrado).',
    )
    target_phone = models.CharField('Telefone do visitado', max_length=20, blank=True)
    prayer_request = models.ForeignKey(
        'PrayerRequest',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='visits',
        verbose_name='Pedido de Oração Vinculado',
    )
    visit_type = models.CharField(
        'Tipo de visita',
        max_length=20,
        choices=VisitType.choices,
        default=VisitType.ROUTINE,
    )
    status = models.CharField(
        'Status',
        max_length=20,
        choices=Status.choices,
        default=Status.PLANNED,
    )
    competence_year = models.PositiveSmallIntegerField('Ano da competência')
    competence_month = models.PositiveSmallIntegerField('Mês da competência')
    scheduled_date = models.DateField('Data agendada')
    completed_at = models.DateTimeField('Realizada em', null=True, blank=True)
    visited_by = models.CharField('Visitadores', max_length=200, blank=True)
    notes = models.TextField('Relatório da visita', blank=True)
    needs_followup = models.BooleanField('Requer acompanhamento', default=False)

    # Endereço + coordenadas persistidos apenas na visita.
    cep = models.CharField('CEP', max_length=9, blank=True)
    street = models.CharField('Logradouro', max_length=200, blank=True)
    number = models.CharField('Número', max_length=20, blank=True)
    neighborhood = models.CharField('Bairro', max_length=100, blank=True)
    city = models.CharField('Cidade', max_length=100, blank=True)
    state = models.CharField('UF', max_length=2, blank=True)
    latitude = models.FloatField('Latitude', null=True, blank=True)
    longitude = models.FloatField('Longitude', null=True, blank=True)

    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        related_name='pastoral_visits_created',
        null=True,
        blank=True,
        verbose_name='Criado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Visita Pastoral'
        verbose_name_plural = 'Visitas Pastorais'
        ordering = ['-scheduled_date', '-created_at']
        indexes = [
            models.Index(fields=['church', 'competence_year', 'competence_month'], name='acct_visit_church_comp_idx'),
            models.Index(fields=['church', 'status', 'scheduled_date'], name='acct_visit_church_status_idx'),
        ]

    def __str__(self):
        return f'{self.get_visit_type_display()} - {self.target_name or getattr(self.member, "name", "")} ({self.competence_month}/{self.competence_year})'

    @property
    def display_name(self) -> str:
        """Nome exibido: membro cadastrado ou ponto avulso."""
        if self.member_id:
            return self.member.name
        return self.target_name


class PrayerRequest(models.Model):
    """Pedido de Oração: captação pública (agregador de links) ou interna (intercessão)."""

    class Category(models.TextChoices):
        HEALTH = 'HEALTH', 'Saúde / Enfermidade'
        FAMILY = 'FAMILY', 'Família & Lar'
        SPIRITUAL = 'SPIRITUAL', 'Vida Espiritual'
        FINANCIAL = 'FINANCIAL', 'Emprego & Provisão'
        GRIEF = 'GRIEF', 'Luto & Consolo'
        THANKSGIVING = 'THANKSGIVING', 'Ações de Graças'
        OTHER = 'OTHER', 'Outro Motivo'

    class PreferredPeriod(models.TextChoices):
        ANY = 'ANY', 'Qualquer Horário'
        MORNING = 'MORNING', 'Manhã'
        AFTERNOON = 'AFTERNOON', 'Tarde'
        NIGHT = 'NIGHT', 'Noite'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Novo / Aguardando'
        PRAYING = 'PRAYING', 'Em Oração'
        VISIT_SCHEDULED = 'VISIT_SCHEDULED', 'Visita Agendada'
        ANSWERED = 'ANSWERED', 'Respondido / Testemunho'
        ARCHIVED = 'ARCHIVED', 'Arquivado'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='prayer_requests',
        verbose_name='Igreja',
    )
    requester_name = models.CharField('Nome do solicitante', max_length=150)
    requester_phone = models.CharField('Telefone do solicitante', max_length=25, blank=True, default='')
    is_anonymous = models.BooleanField('Solicita anonimato', default=False)
    category = models.CharField(
        'Categoria do pedido',
        max_length=30,
        choices=Category.choices,
        default=Category.SPIRITUAL,
    )
    description = models.TextField('Descrição / Motivo da oração')
    wants_visit = models.BooleanField('Deseja visita pastoral', default=False)
    cep = models.CharField('CEP', max_length=9, blank=True, default='')
    street = models.CharField('Logradouro', max_length=200, blank=True, default='')
    number = models.CharField('Número', max_length=20, blank=True, default='')
    complement = models.CharField('Complemento', max_length=100, blank=True, default='')
    neighborhood = models.CharField('Bairro', max_length=100, blank=True, default='')
    city = models.CharField('Cidade', max_length=100, blank=True, default='')
    state = models.CharField('Estado (UF)', max_length=2, blank=True, default='')
    preferred_period = models.CharField(
        'Período preferido',
        max_length=20,
        choices=PreferredPeriod.choices,
        default=PreferredPeriod.ANY,
    )
    status = models.CharField(
        'Status',
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    assigned_to = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_prayer_requests',
        verbose_name='Responsável',
    )
    pastoral_notes = models.TextField('Anotações pastorais', blank=True, default='')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Pedido de Oração'
        verbose_name_plural = 'Pedidos de Oração'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['church', 'status', 'created_at'], name='acct_prayer_church_status_idx'),
        ]

    @property
    def requester_display(self) -> str:
        """Nome exibido: respeita o pedido de anonimato."""
        if self.is_anonymous:
            return 'Anônimo (Sigilo)'
        return self.requester_name

    def __str__(self) -> str:
        requester = 'Anônimo' if self.is_anonymous else self.requester_name
        return f'{requester} — {self.get_category_display()}'


class CertificateTemplate(models.Model):
    """Modelos e molduras de certificados eclesiais da igreja.

    A igreja pode usar o layout padrão do sistema ou cadastrar seus próprios
    modelos via upload de imagem de fundo (media_storage) ou PDF base
    (raw_storage).
    """

    class CertificateType(models.TextChoices):
        BAPTISM = 'BAPTISM', 'Batismo nas Águas'
        CHILD_PRESENTATION = 'CHILD_PRESENTATION', 'Apresentação de Crianças'
        MEMBERSHIP_COURSE = 'MEMBERSHIP_COURSE', 'Curso de Membresia'
        CUSTOM = 'CUSTOM', 'Personalizado'

    class LayoutMode(models.TextChoices):
        SYSTEM_DEFAULT = 'SYSTEM_DEFAULT', 'Padrão do Sistema (Layout Clássico)'
        CUSTOM_IMAGE = 'CUSTOM_IMAGE', 'Imagem de Fundo / Moldura (PNG/JPG)'
        BASE_PDF = 'BASE_PDF', 'Documento Base em PDF'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='certificate_templates',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome do modelo', max_length=120)
    certificate_type = models.CharField(
        'Tipo de certificado',
        max_length=30,
        choices=CertificateType.choices,
        default=CertificateType.CUSTOM,
    )
    layout_mode = models.CharField(
        'Modo de layout',
        max_length=20,
        choices=LayoutMode.choices,
        default=LayoutMode.SYSTEM_DEFAULT,
    )
    fields_layout = models.JSONField(default=dict, blank=True)
    background_image = models.ImageField(
        'Imagem de fundo / moldura',
        upload_to=church_upload_to('certificate_templates'),
        storage=media_storage,
        max_length=255,
        null=True,
        blank=True,
    )
    base_pdf = models.FileField(
        'Documento base em PDF',
        upload_to=church_upload_to('certificate_templates'),
        storage=raw_storage,
        max_length=255,
        null=True,
        blank=True,
    )
    default_verse = models.TextField('Versículo padrão', blank=True, default='')
    is_active = models.BooleanField('Ativo', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Modelo de Certificado'
        verbose_name_plural = 'Modelos de Certificados'
        ordering = ['-created_at']

    def __str__(self):
        return self.name


class EcclesiasticalCertificate(models.Model):
    """Registro de emissão de um certificado eclesial (PDF final no Cloudinary)."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='certificates',
        verbose_name='Igreja',
    )
    template = models.ForeignKey(
        CertificateTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_certificates',
        verbose_name='Modelo utilizado',
    )
    certificate_type = models.CharField(
        'Tipo de certificado',
        max_length=30,
        choices=CertificateTemplate.CertificateType.choices,
    )
    recipient_name = models.CharField('Destinatário', max_length=200)
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='certificates',
        verbose_name='Membro (opcional)',
    )
    event_date = models.DateField('Data do evento')
    officiant_name = models.CharField('Ministro celebrante', max_length=150)
    father_name = models.CharField('Nome do Pai', max_length=150, blank=True, default='')
    mother_name = models.CharField('Nome da Mãe', max_length=150, blank=True, default='')
    scripture_verse = models.TextField('Versículo bíblico', blank=True, default='')
    registry_book = models.CharField(
        'Livro de Registro', max_length=50, blank=True, default=''
    )
    registry_page = models.CharField(
        'Folha / Página', max_length=50, blank=True, default=''
    )
    registry_number = models.CharField(
        'Número do Termo', max_length=50, blank=True, default=''
    )
    generated_pdf = models.FileField(
        'PDF emitido',
        upload_to=church_upload_to('certificates'),
        storage=raw_storage,
        max_length=255,
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Emitido por',
    )
    created_at = models.DateTimeField('Emitido em', auto_now_add=True)

    class Meta:
        verbose_name = 'Certificado Eclesiástico'
        verbose_name_plural = 'Certificados Eclesiásticos'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_certificate_type_display()} — {self.recipient_name}'


class MessageTemplate(models.Model):
    """Modelo de mensagem reutilizável para envio semiautomático via WhatsApp.

    Os templates aceitam os tokens `{{NOME}}`, `{{PRIMEIRO_NOME}}`, `{{IGREJA}}`
    e `{{CIDADE}}`, interpolados no momento do envio.
    """

    class Category(models.TextChoices):
        BIRTHDAY = 'BIRTHDAY', 'Aniversário'
        WELCOME = 'WELCOME', 'Boas-Vindas'
        CARE = 'CARE', 'Cuidado / Ausência'
        VERSE = 'VERSE', 'Versículo'
        CARD_EXPIRING = 'CARD_EXPIRING', 'Carteirinha a Vencer'
        DISCIPLER_REMINDER = 'DISCIPLER_REMINDER', 'Lembrete ao Discipulador'
        EBD_CLASS_ANNOUNCEMENT = 'EBD_CLASS_ANNOUNCEMENT', 'Aviso de Aula (EBD)'
        EBD_ABSENCE_RESCUE = 'EBD_ABSENCE_RESCUE', 'Resgate de Ausência (EBD)'
        EBD_BIRTHDAY = 'EBD_BIRTHDAY', 'Aniversariante da Semana (EBD)'
        CUSTOM = 'CUSTOM', 'Personalizado'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='message_templates',
        verbose_name='Igreja',
    )
    title = models.CharField('Título', max_length=120)
    category = models.CharField(
        'Categoria', max_length=30, choices=Category.choices, default=Category.CUSTOM,
    )
    content = models.TextField(
        'Conteúdo da mensagem',
        help_text='Tokens disponíveis: {{NOME}}, {{PRIMEIRO_NOME}}, {{IGREJA}}, {{CIDADE}}.',
    )
    is_active = models.BooleanField('Ativo', default=True)
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Modelo de Mensagem'
        verbose_name_plural = 'Modelos de Mensagem'
        ordering = ['category', 'title']

    def __str__(self):
        return f'{self.title} - {self.church.name}'


class MemberContactLog(models.Model):
    """Registro de contato com um membro.

    `kind` separa a origem do registro (envio automático via WhatsApp ou
    anotação manual), enquanto `category` guarda o assunto usado pelo modelo de
    mensagem. `category` continua em uso para preservar o histórico já gravado.
    """

    class Kind(models.TextChoices):
        WHATSAPP_AUTO = 'WHATSAPP_AUTO', 'Envio automático (WhatsApp)'
        MANUAL = 'MANUAL', 'Registro manual'

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='contact_log',
        verbose_name='Membro',
    )
    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='member_contact_log',
        verbose_name='Igreja',
    )
    contacted_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+' ,
        verbose_name='Contatado por',
    )
    kind = models.CharField(
        'Origem', max_length=20, choices=Kind.choices,
        default=Kind.WHATSAPP_AUTO,
    )
    category = models.CharField(
        'Categoria', max_length=30, choices=MessageTemplate.Category.choices,
        default=MessageTemplate.Category.CUSTOM,
    )
    message_content = models.TextField('Conteúdo enviado', blank=True, default='')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Contato via WhatsApp'
        verbose_name_plural = 'Contatos via WhatsApp'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['church', 'created_at']),
        ]

    def __str__(self):
        return f'{self.member.name} - {self.created_at:%d/%m/%Y %H:%M}'


class MemberInvite(models.Model):
    """Convite público gerado por um membro da igreja.

    O token abre a página `/convite/{token}`, onde o visitante se cadastra e já
    nasce atribuído a quem convidou. Um convite pode ter validade e limite de
    usos; ao ser revogado ou esgotado, o link deixa de aceitar cadastros.
    """

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='member_invites',
        verbose_name='Igreja',
    )
    inviter = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='sent_invites',
        verbose_name='Convidante',
    )
    token = models.CharField(
        'Token', max_length=44, unique=True, editable=False,
        help_text='Segmento público do link de convite.',
    )
    label = models.CharField('Nome do convite', max_length=120, blank=True, default='')
    is_active = models.BooleanField('Ativo', default=True)
    max_uses = models.PositiveIntegerField(
        'Limite de usos', null=True, blank=True,
        help_text='Em branco = usos ilimitados.',
    )
    uses_count = models.PositiveIntegerField('Usos', default=0)
    expires_at = models.DateTimeField(
        'Válido até', null=True, blank=True,
        help_text='Em branco = sem prazo de validade.',
    )
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Criado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Convite de visitante'
        verbose_name_plural = 'Convites de visitantes'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['church', 'is_active'], name='acct_invite_church_active_idx'),
            models.Index(fields=['inviter'], name='acct_invite_inviter_idx'),
        ]

    def __str__(self):
        return f'Convite de {self.inviter.name} ({self.uses_count} usos)'

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)

    @property
    def remaining_uses(self) -> int | None:
        """Usos restantes, ou `None` quando o convite é ilimitado."""
        if self.max_uses is None:
            return None
        return max(self.max_uses - self.uses_count, 0)

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at and timezone.now() >= self.expires_at)

    @property
    def is_usable(self) -> bool:
        """`True` enquanto o link ainda aceita novos cadastros."""
        if not self.is_active or self.is_expired:
            return False
        if self.max_uses is not None and self.uses_count >= self.max_uses:
            return False
        return True

    @property
    def status(self) -> str:
        """Situação sintética do convite, para exibição na tela do membro."""
        if not self.is_active:
            return 'DISABLED'
        if self.is_expired:
            return 'EXPIRED'
        if self.max_uses is not None and self.uses_count >= self.max_uses:
            return 'EXHAUSTED'
        return 'ACTIVE'

    def regenerate_token(self) -> str:
        """Emite um novo token, invalidando o link anterior."""
        self.token = secrets.token_urlsafe(32)
        self.save(update_fields=['token', 'updated_at'])
        return self.token


class GrowthGroup(models.Model):
    """Grupo de Crescimento (GC): célula com líder, dia/horário e área de cobertura.

    Reuniões não podem ocorrer em dias de culto oficial (quinta, sábado e
    domingo). Dias permitidos: segunda (0), terça (1, default), quarta (2) e
    sexta (4) — mesma convenção de `CalendarEvent.weekdays` (0 = segunda).
    """

    ALLOWED_WEEKDAYS = [0, 1, 2, 4]
    FORBIDDEN_WEEKDAYS = [3, 5, 6]
    DEFAULT_WEEKDAY = 1

    class Weekday(models.IntegerChoices):
        MONDAY = 0, 'Segunda-feira'
        TUESDAY = 1, 'Terça-feira'
        WEDNESDAY = 2, 'Quarta-feira'
        FRIDAY = 4, 'Sexta-feira'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='growth_groups',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome do GC', max_length=150)
    leader = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name='linked_growth_groups',
        verbose_name='Líder',
    )
    host = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hosted_growth_groups',
        verbose_name='Anfitrião',
    )
    weekday = models.PositiveSmallIntegerField(
        'Dia de encontro', choices=Weekday.choices, default=DEFAULT_WEEKDAY,
    )
    time = models.TimeField('Horário')
    cep = models.CharField('CEP', max_length=9, blank=True, default='')
    street = models.CharField('Rua / Avenida', max_length=150, blank=True, default='')
    number = models.CharField('Número', max_length=20, blank=True, default='')
    complement = models.CharField('Complemento', max_length=100, blank=True, default='')
    neighborhood = models.CharField('Bairro', max_length=100, blank=True, default='')
    city = models.CharField('Cidade', max_length=100, blank=True, default='')
    state = models.CharField('UF', max_length=2, blank=True, default='')
    radius_meters = models.PositiveIntegerField(
        'Raio de cobertura (m)', default=1000,
    )
    latitude = models.FloatField('Latitude', null=True, blank=True)
    longitude = models.FloatField('Longitude', null=True, blank=True)
    is_active = models.BooleanField('Ativo', default=True)
    category = models.CharField(
        'Categoria', max_length=20,
        choices=[
            ('ADULTS', 'Adultos / Famílias'),
            ('YOUTH', 'Jovens'),
            ('TEENS', 'Adolescentes'),
            ('WOMEN', 'Mulheres'),
            ('MEN', 'Homens'),
            ('MIXED', 'Misto / Geral'),
        ],
        default='MIXED',
    )
    is_full = models.BooleanField(
        'Está cheio (sem vagas)',
        default=False,
        help_text='Quando ligado, o card público mostra "Grupo cheio" e o botão '
                  'WhatsApp vira "Falar com o Líder" (não "Quero Participar").',
    )
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Grupo de Crescimento'
        verbose_name_plural = 'Grupos de Crescimento'
        ordering = ['weekday', 'name']
        indexes = [
            models.Index(fields=['church', 'weekday'], name='acct_growth_church_weekday_idx'),
        ]

    def __str__(self):
        return f'{self.name} — {self.get_weekday_display()} {self.time}'

    @property
    def full_address(self) -> str:
        """Endereço completo formatado, ex.: `Rua X, 100 — Centro — Campina Grande/PB`."""
        parts = []
        line = ', '.join(x for x in (self.street, self.number) if x)
        if line:
            parts.append(line)
        if self.complement:
            parts.append(self.complement)
        if self.neighborhood:
            parts.append(self.neighborhood)
        city_line = self.city
        if self.state:
            city_line = f'{city_line}/{self.state}' if city_line else self.state
        if city_line:
            parts.append(city_line)
        if self.cep:
            parts.append(f'CEP {self.cep}')
        return ' — '.join(parts)

    def clean(self):
        super().clean()
        if self.weekday in self.FORBIDDEN_WEEKDAYS:
            raise ValidationError(
                'Reuniões de GC não podem ocorrer em dias de culto oficial '
                '(quinta-feira, sábado e domingo).'
            )
        if (self.latitude is None) != (self.longitude is None):
            raise ValidationError(
                'Informe latitude e longitude juntas para o endereço do GC.'
            )


class GrowthGroupMembership(models.Model):
    """Inscricao de um membro (ou participante avulso) em um Grupo de Crescimento.

    Membro cadastrado: vinculado por `member`. Participante avulso: sem `member`,
    identificado por `guest_name` + `guest_birth_date` (nao cria cadastro em Membros).
    Saiu e voltou e a mesma linha: basta alternar o status.
    """

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Inscrito'
        LEFT = 'LEFT', 'Saiu'

    group = models.ForeignKey(
        GrowthGroup,
        on_delete=models.CASCADE,
        related_name='memberships',
        verbose_name='Grupo',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='growth_group_memberships',
        verbose_name='Membro',
        null=True,
        blank=True,
    )
    guest_name = models.CharField('Nome (avulso)', max_length=150, blank=True, default='')
    guest_birth_date = models.DateField('Data de nascimento (avulso)', null=True, blank=True)
    status = models.CharField(
        'Situacao', max_length=10, choices=Status.choices, default=Status.ACTIVE,
    )
    joined_at = models.DateTimeField('Inscrito em', auto_now_add=True)
    left_at = models.DateTimeField('Saiu em', null=True, blank=True)
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Inscricao em Grupo de Crescimento'
        verbose_name_plural = 'Inscricoes em Grupos de Crescimento'
        ordering = ['-joined_at']
        constraints = [
            models.UniqueConstraint(
                fields=['group', 'member'],
                condition=models.Q(member__isnull=False),
                name='uniq_growth_group_member',
            ),
            models.UniqueConstraint(
                fields=['group', 'guest_name', 'guest_birth_date'],
                condition=models.Q(member__isnull=True),
                name='uniq_growth_group_guest',
            ),
            models.UniqueConstraint(
                fields=['group', 'guest_name'],
                condition=models.Q(member__isnull=True, guest_birth_date__isnull=True),
                name='uniq_growth_group_guest_nobirth',
            ),
        ]
        indexes = [
            models.Index(fields=['group', 'status'], name='acct_ggm_group_status_idx'),
        ]

    def clean(self):
        super().clean()
        if self.member_id:
            if self.guest_name or self.guest_birth_date:
                self.guest_name = ''
                self.guest_birth_date = None
        else:
            if not (self.guest_name or '').strip():
                raise ValidationError({'guest_name': 'Informe o nome do participante avulso.'})

    def __str__(self):
        name = self.member.name if self.member_id else (self.guest_name or 'Avulso')
        return f'{name} - {self.group.name} ({self.status})'

    @property
    def is_guest(self) -> bool:
        return self.member_id is None

    @property
    def display_name(self) -> str:
        return self.member.name if self.member_id else (self.guest_name or '')

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE

    def join(self):
        """(Re)ativa a inscricao zerando o relogio de entrada."""
        self.status = self.Status.ACTIVE
        self.left_at = None
        self.save(update_fields=['status', 'left_at', 'updated_at'])

    def leave(self):
        if self.status == self.Status.LEFT:
            return
        self.status = self.Status.LEFT
        self.left_at = timezone.now()
        self.save(update_fields=['status', 'left_at', 'updated_at'])


class GrowthGroupMaterial(models.Model):
    """Material de apoio do módulo de Grupos de Crescimento."""

    class Category(models.TextChoices):
        ESTUDO_SEMANAL = 'ESTUDO_SEMANAL', 'Estudo Semanal'
        QUEBRA_GELO = 'QUEBRA_GELO', 'Quebra-Gelo'
        TREINAMENTO_LIDERES = 'TREINAMENTO_LIDERES', 'Treinamento de Líderes'
        DIVULGACAO = 'DIVULGACAO', 'Divulgação'
        PALAVRA_VIDEO_CURTO = 'PALAVRA_VIDEO_CURTO', 'Palavra / Vídeo Curto'

    class MediaType(models.TextChoices):
        PDF = 'PDF', 'PDF'
        IMAGE = 'IMAGE', 'Imagem'
        VIDEO = 'VIDEO', 'Vídeo Curto'
        YOUTUBE = 'YOUTUBE', 'YouTube'

    MAX_SIZES = {
        'PDF': 10 * 1024 * 1024,
        'IMAGE': 8 * 1024 * 1024,
        'VIDEO': 50 * 1024 * 1024,
    }
    ALLOWED_MIME_TYPES = {
        'PDF': {'application/pdf'},
        'IMAGE': {'image/jpeg', 'image/png', 'image/webp'},
        'VIDEO': {'video/mp4', 'video/webm', 'video/quicktime'},
    }
    ALLOWED_EXTENSIONS = {
        'PDF': {'.pdf'},
        'IMAGE': {'.jpg', '.jpeg', '.png', '.webp'},
        'VIDEO': {'.mp4', '.webm', '.mov'},
    }

    church = models.ForeignKey(Church, on_delete=models.CASCADE, related_name='gc_materials', verbose_name='Igreja')
    title = models.CharField('Título', max_length=150)
    description = models.TextField('Descrição', blank=True, default='')
    category = models.CharField('Categoria', max_length=30, choices=Category.choices, default=Category.ESTUDO_SEMANAL)
    media_type = models.CharField('Tipo de mídia', max_length=20, choices=MediaType.choices)
    file = models.FileField('Arquivo', storage=media_storage, upload_to=church_upload_to('gc_materials'), max_length=255, null=True, blank=True)
    youtube_url = models.URLField('URL do YouTube', blank=True, default='')
    original_name = models.CharField('Nome original', max_length=255, blank=True, default='')
    mime_type = models.CharField('Tipo MIME', max_length=120, blank=True, default='')
    size = models.PositiveBigIntegerField('Tamanho (bytes)', default=0)
    publico = models.BooleanField('Público', default=True)
    public_code = models.CharField('Código público', max_length=32, unique=True, null=True, blank=True)
    is_active = models.BooleanField('Ativo', default=True)
    created_by = models.ForeignKey('User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='Criado por')
    updated_by = models.ForeignKey('User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='Atualizado por')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Material de GC'
        verbose_name_plural = 'Materiais de GC'
        ordering = ['-created_at']

    def __str__(self):
        return self.title

    @staticmethod
    def extract_youtube_id(url: str) -> str:
        if not url:
            return ''
        raw = (url or '').strip()
        m = re.search(r'(?:youtu\.be/|youtube\.com/(?:watch\?v=|embed/|shorts/))([A-Za-z0-9_-]{6,})', raw)
        if m:
            return m.group(1)
        m = re.search(r'[?&]v=([A-Za-z0-9_-]{6,})', raw)
        return m.group(1) if m else ''

    @property
    def youtube_embed_url(self) -> str:
        vid = self.extract_youtube_id(self.youtube_url)
        return f'https://www.youtube.com/embed/{vid}' if vid else ''

    def save(self, *args, **kwargs):
        if not self.public_code:
            self.public_code = secrets.token_urlsafe(9).replace('-', '').replace('_', '')[:16]
        super().save(*args, **kwargs)


class GrowthGroupMeetingReport(models.Model):
    """Relatório semanal (check-in) do encontro do GC."""

    class Status(models.TextChoices):
        REALIZADO = 'REALIZADO', 'Realizado'
        CANCELADO = 'CANCELADO', 'Cancelado / Adiado'

    group = models.ForeignKey(GrowthGroup, on_delete=models.CASCADE, related_name='meeting_reports', verbose_name='Grupo')
    church = models.ForeignKey(Church, on_delete=models.CASCADE, related_name='gc_meeting_reports', verbose_name='Igreja')
    meeting_date = models.DateField('Data do encontro')
    status = models.CharField('Status do encontro', max_length=12, choices=Status.choices, default=Status.REALIZADO)
    topic = models.CharField('Tema/observações', max_length=255, blank=True, default='')
    notes = models.TextField('Observações', blank=True, default='')
    prayer_requests = models.TextField('Pedidos de oração', blank=True, default='')
    visitors_count = models.PositiveIntegerField('Quantidade de visitantes', default=0)
    photo = models.FileField('Foto do encontro', storage=media_storage, upload_to=church_upload_to('gc_checkins'), max_length=255, null=True, blank=True)
    created_by = models.ForeignKey('User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='Registrado por')
    leader_member = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True, related_name='gc_meeting_reports_led', verbose_name='Líder responsável')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Relatório de encontro do GC'
        verbose_name_plural = 'Relatórios de encontros do GC'
        ordering = ['-meeting_date', '-created_at']
        constraints = [
            models.UniqueConstraint(fields=['group', 'meeting_date'], name='uniq_gc_report_group_date'),
        ]

    def __str__(self):
        return f'{self.group.name} - {self.meeting_date}'


class GrowthGroupMeetingAttendance(models.Model):
    """Presença de integrante/visitante em um encontro do GC."""

    report = models.ForeignKey(GrowthGroupMeetingReport, on_delete=models.CASCADE, related_name='attendances', verbose_name='Relatório')
    member = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True, related_name='gc_meeting_attendances', verbose_name='Membro')
    person_name = models.CharField('Nome (visitante)', max_length=150, blank=True, default='')
    is_visitor = models.BooleanField('Visitante', default=False)
    present = models.BooleanField('Presente', default=False)

    class Meta:
        verbose_name = 'Presença no encontro do GC'
        verbose_name_plural = 'Presenças no encontro do GC'
        ordering = ['is_visitor', 'person_name']

    def __str__(self):
        name = self.member.name if self.member_id else self.person_name
        return f'{name} ({self.report_id})'


class GrowthGroupNotice(models.Model):
    """Aviso/recado da supervisão para líderes de GC."""

    class Priority(models.TextChoices):
        NORMAL = 'NORMAL', 'Normal'
        IMPORTANTE = 'IMPORTANTE', 'Importante'
        URGENTE = 'URGENTE', 'Urgente'

    church = models.ForeignKey(Church, on_delete=models.CASCADE, related_name='gc_notices', verbose_name='Igreja')
    title = models.CharField('Título', max_length=150)
    message = models.TextField('Mensagem')
    priority = models.CharField('Prioridade', max_length=12, choices=Priority.choices, default=Priority.NORMAL)
    pinned = models.BooleanField('Fixado no topo', default=False)
    expires_at = models.DateTimeField('Expira em', null=True, blank=True)
    link_url = models.URLField('Link (opcional)', blank=True, default='')
    link_label = models.CharField('Texto do link', max_length=80, blank=True, default='')
    is_active = models.BooleanField('Ativo', default=True)
    created_by = models.ForeignKey('User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='Criado por')
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Aviso de GC'
        verbose_name_plural = 'Avisos de GC'
        ordering = ['-pinned', '-created_at']

    def __str__(self):
        return self.title


class GrowthGroupNoticeRead(models.Model):
    """Confirmação de leitura de aviso por membro/líder."""

    notice = models.ForeignKey(GrowthGroupNotice, on_delete=models.CASCADE, related_name='reads', verbose_name='Aviso')
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name='gc_notice_reads', verbose_name='Membro')
    read_at = models.DateTimeField('Lido em', auto_now_add=True)

    class Meta:
        verbose_name = 'Leitura de aviso de GC'
        verbose_name_plural = 'Leituras de avisos de GC'
        constraints = [
            models.UniqueConstraint(fields=['notice', 'member'], name='uniq_gc_notice_read'),
        ]

class ChurchPublicLink(models.Model):
    """Link exibido na página pública de agregador de links da igreja (Linktree).

    Tipos dinâmicos (CALENDAR/MEMBERSHIP) não guardam URL própria: a URL é
    resolvida a partir dos hashes públicos da igreja no momento da leitura.
    """

    class LinkType(models.TextChoices):
        CUSTOM = 'CUSTOM', 'Personalizado'
        PIX = 'PIX', 'Chave PIX'
        WHATSAPP = 'WHATSAPP', 'WhatsApp'
        YOUTUBE = 'YOUTUBE', 'YouTube'
        MAPS = 'MAPS', 'Localização / Mapa'
        INSTAGRAM = 'INSTAGRAM', 'Instagram'
        CALENDAR = 'CALENDAR', 'Agenda de Cultos'
        MEMBERSHIP = 'MEMBERSHIP', 'Ficha de Membro / Cadastro'
        PRAYER = 'PRAYER', 'Pedido de Oração'
        GROWTH_GROUPS = 'GROWTH_GROUPS', 'Grupos de Crescimento'
        VISITOR = 'VISITOR', 'Cadastro de Visitante'

    PIX_TYPES = ['CNPJ', 'CPF', 'Telefone', 'E-mail', 'Chave Aleatória']

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='public_links',
        verbose_name='Igreja',
    )
    title = models.CharField('Título', max_length=100)
    url = models.CharField(
        'URL',
        max_length=500,
        blank=True,
        default='',
        help_text='URL externa (tipos CUSTOM/WHATSAPP/YOUTUBE/MAPS/INSTAGRAM).',
    )
    link_type = models.CharField(
        'Tipo do link',
        max_length=20,
        choices=LinkType.choices,
        default=LinkType.CUSTOM,
    )
    pix_key = models.CharField('Chave PIX', max_length=100, null=True, blank=True)
    pix_type = models.CharField('Tipo da chave PIX', max_length=20, null=True, blank=True)
    pix_amount_mode = models.CharField(
        'Modo de valor PIX',
        max_length=10,
        choices=[
            ('OPEN', 'Valor livre'),
            ('FIXED', 'Valor fixo'),
            ('GRID', 'Grade de valores'),
        ],
        default='OPEN',
        help_text='OPEN = usuário digita o valor; FIXED = valor único; GRID = botões com valores pré-definidos.',
    )
    pix_fixed_amount = models.DecimalField(
        'Valor fixo PIX',
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        default=None,
        help_text='Usado quando pix_amount_mode = FIXED.',
    )
    pix_grid_amounts = models.JSONField(
        'Valores PIX pré-definidos',
        null=True,
        blank=True,
        default=list,
        help_text='Botões de valor exibidos quando pix_amount_mode = GRID (padrão: 30, 50, 100, 200).',
    )
    pix_open_amount = models.BooleanField(
        'Permitir valor livre no grid',
        default=True,
        help_text='Exibe a opção "Outro valor" além dos presets quando pix_amount_mode = GRID.',
    )
    whatsapp_number = models.CharField(
        'Número do WhatsApp',
        max_length=20,
        blank=True,
        default='',
        help_text='Só dígitos (com DDI). O link wa.me é montado automaticamente.',
    )
    address_cep = models.CharField('CEP', max_length=9, blank=True, default='')
    address_street = models.CharField('Logradouro', max_length=200, blank=True, default='')
    address_number = models.CharField('Número', max_length=20, blank=True, default='')
    address_neighborhood = models.CharField('Bairro', max_length=100, blank=True, default='')
    address_city = models.CharField('Cidade', max_length=100, blank=True, default='')
    address_state = models.CharField('UF', max_length=2, blank=True, default='')
    icon_key = models.CharField(
        'Ícone', max_length=50, null=True, blank=True,
        help_text='Chave do ícone (tabler): brand-whatsapp, brand-youtube, ...',
    )
    order = models.PositiveIntegerField('Ordem', default=0)
    is_active = models.BooleanField('Ativo', default=True)
    highlight = models.BooleanField(
        'Destaque visual', default=False,
        help_text='Exibe o link com borda destacada/pulsante na página pública.',
    )
    click_count = models.PositiveIntegerField('Cliques', default=0)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Link público'
        verbose_name_plural = 'Links públicos'
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.title} ({self.get_link_type_display()})'


class MemberSubmission(models.Model):
    """Submissão de dados de membro via link público (cartão ou formulário).

    Uma submissão entra como **pendência de revisão**: a Secretaria/Pastor
    aprova (aplica os dados ao member existente ou cria candidato novo) ou
    rejeita. `data` guarda o JSON enviado e `source_hash` identifica o link
    usado (hash do cartão do membro ou o formulário genérico da igreja).
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pendente de revisão'
        APPROVED = 'APPROVED', 'Aprovado'
        REJECTED = 'REJECTED', 'Rejeitado'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='member_submissions',
        verbose_name='Igreja',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submissions',
        verbose_name='Membro (se submissão vem do cartão)',
    )
    source_hash = models.CharField(
        'Hash do link de origem', max_length=44,
        help_text='Hash do cartão do membro ou do formulário genérico da igreja.',
    )
    data = models.JSONField('Dados enviados')
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.PENDING,
    )
    reviewed_at = models.DateTimeField('Revisado em', null=True, blank=True)
    reviewed_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Revisado por',
    )
    notes = models.TextField('Observações', blank=True)
    created_at = models.DateTimeField('Enviado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Submissão de membro'
        verbose_name_plural = 'Submissões de membros'
        ordering = ['-created_at']

    def __str__(self):
        target = self.member.name if self.member else 'candidato(a)'
        return f'{target} → {self.church.name} ({self.get_status_display()})'


class MemberRelative(models.Model):
    """Parente de um membro (relações de parentesco do diretório).

    Cobre cônjuge, filhos, pais, irmãos e demais vínculos familiares,
    exibidos na carteirinha e no cadastro do membro.
    """

    class Kinship(models.TextChoices):
        CONJUGE = 'CONJUGE', 'Cônjuge'
        PAI = 'PAI', 'Pai'
        MAE = 'MAE', 'Mãe'
        FILHO = 'FILHO', 'Filho(a)'
        IRMAO = 'IRMAO', 'Irmão(ã)'
        AVO = 'AVO', 'Avô(ó)'
        NETO = 'NETO', 'Neto(a)'
        OUTRO = 'OUTRO', 'Outro'

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='relatives',
        verbose_name='Membro',
    )
    name = models.CharField('Nome', max_length=150)
    kinship = models.CharField(
        'Grau de Parentesco',
        max_length=20,
        choices=Kinship.choices,
    )
    birth_date = models.DateField('Data de Nascimento', null=True, blank=True)
    phone = models.CharField('Telefone', max_length=20, blank=True)
    is_guardian = models.BooleanField(
        'Responsável legal',
        default=False,
        db_index=True,
        help_text='Marca o parente como responsável autorizado pelo menor.',
    )
    linked_member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='linked_relatives',
        verbose_name='Membro vinculado',
        help_text='Usado para exibir a foto do parente na entrega da carteirinha.',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Parente do Membro'
        verbose_name_plural = 'Parentes dos Membros'
        ordering = ['name']
        indexes = [
            models.Index(
                fields=['is_guardian', 'phone'],
                name='acct_rel_guardian_phone_idx',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.get_kinship_display()}) - {self.member.name}'


class CardAccessLink(models.Model):
    """Link de entrega da carteirinha digital; guarda só o hash do token."""

    class LinkType(models.TextChoices):
        ADULT = 'ADULT', 'Adulto'
        MINOR_DIRECT = 'MINOR_DIRECT', 'Menor direto'
        GUARDIAN = 'GUARDIAN', 'Responsável'
        RELATIVE = 'RELATIVE', 'Parente'
        LEGACY = 'LEGACY', 'Legado'

    class State(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Ativo'
        CONFIRMED = 'CONFIRMED', 'Confirmado'
        CONSUMED = 'CONSUMED', 'Consumido'
        EXPIRED = 'EXPIRED', 'Expirado'
        BLOCKED = 'BLOCKED', 'Bloqueado'
        REVOKED = 'REVOKED', 'Revogado'

    ACTIVE_STATES = (State.ACTIVE, State.CONFIRMED)
    TERMINAL_STATES = (
        State.CONSUMED, State.EXPIRED, State.BLOCKED, State.REVOKED,
    )

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='card_access_links',
        verbose_name='Igreja',
    )
    anchor_member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='card_access_links',
        verbose_name='Membro âncora',
    )
    guardian_relative = models.ForeignKey(
        MemberRelative,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='card_access_links',
        verbose_name='Responsável',
    )
    link_type = models.CharField(
        'Tipo do link', max_length=20, choices=LinkType.choices,
    )
    include_family = models.BooleanField(
        'Incluir família',
        default=False,
        help_text='Somente para link de adulto: inclui cônjuge e dependentes.',
    )
    recipient_phone = models.CharField(
        'Telefone do destinatário', max_length=20, null=True, blank=True,
    )
    token_hash = models.CharField('Hash do token', max_length=64, unique=True)
    state = models.CharField(
        'Estado', max_length=16, choices=State.choices,
        default=State.ACTIVE, db_index=True,
    )
    expires_at = models.DateTimeField('Expira em')
    attempts = models.PositiveSmallIntegerField('Tentativas', default=0)
    max_attempts = models.PositiveSmallIntegerField(
        'Máximo de tentativas', default=5,
    )
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='card_access_links_created',
        verbose_name='Criado por',
    )
    created_at = models.DateTimeField(
        'Criado em', auto_now_add=True, db_index=True,
    )
    sent_at = models.DateTimeField('Enviado em', null=True, blank=True)
    confirmed_at = models.DateTimeField('Confirmado em', null=True, blank=True)
    blocked_at = models.DateTimeField('Bloqueado em', null=True, blank=True)
    consumed_at = models.DateTimeField('Consumido em', null=True, blank=True)
    revoked_at = models.DateTimeField('Revogado em', null=True, blank=True)
    revoke_reason = models.CharField(
        'Motivo da revogação', max_length=32, blank=True, default='',
    )

    class Meta:
        verbose_name = 'Link de Acesso da Carteirinha'
        verbose_name_plural = 'Links de Acesso da Carteirinha'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'recipient_phone'],
                condition=models.Q(
                    recipient_phone__isnull=False,
                    state__in=('ACTIVE', 'CONFIRMED'),
                ),
                name='unique_active_card_link_per_phone',
            ),
        ]
        indexes = [
            models.Index(
                fields=['church', 'state'],
                name='card_link_church_state_idx',
            ),
            models.Index(
                fields=['recipient_phone', 'state'],
                name='card_link_phone_state_idx',
            ),
            models.Index(
                fields=['expires_at'],
                name='card_link_expires_idx',
            ),
        ]

    def __str__(self):
        return f'Link {self.pk} ({self.link_type}/{self.state})'


class CardViewSession(models.Model):
    """Sessão de visualização confirmada, presa ao navegador."""

    class State(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Ativa'
        EXPIRED = 'EXPIRED', 'Expirada'
        REVOKED = 'REVOKED', 'Revogada'

    link = models.OneToOneField(
        CardAccessLink,
        on_delete=models.CASCADE,
        related_name='session',
        verbose_name='Link',
    )
    token_hash = models.CharField('Hash da sessão', max_length=64, unique=True)
    state = models.CharField(
        'Estado', max_length=12, choices=State.choices,
        default=State.ACTIVE,
    )
    expires_at = models.DateTimeField('Expira em', db_index=True)
    created_at = models.DateTimeField('Criada em', auto_now_add=True)
    last_seen_at = models.DateTimeField('Vista em', null=True, blank=True)
    revoked_at = models.DateTimeField('Revogada em', null=True, blank=True)

    class Meta:
        verbose_name = 'Sessão de Visualização'
        verbose_name_plural = 'Sessões de Visualização'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['state', 'expires_at'],
                name='card_view_state_exp_idx',
            ),
        ]

    def __str__(self):
        return f'Sessão {self.pk} ({self.state})'


class MemberTransfer(models.Model):
    """Transferência de membresia entre igrejas.

    A igreja de origem emite um "cartão de transferência" (snapshot dos dados
    do membro) para uma igreja de destino; esta, ao receber, cria o membro no
    próprio rol (church_entry = TRANSFERENCIA) e inativa o membro de origem.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pendente de Recebimento'
        RECEIVED = 'RECEIVED', 'Recebida'
        CANCELED = 'CANCELED', 'Cancelada'

    source_church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='outgoing_transfers',
        verbose_name='Igreja de Origem',
    )
    source_member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='transfers_out',
        verbose_name='Membro Transferido',
    )
    target_church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='incoming_transfers',
        verbose_name='Igreja de Destino',
    )
    status = models.CharField(
        'Status', max_length=20, choices=Status.choices, default=Status.PENDING,
    )
    issued_at = models.DateTimeField('Emitida em', auto_now_add=True)
    received_at = models.DateTimeField('Recebida em', null=True, blank=True)
    received_by = models.ForeignKey(
        'User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transfers_received',
        verbose_name='Recebida por',
    )
    canceled_at = models.DateTimeField('Cancelada em', null=True, blank=True)
    canceled_by = models.ForeignKey(
        'User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transfers_canceled',
        verbose_name='Cancelada por',
    )

    # Snapshot do membro no momento da emissão (estável mesmo se o rol de
    # origem for editado ou excluído).
    member_name = models.CharField('Nome', max_length=150)
    member_cpf = models.CharField('CPF', max_length=14, blank=True)
    member_rg = models.CharField('RG', max_length=20, blank=True)
    member_birth_date = models.DateField('Data de Nascimento', null=True, blank=True)
    member_baptism_date = models.DateField('Data de Batismo', null=True, blank=True)
    member_phone = models.CharField('Telefone / WhatsApp', max_length=20, blank=True)
    member_email = models.EmailField('E-mail', blank=True)
    member_profession = models.CharField(
        'Profissão / Ocupação', max_length=100, blank=True,
    )
    member_father_name = models.CharField('Nome do Pai', max_length=150, blank=True)
    member_mother_name = models.CharField('Nome da Mãe', max_length=150, blank=True)
    member_street = models.CharField('Rua / Avenida', max_length=150, blank=True)
    member_number = models.CharField('Número', max_length=20, blank=True)
    member_complement = models.CharField('Complemento', max_length=100, blank=True)
    member_neighborhood = models.CharField('Bairro', max_length=100, blank=True)
    member_city = models.CharField('Cidade', max_length=100, blank=True)
    member_state = models.CharField('UF', max_length=2, blank=True)
    member_cep = models.CharField('CEP', max_length=9, blank=True)
    member_notes = models.TextField('Observações', blank=True)

    class Meta:
        verbose_name = 'Transferência de Membro'
        verbose_name_plural = 'Transferências de Membros'
        ordering = ['-issued_at']

    def __str__(self):
        return (
            f'{self.member_name} - {self.source_church.name} → '
            f'{self.target_church.name} ({self.get_status_display()})'
        )


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField("E-mail", unique=True)
    name = models.CharField("Nome Completo", max_length=150, blank=True)
    church = models.ForeignKey(
        Church,
        on_delete=models.SET_NULL,
        related_name="users",
        null=True,
        blank=True,
        verbose_name="Igreja Ativa (contexto)",
        help_text=(
            'Igreja em operação no momento (contexto ativo). A autorização é '
            'definida pelo ChurchMembership; User.church é apenas um ponteiro.'
        ),
    )
    is_active = models.BooleanField("Ativo", default=False)
    is_staff = models.BooleanField("Acesso Admin", default=False)
    created_at = models.DateTimeField("Criado em", auto_now_add=True)
    updated_at = models.DateTimeField("Atualizado em", auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = "Usuário"
        verbose_name_plural = "Usuários"

    def __str__(self):
        return self.email

    def get_role_for(self, church) -> str | None:
        """Papel operacional do usuário em uma igreja (ou None se não vinculado).

        Superadmins (is_staff/is_superuser) não possuem papel: as permissões de
        admin são avaliadas à parte e permitem acesso a tudo.

        Pastor de Sede operando uma de suas congregações sem vínculo local herda
        o papel de Pastor — ele é o responsável pela igreja. O Administrador(a)
        Técnico(a) vinculado à Sede herda o próprio papel nas congregações
        aprovadas, para operar os módulos locais (sem governança de Sede). Um
        vínculo local (ex.: Tesoureiro da congregação) tem precedência sobre a
        herança.
        """
        if self.is_staff or self.is_superuser:
            return None
        membership = self.church_memberships.filter(church=church).first()
        if membership:
            return membership.role
        parent = church.parent_church
        if parent is not None and parent.is_sede():
            if self.church_memberships.filter(
                church=parent, role=ChurchMembership.Role.PASTOR
            ).exists():
                return ChurchMembership.Role.PASTOR
            if self.church_memberships.filter(
                church=parent, role=ChurchMembership.Role.ADMIN_TECNICO
            ).exists():
                return ChurchMembership.Role.ADMIN_TECNICO
        return None

    @property
    def can_manage_churches(self) -> bool:
        """Se o usuário opera múltiplas igrejas (ADMIN, Pastor de Sede ou Tesoureiro de Sede).

        Orientada a exibição do seletor de igreja e dos menus de governança no
        frontend. É membership-based (não depende da igreja ativa): um Pastor ou
        Tesoureiro de Sede continua podendo trocar de contexto mesmo quando ativo
        dentro de uma congregação.
        """
        if self.is_staff or self.is_superuser:
            return True
        return self.church_memberships.filter(
            church__church_type=Church.ChurchType.INDEPENDENT,
            role__in=[
                ChurchMembership.Role.PASTOR,
                ChurchMembership.Role.TESOUREIRO,
            ],
        ).exists()

    @property
    def can_access_sede_congregations(self) -> bool:
        """Se o Admin Técnico está vinculado a uma Sede.

        Habilita o seletor de igreja e a operação dos módulos locais nas
        congregações aprovadas. Não concede governança de Sede.
        """
        if self.is_staff or self.is_superuser:
            return True
        return self.church_memberships.filter(
            church__church_type=Church.ChurchType.INDEPENDENT,
            role=ChurchMembership.Role.ADMIN_TECNICO,
        ).exists()

    @property
    def can_approve_congregations(self) -> bool:
        """Se o usuário aprova congregações pendentes (ADMIN ou Pastor de Sede)."""
        if self.is_staff or self.is_superuser:
            return True
        return self.church_memberships.filter(
            church__church_type=Church.ChurchType.INDEPENDENT,
            role=ChurchMembership.Role.PASTOR,
        ).exists()

    @property
    def active_role(self) -> str | None:
        """Papel do usuário na igreja ativa (user.church)."""
        if self.church is None:
            return None
        return self.get_role_for(self.church)


class MemberDocument(models.Model):
    """Documento anexado ao cadastro do membro (comprovantes e outros).

    Arquivos confidenciais sobem para o Cloudinary (raw) na pasta da igreja e
    são baixados exclusivamente pelo endpoint autenticado e restrito à igreja
    do membro. RG/CPF são registrados como texto nos campos do próprio membro.
    """

    class DocType(models.TextChoices):
        RESIDENCE_PROOF = 'RESIDENCE_PROOF', 'Comprovante de Residência'
        OTHER = 'OTHER', 'Outro'

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name='documents',
        verbose_name='Membro',
    )
    doc_type = models.CharField(
        'Tipo de Documento',
        max_length=20,
        choices=DocType.choices,
    )
    file = models.FileField(
        'Arquivo',
        storage=raw_storage,
        upload_to=church_upload_to('member_documents'),
        max_length=255,
    )
    notes = models.CharField('Observações', max_length=200, blank=True)
    uploaded_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Enviado por',
    )
    uploaded_at = models.DateTimeField('Enviado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Documento do Membro'
        verbose_name_plural = 'Documentos dos Membros'
        ordering = ['-uploaded_at', 'id']


class StorageLocation(models.Model):
    """Local de armazenamento dos materiais/equipamentos da igreja."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='storage_locations',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome do local', max_length=200)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Local de Armazenamento'
        verbose_name_plural = 'Locais de Armazenamento'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                fields=['church', 'name'],
                name='unique_church_storage_location',
            )
        ]

    def __str__(self):
        return self.name


class MaterialItem(models.Model):
    """Material/instrumento do inventário da igreja.

    Sem numeração: cada unidade física é um registro próprio, identificado pelo
    nome e pelas características (ex.: duas guitarras iguais = dois registros
    com descrições que as distinguem).
    """

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='material_items',
        verbose_name='Igreja',
    )
    name = models.CharField('Nome', max_length=200)
    description = models.TextField('Características', blank=True)
    photo = models.FileField(
        'Foto',
        storage=media_storage,
        upload_to=church_upload_to('materials/photos'),
        max_length=255,
        null=True,
        blank=True,
    )
    manual = models.FileField(
        'Manual / Documentação',
        storage=raw_storage,
        upload_to=church_upload_to('materials/manuals'),
        max_length=255,
        null=True,
        blank=True,
    )
    location = models.ForeignKey(
        StorageLocation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='items',
        verbose_name='Local de armazenamento',
    )

    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Material/Equipamento'
        verbose_name_plural = 'Materiais/Equipamentos'
        ordering = ['name']

    def __str__(self):
        return self.name

    def current_open_loan(self):
        """Empréstimo aberto mais recente do item (ou None)."""
        return (
            self.loans.filter(returned_at__isnull=True)
            .order_by('-borrowed_at', '-id')
            .first()
        )


class Loan(models.Model):
    """Empréstimo de um material/equipamento com prazo de devolução esperada."""

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='loans',
        verbose_name='Igreja',
    )
    item = models.ForeignKey(
        MaterialItem,
        on_delete=models.CASCADE,
        related_name='loans',
        verbose_name='Material/Equipamento',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans',
        verbose_name='Membro',
    )
    borrower_name = models.CharField(
        'Nome do tomador (quando não vinculado a um membro)',
        max_length=200,
        blank=True,
    )
    borrower_phone = models.CharField(
        'Telefone do tomador (quando não vinculado a um membro)',
        max_length=25,
        blank=True,
        default='',
    )
    borrowed_at = models.DateField('Data do empréstimo')
    expected_return = models.DateField('Devolução prevista')
    returned_at = models.DateTimeField(
        'Devolvido em', null=True, blank=True,
    )
    notes = models.TextField('Observações', blank=True)
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrado por',
    )
    returned_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Baixa dada por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Empréstimo de Material'
        verbose_name_plural = 'Empréstimos de Materiais'
        ordering = ['-borrowed_at', '-id']

    def __str__(self):
        return f'{self.item} → {self.borrower_display}'

    @property
    def borrower_display(self):
        if self.member_id:
            return self.member.name
        return self.borrower_name or '—'

    def status_on(self, on=None):
        """Situação do empréstimo na data `on` (injetável para testes).

        - 'returned': baixa da devolução registrada;
        - 'overdue':  prazo passou sem baixa;
        - 'active':   aberto dentro do prazo.
        """
        from django.utils import timezone  # noqa: PLC0415

        if self.returned_at is not None:
            return 'returned'
        today = on or timezone.localdate()
        if self.expected_return < today:
            return 'overdue'
        return 'active'


class WorshipService(models.Model):
    """Registro de um culto/serviço já realizado pela igreja (livro de cultos)."""

    class ServiceType(models.TextChoices):
        CELEBRACAO = 'CELEBRACAO', 'Culto de Celebração'
        DOUTRINA = 'DOUTRINA', 'Culto de Doutrina'
        ORACAO = 'ORACAO', 'Culto de Oração'
        VIGILIA = 'VIGILIA', 'Vigília'
        CEIA = 'CEIA', 'Ceia do Senhor'
        ESCOLA_BIBLICA = 'ESCOLA_BIBLICA', 'Escola Bíblica'
        JOVENS = 'JOVENS', 'Culto de Jovens'
        OUTRO = 'OUTRO', 'Outro'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='worship_services',
        verbose_name='Igreja',
    )
    date = models.DateField('Data do culto')
    time = models.TimeField('Horário', null=True, blank=True)
    service_type = models.CharField(
        'Tipo de culto',
        max_length=20,
        choices=ServiceType.choices,
        default=ServiceType.CELEBRACAO,
    )
    presider = models.CharField('Dirigente', max_length=200, blank=True)
    preacher = models.CharField(
        'Pregador/ministrante', max_length=200, blank=True,
    )
    theme = models.CharField('Tema', max_length=200, blank=True)
    scripture = models.CharField('Texto bíblico', max_length=200, blank=True)
    visitors = models.PositiveIntegerField('Visitantes', default=0)
    conversions = models.PositiveIntegerField('Conversões', default=0)
    offering = models.DecimalField(
        'Ofertas', max_digits=12, decimal_places=2, default=Decimal('0.00'),
    )
    notes = models.TextField('Observações', blank=True)
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Registro de Culto'
        verbose_name_plural = 'Registros de Cultos'
        ordering = ['-date', '-id']
        indexes = [
            models.Index(fields=['church', 'date'], name='acct_worship_church_date_idx'),
        ]

    def __str__(self):
        return f'{self.get_service_type_display()} — {self.date.isoformat()}'


class MinutesStorage(FileSystemStorage):
    """DEPRECIADO — mantido apenas para compatibilidade de migrações.

    Desde a migração para o Cloudinary os PDFs de atas usam `raw_storage`
    (RawMediaCloudinaryStorage).
    """

    def __init__(self, **kwargs):
        kwargs.setdefault('location', settings.MEDIA_ROOT)
        kwargs.setdefault('base_url', settings.MEDIA_URL)
        super().__init__(**kwargs)

    def deconstruct(self):
        return (
            'accounts.models.MinutesStorage',
            [],
            {},
        )


minutes_storage = MinutesStorage()


class ChurchMinutes(models.Model):
    """Ata de reunião/assembleia da igreja, com link público por hash."""

    class MeetingType(models.TextChoices):
        ASSEMBLEIA_GERAL = 'ASSEMBLEIA_GERAL', 'Assembleia Geral'
        ASSEMBLEIA_EXTRAORDINARIA = (
            'ASSEMBLEIA_EXTRAORDINARIA',
            'Assembleia Extraordinária',
        )
        DIRETORIA = 'DIRETORIA', 'Reunião da Diretoria'
        CONSELHO = 'CONSELHO', 'Reunião do Conselho'
        OUTRO = 'OUTRO', 'Outro'

    church = models.ForeignKey(
        Church,
        on_delete=models.CASCADE,
        related_name='minutes',
        verbose_name='Igreja',
    )
    title = models.CharField('Título da ata', max_length=200)
    meeting_type = models.CharField(
        'Tipo de reunião',
        max_length=30,
        choices=MeetingType.choices,
        default=MeetingType.ASSEMBLEIA_GERAL,
    )
    meeting_date = models.DateField('Data da reunião')
    location = models.CharField('Local', max_length=200, blank=True)
    recorder = models.CharField('Redator (quem lavrou)', max_length=200, blank=True)
    participants = models.TextField('Participantes / presentes', blank=True)
    content = models.TextField('Texto da ata')
    pdf = models.FileField(
        'PDF da ata',
        storage=raw_storage,
        upload_to=church_upload_to('minutes'),
        max_length=255,
        blank=True,
        null=True,
    )
    public_hash = models.CharField(
        'Hash público', max_length=44, unique=True, editable=False,
        default=None, null=True,
    )
    created_by = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Redigida por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Ata'
        verbose_name_plural = 'Atas'
        ordering = ['-meeting_date', '-id']

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.public_hash:
            self.public_hash = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)

    def regenerate_public_hash(self):
        self.public_hash = secrets.token_urlsafe(32)
        self.save(update_fields=['public_hash', 'updated_at'])

class AuditEventQuerySet(models.QuerySet):
    """Impede alteração/exclusão em massa da trilha de auditoria.

    A única exclusão permitida é o expurgo por retenção, feito pelo comando
    `purge_audit_events` através de `hard_delete()`.
    """

    def update(self, **kwargs):
        raise TypeError('AuditEvent é append-only: update() não é permitido.')

    def delete(self):
        raise TypeError('AuditEvent é append-only: delete() não é permitido.')

    def hard_delete(self):
        """Exclusão física usada apenas pelo expurgo por retenção."""
        return super().delete()


class AuditEventManager(models.Manager.from_queryset(AuditEventQuerySet)):
    def purge_older_than(self, cutoff):
        """Remove eventos anteriores ao corte (retenção configurada)."""
        return self.get_queryset().filter(created_at__lt=cutoff).hard_delete()


class AuditEvent(models.Model):
    """Trilha append-only das ações de negócio e leituras sensíveis.

    Não armazena corpo de requisição, query string, credenciais nem dados
    pessoais: apenas identificadores internos, papéis, rota e correlação.
    """

    class Action(models.TextChoices):
        USER_CREATED = 'USER_CREATED', 'Usuário criado'
        USER_ROLE_CHANGED = 'USER_ROLE_CHANGED', 'Papel alterado'
        USER_REMOVED = 'USER_REMOVED', 'Vínculo removido'
        USER_PASSWORD_RESET = 'USER_PASSWORD_RESET', 'Senha redefinida'
        USER_MANAGEMENT_DENIED = 'USER_MANAGEMENT_DENIED', 'Gestão negada'
        ACTION_PERFORMED = 'ACTION_PERFORMED', 'Ação realizada'
        SENSITIVE_READ = 'SENSITIVE_READ', 'Leitura sensível'
        CARD_LINK_CREATED = 'CARD_LINK_CREATED', 'Link de carteirinha criado'
        CARD_LINK_SENT = 'CARD_LINK_SENT', 'Link de carteirinha enviado'
        CARD_LINK_ACCESSED = 'CARD_LINK_ACCESSED', 'Link de carteirinha acessado'
        CARD_LINK_CONFIRMATION_FAILED = (
            'CARD_LINK_CONFIRMATION_FAILED',
            'Confirmação de link falhou',
        )
        CARD_LINK_CONFIRMED = 'CARD_LINK_CONFIRMED', 'Link de carteirinha confirmado'
        CARD_LINK_BLOCKED = 'CARD_LINK_BLOCKED', 'Link de carteirinha bloqueado'
        CARD_LINK_REVOKED = 'CARD_LINK_REVOKED', 'Link de carteirinha revogado'
        CARD_LINK_EXPIRED = 'CARD_LINK_EXPIRED', 'Link de carteirinha expirado'

    class Result(models.TextChoices):
        SUCCESS = 'SUCCESS', 'Sucesso'
        DENIED = 'DENIED', 'Negado'
        ERROR = 'ERROR', 'Erro'

    class EntityType(models.TextChoices):
        USER = 'USER', 'Usuário'
        MEMBERSHIP = 'MEMBERSHIP', 'Vínculo'
        CHURCH = 'CHURCH', 'Igreja'
        CARD_LINK = 'CARD_LINK', 'Link de carteirinha'
        NONE = 'NONE', 'Nenhum'

    created_at = models.DateTimeField(
        'Criado em', auto_now_add=True, db_index=True,
    )
    actor = models.ForeignKey(
        'User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_events',
        verbose_name='Ator',
    )
    actor_ref = models.PositiveBigIntegerField(
        'ID do ator (snapshot)', null=True, blank=True,
    )
    actor_role = models.CharField(
        'Papel do ator', max_length=20, choices=ChurchMembership.Role.choices,
        blank=True, default='',
    )
    church = models.ForeignKey(
        Church,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_events',
        verbose_name='Igreja',
    )
    church_ref = models.PositiveBigIntegerField(
        'ID da igreja (snapshot)', null=True, blank=True,
    )
    action = models.CharField(
        'Ação', max_length=40, choices=Action.choices,
    )
    result = models.CharField(
        'Resultado', max_length=10, choices=Result.choices,
    )
    entity_type = models.CharField(
        'Tipo do alvo', max_length=20, choices=EntityType.choices,
        blank=True, default=EntityType.NONE,
    )
    entity_id = models.PositiveBigIntegerField(
        'ID do alvo', null=True, blank=True,
    )
    role_before = models.CharField(
        'Papel anterior', max_length=20, choices=ChurchMembership.Role.choices,
        blank=True, default='',
    )
    role_after = models.CharField(
        'Papel resultante', max_length=20, choices=ChurchMembership.Role.choices,
        blank=True, default='',
    )
    requested_role = models.CharField(
        'Papel solicitado', max_length=20, choices=ChurchMembership.Role.choices,
        blank=True, default='',
    )
    method = models.CharField('Método HTTP', max_length=10, blank=True, default='')
    route = models.CharField('Rota', max_length=255, blank=True, default='')
    status_code = models.PositiveSmallIntegerField(
        'Status HTTP', null=True, blank=True,
    )
    metadata = models.JSONField('Metadados', default=dict, blank=True)
    request_id = models.CharField(
        'Request ID', max_length=64, blank=True, default='', db_index=True,
    )
    trace_id = models.CharField(
        'Trace ID', max_length=32, blank=True, default='', db_index=True,
    )
    span_id = models.CharField(
        'Span ID', max_length=16, blank=True, default='',
    )
    ip_address = models.GenericIPAddressField(
        'Endereço IP', null=True, blank=True,
    )
    user_agent = models.CharField(
        'User-Agent', max_length=255, blank=True, default='',
    )

    objects = AuditEventManager()

    class Meta:
        verbose_name = 'Evento de Auditoria'
        verbose_name_plural = 'Eventos de Auditoria'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['church', 'created_at'],
                name='audit_event_church_created_idx',
            ),
            models.Index(
                fields=['actor', 'created_at'],
                name='audit_event_actor_created_idx',
            ),
            models.Index(
                fields=['entity_type', 'entity_id'],
                name='audit_event_entity_idx',
            ),
        ]

    def __str__(self):
        return f'{self.action} ({self.result}) em {self.created_at:%Y-%m-%d %H:%M:%S}'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise TypeError('AuditEvent é append-only: não pode ser alterado.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise TypeError('AuditEvent é append-only: não pode ser excluído.')


class MemberVerification(models.Model):
    """Resultado atual da Análise Cadastral de um membro."""

    class Status(models.TextChoices):
        PENDENTE = 'PENDENTE', 'Pendente'
        EM_ANALISE = 'EM_ANALISE', 'Em análise'
        VERIFICADO = 'VERIFICADO', 'Verificado'
        RESSALVA = 'RESSALVA', 'Ressalva/Pendência'

    member = models.OneToOneField(
        Member, on_delete=models.CASCADE, related_name='verification',
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDENTE,
    )
    basic_data_checked = models.BooleanField(default=False)
    cpf_checked = models.BooleanField(default=False)
    records_checked = models.BooleanField(default=False)
    records_checked_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True, max_length=2000)
    updated_at = models.DateTimeField(auto_now=True)


class MemberVerificationLog(models.Model):
    """Quem abriu ou registrou a análise, e quando. Sem dados pessoais."""

    member = models.ForeignKey(
        Member, on_delete=models.CASCADE, related_name='verification_logs',
    )
    actor = models.ForeignKey(
        'User', on_delete=models.SET_NULL, null=True, related_name='+',
    )
    action = models.CharField(
        max_length=4, choices=[('VIEW', 'Consulta'), ('SAVE', 'Registro')],
    )
    summary = models.CharField(max_length=200, blank=True)
    # Papel no momento do evento; o papel atual do usuário pode mudar depois
    actor_role = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


class ConsultationLink(models.Model):
    """Portal de consulta configurável por igreja."""

    church = models.ForeignKey(
        Church, on_delete=models.CASCADE, related_name='consultation_links',
    )
    category = models.CharField(
        max_length=14,
        choices=[('CPF', 'CPF'), ('ANTECEDENTES', 'Antecedentes'), ('OUTRO', 'Outro')],
        default='OUTRO',
    )
    title = models.CharField(max_length=120)
    description = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=500)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['category', 'id']
