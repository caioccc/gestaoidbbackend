import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

ROLE_CHOICES = [
    ('MEMBRO', 'Membro / Discipulador'),
    ('PASTOR', 'Pastor(a)'),
    ('SECRETARIA', 'Secretário(a)'),
    ('TESOUREIRO', 'Tesoureiro(a)'),
    ('INTERCESSAO', 'Intercessão & Visitação'),
    ('LOUVOR', 'Líder de Louvor & Música'),
    ('MUSICO', 'Músico / Voluntário'),
    ('PROFESSOR_EBD', 'Professor(a) de EBD'),
    ('ADMIN_TECNICO', 'Administrador(a) Técnico(a)'),
]


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0056_alter_churchmembership_role'),
    ]

    operations = [
        migrations.CreateModel(
            name='AuditEvent',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID',
                    ),
                ),
                (
                    'created_at',
                    models.DateTimeField(
                        auto_now_add=True,
                        db_index=True,
                        verbose_name='Criado em',
                    ),
                ),
                (
                    'actor_ref',
                    models.PositiveBigIntegerField(
                        blank=True,
                        null=True,
                        verbose_name='ID do ator (snapshot)',
                    ),
                ),
                (
                    'actor_role',
                    models.CharField(
                        blank=True,
                        choices=ROLE_CHOICES,
                        default='',
                        max_length=20,
                        verbose_name='Papel do ator',
                    ),
                ),
                (
                    'church_ref',
                    models.PositiveBigIntegerField(
                        blank=True,
                        null=True,
                        verbose_name='ID da igreja (snapshot)',
                    ),
                ),
                (
                    'action',
                    models.CharField(
                        choices=[
                            ('USER_CREATED', 'Usuário criado'),
                            ('USER_ROLE_CHANGED', 'Papel alterado'),
                            ('USER_REMOVED', 'Vínculo removido'),
                            ('USER_PASSWORD_RESET', 'Senha redefinida'),
                            ('USER_MANAGEMENT_DENIED', 'Gestão negada'),
                            ('ACTION_PERFORMED', 'Ação realizada'),
                            ('SENSITIVE_READ', 'Leitura sensível'),
                        ],
                        max_length=40,
                        verbose_name='Ação',
                    ),
                ),
                (
                    'result',
                    models.CharField(
                        choices=[
                            ('SUCCESS', 'Sucesso'),
                            ('DENIED', 'Negado'),
                            ('ERROR', 'Erro'),
                        ],
                        max_length=10,
                        verbose_name='Resultado',
                    ),
                ),
                (
                    'entity_type',
                    models.CharField(
                        blank=True,
                        choices=[
                            ('USER', 'Usuário'),
                            ('MEMBERSHIP', 'Vínculo'),
                            ('CHURCH', 'Igreja'),
                            ('NONE', 'Nenhum'),
                        ],
                        default='NONE',
                        max_length=20,
                        verbose_name='Tipo do alvo',
                    ),
                ),
                (
                    'entity_id',
                    models.PositiveBigIntegerField(
                        blank=True,
                        null=True,
                        verbose_name='ID do alvo',
                    ),
                ),
                (
                    'role_before',
                    models.CharField(
                        blank=True,
                        choices=ROLE_CHOICES,
                        default='',
                        max_length=20,
                        verbose_name='Papel anterior',
                    ),
                ),
                (
                    'role_after',
                    models.CharField(
                        blank=True,
                        choices=ROLE_CHOICES,
                        default='',
                        max_length=20,
                        verbose_name='Papel resultante',
                    ),
                ),
                (
                    'requested_role',
                    models.CharField(
                        blank=True,
                        choices=ROLE_CHOICES,
                        default='',
                        max_length=20,
                        verbose_name='Papel solicitado',
                    ),
                ),
                (
                    'method',
                    models.CharField(
                        blank=True,
                        default='',
                        max_length=10,
                        verbose_name='Método HTTP',
                    ),
                ),
                (
                    'route',
                    models.CharField(
                        blank=True,
                        default='',
                        max_length=255,
                        verbose_name='Rota',
                    ),
                ),
                (
                    'status_code',
                    models.PositiveSmallIntegerField(
                        blank=True,
                        null=True,
                        verbose_name='Status HTTP',
                    ),
                ),
                (
                    'metadata',
                    models.JSONField(
                        blank=True,
                        default=dict,
                        verbose_name='Metadados',
                    ),
                ),
                (
                    'request_id',
                    models.CharField(
                        blank=True,
                        db_index=True,
                        default='',
                        max_length=64,
                        verbose_name='Request ID',
                    ),
                ),
                (
                    'trace_id',
                    models.CharField(
                        blank=True,
                        db_index=True,
                        default='',
                        max_length=32,
                        verbose_name='Trace ID',
                    ),
                ),
                (
                    'span_id',
                    models.CharField(
                        blank=True,
                        default='',
                        max_length=16,
                        verbose_name='Span ID',
                    ),
                ),
                (
                    'ip_address',
                    models.GenericIPAddressField(
                        blank=True,
                        null=True,
                        verbose_name='Endereço IP',
                    ),
                ),
                (
                    'user_agent',
                    models.CharField(
                        blank=True,
                        default='',
                        max_length=255,
                        verbose_name='User-Agent',
                    ),
                ),
                (
                    'actor',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='audit_events',
                        to=settings.AUTH_USER_MODEL,
                        verbose_name='Ator',
                    ),
                ),
                (
                    'church',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='audit_events',
                        to='accounts.church',
                        verbose_name='Igreja',
                    ),
                ),
            ],
            options={
                'verbose_name': 'Evento de Auditoria',
                'verbose_name_plural': 'Eventos de Auditoria',
                'ordering': ['-created_at', '-id'],
                'indexes': [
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
                ],
            },
        ),
    ]
