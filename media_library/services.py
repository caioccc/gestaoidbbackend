"""Agregação e resolução de mídias da igreja.

A biblioteca administrativa combina dois grupos:

- uploads feitos diretamente em `MediaAsset` (podem ser excluídos);
- mídias não sensíveis já existentes em outros modelos (somente leitura).

Ficam fora da biblioteca, por privacidade: fotos e documentos de membros,
atas, assinaturas/fotos de validação e PDFs gerados.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime
from pathlib import PurePosixPath
from urllib.parse import quote, unquote

from django.db.models import Q
from django.utils import timezone

from accounts.services import cloudinary_url

from .models import MediaAsset

IMAGE_EXTENSIONS = {
    '.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.svg', '.avif',
}

PUBLIC_MEDIA_URL_PREFIX = '/logos/'
PUBLIC_MEDIA_REFERENCE_PREFIX = 'public:'

SOURCE_LIBRARY = 'library'
SOURCE_LABELS = {
    SOURCE_LIBRARY: 'Biblioteca',
    'church': 'Igreja',
    'certificate': 'Certificados',
    'material': 'Materiais',
    'folder': 'Folders',
    'music': 'Música',
    'finance': 'Financeiro',
}


def _safe_public_name(value: str) -> str | None:
    name = unquote((value or '').strip())
    if not name or name in {'.', '..'}:
        return None
    if '/' in name or '\\' in name or '\x00' in name:
        return None
    extension = PurePosixPath(name).suffix.lower()
    if extension not in IMAGE_EXTENSIONS:
        return None
    return name


def public_media_reference(url: str) -> str | None:
    """Converte `/logos/arquivo.png` em uma referência persistível."""
    if not isinstance(url, str):
        return None
    path = url.strip()
    if not path.startswith(PUBLIC_MEDIA_URL_PREFIX):
        return None
    name = _safe_public_name(path[len(PUBLIC_MEDIA_URL_PREFIX):])
    if not name:
        return None
    return f'{PUBLIC_MEDIA_REFERENCE_PREFIX}{PUBLIC_MEDIA_URL_PREFIX}{name}'


def public_media_reference_url(value) -> str | None:
    """Resolve uma referência `public:/logos/...` para a URL pública."""
    name = getattr(value, 'name', '') or ''
    if not isinstance(name, str) or not name.startswith(PUBLIC_MEDIA_REFERENCE_PREFIX):
        return None
    path = name[len(PUBLIC_MEDIA_REFERENCE_PREFIX):]
    if not path.startswith(PUBLIC_MEDIA_URL_PREFIX):
        return None
    safe_name = _safe_public_name(path[len(PUBLIC_MEDIA_URL_PREFIX):])
    if not safe_name:
        return None
    return f'{PUBLIC_MEDIA_URL_PREFIX}{quote(safe_name)}'


def media_reference_url(value) -> str | None:
    """URL de um campo de mídia, incluindo logos públicos."""
    public_url = public_media_reference_url(value)
    if public_url:
        return public_url
    return cloudinary_url(value)


def kind_for(name: str, mime_type: str = '') -> str:
    """Classifica um arquivo como imagem ou arquivo genérico."""
    if (mime_type or '').lower().startswith('image/'):
        return MediaAsset.Kind.IMAGE
    extension = PurePosixPath(str(name or '').replace('\\', '/')).suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        return MediaAsset.Kind.IMAGE
    return MediaAsset.Kind.FILE


def _basename(name: str) -> str:
    cleaned = str(name or '').replace('\\', '/')
    return PurePosixPath(cleaned).name


def _iso(value):
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            value = timezone.make_aware(value, timezone.utc)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _aggregated_id(url: str) -> str:
    digest = hashlib.sha1(url.encode('utf-8')).hexdigest()[:16]
    return f'agg-{digest}'


def _label_with_file(label: str, stored_name: str) -> str:
    filename = _basename(stored_name)
    if not filename:
        return label
    return f'{label} · {filename}'


class _Collector:
    def __init__(self):
        self.items: list[dict] = []
        self._seen: set[str] = set()

    def add_field(
        self,
        *,
        obj,
        field_name: str,
        source: str,
        name: str,
        created_at=None,
    ):
        field = getattr(obj, field_name, None)
        if not field:
            return
        stored_name = getattr(field, 'name', '') or ''
        if not stored_name:
            return
        try:
            url = media_reference_url(field)
        except Exception:  # noqa: BLE001 - storage indisponível não quebra a lista
            url = None
        if not url:
            return
        self._add(
            item_id=_aggregated_id(url),
            name=_label_with_file(name, stored_name),
            url=url,
            stored_name=stored_name,
            source=source,
            created_at=created_at if created_at is not None else getattr(
                obj, 'created_at', None,
            ),
        )

    def add_asset(self, asset: MediaAsset):
        url = asset.url or cloudinary_url(asset.file)
        if not url:
            return
        stored_name = asset.storage_name or asset.file.name
        self._add(
            item_id=f'asset-{asset.pk}',
            name=asset.original_name or _basename(stored_name) or 'Mídia',
            url=url,
            stored_name=stored_name,
            source=SOURCE_LIBRARY,
            created_at=asset.created_at,
            kind=asset.kind,
            mime_type=asset.mime_type,
            size=asset.size,
            can_delete=True,
            is_library=True,
            created_by_name=getattr(asset.created_by, 'name', '') or '',
        )

    def _add(
        self,
        *,
        item_id: str,
        name: str,
        url: str,
        stored_name: str,
        source: str,
        created_at=None,
        kind: str | None = None,
        mime_type: str = '',
        size=None,
        can_delete: bool = False,
        is_library: bool = False,
        created_by_name: str = '',
    ):
        normalized_url = (url or '').strip()
        if not normalized_url or normalized_url in self._seen:
            return
        self._seen.add(normalized_url)
        self.items.append(
            {
                'id': item_id,
                'name': name,
                'url': normalized_url,
                'kind': kind or kind_for(stored_name or normalized_url, mime_type),
                'mime_type': mime_type or '',
                'size': size,
                'source': source,
                'source_label': SOURCE_LABELS.get(source, source),
                'created_at': _iso(created_at),
                'can_delete': can_delete,
                'is_library': is_library,
                'created_by_name': created_by_name,
                '_storage_name': stored_name,
            }
        )


def _build_items(church) -> list[dict]:
    """Monta a lista bruta (com metadados internos) para a igreja."""
    if church is None:
        return []

    from accounts.models import CertificateTemplate, Church, MaterialItem
    from boletim.models import FolderCulto
    from finance.models import FinancialEntry, FinancialExit
    from music.models import Band

    church_id = church.pk
    collector = _Collector()

    for asset in MediaAsset.objects.filter(church_id=church_id).select_related(
        'created_by',
    ):
        collector.add_asset(asset)

    church_obj = Church.objects.filter(pk=church_id).first()
    if church_obj is not None:
        collector.add_field(
            obj=church_obj,
            field_name='logo',
            source='church',
            name=f'Logo da igreja — {church_obj.name}',
            created_at=getattr(church_obj, 'created_at', None),
        )

    for template in CertificateTemplate.objects.filter(church_id=church_id):
        collector.add_field(
            obj=template,
            field_name='background_image',
            source='certificate',
            name=f'Moldura do certificado — {template.name}',
        )
        collector.add_field(
            obj=template,
            field_name='base_pdf',
            source='certificate',
            name=f'PDF base do certificado — {template.name}',
        )

    for item in MaterialItem.objects.filter(church_id=church_id):
        collector.add_field(
            obj=item,
            field_name='photo',
            source='material',
            name=f'Foto do material — {item.name}',
        )
        collector.add_field(
            obj=item,
            field_name='manual',
            source='material',
            name=f'Manual do material — {item.name}',
        )

    for folder in FolderCulto.objects.filter(church_id=church_id):
        collector.add_field(
            obj=folder,
            field_name='cover_logo',
            source='folder',
            name=f'Logo do folder — {folder.title}',
        )
        collector.add_field(
            obj=folder,
            field_name='cover_bg_image',
            source='folder',
            name=f'Fundo da capa do folder — {folder.title}',
        )
        collector.add_field(
            obj=folder,
            field_name='page_bg_image',
            source='folder',
            name=f'Fundo das folhas do folder — {folder.title}',
        )

    for band in Band.objects.filter(church_id=church_id):
        collector.add_field(
            obj=band,
            field_name='photo',
            source='music',
            name=f'Foto da banda — {band.name}',
        )

    for entry in FinancialEntry.objects.filter(church_id=church_id):
        collector.add_field(
            obj=entry,
            field_name='receipt',
            source='finance',
            name=f'Comprovante de entrada — {entry.date:%d/%m/%Y}',
        )

    for exit_ in FinancialExit.objects.filter(church_id=church_id):
        collector.add_field(
            obj=exit_,
            field_name='receipt',
            source='finance',
            name=f'Comprovante de saída — {exit_.date:%d/%m/%Y}',
        )

    return collector.items


def _sort_items(items: list[dict], ordering: str) -> list[dict]:
    ordering = (ordering or '-created_at').strip()
    field = ordering.lstrip('-')
    if field not in {'name', 'created_at', 'size', 'kind', 'source'}:
        field = 'created_at'
        ordering = '-created_at'
    reverse = ordering.startswith('-')

    def key(item):
        value = item.get(field)
        if isinstance(value, str):
            return value.casefold()
        return value

    present = [item for item in items if item.get(field) not in (None, '')]
    missing = [item for item in items if item.get(field) in (None, '')]
    present.sort(key=key, reverse=reverse)
    return present + missing


def collect_church_media(
    church,
    *,
    search: str = '',
    kind: str = '',
    source: str = '',
    ordering: str = '-created_at',
) -> list[dict]:
    """Lista pública (serializável) das mídias de uma igreja."""
    items = _build_items(church)

    needle = (search or '').strip().casefold()
    if needle:
        items = [
            item for item in items
            if needle in item['name'].casefold()
            or needle in item['source_label'].casefold()
        ]

    kind = (kind or '').strip().upper()
    if kind in dict(MediaAsset.Kind.choices):
        items = [item for item in items if item['kind'] == kind]

    source = (source or '').strip()
    if source:
        items = [item for item in items if item['source'] == source]

    items = _sort_items(items, ordering)
    for item in items:
        item.pop('_storage_name', None)
    return items


def resolve_media_reference(church, url: str) -> str | None:
    """Resolve uma URL de mídia da igreja para o nome armazenado no storage.

    Usado pelo Folder para referenciar a mídia existente sem reenviar/duplicar
    o arquivo no Cloudinary.
    """
    if church is None or not isinstance(url, str):
        return None
    normalized = url.strip()
    if not normalized or normalized.startswith('data:'):
        return None

    public_reference = public_media_reference(normalized)
    if public_reference:
        return public_reference

    asset = (
        MediaAsset.objects
        .filter(church=church, url=normalized)
        .only('storage_name', 'file')
        .first()
    )
    if asset is not None:
        return asset.storage_name or asset.file.name or None

    for item in _build_items(church):
        if item['url'] == normalized:
            return item.get('_storage_name') or None
    return None


def media_is_referenced_by_folder(church, storage_name: str) -> bool:
    """True se algum folder da igreja referencia o arquivo informado."""
    if church is None or not storage_name:
        return False
    from boletim.models import FolderCulto

    return FolderCulto.objects.filter(church=church).filter(
        Q(cover_logo=storage_name)
        | Q(cover_bg_image=storage_name)
        | Q(page_bg_image=storage_name)
    ).exists()
