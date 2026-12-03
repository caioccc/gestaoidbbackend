"""Biblioteca de mídias da igreja.

Guarda uploads feitos diretamente na biblioteca. As demais mídias da igreja
(logos, branding de folders, molduras de certificados, comprovantes etc.) são
agregadas em tempo de leitura pela camada de serviços, sem duplicar registros.
"""
from django.conf import settings
from django.db import models

from core.storage import church_upload_to, media_storage


class MediaAsset(models.Model):
    """Arquivo enviado pela própria biblioteca de mídias."""

    class Kind(models.TextChoices):
        IMAGE = 'IMAGE', 'Imagem'
        FILE = 'FILE', 'Arquivo'

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='media_assets',
        verbose_name='Igreja',
    )
    file = models.FileField(
        'Arquivo',
        storage=media_storage,
        upload_to=church_upload_to('media_library'),
        max_length=255,
    )
    original_name = models.CharField('Nome original', max_length=255, blank=True)
    mime_type = models.CharField('Tipo MIME', max_length=120, blank=True)
    size = models.PositiveBigIntegerField('Tamanho (bytes)', default=0)
    kind = models.CharField(
        'Categoria', max_length=10, choices=Kind.choices, default=Kind.FILE,
    )
    storage_name = models.CharField('Nome no storage', max_length=255, blank=True)
    url = models.TextField('URL', blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='media_assets_created',
        verbose_name='Enviado por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)

    class Meta:
        verbose_name = 'Mídia'
        verbose_name_plural = 'Mídias'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['church', 'created_at'],
                name='media_asset_church_created_idx',
            ),
        ]

    def __str__(self):
        return self.original_name or self.file.name or f'Mídia #{self.pk}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from accounts.services import cloudinary_url

        storage_name = self.file.name or ''
        url = cloudinary_url(self.file) or ''
        update_fields = []
        if storage_name and self.storage_name != storage_name:
            self.storage_name = storage_name
            update_fields.append('storage_name')
        if url and self.url != url:
            self.url = url
            update_fields.append('url')
        if update_fields:
            super().save(update_fields=update_fields)
