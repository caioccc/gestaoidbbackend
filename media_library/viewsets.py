"""Endpoints da biblioteca de mídias."""
from rest_framework import status, viewsets
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from accounts.permissions import IsChurchRole

from .models import MediaAsset
from .serializers import MediaAssetUploadSerializer, asset_to_item
from .services import (
    SOURCE_LABELS,
    collect_church_media,
    media_is_referenced_by_folder,
)


class MediaPagination(PageNumberPagination):
    page_size = 24
    page_size_query_param = 'page_size'
    max_page_size = 100


class MediaInUse(ValidationError):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Esta mídia está em uso por um folder e não pode ser excluída.'
    default_code = 'media_in_use'


class MediaAssetViewSet(viewsets.ModelViewSet):
    """Lista, envia e exclui mídias da igreja ativa.

    Filtros de listagem:
    - `?search=<texto>` (nome/origem);
    - `?kind=IMAGE|FILE`;
    - `?source=library|church|certificate|material|folder|music|finance`;
    - `?ordering=name|-name|created_at|-created_at|size|-size`;
    - `?paginate=1` (+ `page`, `page_size`) para resposta paginada.
    """

    serializer_class = MediaAssetUploadSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        church = getattr(self.request.user, 'church', None)
        if church is None:
            return MediaAsset.objects.none()
        return MediaAsset.objects.filter(church=church).select_related('created_by')

    def get_object(self):
        pk = str(self.kwargs.get('pk') or '')
        if not pk.isdigit():
            raise NotFound('Mídia não encontrada.')
        obj = self.get_queryset().filter(pk=pk).first()
        if obj is None:
            raise NotFound('Mídia não encontrada.')
        self.check_object_permissions(self.request, obj)
        return obj

    def list(self, request, *args, **kwargs):
        church = getattr(request.user, 'church', None)
        params = request.query_params
        items = collect_church_media(
            church,
            search=(params.get('search') or '').strip(),
            kind=(params.get('kind') or '').strip(),
            source=(params.get('source') or '').strip(),
            ordering=(params.get('ordering') or '-created_at').strip(),
        )
        if params.get('paginate') == '1':
            paginator = MediaPagination()
            page = paginator.paginate_queryset(items, request, view=self)
            response = paginator.get_paginated_response(page)
            response.data['sources'] = SOURCE_LABELS
            return response
        return Response({'results': items, 'sources': SOURCE_LABELS})

    def create(self, request, *args, **kwargs):
        church = getattr(request.user, 'church', None)
        if church is None:
            raise ValidationError({'church': 'Usuário sem igreja ativa.'})
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        asset = serializer.save(church=church, created_by=request.user)
        return Response(asset_to_item(asset), status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        asset = self.get_object()
        storage_name = asset.storage_name or asset.file.name
        if media_is_referenced_by_folder(asset.church, storage_name):
            raise MediaInUse()
        stored_file = asset.file
        try:
            stored_file.delete(save=False)
        except Exception:  # noqa: BLE001 - remoção remota best-effort
            pass
        asset.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
