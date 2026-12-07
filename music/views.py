import logging
import re

from django.db import models as django_models
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.contrib.auth import get_user_model
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsChurchRole
from .permissions import (
    IsSongBulkImporter,
    IsSongOwnerOrAdmin,
    IsSetlistOwnerOrPastor,
)

from .models import (
    Band,
    BandSetlist,
    BandSetlistItem,
    Ministry,
    MinistryRole,
    RosterAssignment,
    SetlistItem,
    Song,
    SongHighlight,
    VolunteerRoster,
    WorshipSetlist,
)
from .serializers import (
    BandSerializer,
    BandSetlistPayloadSerializer,
    BandSetlistSerializer,
    MinistryRoleSerializer,
    MinistrySerializer,
    RosterAssignmentSerializer,
    RosterCreatePayloadSerializer,
    RosterSerializer,
    SetlistCreateSerializer,
    SongHistorySerializer,
    SongListSerializer,
    SongPrefillSerializer,
    SongSerializer,
    WorshipSetlistSerializer,
    apply_visibility,
    band_stats_map,
    visible_songs,
)
from .services import chordify as chordify_service
from .services import exports as exports_service
from .services import youtube as youtube_service

logger = logging.getLogger(__name__)

MANAGER_ROLES = ('LOUVOR', 'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA')
VIEW_ROLES = ('MUSICO',) + MANAGER_ROLES

# Editar/excluir setlists: PASTOR, Admin Técnico local e ADMIN.
SETLIST_GOVERNANCE_ROLES = ('PASTOR', 'ADMIN_TECNICO')

# Ordenações aceitas no list de músicas (repertório). A "chave" é enviada
# via `?ordering=` pelo frontend; o valor é o alvo do `order_by`.
SONG_ORDERING_MAP = {
    'random': '?',
    'times_played': '-total_band_plays',
    '-times_played': 'total_band_plays',
    'band': 'band__name',
    '-band': '-band__name',
    'artist': 'artist',
    '-artist': '-artist',
    'title': 'title',
    '-title': '-title',
}

# "Adicionar Múltiplos": tetos por requisição. O modal acumula linhas de
# várias buscas, então um teto alto demais deixaria o envio único pesar
# (validação + insert) sem ganho prático — 50 itens por lote já é 5x a
# tela de resultados do YouTube (limite 30).
BULK_SONGS_MAX = 100
BULK_PREFILL_MAX = 50


class SongPagination(PageNumberPagination):
    """Paginação das músicas do repertório (?page & ?page_size)."""

    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


def _apply_month_filter(qs, query_params):
    month = query_params.get('month')
    if month and len(month) == 7:
        try:
            year, month_num = month.split('-')
            qs = qs.filter(date__year=int(year), date__month=int(month_num))
        except ValueError:
            pass
    return qs


class BandViewSet(viewsets.ModelViewSet):
    """Bandas fixas da igreja (Águia da Paz, Siloé, ...).

    Cada banda tem membros fixos e repertório próprio; as músicas podem ser
    filtradas por `?band=<id>` no endpoint de músicas.
    """

    serializer_class = BandSerializer
    permission_classes = [IsChurchRole(*MANAGER_ROLES)]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return Band.objects.none()
        return Band.objects.filter(church=church).annotate(
            song_count=django_models.Count('songs')
        )

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {'detail': 'Esta banda tem músicas vinculadas e não pode ser excluída.'},
                status=status.HTTP_400_BAD_REQUEST,
            )


class BandSetlistViewSet(viewsets.ModelViewSet):
    """Setlists das bandas (data, descrição, tema opcional e músicas do repertório).

    Leitura: MÚSICO+; escrita: gestores. No payload de escrita, `items` é uma
    lista de {song, order?, custom_key?, notes?}; a ordem usada é a posição
    quando `order` não vem informado.
    """

    pagination_class = None

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return BandSetlistPayloadSerializer
        return BandSetlistSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsChurchRole(*VIEW_ROLES)()]
        if self.action in ('create',):
            # Qualquer membro ativo pode criar a SUA setlist de banda
            # (quem cria vira `created_by`). Governança fica no objeto.
            return [IsSetlistOwnerOrPastor()]
        if self.action in ('update', 'partial_update', 'destroy'):
            # Ownership: o criador edita/exclui a sua; PASTOR/ADMIN
            # governa todas; demais perfis recebem HTTP 403.
            return [IsSetlistOwnerOrPastor()]
        return [IsChurchRole(*VIEW_ROLES)()]

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return BandSetlist.objects.none()
        qs = apply_visibility(
            BandSetlist.objects.filter(church=church),
            self.request.user,
            self.request.query_params.get('visibility'),
        ).prefetch_related('items__song', 'band')
        month = self.request.query_params.get('month')
        if month and len(month) == 7 and month[4] == '-':
            year, _, month_num = month.partition('-')
            qs = qs.filter(date__year=int(year), date__month=int(month_num))
        band_id = self.request.query_params.get('band')
        if band_id:
            qs = qs.filter(band_id=band_id)
        return qs.order_by('-date', 'created_at')

    def _save_items(self, setlist, items_data):
        BandSetlistItem.objects.bulk_create(
            BandSetlistItem(
                setlist=setlist, song_id=data.pop('song'), **data
            )
            for data in items_data
        )

    def create(self, request, *args, **kwargs):
        payload = BandSetlistPayloadSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        payload.is_valid(raise_exception=True)
        data = payload.validated_data.copy()
        items_data = data.pop('items', [])
        setlist = BandSetlist.objects.create(
            church=request.user.church, created_by=request.user, **data
        )
        self._save_items(setlist, items_data)
        return Response(
            BandSetlistSerializer(setlist, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, *args, **kwargs):
        setlist = self.get_object()
        context = self.get_serializer_context()
        context['setlist'] = setlist
        payload = BandSetlistPayloadSerializer(data=request.data, context=context)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data.copy()
        items_data = data.pop('items', None)
        for key, value in data.items():
            setattr(setlist, key, value)
        setlist.save()
        if items_data is not None:
            BandSetlistItem.objects.filter(setlist=setlist).delete()
            self._save_items(setlist, items_data)
        return Response(BandSetlistSerializer(setlist, context=context).data)


class MinistryViewSet(viewsets.ModelViewSet):
    serializer_class = MinistrySerializer
    permission_classes = [IsChurchRole(*MANAGER_ROLES)]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return Ministry.objects.none()
        return Ministry.objects.filter(church=church).prefetch_related('roles')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {'detail': 'Este ministério tem escalas vinculadas e não pode ser excluído.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    @action(detail=True, methods=['post'], url_path='roles')
    def add_role(self, request, pk=None):
        """Cria uma função (role) dentro do ministério."""
        ministry = self.get_object()
        name = (request.data.get('name') or '').strip()
        if not name:
            return Response({'name': 'Informe o nome da função.'}, status=400)
        role = MinistryRole.objects.create(ministry=ministry, name=name)
        return Response(MinistryRoleSerializer(role).data, status=201)

    @action(detail=True, methods=['delete'], url_path=r'roles/(?P<role_pk>[^/.]+)')
    def delete_role(self, request, pk=None, role_pk=None):
        """Remove uma função do ministério."""
        ministry = self.get_object()
        role = get_object_or_404(MinistryRole, pk=role_pk, ministry=ministry)
        role.delete()
        return Response(status=204)


class VolunteerRosterViewSet(viewsets.ModelViewSet):
    """Escalas de voluntários (legado, somente leitura).

    A edição foi movida para a Central de Escalas (`/api/schedules/`). Este
    endpoint permanece para consulta e exportação do histórico do Louvor.
    A gestão da setlist do culto continua disponível em `manage_setlist`.
    """

    pagination_class = None

    def _read_only(self, request, *args, **kwargs):
        return Response(
            {
                'detail': (
                    'As escalas do Louvor agora são somente leitura. '
                    'Use a Central de Escalas em /schedules.'
                ),
            },
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def create(self, request, *args, **kwargs):
        return self._read_only(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        return self._read_only(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        return self._read_only(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        return self._read_only(request, *args, **kwargs)

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return RosterCreatePayloadSerializer
        return RosterSerializer

    def get_permissions(self):
        if self.action in ('my_assignments', 'my_rosters'):
            return [IsChurchRole(*VIEW_ROLES)()]
        if self.action == 'manage_setlist':
            # Ownership: quem criou o roster governa a setlist do culto; a
            # sua; PASTOR/ADMIN governa todas. Demais perfis HTTP 403.
            return [IsSetlistOwnerOrPastor()]
        if self.action == 'create':
            # Criação aberta a qualquer membro com igreja ativa (a setlist
            # do culto vira "sua", com ownership no `created_by` do roster).
            return [IsChurchRole(*VIEW_ROLES)()]
        return [IsChurchRole(*MANAGER_ROLES)()]

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return VolunteerRoster.objects.none()
        qs = VolunteerRoster.objects.filter(church=church).prefetch_related(
            'assignments__ministry',
            'assignments__role',
            'assignments__user',
            'setlist__items__song',
        )
        month = self.request.query_params.get('month')
        if month and len(month) == 7:
            year, month_num = month.split('-')
            qs = qs.filter(date__year=int(year), date__month=int(month_num))
        return qs.order_by('date', 'time')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    @action(detail=False, methods=['get'])
    def my_rosters(self, request):
        """Lista de escalas do MÚSICO logado (somente as que tem atribuição)."""
        church = request.user.church
        if church is None:
            return Response([], status=200)
        qs = VolunteerRoster.objects.filter(
            church=church, assignments__user=request.user,
        ).prefetch_related(
            'assignments__ministry',
            'assignments__role',
            'assignments__user',
            'setlist__items__song',
        ).distinct()
        qs = _apply_month_filter(qs, request.query_params).order_by('date', 'time')
        serializer = RosterSerializer(qs, many=True, context=self.get_serializer_context())
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def volunteers(self, request):
        """Lista os usuários da igreja para seleção de voluntários (dados mínimos)."""
        church = request.user.church
        if church is None:
            return Response([], status=status.HTTP_200_OK)
        User = get_user_model()
        users = (
            User.objects.filter(church_memberships__church=church, is_active=True)
            .order_by('name', 'email')
            .values_list('id', 'name', 'email')
        )
        data = [
            {'id': uid, 'name': name or email, 'email': email}
            for uid, name, email in users
        ]
        return Response(data)

    @action(detail=True, methods=['get'])
    def export_text(self, request, pk=None):
        roster = self.get_object()
        return Response({'text': exports_service.format_roster_export(roster)})

    @action(detail=True, methods=['get'])
    def board(self, request, pk=None):
        roster = self.get_object()
        return Response(exports_service.build_roster_board(roster))

    @action(detail=True, methods=['get'])
    def my_assignments(self, request, pk=None):
        """Escalas do mês em que o MÚSICO está escalado (visão do voluntário)."""
        user = request.user
        roster = self.get_object()
        qs = roster.assignments.filter(user=user).select_related('ministry', 'role')
        rows = [
            {
                'assignment_id': a.id,
                'ministry': a.ministry.name,
                'ministry_color': a.ministry.color,
                'role': a.role.name,
                'status': a.status,
                'status_display': a.get_status_display(),
            }
            for a in qs
        ]
        return Response({'roster_id': roster.id, 'date': roster.date, 'rows': rows})

    @action(detail=True, methods=['post', 'put', 'delete'], url_path='setlist')
    def manage_setlist(self, request, pk=None):
        """Define/substitui a ordem das músicas de um culto.

        POST/PUT: corpo `{items: [{song, order?, custom_key?, notes?}]}`.
        DELETE: remove o setlist do culto.
        """
        roster = self.get_object()
        if request.method == 'DELETE':
            WorshipSetlist.objects.filter(roster=roster).delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        serializer = SetlistCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items_data = serializer.validated_data['items']

        setlist, _created = WorshipSetlist.objects.get_or_create(
            roster=roster, defaults={'created_by': request.user},
        )
        song_ids = [item['song'] for item in items_data]
        # O setlist do culto é um contêiner público (a escala é publicada e tem
        # link público), então ele segue a mesma regra das setlists de banda:
        # só entram músicas visíveis ao autor e nunca uma música privada.
        visible = {
            song.pk: song for song in
            visible_songs(request.user, church=request.user.church)
            .filter(pk__in=song_ids)
            .only('pk', 'is_private', 'title')
        }
        for item in items_data:
            if item['song'] not in visible:
                raise ValidationError(
                    {'items': f'Música {item["song"]} não pertence à sua igreja ou não está disponível.'}
                )
        private = [s for s in visible.values() if s.is_private]
        if private:
            raise ValidationError({
                'items': (
                    'Não é possível adicionar música privada ao setlist do culto: '
                    + ', '.join(song.title for song in private[:5])
                    + '.'
                )
            })

        with transaction.atomic():
            SetlistItem.objects.filter(setlist=setlist).delete()
            items = [
                SetlistItem(
                    setlist=setlist, song_id=item['song'],
                    order=item['order'], custom_key=item['custom_key'],
                    notes=item['notes'],
                )
                for item in items_data
            ]
            SetlistItem.objects.bulk_create(items)

        setlist.refresh_from_db()
        return Response(WorshipSetlistSerializer(setlist).data)


class RosterAssignmentViewSet(viewsets.ReadOnlyModelViewSet):
    """Atribuições das escalas legadas (somente leitura).

    A edição foi movida para a Central de Escalas (`/api/schedules/`).
    """

    serializer_class = RosterAssignmentSerializer
    permission_classes = [IsChurchRole(*MANAGER_ROLES)]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return RosterAssignment.objects.none()
        return RosterAssignment.objects.filter(
            roster__church=church,
        ).select_related('ministry', 'role', 'user')


class SongViewSet(viewsets.ModelViewSet):
    serializer_class = SongSerializer
    pagination_class = SongPagination

    def get_serializer_class(self):
        if self.action == 'list':
            return SongListSerializer
        return super().get_serializer_class()

    def get_permissions(self):
        if self.action in (
            'list', 'retrieve', 'history', 'check_youtube', 'reprocess',
            'highlight', 'highlights',
        ):
            return [IsChurchRole(*VIEW_ROLES)()]
        if self.action in ('bulk_create', 'check_youtube_bulk'):
            return [IsSongBulkImporter()]
        return [IsSongOwnerOrAdmin()]

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return Song.objects.none()
        today = timezone.localdate()
        qs = apply_visibility(
            Song.objects.filter(church=church), self.request.user,
            self.request.query_params.get('visibility'),
        ).select_related('band', 'created_by').annotate(
            # Mesmo recorte de `band_stats_map`: setlists visíveis apenas, senão
            # a contagem usada na ordenação revelaria setlists privados alheios.
            total_band_plays=django_models.Count(
                'band_setlist_items',
                filter=django_models.Q(
                    band_setlist_items__setlist__date__lte=today
                ) & (
                    django_models.Q(
                        band_setlist_items__setlist__is_private=False
                    )
                    | django_models.Q(
                        band_setlist_items__setlist__created_by=self.request.user
                    )
                ),
                distinct=True,
            ),
            is_highlighted=django_models.Exists(
                SongHighlight.objects.filter(
                    song=django_models.OuterRef('pk'),
                    user=self.request.user,
                )
            ),
        )
        if self.action == 'list':
            qs = qs.defer('chords', 'chords_json', 'lyrics')
            # `band=<id>` no list filtra a banda FIXA do repertório. Em actions
            # de detalhe (ex.: `history`) o mesmo param tem outro significado
            # (banda do setlist) e não pode esvaziar o `get_object()`.
            band = self.request.query_params.get('band')
            if band:
                qs = qs.filter(band_id=band)
        key = self.request.query_params.get('key')
        if key:
            qs = qs.filter(church_key__iexact=key)
        tag = self.request.query_params.get('tag')
        if tag:
            qs = qs.filter(tags__icontains=tag)
        search = self.request.query_params.get('q')
        if search:
            qs = qs.filter(
                django_models.Q(title__icontains=search)
                | django_models.Q(artist__icontains=search)
                | django_models.Q(tags__icontains=search)
            )
        ordering = self.request.query_params.get('ordering')
        if ordering == 'highlighted':
            return (
                qs.filter(highlights__user=self.request.user)
                .order_by('-highlights__created_at', 'title')
            )
        order_target = SONG_ORDERING_MAP.get(ordering, '?')
        return qs.order_by(order_target)

    def _attach_band_stats(self, songs):
        """Preenche `band_stats` de toda a página com UMA consulta agrupada
        (evita N+1 no list). Músicas privadas ficam sem contagem."""
        songs = list(songs)
        if not songs:
            return songs
        stats = band_stats_map(
            [song.pk for song in songs],
            timezone.localdate(),
            user=self.request.user,
            church=self.request.user.church,
        )
        for song in songs:
            song._band_stats_cache = [] if song.is_private else stats.get(song.pk, [])
        return songs

    def list(self, request, *args, **kwargs):
        """Lista leve; pagina quando o cliente envia `page` ou `page_size`."""
        queryset = self.filter_queryset(self.get_queryset())
        if request.query_params.get('page') or request.query_params.get('page_size'):
            page = self.paginate_queryset(queryset)
            page = self._attach_band_stats(page)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        rows = self._attach_band_stats(queryset)
        serializer = self.get_serializer(rows, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='highlights')
    def highlights(self, request):
        """Lista todas as músicas destacadas pelo usuário autenticado."""
        qs = (
            self.get_queryset()
            .filter(highlights__user=request.user)
            .order_by('-highlights__created_at', 'title')
        )
        rows = self._attach_band_stats(qs)
        serializer = SongListSerializer(
            rows, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    @action(detail=True, methods=['post', 'delete'], url_path='highlight')
    def highlight(self, request, pk=None):
        """Adiciona/remove a música dos destaques pessoais do usuário."""
        song = self.get_object()
        if request.method == 'DELETE':
            SongHighlight.objects.filter(user=request.user, song=song).delete()
            return Response({'is_highlighted': False})
        SongHighlight.objects.get_or_create(user=request.user, song=song)
        return Response({'is_highlighted': True})

    def perform_create(self, serializer):
        saved = serializer.save(
            church=self.request.user.church, created_by=self.request.user
        )
        logger.info(
            'Songs[create] música #%s "%s" (youtube_id=%s) salva com chord_status=%s%s',
            saved.pk,
            saved.title,
            saved.youtube_id or '-',
            saved.chord_status,
            ' | cifras fornecidas manualmente' if saved.chord_status == 'MANUAL' else '',
        )

    def perform_update(self, serializer):
        saved = serializer.save()
        logger.info(
            'Songs[update] música #%s "%s" atualizada (chord_status=%s retries=%d)',
            saved.pk,
            saved.title,
            saved.chord_status,
            saved.chord_retries,
        )

    @action(detail=True, methods=['post'], url_path='reprocess')
    def reprocess(self, request, pk=None):
        """Coloca a música de volta na fila do worker de extração de cifras.

        Qualquer perfil da igreja com acesso ao repertório pode reprocessar.
        Reseta status/erro/tentativas; o worker local (Docker, IP residencial)
        faz a coleta no Chordify em background.
        """
        song = self.get_object()
        song.chord_status = Song.ChordStatus.PENDING
        song.chord_error = ''
        song.chord_retries = 0
        song.chord_processed_at = None
        song.save(update_fields=[
            'chord_status', 'chord_error', 'chord_retries', 'chord_processed_at',
            'updated_at',
        ])
        logger.info(
            'Songs[reprocess] música #%s "%s" (youtube_id=%s) reenfileirada '
            'para extração (PENDING) por usuário #%s',
            song.pk,
            song.title,
            song.youtube_id or '-',
            request.user.pk,
        )
        return Response(
            {
                'success': True,
                'message': 'Música enviada para reprocessamento da cifra.',
                'song': SongSerializer(song).data,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=False, methods=['get'], url_path='check-youtube')
    def check_youtube(self, request):
        """Busca global (catálogo da denominação) por youtube_id para pré-cadastro.

        Se um vídeo já foi cadastrado por qualquer igreja, devolve os dados para
        preencher o formulário e evitar novo scraping (Selenium/Chordify).

        ATENÇÃO: aqui a visibilidade NÃO é aplicada de propósito — o objetivo é
        reaproveitar o scraping de qualquer timbre. Consequência aceita: uma
        música marcada como privada por outra igreja também é devolvida
        (letra/cifras). Não usar este endpoint para listar o repertório.
        """
        video_id = (request.query_params.get('video_id') or '').strip()
        if not video_id:
            return Response({'found': False, 'song': None})
        existing = (
            Song.objects.filter(youtube_id=video_id)
            .select_related('band')
            .order_by('-updated_at')
            .first()
        )
        if existing is None:
            return Response({'found': False, 'song': None})
        existing._band_stats_cache = (
            [] if existing.is_private
            else band_stats_map(
                [existing.pk], timezone.localdate(), church=request.user.church
            ).get(existing.pk, [])
        )
        return Response({
            'found': True,
            'song': SongSerializer(existing, context={'request': request}).data,
        })

    @action(detail=False, methods=['post'], url_path='check-youtube-bulk')
    def check_youtube_bulk(self, request):
        """Versão em lote do `check-youtube`, para o modal de múltiplos.

        O "Adicionar Múltiplos" acumula linhas de várias buscas antes de
        salvar; consultar item a item faria uma requisição por música.
        Aqui recebe todos os `video_ids` pendentes de uma vez e responde
        apenas os que existem, já preenchidos.

        Mesmas regras (e o mesmo aceite) de `check_youtube`: busca GLOBAL,
        sem aplicar visibilidade, para reaproveitar o scraping de qualquer
        timbre. Não usar este endpoint para listar o repertório.
        """
        raw_ids = request.data.get('video_ids') or []
        if not isinstance(raw_ids, list):
            raise ValidationError({
                'video_ids': 'Envie uma lista de youtube_id.',
            })
        video_ids = []
        for value in raw_ids:
            video_id = str(value or '').strip()
            if video_id and video_id not in video_ids:
                video_ids.append(video_id)
        if not video_ids:
            return Response({'found': {}})
        if len(video_ids) > BULK_PREFILL_MAX:
            raise ValidationError({
                'video_ids': (
                    f'No máximo {BULK_PREFILL_MAX} youtube_id por requisição '
                    f'(recebido: {len(video_ids)}).'
                ),
            })
        existing = (
            Song.objects.filter(youtube_id__in=video_ids)
            .select_related('band')
            .order_by('-updated_at')
        )
        # Vários registros podem ter o mesmo youtube_id (o model não é
        # único): vence o mais recente, como no `check-youtube` unitário.
        prefill = {}
        for song in existing:
            prefill.setdefault(
                song.youtube_id,
                SongPrefillSerializer(song, context={'request': request}).data,
            )
        return Response({'found': prefill})

    @action(detail=False, methods=['post'], url_path='bulk-create')
    def bulk_create(self, request):
        """Cadastra várias músicas de uma vez ("Adicionar Múltiplos").

        O modal deixa acumular linhas de quantas buscas o ADMIN quiser e
        envia tudo num único pedido. Cada linha é validada e criada de
        forma independente: uma linha inválida vira `failed` com o erro por
        campo e **não** derruba as demais.

        Regras:
        - `youtube_id` já cadastrado na igreja ativa → `skipped` (evita
          duplicar o repertório);
        - `church`/`created_by` vêm do usuário, nunca do payload;
        - sem `chords`/`chords_json` no payload, a música entra em PENDING e
          o worker local (`process_chordify_queue`) faz a extração no
          Chordify em background, como no cadastro unitário.
        """
        rows = request.data.get('songs')
        if not isinstance(rows, list) or not rows:
            raise ValidationError({
                'songs': 'Envie uma lista de músicas em "songs".',
            })
        if len(rows) > BULK_SONGS_MAX:
            raise ValidationError({
                'songs': (
                    f'No máximo {BULK_SONGS_MAX} músicas por requisição '
                    f'(recebido: {len(rows)}).'
                ),
            })
        church = request.user.church

        # Uma consulta só para descobrir os repetidos: o item 2 do laço
        # abaixo não pode virar query por linha.
        claimed_ids = {
            str(row.get('youtube_id') or '').strip()
            for row in rows
            if isinstance(row, dict) and str(row.get('youtube_id') or '').strip()
        }
        duplicated = set(
            Song.objects.filter(church=church, youtube_id__in=claimed_ids)
            .values_list('youtube_id', flat=True)
        )

        results = []
        created_songs = []
        skipped = failed = 0
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                failed += 1
                results.append({
                    'index': index,
                    'status': 'failed',
                    'errors': {'detail': 'Item inválido: envie um objeto.'},
                })
                continue
            youtube_id = str(row.get('youtube_id') or '').strip()
            if youtube_id and youtube_id in duplicated:
                skipped += 1
                results.append({
                    'index': index,
                    'status': 'skipped',
                    'youtube_id': youtube_id,
                    'reason': 'already_registered',
                    'title': row.get('title') or '',
                })
                continue
            serializer = SongSerializer(data=row, context={'request': request})
            if not serializer.is_valid():
                failed += 1
                results.append({
                    'index': index,
                    'status': 'failed',
                    'youtube_id': youtube_id,
                    'title': row.get('title') or '',
                    'errors': serializer.errors,
                })
                continue
            try:
                # Savepoint por linha: se o insert falhar no banco, as
                # linhas já criadas permanecem.
                with transaction.atomic():
                    saved = serializer.save(church=church, created_by=request.user)
            except ProtectedError as exc:
                failed += 1
                results.append({
                    'index': index,
                    'status': 'failed',
                    'youtube_id': youtube_id,
                    'title': str(row.get('title') or ''),
                    'errors': {'detail': str(exc)},
                })
                logger.warning(
                    'Songs[bulk-create] linha #%s recusada pelo banco: %s',
                    index,
                    exc,
                )
                continue
            if youtube_id:
                # Repetido dentro do próprio pedido: a primeira ocorrência
                # vence, as seguintes caem como `skipped`.
                duplicated.add(youtube_id)
            created_songs.append(saved)
            results.append({
                'index': index,
                'status': 'created',
                'id': saved.pk,
                'youtube_id': saved.youtube_id,
                'title': saved.title,
            })
            logger.info(
                'Songs[bulk-create] linha #%s "%s" (youtube_id=%s) salva por '
                'usuário #%s com chord_status=%s',
                index,
                saved.title,
                saved.youtube_id or '-',
                request.user.pk,
                saved.chord_status,
            )
        logger.info(
            'Songs[bulk-create] pedido do usuário #%s: %d criadas, %d '
            'ignoradas (já cadastradas), %d com erro',
            request.user.pk, len(created_songs), skipped, failed,
        )
        return Response({
            'created': len(created_songs),
            'skipped': skipped,
            'failed': failed,
            'results': results,
            'songs': SongSerializer(
                created_songs, many=True, context={'request': request},
            ).data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        """Setlists de BANDA em que a música já tocou.

        Regras: só conta setlist de banda (não o do culto), só quando a música
        é pública, e só setlists que o próprio solicitante pode ver.
        """
        song = self.get_object()
        if song.is_private:
            return Response({'results': []})

        fallback_key = song.church_key or song.original_key
        band_items = (
            BandSetlistItem.objects
            .filter(
                song=song,
                setlist__church_id=song.church_id,
                setlist__date__lte=timezone.localdate(),
            )
            .filter(
                django_models.Q(setlist__is_private=False)
                | django_models.Q(setlist__created_by=request.user)
            )
            .select_related('setlist', 'setlist__band')
        )
        band_param = str(request.query_params.get('band', '')).strip()
        if band_param:
            try:
                band_items = band_items.filter(setlist__band_id=int(band_param))
            except (TypeError, ValueError):
                pass
        rows = [
            {
                'date': item.setlist.date,
                'name': item.setlist.description or item.setlist.theme or 'Setlist',
                'key': item.custom_key or fallback_key,
                'kind': 'band',
                'setlist_id': item.setlist_id,
                'band': item.setlist.band_id,
                'band_name': item.setlist.band.name if item.setlist.band else '',
                'band_color': item.setlist.band.color if item.setlist.band else '',
            }
            for item in band_items
        ]

        rows.sort(key=lambda row: row['date'], reverse=True)
        serializer = SongHistorySerializer(rows[:60], many=True)
        return Response({'results': serializer.data})


# ---------------------------------------------------------------------------
# Scraping endpoints (YouTube / Chordify)
# ---------------------------------------------------------------------------

class YouTubeSearchView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = (request.GET.get('q') or '').strip()
        if not query:
            return Response({'error': 'Parâmetro "q" é obrigatório.'}, status=400)
        limit = min(int(request.GET.get('limit') or 20), 30)
        youtube_id = youtube_service.extract_youtube_id(query)
        if youtube_id:
            query = youtube_id
        data = youtube_service.youtube_search(query, limit=limit)
        return Response(data)


class ChordifyView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        youtube_id = (request.GET.get('youtube_id') or '').strip()
        if not youtube_id:
            return Response({'error': 'O parâmetro "youtube_id" é obrigatório.'}, status=400)
        if not re.fullmatch(r'[\w-]{11}', youtube_id):
            return Response(
                {'error': 'O parâmetro "youtube_id" deve ter exatamente 11 caracteres.',
                 'success': False},
                status=400,
            )
        instrument = request.GET.get('instrument') or 'guitar'
        try:
            data = chordify_service.enrich_chordify_data(youtube_id, instrument)
        except Exception as exc:  # noqa: BLE001
            logger.error('Erro inesperado no Chordify para %s: %s', youtube_id, exc)
            data = chordify_service.chordify_unavailable(str(exc))
        return Response(data)