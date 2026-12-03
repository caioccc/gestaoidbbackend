"""Serializers do app boletim (Folder / Boletim)."""
import re
import uuid

from django.conf import settings
from rest_framework import serializers

from accounts.services import data_url_to_file
from media_library.services import media_reference_url, resolve_media_reference

from .models import FolderCulto, FolderCultoRow
from .services import default_qr_urls


DESIGN_FONT_KEYS = {'', 'sans', 'serif', 'mono', 'condensed'}
DESIGN_BLOCK_KEYS = {
    'mensagem_pastoral', 'avisos', 'aniversariantes', 'programacao', 'agenda',
}
HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


def _is_color(value) -> bool:
    return value in (None, '') or (
        isinstance(value, str) and HEX_COLOR_RE.fullmatch(value.strip()) is not None
    )


def _validate_color(value, field):
    if not _is_color(value):
        raise serializers.ValidationError({field: 'Cor inválida. Use #RRGGBB.'})
    return value or ''


def _validate_font(value, field):
    if value is None:
        return ''
    if value not in DESIGN_FONT_KEYS:
        raise serializers.ValidationError({field: 'Fonte inválida.'})
    return value


def _validate_number(value, field, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise serializers.ValidationError({field: 'Valor numérico inválido.'})
    if value < minimum or value > maximum:
        raise serializers.ValidationError({
            field: f'Valor deve estar entre {minimum} e {maximum}.',
        })
    return value


def _normalize_text_style(raw, *, minimum, maximum, default=None):
    if raw is None:
        return dict(default or {})
    if not isinstance(raw, dict):
        raise serializers.ValidationError('Estilo de texto inválido.')
    out = dict(default or {})
    if 'font' in raw:
        out['font'] = _validate_font(raw.get('font'), 'font')
    if 'size' in raw:
        out['size'] = _validate_number(raw.get('size'), 'size', minimum, maximum)
    if 'color' in raw:
        out['color'] = _validate_color(raw.get('color'), 'color')
    return out


def _normalize_background(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise serializers.ValidationError('Fundo inválido.')
    out = {}
    if 'enabled' in raw:
        out['enabled'] = bool(raw.get('enabled'))
    if 'color' in raw:
        out['color'] = _validate_color(raw.get('color'), 'color')
    if 'imageEnabled' in raw:
        out['imageEnabled'] = bool(raw.get('imageEnabled'))
    if 'transparency' in raw:
        out['transparency'] = _validate_number(
            raw.get('transparency'), 'transparency', 0, 100,
        )
    elif 'opacity' in raw:
        out['transparency'] = 100 - _validate_number(
            raw.get('opacity'), 'opacity', 0, 100,
        )
    if 'grayscale' in raw:
        out['grayscale'] = bool(raw.get('grayscale'))
    return out


def _normalize_cover(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise serializers.ValidationError('Design da capa inválido.')
    out = {}
    for key in ('showHeader', 'showFooter', 'showLogo'):
        if key in raw:
            out[key] = bool(raw.get(key))
    for key in (
        'logoX', 'logoY', 'titleX', 'titleY', 'subtitleX', 'subtitleY',
    ):
        if key in raw:
            out[key] = _validate_number(raw.get(key), key, 0, 100)
    if 'logoWidth' in raw:
        out['logoWidth'] = _validate_number(raw.get('logoWidth'), 'logoWidth', 10, 100)
    if 'titleWidth' in raw:
        out['titleWidth'] = _validate_number(raw.get('titleWidth'), 'titleWidth', 10, 100)
    if 'subtitleWidth' in raw:
        out['subtitleWidth'] = _validate_number(
            raw.get('subtitleWidth'), 'subtitleWidth', 10, 100,
        )
    if 'background' in raw:
        out['background'] = _normalize_background(raw.get('background'))
    if 'title' in raw:
        out['title'] = _normalize_text_style(
            raw.get('title'), minimum=16, maximum=48,
        )
    if 'subtitle' in raw:
        out['subtitle'] = _normalize_text_style(
            raw.get('subtitle'), minimum=8, maximum=24,
        )
    return out


def _normalize_page(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise serializers.ValidationError('Design das folhas inválido.')
    out = {}
    if 'background' in raw:
        out['background'] = _normalize_background(raw.get('background'))
    return out


def _normalize_block_styles(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise serializers.ValidationError('Estilos dos blocos inválidos.')
    out = {}
    for key, value in raw.items():
        if key not in DESIGN_BLOCK_KEYS:
            raise serializers.ValidationError({
                'blockStyles': f'Bloco inválido: {key}.',
            })
        out[key] = _normalize_text_style(value, minimum=8, maximum=24)
    return out


def normalize_design(raw):
    if raw in (None, ''):
        return {}
    if not isinstance(raw, dict):
        raise serializers.ValidationError('Design inválido.')
    out = {}
    if 'classicCover' in raw:
        out['classicCover'] = _normalize_cover(raw.get('classicCover'))
    if 'page' in raw:
        out['page'] = _normalize_page(raw.get('page'))
    if 'blockStyles' in raw:
        out['blockStyles'] = _normalize_block_styles(raw.get('blockStyles'))
    return out


class FolderImageField(serializers.Field):
    """Imagem do folder: aceita data URL e devolve a URL salva.

    Reenviar a URL atual é ignorado para que um PUT com a resposta completa do
    GET não apague/substitua a imagem existente.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault('required', False)
        kwargs.setdefault('allow_null', True)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if data in (None, '', False):
            return None
        instance = getattr(self.parent, 'instance', None)
        current = media_reference_url(
            getattr(instance, self.field_name, None) if instance else None
        )
        if isinstance(data, str) and current and data == current:
            raise serializers.SkipField()
        if not isinstance(data, str):
            raise serializers.ValidationError('Envie uma imagem válida.')
        if data.startswith(('http://', 'https://', '/')):
            request = self.parent.context.get('request') if self.parent else None
            church = getattr(getattr(request, 'user', None), 'church', None)
            storage_name = resolve_media_reference(church, data)
            if not storage_name:
                raise serializers.ValidationError(
                    'Mídia não encontrada na biblioteca da igreja.'
                )
            return storage_name
        mime_type = data.partition(';')[0]
        if mime_type.startswith('data:'):
            mime_type = mime_type[5:]
        if mime_type not in {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}:
            raise serializers.ValidationError(
                'Formato inválido. Use uma imagem JPEG, PNG, WebP ou GIF.',
            )
        extension = {
            'image/jpeg': 'jpg',
            'image/png': 'png',
            'image/webp': 'webp',
            'image/gif': 'gif',
        }[mime_type]
        uploaded = data_url_to_file(
            data, f'{self.field_name}_{uuid.uuid4().hex}.{extension}',
        )
        if uploaded is None or uploaded.content_type != mime_type:
            raise serializers.ValidationError('Imagem inválida.')
        return uploaded

    def to_representation(self, value):
        return media_reference_url(value)


class FolderCultoRowSerializer(serializers.ModelSerializer):
    """Linha do agenda de cultos do folder."""

    service_type_display = serializers.CharField(
        source='get_service_type_display', read_only=True,
    )

    class Meta:
        model = FolderCultoRow
        fields = [
            'id', 'service_type', 'service_type_display', 'date',
            'start_time', 'end_time', 'title', 'preacher', 'sort_order',
        ]


class FolderCultoSerializer(serializers.ModelSerializer):
    """Folder com linhas de agenda, QR, aniversariantes e link público."""

    tipo_display = serializers.CharField(source='get_tipo_display', read_only=True)
    cover_template_display = serializers.CharField(
        source='get_cover_template_display', read_only=True,
    )
    service_type_display = serializers.CharField(
        source='get_service_type_display', read_only=True, default='',
    )
    rows = FolderCultoRowSerializer(many=True, required=False)
    cover_logo = FolderImageField()
    cover_bg_image = FolderImageField()
    page_bg_image = FolderImageField()
    created_by_name = serializers.CharField(
        source='created_by.name', read_only=True, default='',
    )
    updated_by_name = serializers.CharField(
        source='updated_by.name', read_only=True, default='',
    )
    public_url = serializers.SerializerMethodField()
    default_qr = serializers.SerializerMethodField()

    class Meta:
        model = FolderCulto
        fields = [
            'id', 'church', 'tipo', 'tipo_display', 'title', 'subtitle',
            'service_type', 'service_type_display',
            'cover_template', 'cover_template_display', 'theme_color',
            'background_color', 'cover_font', 'cover_show_time', 'cover_time',
            'design', 'cover_logo', 'cover_bg_image', 'page_bg_image',
            'mensagem_pastoral', 'article_title', 'versiculo',
            'reference_start', 'reference_end',
            'programacao', 'anuncios', 'aniversariantes', 'qr', 'social',
            'blocks', 'block_order', 'rows',
            'public_hash', 'public_url', 'default_qr',
            'created_by', 'created_by_name', 'updated_by',
            'updated_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_by', 'updated_by', 'public_hash']

    def get_public_url(self, obj):
        if not obj.public_hash:
            return ''
        return f'{settings.FRONTEND_URL}/folder/{obj.public_hash}'

    def get_default_qr(self, obj):
        return default_qr_urls(obj.church)

    def validate_design(self, value):
        return normalize_design(value)

    def validate(self, attrs):
        start = attrs.get('reference_start') or getattr(self.instance, 'reference_start', None)
        end = attrs.get('reference_end') or getattr(self.instance, 'reference_end', None)
        if start and end and end < start:
            raise serializers.ValidationError({
                'reference_end': 'O fim do per��odo deve ser igual ou posterior ao in��cio.',
            })

        cover_time = attrs.get('cover_time')
        if cover_time is not None:
            value = str(cover_time).strip()
            if value:
                import re
                if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
                    raise serializers.ValidationError({
                        'cover_time': 'Horário da capa inválido. Use HH:MM.',
                    })
                attrs['cover_time'] = value
            else:
                attrs['cover_time'] = ''

        request = self.context.get('request')
        church = request.user.church if request and request.user else None
        tipo = attrs.get('tipo') or getattr(self.instance, 'tipo', None)
        if church is not None and start is not None and tipo:
            qs = FolderCulto.objects.filter(
                church=church, tipo=tipo, reference_start=start,
            )
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({
                    'reference_start': (
                        f'Já existe um folder {tipo} para este período.'
                    ),
                })
        return attrs

    def _set_rows(self, folder, rows_data):
        allowed = {
            'service_type', 'date', 'start_time', 'end_time',
            'title', 'preacher', 'sort_order',
        }
        for index, row in enumerate(rows_data):
            payload = {k: v for k, v in row.items() if k in allowed and v is not None}
            payload.setdefault('sort_order', index)
            folder.rows.create(**payload)

    def create(self, validated_data):
        rows_data = validated_data.pop('rows', [])
        if not validated_data.get('qr'):
            validated_data.pop('qr', None)
            validated_data['qr'] = default_qr_urls(
                self.context['request'].user.church
            )
        folder = FolderCulto.objects.create(**validated_data)
        self._set_rows(folder, rows_data)
        return folder

    def update(self, instance, validated_data):
        rows_data = validated_data.pop('rows', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if rows_data is not None:
            instance.rows.all().delete()
            self._set_rows(instance, rows_data)
        return instance