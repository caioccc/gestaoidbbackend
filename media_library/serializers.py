"""Serializers da biblioteca de mídias."""
from pathlib import PurePosixPath

from rest_framework import serializers

from .models import MediaAsset
from .services import kind_for

MAX_UPLOAD_SIZE = 25 * 1024 * 1024

IMAGE_CONTENT_TYPES = {
    'image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/bmp',
    'image/avif',
}
FILE_CONTENT_TYPES = {
    'application/pdf',
    'application/msword',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.ms-excel',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'text/plain',
    'text/csv',
    'application/zip',
    'application/x-zip-compressed',
}
ALLOWED_CONTENT_TYPES = IMAGE_CONTENT_TYPES | FILE_CONTENT_TYPES

ALLOWED_EXTENSIONS = {
    '.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.txt', '.csv', '.zip',
}


def asset_to_item(asset: MediaAsset) -> dict:
    """Formato de item compartilhado entre upload e listagem."""
    return {
        'id': f'asset-{asset.pk}',
        'name': asset.original_name or PurePosixPath(asset.file.name).name or 'Mídia',
        'url': asset.url,
        'kind': asset.kind,
        'mime_type': asset.mime_type,
        'size': asset.size,
        'source': 'library',
        'source_label': 'Biblioteca',
        'created_at': asset.created_at.isoformat() if asset.created_at else None,
        'can_delete': True,
        'is_library': True,
        'created_by_name': getattr(asset.created_by, 'name', '') or '',
    }


class MediaAssetUploadSerializer(serializers.ModelSerializer):
    class Meta:
        model = MediaAsset
        fields = ['id', 'file']
        extra_kwargs = {'file': {'write_only': True}}

    def validate_file(self, value):
        size = getattr(value, 'size', 0) or 0
        if size > MAX_UPLOAD_SIZE:
            raise serializers.ValidationError(
                'Arquivo muito grande. O limite é 25 MB.'
            )
        content_type = (getattr(value, 'content_type', '') or '').lower()
        extension = PurePosixPath(str(value.name or '')).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise serializers.ValidationError(
                'Formato não permitido. Envie imagens, PDF, Office, TXT, CSV ou ZIP.'
            )
        if (
            content_type
            and content_type not in ALLOWED_CONTENT_TYPES
            and content_type != 'application/octet-stream'
        ):
            raise serializers.ValidationError('Tipo de arquivo não permitido.')
        return value

    def create(self, validated_data):
        uploaded = validated_data['file']
        church = validated_data.pop('church')
        created_by = validated_data.pop('created_by', None)
        original_name = PurePosixPath(str(uploaded.name or '')).name[:255]
        mime_type = (getattr(uploaded, 'content_type', '') or '')[:120]
        asset = MediaAsset(
            church=church,
            created_by=created_by,
            file=uploaded,
            original_name=original_name,
            mime_type=mime_type,
            size=getattr(uploaded, 'size', 0) or 0,
            kind=kind_for(original_name, mime_type),
        )
        asset.save()
        return asset
