# US8 (2026-12-27, T211): ciência de pendências conhecidas.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('scheduling', '0015_remove_legacy_coverage_and_unused_fields'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PendingAcknowledgment',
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
                    'acknowledged_at',
                    models.DateTimeField(
                        default=django.utils.timezone.now,
                        verbose_name='Registrada em',
                    ),
                ),
                (
                    'reason_category',
                    models.CharField(
                        blank=True,
                        choices=[
                            ('NO_SUBSTITUTE', 'Sem substituto'),
                            ('TEAM_REORGANIZED', 'Equipe reorganizada'),
                        ],
                        default='',
                        max_length=30,
                        verbose_name='Motivo por categoria',
                    ),
                ),
                (
                    'state_fingerprint',
                    models.CharField(
                        blank=True,
                        default='',
                        max_length=128,
                        verbose_name='Assinatura do estado pendente',
                    ),
                ),
                (
                    'active',
                    models.BooleanField(default=True, verbose_name='Ativa'),
                ),
                (
                    'invalidated_at',
                    models.DateTimeField(
                        blank=True, null=True, verbose_name='Invalidada em',
                    ),
                ),
                (
                    'invalidated_reason',
                    models.CharField(
                        blank=True,
                        default='',
                        max_length=40,
                        verbose_name='Motivo da invalidação',
                    ),
                ),
                (
                    'undone_at',
                    models.DateTimeField(
                        blank=True, null=True, verbose_name='Desfeita em',
                    ),
                ),
                (
                    'created_at',
                    models.DateTimeField(
                        auto_now_add=True, verbose_name='Criada em',
                    ),
                ),
                (
                    'updated_at',
                    models.DateTimeField(
                        auto_now=True, verbose_name='Atualizada em',
                    ),
                ),
                (
                    'acknowledged_by',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='scheduling_pending_acknowledgments',
                        to=settings.AUTH_USER_MODEL,
                        verbose_name='Registrada por',
                    ),
                ),
                (
                    'activity',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='pending_acknowledgments',
                        to='scheduling.activity',
                        verbose_name='Atividade',
                    ),
                ),
                (
                    'church',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='scheduling_pending_acknowledgments',
                        to='accounts.church',
                        verbose_name='Igreja',
                    ),
                ),
                (
                    'invalidated_by',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='scheduling_pending_invalidated',
                        to=settings.AUTH_USER_MODEL,
                        verbose_name='Invalidada por',
                    ),
                ),
                (
                    'scope_department',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='pending_acknowledgments',
                        to='scheduling.department',
                        verbose_name='Departamento do escopo',
                    ),
                ),
                (
                    'undone_by',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='scheduling_pending_undone',
                        to=settings.AUTH_USER_MODEL,
                        verbose_name='Desfeita por',
                    ),
                ),
            ],
            options={
                'verbose_name': 'Ciência de Pendência Conhecida',
                'verbose_name_plural': 'Ciências de Pendências Conhecidas',
                'ordering': ['-acknowledged_at', '-id'],
            },
        ),
        migrations.AddIndex(
            model_name='pendingacknowledgment',
            index=models.Index(
                fields=['activity', 'active'],
                name='sched_pending_ack_act_idx',
            ),
        ),
    ]
