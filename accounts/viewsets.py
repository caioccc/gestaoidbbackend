"""Views de autenticação, cadastro e moderação (app accounts)."""
import json
import logging
import mimetypes
import os
import secrets
import time
import uuid
from urllib.parse import urlsplit

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.db.models import (
    Case,
    Count,
    DateField,
    DateTimeField,
    Exists,
    ExpressionWrapper,
    F,
    FloatField,
    IntegerField,
    Max,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Replace
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.text import slugify
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import (
    NotFound,
    PermissionDenied,
    Throttled,
    ValidationError,
)
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import SAFE_METHODS
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from . import card_links, services
from .models import (
    AccountingCategory,
    AuditEvent,
    CardAccessLink,
    CardViewSession,
    CertificateTemplate,
    Church,
    ChurchMembership,
    ChurchMinutes,
    ChurchPublicLink,
    EcclesiasticalCertificate,
    Loan,
    MaterialItem,
    Member,
    MemberContactLog,
    MemberDocument,
    MemberInvite,
    MemberRelative,
    MemberSubmission,
    MemberTransfer,
    MessageTemplate,
    MinistryArea,
    StorageLocation,
    WorshipService,
    GrowthGroup,
    GrowthGroupMembership,
    GrowthGroupMaterial,
    GrowthGroupMeetingAttendance,
    GrowthGroupMeetingReport,
    GrowthGroupNotice,
    GrowthGroupNoticeRead,
    PastoralVisit,
    PrayerRequest,
    SundaySchoolAttendance,
    SundaySchoolClass,
    SundaySchoolEnrollment,
    SundaySchoolSession,
    User as UserModel,
)
from .permissions import (
    GrowthGroupMaterialPermission,
    GrowthGroupMeetingReportPermission,
    GrowthGroupNoticePermission,
    CanAccessTargetChurch,
    GrowthGroupPermission,
    IsChurchRole,
    IsSedeManager,
    IsStaffPermission,
    MEMBER_OPS_ROLES,
    accessible_churches,
    can_edit_member_card_delivery,
    can_manage_church,
    can_view_all_members,
    is_admin,
    resolve_own_member,
)
from .serializers import (
    AddChurchUserSerializer,
    ChurchCreateSerializer,
    ChurchLinksConfigSerializer,
    ChurchMembershipSerializer,
    ChurchMinutesSerializer,
    ChurchProfileSerializer,
    ChurchPublicLinkSerializer,
    ChurchSerializer,
    ChurchUpdateSerializer,
    CertificateTemplateSerializer,
    DiscipleOptionSerializer,
    EcclesiasticalCertificateSerializer,
    LoanSerializer,
    MaterialItemSerializer,
    MemberDocumentSerializer,
    MemberSerializer,
    MemberSubmissionSerializer,
    MemberTransferSerializer,
    MessageTemplateSerializer,
    MinistryAreaSerializer,
    PastoralVisitSerializer,
    PendingChurchSerializer,
    PendingCongregationSerializer,
    PublicChurchLinksSerializer,
    PublicMemberFormSerializer,
    PublicQrValidationSerializer,
    PublicSubmissionSerializer,
    RegisterSerializer,
    StorageLocationSerializer,
    UpdateChurchUserSerializer,
    UserSerializer,
    WorshipServiceSerializer,
    GrowthGroupSerializer,
    GrowthGroupMaterialSerializer,
    GrowthGroupMaterialPublicSerializer,
    GrowthGroupMeetingReportSerializer,
    GrowthGroupNoticeSerializer,
    GrowthGroupPublicSerializer,
    GrowthGroupMembershipSerializer,
    GrowthGroupGuestSerializer,
    SyncMemberGroupsSerializer,
    SyncGroupMembersSerializer,
    MemberInviteSerializer,
    PublicInviteCreateSerializer,
    PublicInviteMetaSerializer,
    PrayerRequestSerializer,
    PublicPrayerRequestSerializer,
    PublicVisitorCreateSerializer,
    SundaySchoolClassSerializer,
    SundaySchoolEnrollmentSerializer,
    SundaySchoolSessionSerializer,
)

logger = logging.getLogger(__name__)

ALLOWED_DOC_EXTENSIONS = {'.pdf', '.png', '.jpg', '.jpeg', '.webp'}
MAX_MEMBER_GEOCODES_PER_REQUEST = 12

PUBLIC_QR_ROBOTS_HEADERS = {
    'X-Robots-Tag': 'noindex, nofollow, noarchive, nosnippet',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
}


def _geocode_force(value):
    return value is True or value in ('true', 'True', '1', 1)


def _geocode_limit(value):
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return MAX_MEMBER_GEOCODES_PER_REQUEST
    return max(1, min(limit, MAX_MEMBER_GEOCODES_PER_REQUEST))


def _query_date(value):
    """Query param de data em `YYYY-MM-DD`, ou `None` se não for utilizável.

    O `parse_date` do Django levanta `ValueError` quando o formato é válido mas
    a data não existe no calendário (`2026-02-31`). Num filtro vindo da query
    string isso viraria 500, então um formato inválido é simplesmente ignorado.
    """
    raw = (value or '').strip()
    if not raw:
        return None
    try:
        return parse_date(raw)
    except ValueError:
        return None


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distância em metros entre dois pontos (fórmula de Haversine)."""
    from math import asin, cos, radians, sin, sqrt

    r = 6371000.0  # raio médio da Terra (m)
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dlmb = radians(lng2 - lng1)
    a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlmb / 2) ** 2
    return 2 * r * asin(sqrt(a))


def _format_member_location_address(member):
    street = ' '.join(filter(None, [member.street, member.number])).strip()
    city_state = '/'.join(filter(None, [member.city, member.state]))
    parts = [
        street,
        member.complement,
        member.neighborhood,
        city_state,
        member.cep,
    ]
    return ', '.join(filter(None, parts))


def _format_church_location_address(church):
    return services.format_church_location_address(church)


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Login com payload customizado contendo os dados do usuário/igreja.

    Bloqueia o login de congregações ainda não aprovadas pela Sede (403).
    """

    def validate(self, attrs):
        data = super().validate(attrs)
        user = self.user
        church = getattr(user, 'church', None)
        if church is not None and not church.is_approved:
            if church.church_type == Church.ChurchType.CONGREGATION:
                raise PermissionDenied(
                    'Seu cadastro foi recebido e está aguardando aprovação da Igreja Sede.'
                )
            raise PermissionDenied(
                'Seu cadastro foi recebido e está aguardando aprovação da '
                'administração da IDB.'
            )
        if not user.is_active:
            raise AuthenticationFailed(
                'Usuário inativo. Aguarde a ativação da conta.',
                code='no_active_account',
            )
        if user.church is None and not is_admin(user):
            raise PermissionDenied(
                'Sua conta não está vinculada a nenhuma igreja.'
            )
        token = self.get_token(user)
        data['access'] = str(token.access_token)
        data['refresh'] = str(token)
        data['user'] = UserSerializer(user).data
        return data


class LoginView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer


class RegisterView(APIView):
    """Cadastro público de uma congregação (aguarda aprovação da Sede)."""

    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = serializer.save()

        user = result['user']
        church = result['church']
        is_sede = church.church_type == Church.ChurchType.INDEPENDENT
        detail = (
            'Sede cadastrada com sucesso! Aguarde a aprovação da administração '
            'da IDB para acessar o sistema.'
            if is_sede
            else 'Congregação cadastrada com sucesso! '
                 'Aguarde a aprovação da Igreja Sede para acessar o sistema.'
        )
        return Response(
            {
                'detail': detail,
                'church_id': church.id,
                'user': UserSerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )


class SwitchChurchView(APIView):
    """Altera a igreja ativa (user.church) do usuário autenticado.

    Só permite igrejas operáveis (gateway da troca de contexto): a própria
    igreja, congregações aprovadas do Pastor de Sede, ou a Sede (nos dois
    sentidos). Admins trocam para qualquer igreja.
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        church_id = request.data.get('church_id')
        if not church_id:
            return Response(
                {'detail': 'Informe church_id.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        church = get_object_or_404(Church, pk=church_id)
        if not can_manage_church(request.user, church):
            raise PermissionDenied('Você não pode operar esta igreja.')
        if (
            church.church_type == Church.ChurchType.CONGREGATION
            and not church.is_approved
        ):
            return Response(
                {'detail': 'Congregação ainda não aprovada pela Sede.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        request.user.church = church
        request.user.save(update_fields=['church'])
        return Response({
            'user': UserSerializer(request.user).data,
            'detail': 'Contexto alterado com sucesso.',
        })


class MeView(APIView):
    """Sessão atual do usuário autenticado (dados frescos para o frontend)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({'user': UserSerializer(request.user).data})


class SearchParentChurchesView(APIView):
    """Busca assíncrona de Igrejas Independentes (Sedes) no auto-cadastro.

    Sem `q`: pré-lista 5 sedes. Com `q` (mín. 3 caracteres no frontend):
    busca por nome/cidade (retorna até 20). Pública: o cadastro em /register
    é feito por usuários não autenticados.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        queryset = Church.objects.filter(
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
        ).order_by('name', 'city')
        if len(q) >= 3:
            queryset = queryset.filter(
                Q(name__icontains=q) | Q(city__icontains=q)
            )[:20]
        else:
            queryset = queryset[:5]
        return Response(ChurchSerializer(queryset, many=True).data)


class PendingCongregationsView(APIView):
    """Solicitações pendentes de vínculo das congregações (Sede ou ADMIN)."""

    permission_classes = [permissions.IsAuthenticated, IsSedeManager]

    def get(self, request):
        if is_admin(request.user):
            queryset = Church.objects.filter(
                status='PENDING',
                church_type=Church.ChurchType.CONGREGATION,
            ).order_by('created_at')
        else:
            church = request.user.church
            if church is None or not church.is_sede():
                raise PermissionDenied(
                    'Apenas Igrejas Independentes aprovam congregações.'
                )
            queryset = Church.objects.filter(
                status='PENDING',
                church_type=Church.ChurchType.CONGREGATION,
                parent_church=church,
            ).order_by('created_at')
        return Response(PendingCongregationSerializer(queryset, many=True).data)


class ApproveCongregationView(APIView):
    """Aprova uma congregação pendente: ativa, associa a categoria contábil e
    ativa o usuário solicitante. Restrita à Sede da congregação ou a ADMIN."""

    permission_classes = [permissions.IsAuthenticated, IsSedeManager]

    @transaction.atomic
    def post(self, request, pk):
        church = get_object_or_404(Church, pk=pk)

        if not is_admin(request.user):
            user_church = request.user.church
            if (
                user_church is None
                or church.parent_church_id != user_church.id
            ):
                raise PermissionDenied(
                    'Você só pode aprovar congregações da sua Igreja Sede.'
                )
        if church.status != 'PENDING' or church.is_approved:
            return Response(
                {'detail': 'Esta solicitação já foi avaliada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        accounting_category = (
            request.data.get('accounting_category') or ''
        ).strip()
        if not accounting_category:
            return Response(
                {'detail': 'Informe a categoria contábil do repasse.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Categorias personalizadas (ex.: CONGREGACAO_ABC) são persistidas no
        # catálogo para passarem a existir como opção para a Sede.
        accounting_category = services.persist_accounting_category(
            accounting_category
        )

        church.status = 'ACTIVE'
        church.is_approved = True
        church.accounting_category = accounting_category
        church.save(update_fields=['status', 'is_approved', 'accounting_category'])

        user = church.responsible_user
        if user is not None:
            user.is_active = True
            user.save(update_fields=['is_active'])
            services.send_approval_notification(
                email=user.email,
                church_name=church.name,
                account_name=user.name,
            )

        # Semeia os eventos padrão do calendário financeiro.
        try:
            from finance.services import seed_default_calendar_events
            seed_default_calendar_events(church)
        except Exception:  # noqa: BLE001
            pass

        return Response({
            'detail': 'Congregação aprovada e usuário ativado com sucesso.',
            'church': PendingCongregationSerializer(church).data,
        })


class RejectCongregationView(APIView):
    """Rejeita uma congregação pendente (Sede da congregação ou ADMIN)."""

    permission_classes = [permissions.IsAuthenticated, IsSedeManager]

    def post(self, request, pk):
        church = get_object_or_404(Church, pk=pk)

        if not is_admin(request.user):
            user_church = request.user.church
            if (
                user_church is None
                or church.parent_church_id != user_church.id
            ):
                raise PermissionDenied(
                    'Você só pode rejeitar congregações da sua Igreja Sede.'
                )
        if church.status != 'PENDING' or church.is_approved:
            return Response(
                {'detail': 'Esta solicitação já foi avaliada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        church.status = 'REJECTED'
        church.save(update_fields=['status'])
        user = church.responsible_user
        if user is not None:
            services.send_rejection_notification(
                email=user.email,
                church_name=church.name,
                account_name=user.name,
            )
        return Response({
            'detail': 'Solicitação rejeitada.',
            'church': PendingCongregationSerializer(church).data,
        })


class ChurchViewSet(viewsets.ModelViewSet):
    """Painel de Igrejas da Sede (ou visão nacional do ADMIN).

    - LIST: igrejas acessíveis (sede + congregações; ADMIN vê tudo).
    - CREATE: admin pode criar tanto Sede (INDEPENDENT) quanto Congregação;
      sedes pastorais só criam Congregação vinculada à sua Sede. Criação
      nasce aprovada (is_approved=True, status ACTIVE) com Categoria Contábil
      obrigatória; opcionalmente vincula um responsável.
    - UPDATE/PATCH: edita dados gerais e permite reclassificar a Categoria
      Contábil vinculada.
    - DESTROY: remove a igreja em cascata (dados financeiros, dízimos,
      fechamentos, validações, eventos de calendário, membros, áreas de
      atuação e vínculos de usuários). Excluir uma Sede (apenas ADMIN)
      remove também todas as congregações relacionadas e seus dados.
    """

    serializer_class = ChurchSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_permissions(self):
        if self.action == 'create':
            # Criação de congregação é restrita a Pastor de Sede (ou ADMIN).
            return [IsSedeManager()]
        return [permissions.IsAuthenticated()]

    def get_serializer_class(self):
        if self.action == 'create':
            return ChurchCreateSerializer
        if self.action in ('update', 'partial_update'):
            return ChurchUpdateSerializer
        return ChurchSerializer

    def get_queryset(self):
        return accessible_churches(self.request.user)

    def _assert_sede_manager(self):
        user = self.request.user
        if is_admin(user):
            return None
        if (
            user.church is not None
            and user.church.is_sede()
            and user.get_role_for(user.church) == ChurchMembership.Role.PASTOR
        ):
            return user.church
        raise PermissionDenied(
            'Apenas Pastores de Igreja Independente ou Administradores '
            'podem gerenciar igrejas.'
        )

    def perform_create(self, serializer):
        data = serializer.validated_data
        user = self.request.user
        church_type = data.get('church_type', Church.ChurchType.CONGREGATION)

        if church_type == Church.ChurchType.INDEPENDENT:
            # Só admins podem criar Igrejas Sede.
            if not is_admin(user):
                raise PermissionDenied(
                    'Apenas administradores podem criar Igrejas Sede.'
                )
            parent = None
        else:
            # Congregação: validação de parent_church.
            if is_admin(user):
                parent = data.get('parent_church')
                if parent is None or not parent.is_sede():
                    raise ValidationError(
                        {'parent_church': 'Informe a Igreja Sede para a congregação.'}
                    )
                if parent.status != 'ACTIVE':
                    raise ValidationError(
                        {'parent_church': 'A Igreja Sede informada não está ativa.'}
                    )
            else:
                parent = self._assert_sede_manager()

        responsible = data.pop('responsible_user', None)
        church = serializer.save(
            church_type=church_type,
            parent_church=parent,
            status='ACTIVE',
            is_approved=True,
        )

        if responsible:
            if 'user_id' in responsible:
                u = UserModel.objects.filter(
                    pk=responsible['user_id']
                ).first()
                if u is not None:
                    services.link_church_user(
                        church=church,
                        user=u,
                        role=responsible['role'],
                    )
            else:
                services.create_church_user(
                    church=church,
                    email=responsible['email'],
                    name=responsible.get('name', ''),
                    role=responsible['role'],
                )

        # Semeia os eventos padrão do calendário financeiro, como na aprovação.
        try:
            from finance.services import seed_default_calendar_events
            seed_default_calendar_events(church)
        except Exception:  # noqa: BLE001
            pass

    def perform_update(self, serializer):
        responsible = serializer.validated_data.pop('responsible_user', None)
        if responsible is not None:
            # Troca de responsável é operação de gestão: Sede/ADMIN apenas.
            self._assert_sede_manager()
        church = serializer.save()
        if responsible:
            user = UserModel.objects.filter(pk=responsible['user_id']).first()
            if user is not None:
                self._reassign_responsible(church, user, responsible['role'])

    def _reassign_responsible(self, church, user, role):
        """Troca o responsável da congregação.

        Vincula (ou atualiza o papel de) o usuário escolhido e remove o
        vínculo do responsável anterior — mantendo o modelo de um único
        responsável por congregação.
        """
        previous = church.responsible_user
        services.link_church_user(church=church, user=user, role=role)
        if previous is not None and previous.id != user.id:
            membership = ChurchMembership.objects.filter(
                church=church, user=previous,
            ).first()
            if membership is not None:
                self._unlink_church_user(church, previous, membership)

    def _unlink_church_user(self, church, user, membership):
        """Remove o vínculo de um usuário e re-aponta User.church se preciso."""
        membership.delete()
        if user.church_id == church.id and user.church_memberships.exists():
            first = user.church_memberships.first()
            user.church = first.church
        user.save(update_fields=['church'])

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        # Exclusão de Sede é destrutiva (varre todas as congregações e dados):
        # restrita a administradores. Congregações seguem excluíveis por
        # Pastor de Sede/ADMIN.
        if instance.is_sede() and not is_admin(request.user):
            raise PermissionDenied(
                'Apenas administradores podem excluir uma Igreja Sede.'
            )
        if not instance.is_sede():
            self._assert_sede_manager()
        with transaction.atomic():
            instance.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


USER_MANAGEMENT_DENIED_MESSAGE = (
    'Você não pode criar ou alterar este usuário.'
)


def _record_user_management_event(
    request,
    church,
    action,
    result,
    *,
    membership=None,
    target_user=None,
    entity_type=None,
    entity_id=None,
    role_before='',
    role_after='',
    requested_role='',
    status_code=None,
    metadata=None,
):
    """Grava evento detalhado e sinaliza ao middleware que já houve auditoria."""
    if entity_type is None:
        entity_type = AuditEvent.EntityType.NONE
        if membership is not None:
            entity_type = AuditEvent.EntityType.MEMBERSHIP
        elif target_user is not None:
            entity_type = AuditEvent.EntityType.USER
    if entity_id is None:
        if membership is not None:
            entity_id = membership.pk
        elif target_user is not None:
            entity_id = target_user.pk

    route = ''
    if request.resolver_match is not None:
        route = request.resolver_match.url_name or ''

    services.record_audit_event(
        action=action,
        result=result,
        actor=request.user,
        church=church,
        entity_type=entity_type,
        entity_id=entity_id,
        role_before=role_before,
        role_after=role_after,
        requested_role=requested_role,
        method=request.method,
        route=route,
        status_code=status_code,
        metadata=metadata,
        request=request._request,
    )
    request._request.audit_event_recorded = True


def _update_user_member_link(user, church, member):
    user = UserModel.objects.select_for_update().get(pk=user.pk)
    current_member = Member.objects.select_for_update().filter(user=user).first()
    if current_member is not None and current_member.church_id != church.id:
        raise ValidationError({
            'member': [
                'A conta está vinculada a um membro de outra igreja.',
            ],
        })
    if member is not None:
        member = Member.objects.select_for_update().filter(pk=member.pk).first()
        if member is None:
            raise ValidationError({
                'member': ['O membro selecionado não está mais disponível.'],
            })
        if (
            member.church_id != church.id
            or member.is_sentinel
            or user.church_id != church.id
        ):
            raise ValidationError({
                'member': ['Selecione um membro cadastrado nesta igreja.'],
            })
        if member.user_id and member.user_id != user.id:
            raise ValidationError({
                'member': ['Este membro já está vinculado a outra conta.'],
            })

    if member is None:
        if current_member is not None:
            current_member.user = None
            current_member.save(update_fields=['user'])
        return

    if current_member is not None and current_member.id != member.id:
        current_member.user = None
        current_member.save(update_fields=['user'])
    if member.user_id != user.id:
        member.user = user
        member.save(update_fields=['user'])


class ChurchUsersView(APIView):
    """Usuários da igreja da rota.

    GET: leitura para Pastor(a), Admin Técnico e Secretaria (somente leitura).
    POST: Pastor(a), Pastor(a) de Sede, Admin geral e Admin Técnico, com
    restrições de alvo e papel para o Admin Técnico.
    """

    permission_classes = [IsChurchRole('PASTOR')]

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsChurchRole('PASTOR', 'SECRETARIA')()]
        return super().get_permissions()

    def _church(self, request):
        church = get_object_or_404(Church, pk=self.kwargs['church_pk'])
        if not can_manage_church(request.user, church):
            raise PermissionDenied('Você não pode gerenciar usuários desta igreja.')
        return church

    def get(self, request, church_pk):
        church = self._church(request)
        memberships = (
            ChurchMembership.objects.filter(church=church)
            .select_related('user', 'user__member_profile')
            .order_by('user__name')
        )
        serializer = ChurchMembershipSerializer(
            memberships, many=True, context={'request': request},
        )
        return Response(serializer.data)

    @transaction.atomic
    def post(self, request, church_pk):
        church = self._church(request)
        serializer = AddChurchUserSerializer(
            data=request.data,
            context={'church': church},
        )
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data['email'].lower()
        role = serializer.validated_data['role']
        name = serializer.validated_data.get('name', '')
        password = serializer.validated_data['password']
        member = serializer.validated_data.get('member')

        if not services.can_assign_role(request.user, church, role):
            _record_user_management_event(
                request, church,
                AuditEvent.Action.USER_MANAGEMENT_DENIED,
                AuditEvent.Result.DENIED,
                requested_role=role,
                status_code=status.HTTP_403_FORBIDDEN,
                metadata={'reason_code': 'protected_role'},
            )
            raise PermissionDenied('Você não pode atribuir este papel.')

        user = UserModel.objects.filter(email__iexact=email).first()
        if not services.can_manage_user_account(request.user, church, user):
            _record_user_management_event(
                request, church,
                AuditEvent.Action.USER_MANAGEMENT_DENIED,
                AuditEvent.Result.DENIED,
                target_user=user,
                requested_role=role,
                status_code=status.HTTP_403_FORBIDDEN,
                metadata={'reason_code': 'protected_target'},
            )
            raise PermissionDenied(USER_MANAGEMENT_DENIED_MESSAGE)

        linked_member = getattr(user, 'member_profile', None) if user else None
        member_before_id = linked_member.id if linked_member else None
        member_provided = 'member' in serializer.validated_data
        member_to_link = member if member_provided else linked_member
        roles_requiring_member = {
            ChurchMembership.Role.PROFESSOR_EBD,
            ChurchMembership.Role.PROFESSOR_CFO,
        }
        if role in roles_requiring_member and member_to_link is None:
            labels = {
                ChurchMembership.Role.PROFESSOR_EBD: 'Professor(a) de EBD',
                ChurchMembership.Role.PROFESSOR_CFO: 'Professor(a) do CFO',
            }
            raise ValidationError({
                'member': [
                    f'Associe um membro para atribuir o papel {labels.get(role, role)}.',
                ],
            })

        password_reset = user is not None
        if user is None:
            user = UserModel.objects.create_user(
                email=email,
                password=password,
                name=name,
                is_active=True,
            )
        else:
            # A provisão pelo gestor redefine a senha do usuário já existente.
            user.set_password(password)
            user.save(update_fields=['password'])

        membership, _created = ChurchMembership.objects.get_or_create(
            user=user,
            church=church,
            defaults={'role': role},
        )
        if not _created and membership.role != role:
            membership.role = role
            membership.save(update_fields=['role'])

        if user.church is None:
            user.church = church
            user.is_active = True
            user.save(update_fields=['church', 'is_active'])

        if (
            member_provided
            or role == ChurchMembership.Role.PROFESSOR_EBD
        ):
            _update_user_member_link(user, church, member_to_link)

        member_after_id = member_to_link.id if member_to_link else None
        if member_before_id != member_after_id:
            _record_user_management_event(
                request, church,
                AuditEvent.Action.USER_MEMBER_LINK_CHANGED,
                AuditEvent.Result.SUCCESS,
                membership=membership,
                status_code=status.HTTP_201_CREATED,
                metadata={
                    'member_before': member_before_id,
                    'member_after': member_after_id,
                },
            )

        _record_user_management_event(
            request, church,
            AuditEvent.Action.USER_CREATED,
            AuditEvent.Result.SUCCESS,
            membership=membership,
            target_user=user,
            role_after=membership.role,
            requested_role=role,
            status_code=status.HTTP_201_CREATED,
            metadata=(
                {'member_id': member_to_link.id}
                if member_to_link is not None
                else None
            ),
        )
        if password_reset:
            _record_user_management_event(
                request, church,
                AuditEvent.Action.USER_PASSWORD_RESET,
                AuditEvent.Result.SUCCESS,
                membership=membership,
                target_user=user,
                status_code=status.HTTP_201_CREATED,
            )

        response_serializer = ChurchMembershipSerializer(
            membership, context={'request': request},
        )
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class ChurchUserDetailView(APIView):
    """Edita o papel ou membro associado, ou remove o vínculo de usuário."""

    permission_classes = [IsChurchRole('PASTOR')]

    def _target(self, request, church_pk, membership_pk):
        church = get_object_or_404(Church, pk=church_pk)
        if not can_manage_church(request.user, church):
            raise PermissionDenied('Você não pode gerenciar usuários desta igreja.')
        membership = get_object_or_404(
            ChurchMembership, pk=membership_pk, church=church,
        )
        return membership

    def patch(self, request, church_pk, membership_pk):
        membership = self._target(request, church_pk, membership_pk)
        requested_role = request.data.get('role', '')
        if (
            'role' in request.data
            and requested_role not in ChurchMembership.Role.values
        ):
            return Response(
                {'detail': 'Papel inválido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(requested_role, str):
            requested_role = ''
        if not services.can_manage_membership(request.user, membership):
            _record_user_management_event(
                request, membership.church,
                AuditEvent.Action.USER_MANAGEMENT_DENIED,
                AuditEvent.Result.DENIED,
                membership=membership,
                requested_role=requested_role,
                status_code=status.HTTP_403_FORBIDDEN,
                metadata={'reason_code': 'protected_membership'},
            )
            raise PermissionDenied(USER_MANAGEMENT_DENIED_MESSAGE)

        serializer = UpdateChurchUserSerializer(
            data=request.data,
            context={
                'church': membership.church,
                'membership': membership,
            },
        )
        serializer.is_valid(raise_exception=True)
        updates = serializer.validated_data
        role = updates.get('role', membership.role)
        if 'role' in updates and not services.can_assign_role(
            request.user, membership.church, role,
        ):
            _record_user_management_event(
                request, membership.church,
                AuditEvent.Action.USER_MANAGEMENT_DENIED,
                AuditEvent.Result.DENIED,
                membership=membership,
                requested_role=role,
                status_code=status.HTTP_403_FORBIDDEN,
                metadata={'reason_code': 'protected_role'},
            )
            raise PermissionDenied('Você não pode atribuir este papel.')

        role_before = membership.role
        current_member = getattr(membership.user, 'member_profile', None)
        current_member_id = current_member.id if current_member else None
        member = updates.get('member', current_member)
        member_id = member.id if member else None
        with transaction.atomic():
            if (
                'member' in updates
                or role == ChurchMembership.Role.PROFESSOR_EBD
            ):
                _update_user_member_link(
                    membership.user, membership.church, member,
                )
            if role != role_before:
                membership.role = role
                membership.save(update_fields=['role'])

        if role != role_before:
            _record_user_management_event(
                request, membership.church,
                AuditEvent.Action.USER_ROLE_CHANGED,
                AuditEvent.Result.SUCCESS,
                membership=membership,
                role_before=role_before,
                role_after=role,
                requested_role=role,
                status_code=status.HTTP_200_OK,
            )
        if member_id != current_member_id:
            _record_user_management_event(
                request, membership.church,
                AuditEvent.Action.USER_MEMBER_LINK_CHANGED,
                AuditEvent.Result.SUCCESS,
                membership=membership,
                role_before=role_before,
                role_after=role,
                requested_role=role,
                status_code=status.HTTP_200_OK,
                metadata={
                    'member_before': current_member_id,
                    'member_after': member_id,
                },
            )
        membership = ChurchMembership.objects.select_related(
            'user', 'user__member_profile',
        ).get(pk=membership.pk)
        serializer = ChurchMembershipSerializer(
            membership, context={'request': request},
        )
        return Response(serializer.data)

    def delete(self, request, church_pk, membership_pk):
        membership = self._target(request, church_pk, membership_pk)
        if not services.can_manage_membership(request.user, membership):
            _record_user_management_event(
                request, membership.church,
                AuditEvent.Action.USER_MANAGEMENT_DENIED,
                AuditEvent.Result.DENIED,
                membership=membership,
                role_before=membership.role,
                status_code=status.HTTP_403_FORBIDDEN,
                metadata={'reason_code': 'protected_membership'},
            )
            raise PermissionDenied(USER_MANAGEMENT_DENIED_MESSAGE)

        role_before = membership.role
        membership_id = membership.pk
        user = membership.user
        church = membership.church
        membership.delete()
        if user.church_id == church.id and user.church_memberships.exists():
            first = user.church_memberships.first()
            user.church = first.church
        user.save(update_fields=['church'])

        _record_user_management_event(
            request, church,
            AuditEvent.Action.USER_REMOVED,
            AuditEvent.Result.SUCCESS,
            entity_type=AuditEvent.EntityType.MEMBERSHIP,
            entity_id=membership_id,
            role_before=role_before,
            status_code=status.HTTP_204_NO_CONTENT,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class MembershipPermissionsView(APIView):
    permission_classes = [IsChurchRole('PASTOR')]

    def _target(self, request, church_pk, membership_pk):
        church = get_object_or_404(Church, pk=church_pk)
        if not can_manage_church(request.user, church):
            raise PermissionDenied('Voce nao pode gerenciar usuarios desta igreja.')
        if not services.can_manage_church_users(request.user, church):
            raise PermissionDenied(USER_MANAGEMENT_DENIED_MESSAGE)
        membership = get_object_or_404(
            ChurchMembership.objects.select_related('user', 'user__member_profile'),
            pk=membership_pk, church=church,
        )
        if not services.can_manage_membership(request.user, membership):
            raise PermissionDenied(USER_MANAGEMENT_DENIED_MESSAGE)
        return church, membership

    def get(self, request, church_pk, membership_pk):
        _church, membership = self._target(request, church_pk, membership_pk)
        items = services.get_membership_permissions(membership, actor=request.user)
        return Response({
            'membership_id': membership.id,
            'user_id': membership.user_id,
            'user_name': membership.user.name,
            'user_email': membership.user.email,
            'role': membership.role,
            'role_display': membership.get_role_display(),
            'permissions': items,
        })

    @transaction.atomic
    def patch(self, request, church_pk, membership_pk):
        _church, membership = self._target(request, church_pk, membership_pk)
        from .serializers import MembershipPermissionsUpdateSerializer
        serializer = MembershipPermissionsUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = services.set_membership_permissions(
            membership,
            serializer.validated_data['overrides'],
            actor=request.user,
        )
        return Response({
            'membership_id': membership.id,
            'user_id': membership.user_id,
            'user_name': membership.user.name,
            'user_email': membership.user.email,
            'role': membership.role,
            'role_display': membership.get_role_display(),
            'permissions': items,
        })


def apply_member_filters(qs, params, request=None):
    """Filtros combinados para o diretório de membros (query params):
    search, status, area, education, marital_status, church_entry, photo
    (with|without), age_min,
    age_max, lifecycle_stage, discipler, unassigned.
    `discipler=me` resolve o membro da sessão, por isso `request` é usado.
    Parâmetros inválidos/desconhecidos são ignorados com segurança."""
    from datetime import date

    search = params.get('search', '').strip()
    if search:
        terms = search.split()
        if any(term.isdigit() for term in terms):
            for field, alias in (
                ('cpf', 'member_search_cpf_digits'),
                ('phone', 'member_search_phone_digits'),
            ):
                expression = F(field)
                for char in ('.', '-', '(', ')', ' ', '+'):
                    expression = Replace(expression, Value(char), Value(''))
                qs = qs.annotate(**{alias: expression})
        query = Q()
        for term in terms:
            term_query = (
                Q(name__icontains=term)
                | Q(cpf__icontains=term)
                | Q(phone__icontains=term)
                | Q(email__icontains=term)
                | Q(card_number__icontains=term)
            )
            if term.isdigit():
                term_query |= (
                    Q(member_search_cpf_digits__icontains=term)
                    | Q(member_search_phone_digits__icontains=term)
                )
            query &= term_query
        qs = qs.filter(query)

    status = params.get('status')
    if status in Member.Status.values:
        qs = qs.filter(status=status)

    area = params.get('area')
    if area:
        qs = qs.filter(ministry_areas__id=area).distinct()

    education = params.get('education')
    if education in Member.EducationLevel.values:
        qs = qs.filter(education_level=education)

    marital_status = params.get('marital_status')
    if marital_status in Member.MaritalStatus.values:
        qs = qs.filter(marital_status=marital_status)

    church_entry = params.get('church_entry')
    if church_entry in Member.ChurchEntry.values:
        qs = qs.filter(church_entry=church_entry)

    gender = params.get('gender')
    if gender in Member.Gender.values:
        qs = qs.filter(gender=gender)

    ministerial_role = params.get('ministerial_role')
    if ministerial_role in Member.MinisterialRole.values:
        qs = qs.filter(ministerial_role=ministerial_role)

    administrative_role = params.get('administrative_role')
    if administrative_role in Member.AdministrativeRole.values:
        qs = qs.filter(administrative_role=administrative_role)

    is_leader = params.get('is_leader')
    if is_leader in ('true', '1', 'True'):
        qs = qs.filter(is_leader=True)
    elif is_leader in ('false', '0', 'False'):
        qs = qs.filter(is_leader=False)

    photo = params.get('photo')
    if photo == 'with':
        qs = qs.exclude(Q(photo='') | Q(photo__isnull=True))
    elif photo == 'without':
        qs = qs.filter(Q(photo='') | Q(photo__isnull=True))

    lifecycle_stage = params.get('lifecycle_stage')
    if lifecycle_stage in Member.LifecycleStage.values:
        qs = qs.filter(lifecycle_stage=lifecycle_stage)

    card_status = params.get('card_status')
    if card_status == 'never_sent':
        qs = qs.filter(card_digital_ever_sent=False)
    elif card_status == 'awaiting_send':
        qs = qs.filter(
            card_digital_ever_sent=True,
            card_digital_sent=False,
            card_digital_received=False,
            card_digital_needs_resend=False,
        )
    elif card_status == 'sent':
        qs = qs.filter(
            card_digital_sent=True,
            card_digital_received=False,
            card_digital_needs_resend=False,
        )
    elif card_status == 'received':
        qs = qs.filter(
            card_digital_received=True,
            card_digital_needs_resend=False,
        )
    elif card_status == 'needs_resend':
        qs = qs.filter(card_digital_needs_resend=True)
    elif card_status == 'blocked':
        qs = qs.filter(card_link_blocked=True)

    # O rol de membros (`member_scope=1`) não inclui visitantes nem quem está
    # em integração — essas pessoas pertencem ao funil de /visitors e só
    # aparecem aqui quando a busca/filtro explícito pedir.
    if str(params.get('member_scope', '')).strip() == '1':
        qs = qs.exclude(
            lifecycle_stage__in=[
                Member.LifecycleStage.VISITOR,
                Member.LifecycleStage.INTEGRATION,
            ],
        )

    # `unassigned=1` lista os visitantes sem responsável real: tanto os que
    # apontam para o sentinela da igreja quanto os que ficaram sem vínculo.
    if str(params.get('unassigned', '')).strip() in ('1', 'true', 'True'):
        qs = qs.filter(
            Q(discipler__isnull=True) | Q(discipler__is_sentinel=True),
        )

    raw_discipler = str(params.get('discipler', '')).strip()
    if raw_discipler and raw_discipler.lower() not in ('none', 'null'):
        if raw_discipler.lower() == 'me':
            # "Meus visitantes": o filtro é resolvido no servidor para que a
            # interface não precise expor o id do membro da sessão.
            own = resolve_own_member(request.user) if request is not None else None
            qs = qs.filter(discipler_id=own.id) if own is not None else Member.objects.none()
        else:
            try:
                qs = qs.filter(discipler_id=int(raw_discipler))
            except (TypeError, ValueError):
                pass

    today = date.today()
    try:
        if params.get('age_min'):
            cutoff = date(today.year - int(params['age_min']), today.month, today.day)
            qs = qs.filter(birth_date__lte=cutoff)
        if params.get('age_max'):
            cutoff = date(today.year - int(params['age_max']) - 1, today.month, today.day)
            qs = qs.filter(birth_date__gte=cutoff)
    except ValueError:
        pass
    return qs


class MemberListPagination(PageNumberPagination):
    """Paginação da listagem de membros (ativa com `?paginate=1`)."""

    page_size = 25
    page_size_query_param = 'page_size'
    max_page_size = 200


class MemberAlertsPagination(PageNumberPagination):
    """Paginação fixa da lista de membros com pendências de cadastro."""

    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


class WorshipServicePagination(PageNumberPagination):
    """Paginação do registro de cultos (ativa com `?paginate=1`)."""

    page_size = 25
    page_size_query_param = 'page_size'
    max_page_size = 200


class DocumentListPagination(PageNumberPagination):
    """Paginação das listagens de documentos/registros (inventário, atas,
    certificados). Ativa com `?paginate=1`.

    O default de 10 casa com a primeira opção do seletor "por página" do
    frontend, para a troca de paginação cliente→servidor não mudar o que o
    usuário vê ao abrir a tela.
    """

    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


class OptionalPaginationMixin:
    """Paginação por demanda nas listagens.

    Sem `?paginate=1` a resposta continua sendo o array completo —essencial
    para os pickers (seleção de material em empréstimo) e para os consumidores
    que já esperam lista plana. Com `?paginate=1` vira `{count, results}` e o
    frontend pagina no servidor.
    """

    pagination_class = None
    paginated_pagination_class = DocumentListPagination

    def list(self, request, *args, **kwargs):
        if request.query_params.get('paginate') == '1':
            self.pagination_class = self.paginated_pagination_class
        return super().list(request, *args, **kwargs)


def _annotate_blocked_card_link(queryset):
    """Anota se o membro tem link bloqueado ainda sem substituto.

    Espelha a regra de `services.compute_church_alerts`: um link novo para o
    mesmo telefone resolve o alerta e deixa de marcar o membro.
    """
    newer = CardAccessLink.objects.filter(
        church_id=OuterRef('church_id'),
        recipient_phone=OuterRef('recipient_phone'),
        created_at__gt=OuterRef('created_at'),
    )
    blocked = (
        CardAccessLink.objects.filter(
            anchor_member_id=OuterRef('pk'),
            state=CardAccessLink.State.BLOCKED,
        )
        .annotate(has_newer=Exists(newer))
        .filter(Q(recipient_phone__isnull=True) | Q(has_newer=False))
    )
    return queryset.annotate(card_link_blocked=Exists(blocked))


class MemberSelfViewSet(viewsets.ModelViewSet):
    """CRUD de membros da igreja ativa (Secretaria/Pastor/Admin). Sem dados
    financeiros.

    `list` retorna todos quando chamado sem `paginate`, e paginado
    ({count, next, previous, results}) quando `?paginate=1`. Os filtros
    (search/status/area/education/marital_status/church_entry) aplicam-se
    nos dois modos.
    """

    serializer_class = MemberSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'INTERCESSAO', 'LIDER')]
    pagination_class = None

    def get_permissions(self):
        """INTERCESSAO e MEMBRO têm acesso de acolhimento (funil pastoral).

        O MEMBRO atua somente sobre os visitantes sob sua responsabilidade —
        o recorte é aplicado em `get_queryset` e nas actions, não aqui.

        As actions com `permission_classes` no decorator (ex.: `stage`,
        `disciplers`, `prepare-whatsapp`) mantêm as prórpias regras; o MEMBRO
        é liberado nelas de forma pontual nos respectivos decorators.
        """
        if self.action == 'alerts':
            return [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')()]
        if self.action in ('create', 'update', 'partial_update', 'destroy'):
            return [IsChurchRole(
                'PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER', 'MEMBRO', 'LIDER_GC',
            )()]
        if self.request and self.request.method in SAFE_METHODS:
            return [IsChurchRole(
                'PASTOR', 'SECRETARIA', 'TESOUREIRO', 'INTERCESSAO', 'LIDER', 'MEMBRO', 'LIDER_GC',
            )()]
        return super().get_permissions()

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        if self.request.method in SAFE_METHODS:
            index = getattr(self, '_member_analysis_index', None)
            if index is None:
                index = services.build_member_analysis_index(
                    self.get_member_analysis_scope()
                )
            context['member_analysis_index'] = index
        return context

    def get_member_analysis_scope(self):
        user = self.request.user
        church = user.church
        if church is None:
            return Member.objects.none()
        qs = (
            Member.objects.filter(church=church)
            .exclude(is_sentinel=True)
            .prefetch_related('relatives', 'ministry_areas')
            .order_by('name')
        )
        qs = _annotate_blocked_card_link(qs)
        if not can_view_all_members(user, church):
            role = user.get_role_for(church)
            if role == 'LIDER_GC':
                return qs
            own = resolve_own_member(user)
            if own is None:
                return Member.objects.none()
            unassigned_intake = (
                Q(
                    lifecycle_stage__in=[
                        Member.LifecycleStage.VISITOR,
                        Member.LifecycleStage.INTEGRATION,
                    ]
                )
                & (Q(discipler__isnull=True) | Q(discipler__is_sentinel=True))
            )
            qs = qs.filter(Q(discipler_id=own.id) | unassigned_intake)
        return qs

    def list(self, request, *args, **kwargs):
        if request.query_params.get('paginate') != '1':
            return super().list(request, *args, **kwargs)
        self.pagination_class = MemberListPagination
        return super().list(request, *args, **kwargs)

    @action(detail=False, methods=['get'], url_path='alerts')
    def alerts(self, request, *args, **kwargs):
        scope = (
            self.get_member_analysis_scope()
            .select_related('church', 'discipler')
            .prefetch_related('ministry_areas', 'relatives')
            .order_by('name')
        )
        index = services.build_member_analysis_index(scope)
        self._member_analysis_index = index
        filtered = apply_member_filters(scope, request.query_params, request)
        members_with_issues = [
            member
            for member in filtered
            if services.member_analysis(member, index)['has_issues']
        ]
        paginator = MemberAlertsPagination()
        page = paginator.paginate_queryset(members_with_issues, request, view=self)
        serializer = self.get_serializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def get_queryset(self):
        user = self.request.user
        church = user.church
        if church is None:
            return Member.objects.none()
        # O sentinela da igreja é infraestrutura interna e nunca aparece na lista.
        qs = (
            Member.objects.filter(church=church)
            .exclude(is_sentinel=True)
            .select_related('church', 'discipler')
            .prefetch_related('ministry_areas', 'relatives')
            .order_by('name')
        )
        qs = _annotate_blocked_card_link(qs)
        if not can_view_all_members(user, church):
            role = user.get_role_for(church)
            if role == 'LIDER_GC':
                # Líder de GC precisa listar membros cadastrados para adicioná-los ao seu GC.
                return apply_member_filters(qs, self.request.query_params, self.request)
            # Membro comum: somente os visitantes sob sua responsabilidade.
            own = resolve_own_member(user)
            if own is None:
                return Member.objects.none()
            unassigned_intake = (
                Q(
                    lifecycle_stage__in=[
                        Member.LifecycleStage.VISITOR,
                        Member.LifecycleStage.INTEGRATION,
                    ]
                )
                & (Q(discipler__isnull=True) | Q(discipler__is_sentinel=True))
            )
            if self.action == 'list':
                unassigned = str(
                    self.request.query_params.get('unassigned', '')
                ).strip() in ('1', 'true', 'True')
                if unassigned:
                    qs = qs.filter(unassigned_intake)
                else:
                    qs = qs.filter(discipler_id=own.id)
            else:
                qs = qs.filter(Q(discipler_id=own.id) | unassigned_intake)
        return apply_member_filters(qs, self.request.query_params, self.request)

    def create(self, request, *args, **kwargs):
        if not can_view_all_members(request.user, request.user.church):
            own = resolve_own_member(request.user)
            if own is None:
                raise PermissionDenied('Vínculo de membro não encontrado.')
            data = request.data.copy()
            data['discipler'] = own.pk
            data.setdefault('lifecycle_stage', Member.LifecycleStage.VISITOR)
            serializer = self.get_serializer(data=data)
            serializer.is_valid(raise_exception=True)
            self.perform_create(serializer)
            headers = self.get_success_headers(serializer.data)
            return Response(
                serializer.data, status=status.HTTP_201_CREATED, headers=headers,
            )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        church = self.request.user.church
        if not can_view_all_members(self.request.user, church):
            # Membro comum registra apenas visitantes e assume a
            # responsabilidade por eles no ato da criação.
            own = resolve_own_member(self.request.user)
            if own is None:
                raise PermissionDenied('Vínculo de membro não encontrado.')
            stage = serializer.validated_data.get('lifecycle_stage')
            if stage not in (
                Member.LifecycleStage.VISITOR,
                Member.LifecycleStage.INTEGRATION,
            ):
                raise PermissionDenied(
                    'Membros só podem registrar visitantes no funil de acolhimento.'
                )
            serializer.validated_data['discipler'] = own
        serializer.save(church=church)

    def perform_update(self, serializer):
        if not can_edit_member_card_delivery(
            self.request.user, self.request.user.church,
        ):
            serializer.validated_data.pop('card_physical_received', None)
            serializer.validated_data.pop('card_digital_received', None)
        if not can_view_all_members(
            self.request.user, self.request.user.church,
        ):
            if serializer.instance.lifecycle_stage not in (
                Member.LifecycleStage.VISITOR,
                Member.LifecycleStage.INTEGRATION,
            ):
                raise PermissionDenied(
                    'Você só pode editar visitantes sob seu acompanhamento.'
                )
            # O membro não transfere a responsabilidade nem promove o estágio
            # direto pelo formulário — quem faz isso é a equipe de operação.
            serializer.validated_data.pop('discipler', None)
            serializer.validated_data.pop('lifecycle_stage', None)
        serializer.save()

    def perform_destroy(self, instance):
        if not can_view_all_members(
            self.request.user, self.request.user.church,
        ):
            if instance.lifecycle_stage not in (
                Member.LifecycleStage.VISITOR,
                Member.LifecycleStage.INTEGRATION,
            ):
                raise PermissionDenied(
                    'Você só pode remover visitantes sob seu acompanhamento.'
                )
        instance.delete()

    @action(
        detail=False, methods=['get'], url_path='disciplers',
        permission_classes=[IsChurchRole(
            'PASTOR', 'SECRETARIA', 'TESOUREIRO', 'INTERCESSAO', 'LIDER', 'MEMBRO',
        )],
    )
    def disciplers(self, request):
        """Membros elegíveis a receber a responsabilidade de um visitante.

        Elegível = mesma igreja, `status` Ativo e estágio Membro Ativo. Não
        exige conta de acesso: um responsável ainda sem `Member.user` pode ser
        designado, apenas não receberá os alertas da Fase 2 até ser vinculado.
        Um `MEMBRO` sem cargo vê apenas a si mesmo.
        """
        church = request.user.church
        if church is None:
            return Response([])
        members = (
            Member.objects.filter(
                church=church,
                status=Member.Status.ACTIVE,
                lifecycle_stage=Member.LifecycleStage.ACTIVE,
            )
            .exclude(is_sentinel=True)
            .order_by('name')
        )
        if not can_view_all_members(request.user, church):
            own = resolve_own_member(request.user)
            if own is None:
                return Response([])
            members = members.filter(pk=own.pk)
        return Response(DiscipleOptionSerializer(members, many=True).data)

    @action(
        detail=True, methods=['post'], url_path='prepare-whatsapp',
        permission_classes=[IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER', 'MEMBRO')],
    )
    def prepare_whatsapp(self, request, pk=None):
        """Prepara uma mensagem semiautomática de WhatsApp para o membro.

        Recebe `template_id` (modelo ativo da igreja) **ou** `custom_text`
        (mensagem personalizada), interpola os tokens, valida o telefone,
        monta a URL `wa.me`, registra o contato em `MemberContactLog` e
        atualiza `last_contact_at`. A secretaria abre a URL em nova aba.
        """
        member = self.get_object()
        church = request.user.church
        payload = request.data or {}

        template_id = payload.get('template_id')
        custom_text = (payload.get('custom_text') or '').strip()
        category = (payload.get('category') or '').upper()
        kind = (payload.get('kind') or MemberContactLog.Kind.WHATSAPP_AUTO).upper()

        if category and category not in MessageTemplate.Category.values:
            raise ValidationError({'category': 'Categoria inválida.'})
        if kind not in MemberContactLog.Kind.values:
            raise ValidationError({'kind': 'Origem inválida.'})

        if template_id is not None:
            template = get_object_or_404(
                MessageTemplate.objects.filter(church=church), pk=template_id
            )
            message = services.render_message_template(
                template.content, member, church
            )
            category = category or template.category
        elif custom_text:
            message = services.render_message_template(custom_text, member, church)
            category = category or MessageTemplate.Category.CUSTOM
        else:
            raise ValidationError(
                {'template_id': 'Informe um modelo ou o texto personalizado.'}
            )
        if not category:
            category = MessageTemplate.Category.CUSTOM

        digits = services.normalize_whatsapp_phone(member.phone)
        if not digits:
            raise ValidationError(
                {'phone': 'O membro não possui telefone válido para WhatsApp.'}
            )

        whatsapp_url = services.build_whatsapp_url(member.phone, message)

        MemberContactLog.objects.create(
            member=member,
            church=church,
            contacted_by=request.user,
            kind=kind,
            category=category,
            message_content=message,
        )
        member.last_contact_at = timezone.now()
        member.save(update_fields=['last_contact_at', 'updated_at'])

        return Response({
            'member_id': member.id,
            'whatsapp_url': whatsapp_url,
            'formatted_message': message,
        })

    @action(
        detail=True, methods=['patch'], url_path='stage',
        permission_classes=[IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER', 'MEMBRO')],
    )
    def stage(self, request, pk=None):
        """Move o membro entre os estágios do funil pastoral."""
        member = self.get_object()
        stage_value = (
            (request.data or {}).get('lifecycle_stage')
            or (request.data or {}).get('stage')
        )
        if not stage_value or stage_value not in Member.LifecycleStage.values:
            raise ValidationError({'lifecycle_stage': 'Estágio inválido.'})
        if not can_view_all_members(request.user, request.user.church) and stage_value not in (
            Member.LifecycleStage.VISITOR,
            Member.LifecycleStage.INTEGRATION,
        ):
            # MEMBRO sem cargo acompanha o visitante apenas nas etapas de
            # acolhimento; integrar à membresia é função da equipe.
            raise PermissionDenied(
                'Membros só podem mover entre as etapas de acolhimento.'
            )
        member.lifecycle_stage = stage_value
        member.save(update_fields=['lifecycle_stage', 'updated_at'])
        return Response({
            'id': member.id,
            'lifecycle_stage': member.lifecycle_stage,
            'lifecycle_stage_display': member.get_lifecycle_stage_display(),
        })


class MemberImportInspectView(APIView):
    """Inspeciona a planilha do rol e sugere o mapeamento de colunas."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request):
        file = request.FILES.get('file')
        if file is None:
            raise ValidationError({'file': 'Envie um arquivo.'})
        if request.user.church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        try:
            inspection = services.inspect_members_sheet(file)
        except Exception:  # noqa: BLE001
            raise ValidationError(
                {'file': 'Não foi possível ler a planilha. Use .xlsx, .xls ou .csv.'}
            )
        return Response(inspection)


class MemberImportView(APIView):
    """Importa o rol de membros (dry_run=1 apenas simula, sem gravar)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request):
        file = request.FILES.get('file')
        if file is None:
            raise ValidationError({'file': 'Envie um arquivo.'})
        if request.user.church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        dry_run = str(request.data.get('dry_run', '')).lower() in ('1', 'true', 'yes')
        mapping_raw = request.data.get('mapping')
        mapping = {}
        if mapping_raw:
            if isinstance(mapping_raw, str):
                import json  # noqa: PLC0415
                try:
                    mapping = json.loads(mapping_raw)
                except json.JSONDecodeError:
                    raise ValidationError({'mapping': 'Mapeamento inválido.'})
            else:
                mapping = dict(mapping_raw)
        result = services.import_member_rows(
            request.user.church,
            file,
            mapping,
            dry_run=dry_run,
        )
        if result['errors'] and not dry_run:
            raise ValidationError({'errors': result['errors']})
        return Response(result)


class MessageTemplateViewSet(viewsets.ModelViewSet):
    """CRUD dos modelos de mensagem da igreja ativa (Secretaria/Pastor)."""

    serializer_class = MessageTemplateSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]
    pagination_class = None

    def get_permissions(self):
        # MEMBRO sem cargo consulta os modelos ativos para usar o fluxo de
        # WhatsApp do funil; a gestão (criar/editar/apagar) segue da equipe.
        if self.request and self.request.method in SAFE_METHODS:
            return [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER', 'MEMBRO')()]
        return super().get_permissions()

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return MessageTemplate.objects.none()
        return MessageTemplate.objects.filter(church=church).order_by(
            'category', 'title'
        )


class MinistryAreaViewSet(viewsets.ModelViewSet):
    """CRUD das áreas de atuação da igreja ativa (Secretaria/Pastor/Admin)."""

    serializer_class = MinistryAreaSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return MinistryArea.objects.none()
        return MinistryArea.objects.filter(church=church).order_by('name')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)


class StorageLocationViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    """CRUD dos locais de armazenamento da igreja ativa."""

    serializer_class = StorageLocationSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return StorageLocation.objects.none()
        return StorageLocation.objects.filter(church=church).order_by('name')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)


class MaterialItemViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    """CRUD dos materiais/equipamentos do inventário da igreja ativa.

    Filtros:
    - `?search=<texto>` (nome ou descrição).
    - `?location=<id>` (local de armazenamento).
    """

    serializer_class = MaterialItemSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return MaterialItem.objects.none()
        qs = MaterialItem.objects.filter(church=church).select_related('location')
        params = self.request.query_params
        location = params.get('location')
        if location and location.isdigit():
            qs = qs.filter(location_id=int(location))
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(description__icontains=search)
                | Q(location__name__icontains=search)
            )
        # `current_loan` é serializado item a item; sem o prefetch a página
        # inteira viraria uma query por linha.
        return qs.prefetch_related(
            Prefetch(
                'loans',
                queryset=Loan.objects.filter(returned_at__isnull=True)
                .select_related('member')
                .order_by('-borrowed_at', '-id'),
                to_attr='open_loans_cache',
            )
        ).order_by('name')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    def perform_destroy(self, instance):
        if instance.loans.exists():
            raise ValidationError(
                'O material possui empréstimos registrados e não pode ser excluído.'
            )
        instance.delete()


class LoanViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    """CRUD dos empréstimos de materiais/equipamentos da igreja ativa.

    Filtros:
    - `?status=open|overdue|returned` (situação calculada; ausente = todas).
      `open` = ainda não devolvido (inclui atrasados, como a aba "Abertos");
      `overdue` = não devolvido com prazo vencido.
    - `?item=<id>` (material emprestado).
    """

    serializer_class = LoanSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return Loan.objects.none()
        params = self.request.query_params
        qs = Loan.objects.filter(church=church).select_related('item', 'member')

        status_filter = (params.get('status') or '').strip()
        today = timezone.localdate()
        if status_filter == 'open':
            qs = qs.filter(returned_at__isnull=True)
        elif status_filter == 'overdue':
            qs = qs.filter(returned_at__isnull=True, expected_return__lt=today)
        elif status_filter == 'returned':
            qs = qs.filter(returned_at__isnull=False)

        item = params.get('item')
        if item and item.isdigit():
            qs = qs.filter(item_id=int(item))

        # Mesma ordem da tela: em aberto por prazo (vencendo primeiro) e,
        # depois, devolvidos do mais recente para o mais antigo.
        return qs.annotate(
            open_group=Case(
                When(returned_at__isnull=True, then=0),
                default=1,
                output_field=IntegerField(),
            ),
            open_due=Case(
                When(returned_at__isnull=True, then=F('expected_return')),
                default=Value(None),
                output_field=DateField(),
            ),
            closed_at=Case(
                When(returned_at__isnull=False, then=F('returned_at')),
                default=Value(None),
                output_field=DateTimeField(),
            ),
        ).order_by('open_group', 'open_due', '-closed_at', '-id')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church, created_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(church=self.request.user.church)

    @action(detail=True, methods=['post'], url_path='return')
    def return_item(self, request, pk=None):
        """Registra a baixa da devolução do empréstimo."""
        loan = self.get_object()
        if loan.returned_at is not None:
            return Response(
                {'detail': 'Este empréstimo já foi devolvido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        loan.returned_at = timezone.now()
        loan.returned_by = request.user
        loan.save(update_fields=['returned_at', 'returned_by', 'updated_at'])
        return Response(self.get_serializer(loan).data)


class WorshipServiceViewSet(viewsets.ModelViewSet):
    """Registro de cultos da igreja ativa (livro de cultos).

    Disponível a todos os perfis com igreja ativa (sem restrição de papel).

    Filtros:
    - `?start_date=<YYYY-MM-DD>` / `?end_date=<YYYY-MM-DD>` (período do culto;
      datas inválidas são ignoradas);
    - `?service_type=<CELEBRACAO|DOUTRINA|ORACAO|VIGILIA|CEIA|ESCOLA_BIBLICA|JOVENS|OUTRO>`;
    - `?search=<texto>` (tema, pregador, dirigente, texto bíblico ou observações).
    """

    serializer_class = WorshipServiceSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return WorshipService.objects.none()
        qs = WorshipService.objects.filter(church=church)
        params = self.request.query_params
        start = _query_date(params.get('start_date'))
        if start:
            qs = qs.filter(date__gte=start)
        end = _query_date(params.get('end_date'))
        if end:
            qs = qs.filter(date__lte=end)
        service_type = (params.get('service_type') or '').strip()
        if service_type in dict(WorshipService.ServiceType.choices):
            qs = qs.filter(service_type=service_type)
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(theme__icontains=search)
                | Q(preacher__icontains=search)
                | Q(presider__icontains=search)
                | Q(scripture__icontains=search)
                | Q(notes__icontains=search)
            )
        return qs.order_by('-date', '-id')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('paginate') != '1':
            return super().list(request, *args, **kwargs)
        self.pagination_class = WorshipServicePagination
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church, created_by=self.request.user)


class GrowthGroupViewSet(viewsets.ModelViewSet):
    """Gestão dos Grupos de Crescimento (GCs) da igreja ativa.

    RBAC: leitura para todos os autenticados; criar/editar para secretaria,
    tesoureiro, pastor e admin; excluir estritamente para secretaria, pastor
    e admin (tesoureiro NÃO pode excluir) — ver `GrowthGroupPermission`.

    Filtros:
    - `?search=<texto>` (nome do GC, nome do líder ou endereço — logradouro/bairro/cidade/CEP);
    - `?weekday=<0..4>` (dia de encontro permitido).
    """

    serializer_class = GrowthGroupSerializer
    permission_classes = [GrowthGroupPermission]
    pagination_class = None
    # Usado só pela action `join` (ver `get_throttles`).
    throttle_scope = 'growth_group_join'

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return GrowthGroup.objects.none()
        qs = GrowthGroup.objects.filter(church=church).select_related(
            'church', 'leader', 'host', 'created_by',
        ).annotate(
            member_count=Count(
                'memberships',
                filter=Q(memberships__status=GrowthGroupMembership.Status.ACTIVE),
            ),
        )
        # Líder de GC específico: visualiza apenas o(s) GC(s) sob sua liderança.
        user = self.request.user
        role = user.get_role_for(church) if getattr(user, 'is_authenticated', False) else None
        if role == 'LIDER_GC' and not is_admin(user):
            own = resolve_own_member(user)
            if own is None:
                return GrowthGroup.objects.none()
            qs = qs.filter(leader=own)
        search = self.request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(leader__name__icontains=search)
                | Q(street__icontains=search)
                | Q(neighborhood__icontains=search)
                | Q(city__icontains=search)
                | Q(cep__icontains=search)
            )
        weekday = self.request.query_params.get('weekday')
        if weekday not in (None, ''):
            try:
                qs = qs.filter(weekday=int(weekday))
            except (TypeError, ValueError):
                qs = qs.none()
        return qs.order_by('weekday', 'name')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save()

    def get_permissions(self):
        # Inscrição e saída são ação do próprio membro, não da equipe que
        # gere os GCs; o resto segue `GrowthGroupPermission`.
        if self.action in ('join', 'leave', 'mine', 'member_groups'):
            return [permissions.IsAuthenticated()]
        return super().get_permissions()

    def get_throttles(self):
        if self.action == 'join':
            return [ScopedRateThrottle()]
        return []

    @action(detail=True, methods=['post'])
    def join(self, request, pk=None):
        """O membro logado se inscreve no GC (ou reativa a inscrição)."""
        group = self.get_object()
        own = resolve_own_member(request.user)
        if own is None:
            raise PermissionDenied(
                'Sua conta não está vinculada a um membro desta igreja.'
            )
        if not group.is_active:
            raise ValidationError({'group': 'Este grupo está inativo.'})
        if group.is_full:
            raise ValidationError({'group': 'Este grupo não tem vagas disponíveis.'})

        membership, created = GrowthGroupMembership.objects.get_or_create(
            group=group,
            member=own,
            defaults={
                'status': GrowthGroupMembership.Status.ACTIVE,
                'created_by': request.user,
            },
        )
        if not created:
            if membership.is_active:
                return Response(GrowthGroupMembershipSerializer(membership).data)
            membership.join()
        return Response(
            GrowthGroupMembershipSerializer(membership).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=['post'])
    def leave(self, request, pk=None):
        """O membro logado sai do GC mantendo o histórico da inscrição."""
        group = self.get_object()
        own = resolve_own_member(request.user)
        if own is None:
            raise PermissionDenied(
                'Sua conta não está vinculada a um membro desta igreja.'
            )
        membership = GrowthGroupMembership.objects.filter(
            group=group, member=own,
        ).first()
        if membership is None:
            raise NotFound('Inscrição não encontrada.')
        membership.leave()
        return Response(GrowthGroupMembershipSerializer(membership).data)

    @action(detail=False, methods=['get'])
    def mine(self, request):
        """GCs em que o membro logado está inscrito."""
        own = resolve_own_member(request.user)
        if own is None:
            return Response([])
        qs = GrowthGroupMembership.objects.filter(member=own).select_related(
            'group', 'member',
        )
        return Response(GrowthGroupMembershipSerializer(qs, many=True).data)

    @action(detail=True, methods=['get'])
    def members(self, request, pk=None):
        """Membros/avulsos com inscricao ativa no GC."""
        group = self.get_object()
        qs = GrowthGroupMembership.objects.filter(
            group=group,
            status=GrowthGroupMembership.Status.ACTIVE,
        ).select_related('member', 'group').order_by('member__name', 'guest_name')
        return Response(GrowthGroupMembershipSerializer(qs, many=True).data)

    @action(detail=True, methods=['post'], url_path='members/sync')
    def sync_members(self, request, pk=None):
        """Define exatamente os membros (cadastrados) ativos do GC. Nao remove avulsos."""
        group = self.get_object()
        serializer = SyncGroupMembersSerializer(
            data=request.data,
            context={'church': request.user.church},
        )
        serializer.is_valid(raise_exception=True)
        desired = {m.id: m for m in serializer.validated_data.get('members', [])}
        existing = {
            m.member_id: m
            for m in GrowthGroupMembership.objects.filter(group=group, member__isnull=False)
        }
        role = request.user.get_role_for(request.user.church) if request.user.church else None
        can_remove = is_admin(request.user) or role in ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC')
        with transaction.atomic():
            for member_id, member in desired.items():
                membership = existing.get(member_id)
                if membership is None:
                    GrowthGroupMembership.objects.create(
                        group=group,
                        member=member,
                        status=GrowthGroupMembership.Status.ACTIVE,
                        created_by=request.user,
                    )
                elif not membership.is_active:
                    membership.join()
            if can_remove:
                for member_id, membership in existing.items():
                    if member_id not in desired and membership.is_active:
                        membership.leave()
        qs = GrowthGroupMembership.objects.filter(
            group=group,
            status=GrowthGroupMembership.Status.ACTIVE,
        ).select_related('member', 'group').order_by('member__name', 'guest_name')
        return Response(GrowthGroupMembershipSerializer(qs, many=True).data)

    @action(detail=True, methods=['post'], url_path='guests')
    def add_guest(self, request, pk=None):
        """Adiciona participante avulso (nome + data nascimento) ao GC."""
        group = self.get_object()
        serializer = GrowthGroupGuestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data['guest_name']
        birth = serializer.validated_data.get('guest_birth_date')
        existing_qs = GrowthGroupMembership.objects.filter(
            group=group, member__isnull=True, guest_name__iexact=name,
        )
        if birth is None:
            existing_qs = existing_qs.filter(guest_birth_date__isnull=True)
        else:
            existing_qs = existing_qs.filter(guest_birth_date=birth)
        existing = existing_qs.first()
        if existing:
            if not existing.is_active:
                existing.guest_name = name
                existing.guest_birth_date = birth
                existing.status = GrowthGroupMembership.Status.ACTIVE
                existing.left_at = None
                existing.save(update_fields=['guest_name', 'guest_birth_date', 'status', 'left_at', 'updated_at'])
                return Response(GrowthGroupMembershipSerializer(existing).data, status=status.HTTP_200_OK)
            raise ValidationError({'detail': 'Este participante avulso ja esta no grupo.'})
        membership = GrowthGroupMembership.objects.create(
            group=group,
            member=None,
            guest_name=name,
            guest_birth_date=birth,
            status=GrowthGroupMembership.Status.ACTIVE,
            created_by=request.user,
        )
        return Response(GrowthGroupMembershipSerializer(membership).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['patch', 'delete'], url_path=r'guests/(?P<membership_id>\d+)')
    def manage_guest(self, request, pk=None, membership_id=None):
        """Edita ou remove participante avulso do GC."""
        group = self.get_object()
        membership = get_object_or_404(
            GrowthGroupMembership.objects.select_related('member', 'group'),
            pk=membership_id, group=group, member__isnull=True,
        )
        if request.method.lower() == 'delete':
            role = request.user.get_role_for(request.user.church) if request.user.church else None
            can_remove = is_admin(request.user) or role in ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC', 'LIDER_GC')
            if not can_remove:
                raise PermissionDenied('Você não tem permissão para remover participantes do GC.')
            membership.leave()
            return Response(status=status.HTTP_204_NO_CONTENT)
        serializer = GrowthGroupGuestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data['guest_name']
        birth = serializer.validated_data.get('guest_birth_date')
        dup_qs = GrowthGroupMembership.objects.filter(group=group, member__isnull=True, guest_name__iexact=name).exclude(pk=membership.pk)
        dup_qs = dup_qs.filter(guest_birth_date__isnull=True) if birth is None else dup_qs.filter(guest_birth_date=birth)
        if dup_qs.exists():
            raise ValidationError({'detail': 'Já existe um participante avulso com esses dados.'})
        membership.guest_name = name
        membership.guest_birth_date = birth
        try:
            membership.save(update_fields=['guest_name', 'guest_birth_date', 'updated_at'])
        except Exception:
            raise ValidationError({'detail': 'Nao foi possivel salvar. Verifique se ja existe um avulso com esses dados.'})
        return Response(GrowthGroupMembershipSerializer(membership).data)

    @action(detail=True, methods=['post', 'delete'], url_path=r'members/(?P<member_id>\d+)/leave')
    def leave_member(self, request, pk=None, member_id=None):
        """Remove (marca saida) um membro cadastrado do GC."""
        group = self.get_object()
        role = request.user.get_role_for(request.user.church) if request.user.church else None
        can_remove = is_admin(request.user) or role in ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC', 'LIDER_GC')
        if not can_remove:
            raise PermissionDenied('Você não tem permissão para remover participantes do GC.')
        membership = get_object_or_404(
            GrowthGroupMembership.objects.select_related('member', 'group'),
            group=group, member_id=member_id,
        )
        if membership.is_active:
            membership.leave()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'], url_path='member-groups')
    def member_groups(self, request):
        """Inscrições de um membro específico (todas as situações)."""
        church = request.user.church
        member_id = request.query_params.get('member')
        if not member_id or not str(member_id).isdigit():
            raise ValidationError({'member': 'Informe o membro.'})
        member = Member.objects.filter(pk=member_id, church=church).first()
        if member is None:
            raise NotFound('Membro não encontrado.')
        qs = GrowthGroupMembership.objects.filter(
            member=member,
        ).select_related('member', 'group').order_by('group__name')
        return Response(GrowthGroupMembershipSerializer(qs, many=True).data)

    @action(detail=False, methods=['post'], url_path='sync-member')
    def sync_member(self, request):
        """Define exatamente os GCs ativos do membro informado."""
        serializer = SyncMemberGroupsSerializer(
            data=request.data,
            context={'church': request.user.church},
        )
        serializer.is_valid(raise_exception=True)
        member = serializer.validated_data['member']
        groups = serializer.validated_data.get('groups', [])
        desired = {g.id: g for g in groups}
        existing = {
            m.group_id: m
            for m in GrowthGroupMembership.objects.filter(member=member)
        }
        with transaction.atomic():
            for group_id, group in desired.items():
                membership = existing.get(group_id)
                if membership is None:
                    GrowthGroupMembership.objects.create(
                        group=group,
                        member=member,
                        status=GrowthGroupMembership.Status.ACTIVE,
                        created_by=request.user,
                    )
                elif not membership.is_active:
                    membership.join()
            for group_id, membership in existing.items():
                if group_id not in desired and membership.is_active:
                    membership.leave()
        qs = GrowthGroupMembership.objects.filter(
            member=member,
            status=GrowthGroupMembership.Status.ACTIVE,
        ).select_related('member', 'group').order_by('group__name')
        return Response(GrowthGroupMembershipSerializer(qs, many=True).data)

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Indicadores dos cards da dashboard executiva de GCs."""
        qs = self.get_queryset()
        total_active = qs.filter(is_active=True).count()
        total_leaders = (
            qs.filter(is_active=True).values('leader').distinct().count()
        )
        most_frequent_day = None
        by_day = (
            qs.filter(is_active=True)
            .values('weekday')
            .annotate(n=Count('id'))
            .order_by('-n', 'weekday')
        )
        if by_day:
            most_frequent_day = by_day[0]['weekday']

        with_coords = list(
            qs.filter(latitude__isnull=False, longitude__isnull=False)
        )
        coverage = len(with_coords)

        # Sobreposição: pares de GCs cuja distância < r1 + r2.
        overlaps = 0
        overlap_ids = set()
        for i in range(len(with_coords)):
            a = with_coords[i]
            for b in with_coords[i + 1:]:
                distance = _haversine_m(
                    a.latitude, a.longitude, b.latitude, b.longitude
                )
                if distance < (a.radius_meters + b.radius_meters):
                    overlaps += 1
                    overlap_ids.add(a.id)
                    overlap_ids.add(b.id)

        total_members = (
            GrowthGroupMembership.objects.filter(
                group__in=qs,
                status=GrowthGroupMembership.Status.ACTIVE,
            ).values('member').distinct().count()
        )

        return Response(
            {
                'total_active': total_active,
                'total_leaders': total_leaders,
                'most_frequent_day': most_frequent_day,
                'coverage': coverage,
                'overlap_count': overlaps,
                'overlap_ids': sorted(overlap_ids),
                'total_members': total_members,
            }
        )


class ChurchMinutesViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    """Gestão de atas da igreja ativa, com PDF opcional e link público.

    Disponível a todos os perfis com igreja ativa (sem restrição de papel).

    Filtros:
    - `?start_date=<YYYY-MM-DD>` / `?end_date=<YYYY-MM-DD>` (período da reunião;
      datas inválidas são ignoradas);
    - `?meeting_type=<ASSEMBLEIA_GERAL|ASSEMBLEIA_EXTRAORDINARIA|DIRETORIA|CONSELHO|OUTRO>`;
    - `?search=<texto>` (título, local, redator, participantes ou texto da ata).
    """

    serializer_class = ChurchMinutesSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return ChurchMinutes.objects.none()
        qs = ChurchMinutes.objects.filter(church=church)
        params = self.request.query_params
        start = _query_date(params.get('start_date'))
        if start:
            qs = qs.filter(meeting_date__gte=start)
        end = _query_date(params.get('end_date'))
        if end:
            qs = qs.filter(meeting_date__lte=end)
        meeting_type = (params.get('meeting_type') or '').strip()
        if meeting_type in dict(ChurchMinutes.MeetingType.choices):
            qs = qs.filter(meeting_type=meeting_type)
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(location__icontains=search)
                | Q(recorder__icontains=search)
                | Q(participants__icontains=search)
                | Q(content__icontains=search)
            )
        return qs.order_by('-meeting_date', '-id')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church, created_by=self.request.user)

    @action(detail=True, methods=['post'], url_path='regenerate-hash')
    def regenerate_hash(self, request, pk=None):
        """Regenera o hash público da ata (invalida a URL anterior)."""
        minutes = self.get_object()
        minutes.regenerate_public_hash()
        return Response(self.get_serializer(minutes).data)

    @action(detail=True, methods=['get'], url_path='pdf')
    def download_pdf(self, request, pk=None):
        """Download autenticado do PDF da ata."""
        minutes = self.get_object()
        if not minutes.pdf:
            return Response(
                {'detail': 'Esta ata não possui PDF anexado.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return FileResponse(
            minutes.pdf.open('rb'),
            as_attachment=True,
            filename=os.path.basename(minutes.pdf.name or 'ata.pdf'),
        )


class ChurchPublicLinkViewSet(viewsets.ModelViewSet):
    """CRUD de links públicos da igreja ativa (PASTOR / SECRETARIA)."""

    serializer_class = ChurchPublicLinkSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]
    pagination_class = None

    DEFAULT_LINKS = (
        (ChurchPublicLink.LinkType.CALENDAR, 'Agenda de Cultos', 'calendar'),
        (ChurchPublicLink.LinkType.MEMBERSHIP, 'Ficha de Membro / Cadastro', 'user-plus'),
        (ChurchPublicLink.LinkType.PRAYER, 'Pedido de Oração', 'pray'),
        (ChurchPublicLink.LinkType.VISITOR, 'Cadastro de Visitante', 'user-heart'),
        (ChurchPublicLink.LinkType.GROWTH_GROUPS, 'Grupos de Crescimento', 'users'),
    )

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return ChurchPublicLink.objects.none()
        return ChurchPublicLink.objects.filter(church=church).order_by('order', 'id')

    def list(self, request, *args, **kwargs):
        self._ensure_defaults(request.user.church)
        return super().list(request, *args, **kwargs)

    def _ensure_defaults(self, church):
        """Garante os links padrão do painel, preservando a ordem existente.

        Novos tipos de sistema são inseridos de forma idempotente e o
        visitante é posicionado adjacente ao pedido de oração, sem o
        deslocamento em massa que o comportamento anterior fazia.
        """
        if church is None:
            return
        defaults_by_type = {lt: (lt, title, icon) for lt, title, icon in self.DEFAULT_LINKS}
        with transaction.atomic():
            stored = {
                link.link_type: link
                for link in church.public_links.filter(link_type__in=list(defaults_by_type.keys()))
            }
            missing_types = [lt for lt, _, _ in self.DEFAULT_LINKS if lt not in stored]
            if missing_types:
                max_order = church.public_links.aggregate(m=Max('order'))['m']
                next_order = (max_order if max_order is not None else -1) + 1
                for lt in missing_types:
                    link_type, title, icon = defaults_by_type[lt]
                    stored[lt] = ChurchPublicLink.objects.create(
                        church=church,
                        title=title,
                        link_type=link_type,
                        icon_key=icon,
                        order=next_order,
                        highlight=False,
                    )
                    next_order += 1

            visitor = stored.get(ChurchPublicLink.LinkType.VISITOR)
            prayer = stored.get(ChurchPublicLink.LinkType.PRAYER)
            if visitor and prayer and visitor.order != prayer.order + 1:
                desired = prayer.order + 1
                if visitor.order < desired:
                    (church.public_links
                     .filter(order__gt=visitor.order, order__lte=desired)
                     .exclude(pk=visitor.pk)
                     .update(order=F('order') - 1))
                else:
                    (church.public_links
                     .filter(order__gte=desired, order__lt=visitor.order)
                     .exclude(pk=visitor.pk)
                     .update(order=F('order') + 1))
                visitor.order = desired
                visitor.save(update_fields=['order'])
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def perform_create(self, serializer):
        church = self.request.user.church
        count = ChurchPublicLink.objects.filter(church=church).count()
        serializer.save(church=church, order=count)

    @action(detail=False, methods=['post'])
    def reorder(self, request):
        """Recebe `{"order": [5, 3, 1]}` e atualiza a ordem em bloco."""
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Nenhuma igreja ativa.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ids = request.data.get('order', [])
        if not isinstance(ids, list):
            raise ValidationError({'order': 'Esperado uma lista de IDs.'})
        with transaction.atomic():
            links = {
                l.id: l
                for l in ChurchPublicLink.objects.filter(church=church, id__in=ids)
            }
            for position, pk in enumerate(ids):
                link = links.get(pk)
                if link is None:
                    continue
                ChurchPublicLink.objects.filter(pk=pk).update(order=position)
        return Response({'status': 'ok'}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get', 'patch'], url_path='config')
    def config(self, request):
        """Consulta e edição da configuração de links da igreja."""
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Nenhuma igreja ativa.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if request.method == 'PATCH':
            serializer = ChurchLinksConfigSerializer(
                church, data=request.data, partial=True,
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)
        return Response(ChurchLinksConfigSerializer(church).data)


class PublicMinutesView(APIView):
    """Consulta pública de uma ata pelo hash (sem autenticação)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, hash):
        try:
            minutes = ChurchMinutes.objects.get(public_hash=hash)
        except ChurchMinutes.DoesNotExist:
            raise NotFound('Ata não encontrada.')
        return Response({
            'id': minutes.id,
            'title': minutes.title,
            'meeting_type': minutes.meeting_type,
            'meeting_type_display': minutes.get_meeting_type_display(),
            'meeting_date': minutes.meeting_date.isoformat(),
            'location': minutes.location,
            'recorder': minutes.recorder,
            'participants': minutes.participants,
            'content': minutes.content,
            'has_pdf': bool(minutes.pdf),
            'church': {
                'id': minutes.church.id,
                'name': minutes.church.name,
                'city': minutes.church.city,
                'state': minutes.church.state,
            },
            'created_at': minutes.created_at.isoformat(),
        })


class PublicMinutesPdfView(APIView):
    """Download público do PDF da ata (via hash)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, hash):
        try:
            minutes = ChurchMinutes.objects.get(public_hash=hash)
        except ChurchMinutes.DoesNotExist:
            raise NotFound('Ata não encontrada.')
        if not minutes.pdf:
            raise NotFound('Ata não encontrada.')
        return FileResponse(
            minutes.pdf.open('rb'),
            as_attachment=True,
            filename=os.path.basename(minutes.pdf.name or 'ata.pdf'),
        )


class ChurchMembersViewSet(viewsets.ModelViewSet):
    """CRUD de membros de uma igreja específica da rota (Secretaria/Pastor/Admin)."""

    serializer_class = MemberSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO')]
    pagination_class = None

    def _church(self):
        church = get_object_or_404(Church, pk=self.kwargs['church_pk'])
        if not can_manage_church(self.request.user, church):
            raise PermissionDenied('Você não pode acessar os membros desta igreja.')
        return church

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self._church()
        return context

    def get_queryset(self):
        return apply_member_filters(
            Member.objects.filter(
                church=self._church(),
                is_sentinel=False,
            ).order_by('name'),
            self.request.query_params,
            self.request,
        )

    def perform_create(self, serializer):
        serializer.save(church=self._church())


def _card_link_staff_church(request, church_pk=None):
    """Igreja do staff para o link; a rota aninhada exige gestão da igreja."""
    if church_pk is None:
        church = request.user.church
        if church is None:
            raise NotFound('Igreja ativa não encontrada.')
        return church
    church = get_object_or_404(Church, pk=church_pk)
    if not can_manage_church(request.user, church):
        raise NotFound('Igreja não encontrada.')
    return church


def _card_link_staff_member(request, pk, church_pk=None):
    church = _card_link_staff_church(request, church_pk)
    return get_object_or_404(
        Member,
        pk=pk,
        church=church,
        is_sentinel=False,
    )


def _card_link_staff_link(request, pk):
    link = get_object_or_404(
        CardAccessLink.objects.select_related(
            'church', 'anchor_member', 'guardian_relative', 'session',
        ),
        pk=pk,
    )
    if not can_manage_church(request.user, link.church):
        raise NotFound('Link não encontrado.')
    return link


class MemberCardLinkOptionsView(APIView):
    """Opções de compartilhamento da carteirinha (somente staff autorizado)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]

    def get(self, request, pk, church_pk=None):
        member = _card_link_staff_member(request, pk, church_pk)
        return Response(card_links.build_staff_options(member))


class MemberCardLinkCreateView(APIView):
    """Gera o link e a mensagem de WhatsApp; devolve o token apenas aqui."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]

    def post(self, request, pk, church_pk=None):
        member = _card_link_staff_member(request, pk, church_pk)
        guardian_relative = None
        guardian_id = request.data.get('guardian_relative_id')
        if guardian_id:
            guardian_relative = MemberRelative.objects.filter(
                pk=guardian_id,
                member=member,
            ).first()
        relative = None
        relative_id = request.data.get('relative_id')
        if relative_id:
            relative = MemberRelative.objects.filter(
                pk=relative_id,
                member=member,
            ).first()
        try:
            payload = card_links.create_staff_link(
                member=member,
                link_type=request.data.get('link_type'),
                recipient_phone=request.data.get('recipient_phone') or '',
                guardian_relative=guardian_relative,
                relative=relative,
                created_by=request.user,
                include_family=bool(request.data.get('include_family')),
                acknowledge_missing_guardian=bool(
                    request.data.get('acknowledge_missing_guardian')
                ),
            )
        except card_links.CardLinkError as exc:
            return Response(
                {
                    'detail': 'Não foi possível gerar o link.',
                    'pendencies': exc.pendencies(),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(payload, status=status.HTTP_201_CREATED)


class CardLinkMarkSentView(APIView):
    """Marca o envio manual (idempotente); não afirma entrega pelo WhatsApp."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]

    def post(self, request, pk):
        link = _card_link_staff_link(request, pk)
        already_sent = link.sent_at is not None
        card_links.mark_sent(link)
        if not already_sent:
            card_links.record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_SENT,
                request=request,
                metadata={'scope_type': link.link_type},
            )
        return Response({
            'id': link.id,
            'sent_at': link.sent_at.isoformat() if link.sent_at else None,
        })


class CardLinkRevokeView(APIView):
    """Revoga o link e a sessão; a próxima abertura mostra a página genérica."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]

    def post(self, request, pk):
        link = _card_link_staff_link(request, pk)
        was_revoked = link.state == CardAccessLink.State.REVOKED
        card_links.revoke_link(link, reason='ADMIN')
        if not was_revoked:
            card_links.record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_REVOKED,
                request=request,
                metadata={
                    'scope_type': link.link_type,
                    'reason_code': 'ADMIN',
                },
            )
        return Response({
            'id': link.id,
            'state': link.state,
            'revoked_at': link.revoked_at.isoformat() if link.revoked_at else None,
        })


CARD_LINK_COOKIE = 'idb_card_link'
CARD_SESSION_COOKIE = 'idb_card_session'
CARD_LINK_COOKIE_SALT = 'accounts.card-link'
CARD_LINK_GENERIC_DETAIL = 'Link inválido.'


class PublicCardLinkView(APIView):
    """Base dos endpoints públicos: sem auth, headers fechados e erro genérico."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]

    def throttled(self, request, wait):
        raise Throttled(detail=CARD_LINK_GENERIC_DETAIL)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response['Cache-Control'] = 'no-store'
        response['Referrer-Policy'] = 'no-referrer'
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive, nosnippet'
        return response

    def generic(self, status_code=status.HTTP_404_NOT_FOUND):
        return Response(
            {'detail': CARD_LINK_GENERIC_DETAIL},
            status=status_code,
        )

    def _origin_allowed(self, request):
        origin = request.META.get('HTTP_ORIGIN')
        if not origin:
            referer = request.META.get('HTTP_REFERER')
            if referer:
                parsed = urlsplit(referer)
                origin = f'{parsed.scheme}://{parsed.netloc}'
        if not origin:
            return True
        allowed = {settings.FRONTEND_URL.rstrip('/')}
        allowed.update(
            str(value).rstrip('/')
            for value in getattr(settings, 'CORS_ALLOWED_ORIGINS', [])
        )
        return origin.rstrip('/') in allowed

    def _set_cookie(self, response, name, value, max_age):
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            httponly=True,
            secure=not settings.DEBUG,
            samesite='Lax',
            path='/',
        )
        return response

    def _clear_cookie(self, response, name):
        response.delete_cookie(
            name,
            path='/',
            samesite='Lax',
        )
        return response

    def _pre_link(self, request):
        raw = request.COOKIES.get(CARD_LINK_COOKIE)
        if not raw:
            return None
        try:
            data = signing.loads(
                raw,
                salt=CARD_LINK_COOKIE_SALT,
                max_age=int(getattr(settings, 'CARD_LINK_TTL_DAYS', 7)) * 86400,
            )
        except signing.BadSignature:
            return None
        link_id = data.get('link_id') if isinstance(data, dict) else None
        if not link_id:
            return None
        return CardAccessLink.objects.select_related(
            'church', 'anchor_member', 'guardian_relative', 'session',
        ).filter(pk=link_id).first()

    def _session_from_cookie(self, request):
        raw = request.COOKIES.get(CARD_SESSION_COOKIE)
        if not raw:
            return None
        return CardViewSession.objects.select_related(
            'link__church',
            'link__anchor_member',
            'link__guardian_relative',
        ).filter(token_hash=card_links.hash_token(raw)).first()

    def _revoke_public_link(self, link, reason, request):
        card_links.revoke_link(link, reason=reason)
        card_links.record_card_link_event(
            link,
            AuditEvent.Action.CARD_LINK_REVOKED,
            result=AuditEvent.Result.DENIED,
            request=request,
            metadata={
                'scope_type': link.link_type,
                'reason_code': reason,
            },
        )

    def _link_rate_limited(self, link, bucket, limit=30):
        """Rate limit adicional por link/telefone, além do limite por IP."""
        key = f'card_link_rate:{bucket}:{link.id}'
        try:
            count = cache.incr(key)
        except ValueError:
            cache.add(key, 1, timeout=60)
            count = 1
        return count > limit

    def _log_public(self, event, result, started):
        card_links.log_card_link_event(
            event,
            result,
            (time.monotonic() - started) * 1000,
        )


class PublicCardLinkExchangeView(PublicCardLinkView):
    """Troca o token (corpo) pelo cookie de pré-confirmação, sem PII."""

    throttle_scope = 'card_link_exchange'

    def post(self, request):
        started = time.monotonic()
        if not self._origin_allowed(request):
            return self.generic(status.HTTP_403_FORBIDDEN)
        link = card_links.get_link_by_token(request.data.get('token'))
        if link is None:
            return self.generic()
        if card_links.expire_link_if_needed(link):
            card_links.record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_EXPIRED,
                request=request,
                metadata={
                    'scope_type': link.link_type,
                    'reason_code': 'LINK_TTL',
                },
            )
            return self.generic()
        if link.state != CardAccessLink.State.ACTIVE:
            return self.generic()
        if self._link_rate_limited(link, 'exchange', 30):
            return self.generic()
        # O escopo vazio/inválido revoga o link antes de qualquer confirmação.
        if card_links.card_expired(link.church):
            self._revoke_public_link(link, 'CARD_INVALID', request)
            return self.generic()
        scope = card_links.scope_for_link(link)
        if not scope.entries:
            self._revoke_public_link(link, 'CHURCH_INVALID', request)
            return self.generic()
        card_links.record_card_link_event(
            link,
            AuditEvent.Action.CARD_LINK_ACCESSED,
            request=request,
            metadata={'scope_type': link.link_type},
        )
        response = Response({
            'state': 'CONFIRMATION_REQUIRED',
            'expires_at': link.expires_at.isoformat(),
        })
        self._log_public('exchange', 'success', started)
        signed = signing.dumps({'link_id': link.id}, salt=CARD_LINK_COOKIE_SALT)
        return self._set_cookie(
            response,
            CARD_LINK_COOKIE,
            signed,
            max_age=int(getattr(settings, 'CARD_LINK_TTL_DAYS', 7)) * 86400,
        )


class PublicCardLinkConfirmView(PublicCardLinkView):
    """Confirma a data de nascimento do titular e cria a sessão de 24h."""

    throttle_scope = 'card_link_confirm'

    def post(self, request):
        started = time.monotonic()
        if not self._origin_allowed(request):
            return self.generic(status.HTTP_403_FORBIDDEN)
        link = self._pre_link(request)
        if link is None:
            return self.generic()
        if card_links.expire_link_if_needed(link):
            card_links.record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_EXPIRED,
                request=request,
                metadata={'scope_type': link.link_type, 'reason_code': 'LINK_TTL'},
            )
            response = self.generic()
            self._clear_cookie(response, CARD_LINK_COOKIE)
            return response
        if link.state != CardAccessLink.State.ACTIVE:
            response = self.generic()
            self._clear_cookie(response, CARD_LINK_COOKIE)
            return response
        if self._link_rate_limited(link, 'confirm', 10):
            return self.generic()
        birth_date = parse_date(str(request.data.get('birth_date') or ''))
        session_token, payload, error = card_links.confirm_link(
            link,
            birth_date,
            request=request,
        )
        if error == 'INVALID':
            response = self.generic()
            self._clear_cookie(response, CARD_LINK_COOKIE)
            return response
        if error == 'WRONG':
            self._log_public('confirm', 'wrong', started)
            return Response(
                {'detail': 'Os dados não conferem. Tente de novo.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        response = Response(payload)
        self._set_cookie(
            response,
            CARD_SESSION_COOKIE,
            session_token,
            max_age=int(getattr(settings, 'CARD_LINK_SESSION_HOURS', 24)) * 3600,
        )
        self._clear_cookie(response, CARD_LINK_COOKIE)
        self._log_public('confirm', 'success', started)
        return response


class PublicCardLinkSessionView(PublicCardLinkView):
    """Reabre a sessão confirmada; o escopo é recalculado em cada acesso."""

    throttle_scope = 'card_link_session'

    def get(self, request):
        started = time.monotonic()
        session = self._session_from_cookie(request)
        if session is None:
            return self.generic()
        now = timezone.now()
        if session.state != CardViewSession.State.ACTIVE:
            response = self.generic()
            self._clear_cookie(response, CARD_SESSION_COOKIE)
            return response
        if session.expires_at <= now:
            card_links.consume_session(session, request=request)
            response = self.generic()
            self._clear_cookie(response, CARD_SESSION_COOKIE)
            return response
        link = session.link
        if self._link_rate_limited(link, 'session', 60):
            return self.generic()
        if link.state != CardAccessLink.State.CONFIRMED:
            session.state = CardViewSession.State.REVOKED
            session.revoked_at = now
            session.save(update_fields=['state', 'revoked_at'])
            response = self.generic()
            self._clear_cookie(response, CARD_SESSION_COOKIE)
            return response
        if card_links.card_expired(link.church):
            self._revoke_public_link(link, 'CARD_INVALID', request)
            response = self.generic()
            self._clear_cookie(response, CARD_SESSION_COOKIE)
            return response
        scope = card_links.scope_for_link(link)
        if not scope.entries:
            self._revoke_public_link(link, 'CHURCH_INVALID', request)
            response = self.generic()
            self._clear_cookie(response, CARD_SESSION_COOKIE)
            return response
        session.last_seen_at = now
        session.save(update_fields=['last_seen_at'])
        payload = card_links.build_card_payload(link, session)
        if payload is None:
            self._revoke_public_link(link, 'CHURCH_INVALID', request)
            response = self.generic()
            self._clear_cookie(response, CARD_SESSION_COOKIE)
            return response
        self._log_public('session', 'success', started)
        return Response(payload)


class PublicCardLinkCloseView(PublicCardLinkView):
    """Encerra a sessão e consome o link; opcional, não é o caminho principal."""

    throttle_scope = 'card_link_session'

    def post(self, request):
        started = time.monotonic()
        if not self._origin_allowed(request):
            return self.generic(status.HTTP_403_FORBIDDEN)
        session = self._session_from_cookie(request)
        if session is None:
            return self.generic()
        if session.state == CardViewSession.State.ACTIVE:
            card_links.consume_session(
                session,
                reason='CLOSED',
                request=request,
            )
        response = Response({'ok': True})
        self._clear_cookie(response, CARD_SESSION_COOKIE)
        self._log_public('close', 'success', started)
        return response


class ChurchMinistryAreasViewSet(viewsets.ModelViewSet):
    """CRUD das áreas de atuação de uma igreja específica da rota
    (Secretaria/Pastor/Admin). Espelha ChurchMembersViewSet: a igreja da rota
    é a dona das áreas, não a igreja ativa do usuário."""

    serializer_class = MinistryAreaSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO')]
    pagination_class = None

    def _church(self):
        church = get_object_or_404(Church, pk=self.kwargs['church_pk'])
        if not can_manage_church(self.request.user, church):
            raise PermissionDenied('Você não pode acessar as áreas desta igreja.')
        return church

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self._church()
        return context

    def get_queryset(self):
        return MinistryArea.objects.filter(church=self._church()).order_by('name')

    def perform_create(self, serializer):
        serializer.save(church=self._church())


class AccountingCategoriesView(APIView):
    """Categorias contábeis disponíveis para o repasse de congregações.

    Mescla as categorias padrão do módulo financeiro com as categorias
    personalizadas já persistidas pela Sede (AccountingCategory) — que passam a
    existir como opção após serem criadas na aprovação ou na edição da
    congregação. Um texto livre ("custom_allowed") também é aceito.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from finance.models import DepartmentCategory

        standard = [{'value': c.value, 'label': c.label} for c in DepartmentCategory]
        known = {c['value'] for c in standard}
        custom = [
            {'value': c.key, 'label': c.label}
            for c in AccountingCategory.objects.exclude(key__in=known)
        ]
        return Response({
            'categories': standard + custom,
            'custom_allowed': True,
        })


class TransferTargetChurchesView(APIView):
    """Busca igrejas ativas como destino de transferência (exclui a própria)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            return Response([])
        q = (request.query_params.get('q') or '').strip()
        qs = Church.objects.filter(status='ACTIVE').exclude(pk=church.id)
        if q:
            qs = qs.filter(name__icontains=q)
        qs = qs.order_by('name')[:15]
        return Response([
            {'id': c.id, 'name': c.name, 'city': c.city, 'state': c.state}
            for c in qs
        ])


class MemberTransferView(APIView):
    """Transferências emitidas pela igreja ativa (lista) e emissão."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def _church(self, request):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        return church

    def get(self, request):
        church = self._church(request)
        queryset = MemberTransfer.objects.filter(source_church=church)
        return Response(MemberTransferSerializer(queryset, many=True).data)

    def post(self, request):
        church = self._church(request)
        member_id = request.data.get('member_id')
        target_id = request.data.get('target_church_id')
        if member_id is None or target_id is None:
            raise ValidationError({
                'detail': 'Envie member_id e target_church_id.',
            })
        member = get_object_or_404(Member, pk=member_id, church=church)
        target = get_object_or_404(Church, pk=target_id)
        transfer = services.issue_member_transfer(church, member, target)
        return Response(
            MemberTransferSerializer(transfer).data,
            status=status.HTTP_201_CREATED,
        )


class IncomingMemberTransfersView(APIView):
    """Transferências recebidas pela igreja ativa (entrada)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        queryset = MemberTransfer.objects.filter(target_church=church)
        return Response(MemberTransferSerializer(queryset, many=True).data)


class ReceiveMemberTransferView(APIView):
    """Recebe uma transferência pendente e cria o membro no rol."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request, pk):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        transfer = get_object_or_404(
            MemberTransfer, pk=pk, target_church=church,
        )
        services.receive_member_transfer(church, transfer, request.user)
        return Response(MemberTransferSerializer(transfer).data)


class CancelMemberTransferView(APIView):
    """Cancela uma transferência pendente (somente a igreja de origem)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request, pk):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        transfer = get_object_or_404(
            MemberTransfer, pk=pk, source_church=church,
        )
        services.cancel_member_transfer(church, transfer, request.user)
        return Response(MemberTransferSerializer(transfer).data)


class MemberDeclarationView(APIView):
    """Gera o PDF da declaração/comprovante de membresia de um membro.

    Somente o membro deve pertencer à igreja ativa do usuário
    (Secretaria/Pastor/Admin).
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request, pk):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        member = get_object_or_404(Member, pk=pk, church=church)
        signer_name = (
            church.pastor_name
            or request.user.name
            or request.user.email
        )
        pdf = services.build_membership_declaration_pdf(
            member, signer_name=signer_name, signer_role='Pastor Responsável',
        )
        filename = f'declaracao-membresia-{slugify(member.name)[:40]}.pdf'
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MemberDocumentsView(APIView):
    """Listagem e upload de documentos de um membro da igreja ativa."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def _church(self, request):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        return church

    def get(self, request, pk):
        church = self._church(request)
        member = get_object_or_404(Member, pk=pk, church=church)
        docs = member.documents.all()
        return Response(MemberDocumentSerializer(docs, many=True).data)

    def post(self, request, pk):
        church = self._church(request)
        member = get_object_or_404(Member, pk=pk, church=church)
        upload = request.FILES.get('file')
        doc_type = (request.data.get('doc_type') or '').strip()
        notes = (request.data.get('notes') or '').strip()
        if upload is None:
            raise ValidationError({'file': 'Envie o arquivo (campo file).'})
        if doc_type not in MemberDocument.DocType.values:
            raise ValidationError({'doc_type': 'Tipo de documento inválido.'})
        ext = os.path.splitext(upload.name)[1].lower()
        if ext not in ALLOWED_DOC_EXTENSIONS:
            raise ValidationError({
                'file': 'Formato não permitido (use PDF, PNG ou JPG).',
            })
        doc = MemberDocument.objects.create(
            member=member,
            doc_type=doc_type,
            file=upload,
            notes=notes,
            uploaded_by=request.user,
        )
        return Response(
            MemberDocumentSerializer(doc).data,
            status=status.HTTP_201_CREATED,
        )


class MemberDocumentDetailView(APIView):
    """Exclusão de um documento (restrito à igreja do membro)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def delete(self, request, pk):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        doc = get_object_or_404(
            MemberDocument, pk=pk, member__church=church,
        )
        doc.file.delete(save=False)
        doc.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MemberDocumentDownloadView(APIView):
    """Download autenticado de um documento da igreja ativa."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request, pk):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        doc = get_object_or_404(
            MemberDocument, pk=pk, member__church=church,
        )
        try:
            content = doc.file.read()
        except Exception:  # noqa: BLE001
            raise ValidationError({'detail': 'Arquivo não encontrado.'})
        content_type = (
            mimetypes.guess_type(doc.file.name)[0]
            or 'application/octet-stream'
        )
        response = HttpResponse(content, content_type=content_type)
        response['Content-Disposition'] = (
            f'attachment; filename="{os.path.basename(doc.file.name)}"'
        )
        return response


class MemberReportPdfView(APIView):
    """PDF do rol de membros da igreja ativa (filtro por status).

    Gera um relatório portátil com todos os membros do rol (ativos por
    padrão; `?status=INACTIVE` para inativos), no padrão xhtml2pdf.
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            raise PermissionDenied('Você não tem uma igreja ativa.')
        status_filter = (request.query_params.get('status') or '').strip().upper()
        qs = Member.objects.filter(church=church)
        if status_filter in {Member.Status.ACTIVE, Member.Status.INACTIVE}:
            qs = qs.filter(status=status_filter)
        else:
            qs = qs.filter(status=Member.Status.ACTIVE)
        qs = qs.order_by('name')
        filename = f'rol-membros-{slugify(church.name)[:40]}.pdf'
        pdf = services.build_members_report_pdf(church, qs)
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class CalendarPublicLinkView(APIView):
    """URL pública (hash) do calendário geral da igreja (PASTOR/SECRETARIA).

    GET retorna o hash atual, gerando-o caso não exista ainda.
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Você não tem uma igreja ativa.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        hash_value = church.ensure_public_hash()
        church.save(update_fields=['calendar_public_hash'])
        return Response({
            'hash': hash_value,
            'url': f'/calendario/{hash_value}',
        })


class CalendarPublicLinkRegenerateView(APIView):
    """Regenera o hash público do calendário (PASTOR/SECRETARIA).

    Regenerar invalida a URL antiga que já estiver divulgada.
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request):
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Você não tem uma igreja ativa.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        church.calendar_public_hash = uuid.uuid4().hex
        church.save(update_fields=['calendar_public_hash'])
        return Response({
            'hash': church.calendar_public_hash,
            'url': f'/calendario/{church.calendar_public_hash}',
        })


class ChurchMemberFormLinkView(APIView):
    """Hash do formulário público de candidatos da igreja (PASTOR/SECRETARIA).

    GET  → retorna o link genérico `/formulario/{hash}` (gera se preciso).
    POST → regenera o hash (invalida o link antigo divulgado).
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Você não tem uma igreja ativa.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        hash_value = church.ensure_member_form_hash()
        church.save(update_fields=['member_form_hash'])
        return Response({
            'hash': hash_value,
            'url': f'/formulario/{hash_value}',
        })

    def post(self, request):
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Você não tem uma igreja ativa.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        church.member_form_hash = secrets.token_urlsafe(32)
        church.save(update_fields=['member_form_hash'])
        return Response({
            'hash': church.member_form_hash,
            'url': f'/formulario/{church.member_form_hash}',
        })


class MemberFormCompletionLinkView(APIView):
    """Link privado para concluir/atualizar o cadastro de um membro.

    GET  → retorna o link (gera o hash se ainda não existir).
    POST → regenera o hash e invalida o link anterior.
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def _get_member(self, request, pk):
        church = request.user.church
        if church is None:
            raise NotFound('Você não tem uma igreja ativa.')
        return get_object_or_404(Member, pk=pk, church=church)

    def _payload(self, member):
        return Response({
            'hash': member.form_completion_hash,
            'url': f'{settings.FRONTEND_URL}/formulario/{member.form_completion_hash}',
        })

    def get(self, request, pk):
        member = self._get_member(request, pk)
        member.ensure_form_completion_hash()
        member.save(update_fields=['form_completion_hash', 'updated_at'])
        return self._payload(member)

    def post(self, request, pk):
        member = self._get_member(request, pk)
        member.regenerate_form_completion_hash()
        return self._payload(member)


class MemberQrRegenerateView(APIView):
    """Regera o código curto do QR de um membro."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request, pk):
        church = request.user.church
        if church is None:
            raise NotFound('Você não tem uma igreja ativa.')
        member = get_object_or_404(Member, pk=pk, church=church)
        code = member.regenerate_qr_hash()
        return Response({
            'hash': code,
            'code': code,
            'url': f'{settings.FRONTEND_URL}/validar/{code}',
        })


class MemberLocationsView(APIView):
    """Pontos dos membros, com geolocalização persistida a partir do endereço."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            raise NotFound('Você não tem uma igreja ativa.')
        members = list(Member.objects.filter(
            church=church, is_sentinel=False
        ).order_by('name'))
        church_address = _format_church_location_address(church)
        church_location = services.church_location_query(church)
        grouped = {}
        missing = []
        geocoded_total = 0
        address_total = 0
        pending_total = 0
        if church.latitude is None or church.longitude is None:
            church_reason = 'no_address' if not church_location else 'pending'
            missing.append({
                'id': 'church',
                'kind': 'church',
                'name': church.name,
                'status': 'ACTIVE',
                'status_display': '',
                'address': church_address,
                'reason': church_reason,
            })
            if church_location:
                pending_total += 1
        for member in members:
            address = _format_member_location_address(member)
            has_address = bool(services.member_location_query(member))
            if has_address:
                address_total += 1
            latitude = member.latitude
            longitude = member.longitude
            source = 'geocoded' \
                if member.location_source == Member.LocationSource.GEOCODED \
                else 'manual'
            if latitude is None or longitude is None:
                if not has_address:
                    reason = 'no_address'
                elif member.geocode_status == Member.GeocodeStatus.NOT_FOUND:
                    reason = 'not_found'
                elif member.geocode_status == Member.GeocodeStatus.ERROR:
                    reason = 'error'
                else:
                    reason = 'pending'
                if has_address and member.geocode_status != Member.GeocodeStatus.NOT_FOUND:
                    pending_total += 1
                missing.append({
                    'id': member.id,
                    'kind': 'member',
                    'name': member.name,
                    'status': member.status,
                    'status_display': member.get_status_display(),
                    'address': address,
                    'geocode_status': member.geocode_status,
                    'reason': reason,
                })
                continue
            if member.location_source == Member.LocationSource.GEOCODED:
                geocoded_total += 1
            key = (round(float(latitude), 5), round(float(longitude), 5))
            grouped.setdefault(key, []).append({
                'id': member.id,
                'name': member.name,
                'phone': member.phone or '',
                'card_number': member.card_number or '',
                'status': member.status,
                'status_display': member.get_status_display(),
                'address': address,
                'location_source': source,
            })

        points = []
        for (latitude, longitude), people in sorted(grouped.items()):
            sources = {person['location_source'] for person in people}
            source = 'mixed' if len(sources) > 1 else next(iter(sources))
            points.append({
                'key': f'{latitude}:{longitude}',
                'latitude': latitude,
                'longitude': longitude,
                'address': people[0]['address'],
                'source': source,
                'members': people,
            })

        return Response({
            'church': {
                'id': church.id,
                'name': church.name,
                'latitude': church.latitude,
                'longitude': church.longitude,
                'address': church_address,
            },
            'points': points,
            'missing': missing,
            'counts': {
                'members': len(members),
                'points': len(points),
                'missing': len(missing),
                'geocoded': geocoded_total,
                'withAddress': address_total,
                'pending': pending_total,
                'ready': pending_total == 0,
            },
        })


class MemberGeocodeView(APIView):
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request, pk):
        church = request.user.church
        if church is None:
            raise NotFound('Você não tem uma igreja ativa.')
        member = Member.objects.filter(
            pk=pk, church=church, is_sentinel=False
        ).first()
        if member is None:
            raise NotFound('Membro não encontrado.')
        force = _geocode_force(request.data.get('force'))
        return Response(services.geocode_member(member, force=force))


class ChurchGeocodeView(APIView):
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request):
        church = request.user.church
        if church is None:
            raise NotFound('Você não tem uma igreja ativa.')
        force = _geocode_force(request.data.get('force'))
        return Response(services.geocode_church(church, force=force))


class MemberLocationsGeocodeView(APIView):
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request):
        church = request.user.church
        if church is None:
            raise NotFound('Você não tem uma igreja ativa.')
        force = _geocode_force(request.data.get('force'))
        member_ids = request.data.get('member_ids')
        queryset = Member.objects.filter(church=church, is_sentinel=False)
        if member_ids is not None:
            if not isinstance(member_ids, list):
                raise ValidationError({'member_ids': 'Lista inválida.'})
            try:
                member_ids = [int(value) for value in member_ids]
            except (TypeError, ValueError):
                raise ValidationError({'member_ids': 'Lista inválida.'})
            queryset = queryset.filter(pk__in=member_ids)
        else:
            queryset = queryset.filter(
                latitude__isnull=True, longitude__isnull=True
            )
            if not force:
                queryset = queryset.exclude(
                    geocode_status=Member.GeocodeStatus.NOT_FOUND
                )
        limit = _geocode_limit(request.data.get('limit'))
        results = services.geocode_members(
            queryset.order_by('name'), force=force, limit=limit
        )
        counts = {
            status_name: sum(
                1 for result in results if result['status'] == status_name
            )
            for status_name in (
                'located', 'already_located', 'not_found', 'no_address', 'error'
            )
        }
        return Response({'results': results, 'counts': counts})


class PublicQrValidationView(APIView):
    """Validação pública mínima de QR codes (atualmente: membros).

    Devolve somente nome parcial, situação, igreja emissora, número do
    cartão e validade. Respostas 200 e 404 recebem os mesmos headers de
    não indexação e não cache. Nenhum código, token ou dado pessoal vai
    para os logs.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def _response(self, data, status_code):
        response = Response(data, status=status_code)
        for header, value in PUBLIC_QR_ROBOTS_HEADERS.items():
            response[header] = value
        return response

    def get(self, request, code):
        context = request.query_params.get('context') or None
        started_at = time.monotonic()
        result = 'error'
        try:
            resolved = services.resolve_qr_code(code, context=context)
            if resolved is None:
                result = 'invalid'
                return self._response(
                    {'detail': 'QR code inválido.'},
                    status.HTTP_404_NOT_FOUND,
                )
            result = 'valid'
            payload = {'valid': True, 'member': resolved['member']}
            return self._response(
                PublicQrValidationSerializer(payload).data,
                status.HTTP_200_OK,
            )
        finally:
            duration_ms = round((time.monotonic() - started_at) * 1000, 1)
            logger.info(
                'public_qr_validation %s',
                json.dumps(
                    {
                        'event': 'public_qr_validation',
                        'result': result,
                        'duration_ms': duration_ms,
                    },
                    ensure_ascii=False,
                ),
            )


class PublicMemberFormView(APIView):
    """Formulário público de membro (https://.../formulario/{hash}).

    O hash pode ser:
    - `form_completion_hash` de um membro → conclusão direta do cadastro;
    - `public_hash` de um membro → atualização pendente de revisão;
    - `member_form_hash` da igreja → novo candidato.

    GET  → metadados, mode e, quando aplicável, os dados para prefill.
    POST → conclui o cadastro diretamente ou cria a pendência de revisão.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def _resolve(self, hash):
        member = Member.objects.select_related('church').filter(public_hash=hash).first()
        if member is not None:
            return {
                'type': 'member',
                'mode': 'member',
                'church': member.church,
                'member': member,
            }
        member = (
            Member.objects.select_related('church')
            .filter(form_completion_hash=hash)
            .first()
        )
        if member is not None:
            return {
                'type': 'member',
                'mode': 'completion',
                'church': member.church,
                'member': member,
            }
        church = Church.objects.filter(member_form_hash=hash).first()
        if church is not None:
            return {
                'type': 'candidate',
                'mode': 'candidate',
                'church': church,
                'member': None,
            }
        return None

    def get(self, request, hash):
        resolved = self._resolve(hash)
        if resolved is None:
            raise NotFound('Formulário não encontrado.')
        church = resolved['church']
        meta = {
            'type': resolved['type'],
            'mode': resolved['mode'],
            'church_name': church.name,
            'church_city': church.city,
            'church_state': church.state,
            'church_phone': church.phone,
            'card_config': {
                'card_primary_color': church.card_primary_color,
                'card_secondary_color': church.card_secondary_color,
                'card_valid_until': church.card_valid_until,
                'card_front_phrase': church.card_front_phrase,
                'card_back_phrase': church.card_back_phrase,
                'card_theme': church.card_theme,
            },
            'church_contact': {
                'cnpj': church.cnpj or '',
                'pastor_name': church.pastor_name,
                'phone': church.phone,
                'street': church.street,
                'number': church.number,
                'neighborhood': church.neighborhood,
                'city': church.city,
                'state': church.state,
            },
            'leader_area_options': [
                {'id': area.id, 'name': area.name}
                for area in MinistryArea.objects.filter(church=church).order_by('name')
            ],
        }
        if resolved['member'] is not None:
            meta['member_name'] = resolved['member'].name
            meta['card_number'] = resolved['member'].card_number or ''
            meta['qr_hash'] = resolved['member'].qr_hash or None
            if resolved['mode'] == 'completion':
                meta['prefill'] = resolved['member']
        return Response(PublicMemberFormSerializer(meta).data)

    def post(self, request, hash):
        resolved = self._resolve(hash)
        if resolved is None:
            raise NotFound('Formulário não encontrado.')
        serializer = PublicSubmissionSerializer(
            data=request.data, context={'church': resolved['church']},
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data['data']
        if resolved['mode'] == 'completion':
            member = resolved['member']
            data['rg'] = member.rg or ''
            services.apply_public_member_data(
                member,
                data,
                clear_photo_when_empty=bool(data.get('photo_removed')),
            )
            member.regenerate_form_completion_hash()
            return Response({
                'id': member.id,
                'status': 'COMPLETED',
                'mode': 'completion',
            }, status=status.HTTP_200_OK)
        submission = MemberSubmission.objects.create(
            church=resolved['church'],
            member=resolved['member'],
            source_hash=hash,
            data=data,
        )
        return Response({
            'id': submission.id,
            'status': submission.status,
        }, status=status.HTTP_201_CREATED)


class PublicChurchLinksView(APIView):
    """Página pública de links da igreja (https://.../p/{slug}).

    Aceita o slug amigável ou o `links_hash` alternativo. Retorna 404 quando
    o recurso não existe ou a página pública está desabilitada.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, slug):
        church = (
            Church.objects.select_related('parent_church')
            .filter(slug=slug, public_links_enabled=True)
            .first()
        )
        if church is None:
            church = (
                Church.objects.select_related('parent_church')
                .filter(links_hash=slug, public_links_enabled=True)
                .first()
            )
        if church is None:
            raise NotFound('Página não encontrada.')
        links = church.public_links.filter(is_active=True).order_by('order', 'id')
        return Response(
            PublicChurchLinksSerializer(
                {'church': church, 'links': links}, context={'request': request},
            ).data
        )


class PublicChurchLinksSitemapView(APIView):
    """Lista slugs públicos habilitados para alimentar o sitemap.xml."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        churches = (
            Church.objects.filter(public_links_enabled=True)
            .exclude(slug='')
            .values('slug', 'updated_at')
            .order_by('slug')
        )
        return Response(list(churches))


class PublicChurchLinkClickView(APIView):
    """Incrementa (de forma atômica) o contador de cliques de um link."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        updated = ChurchPublicLink.objects.filter(pk=pk).update(
            click_count=F('click_count') + 1
        )
        if not updated:
            raise NotFound('Link não encontrado.')
        return Response({'status': 'ok'})



class GrowthGroupMaterialViewSet(viewsets.ModelViewSet):
    serializer_class = GrowthGroupMaterialSerializer
    permission_classes = [GrowthGroupMaterialPermission]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    pagination_class = PageNumberPagination

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return GrowthGroupMaterial.objects.none()
        qs = GrowthGroupMaterial.objects.filter(church=church).select_related('created_by', 'updated_by')
        params = self.request.query_params
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(Q(title__icontains=search) | Q(description__icontains=search))
        media_type = (params.get('media_type') or '').strip()
        if media_type:
            qs = qs.filter(media_type=media_type)
        category = (params.get('category') or '').strip()
        if category:
            qs = qs.filter(category=category)
        active = (params.get('active') or '').strip()
        if active == '1':
            qs = qs.filter(is_active=True)
        elif active == '0':
            qs = qs.filter(is_active=False)
        return qs.order_by('-created_at')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['church'] = self.request.user.church
        return ctx

    def list(self, request, *args, **kwargs):
        if request.query_params.get('paginate') != '1':
            self.pagination_class = None
        return super().list(request, *args, **kwargs)

    def perform_destroy(self, instance):
        f = instance.file
        instance.delete()
        if f:
            try:
                f.delete(save=False)
            except Exception:
                pass


class PublicGrowthGroupMaterialView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, code):
        obj = GrowthGroupMaterial.objects.filter(
            public_code=code, publico=True, is_active=True,
        ).select_related('church').first()
        if obj is None:
            raise NotFound('Material não encontrado.')
        if getattr(obj.church, 'status', '') == 'REJECTED':
            raise NotFound('Material não encontrado.')
        return Response(GrowthGroupMaterialPublicSerializer(obj).data)


class GrowthGroupMeetingReportViewSet(viewsets.ModelViewSet):
    serializer_class = GrowthGroupMeetingReportSerializer
    permission_classes = [GrowthGroupMeetingReportPermission]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options']
    pagination_class = None
    queryset = GrowthGroupMeetingReport.objects.none()

    def _coerce_attendances(self, request):
        # DRF may cache request.data; force a plain dict so nested attendances JSON is usable.
        try:
            raw = request.data
        except Exception:
            raw = {}
        try:
            data = raw.dict() if hasattr(raw, 'dict') else dict(raw)
        except Exception:
            try:
                data = dict(raw)
            except Exception:
                data = {}
        att = data.get('attendances', raw.get('attendances') if hasattr(raw, 'get') else None)
        if isinstance(att, str):
            import json
            try:
                data['attendances'] = json.loads(att)
            except Exception:
                data['attendances'] = []
        elif att is not None:
            data['attendances'] = att
        request._full_data = data
        request._data = data
        return data

    def create(self, request, *args, **kwargs):
        self._coerce_attendances(request)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        self._coerce_attendances(request)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        self._coerce_attendances(request)
        return super().partial_update(request, *args, **kwargs)

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return GrowthGroupMeetingReport.objects.none()
        qs = GrowthGroupMeetingReport.objects.filter(church=church).select_related('group', 'leader_member', 'created_by').prefetch_related('attendances', 'attendances__member')
        params = self.request.query_params
        group = params.get('group')
        if group:
            qs = qs.filter(group_id=group)
        status_param = (params.get('status') or '').strip()
        if status_param:
            qs = qs.filter(status=status_param)
        date_from = parse_date(params.get('date_from') or '')
        date_to = parse_date(params.get('date_to') or '')
        if date_from:
            qs = qs.filter(meeting_date__gte=date_from)
        if date_to:
            qs = qs.filter(meeting_date__lte=date_to)
        month = (params.get('month') or '').strip()  # YYYY-MM
        if month and len(month) == 7:
            try:
                y, m = month.split('-')
                qs = qs.filter(meeting_date__year=int(y), meeting_date__month=int(m))
            except Exception:
                pass
        # LIDER_GC só vê os próprios GCs
        role = self.request.user.get_role_for(church)
        if role == 'LIDER_GC' and not is_admin(self.request.user):
            own = resolve_own_member(self.request.user)
            if own is None:
                return GrowthGroupMeetingReport.objects.none()
            qs = qs.filter(group__leader=own)
        return qs.order_by('-meeting_date', '-created_at')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['church'] = self.request.user.church
        return ctx

    @staticmethod
    def _reminder_url(group, month, year):
        """Link wa.me para cobrar o check-in; `None` sem telefone válido."""
        leader = group.leader
        if leader is None or not services.normalize_whatsapp_phone(leader.phone):
            return None
        first_name = (leader.name.split() or [''])[0]
        return services.build_whatsapp_url(
            leader.phone,
            f'Olá, {first_name}! Ainda não recebemos o check-in do '
            f'{group.name} de {month:02d}/{year}. Pode registrar?',
        )

    @action(detail=False, methods=['get'])
    def summary(self, request):
        church = request.user.church
        if church is None:
            return Response({'results': []})
        month = (request.query_params.get('month') or '').strip()
        today = timezone.localdate()
        y, m = today.year, today.month
        if month and len(month) == 7:
            try:
                y, m = [int(x) for x in month.split('-')]
            except Exception:
                pass
        groups = GrowthGroup.objects.filter(church=church, is_active=True).order_by('weekday', 'name')
        reports = GrowthGroupMeetingReport.objects.filter(church=church, meeting_date__year=y, meeting_date__month=m).select_related('group').prefetch_related('attendances')
        role = request.user.get_role_for(church)
        if role == 'LIDER_GC' and not is_admin(request.user):
            own = resolve_own_member(request.user)
            if own is None:
                return Response({'month': f'{y:04d}-{m:02d}', 'results': []})
            groups = groups.filter(leader=own)
            reports = reports.filter(group__leader=own)
        # O link com o telefone do líder só é gerado para quem acompanha todos os GCs
        can_remind = is_admin(request.user) or role in (
            'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_GERAL_GC',
        )
        groups = groups.select_related('leader')
        by_group = {}
        for r in reports:
            by_group.setdefault(r.group_id, []).append(r)
        results = []
        for g in groups:
            gr = by_group.get(g.id, [])
            present_total = 0
            visitors_total = 0
            realized_count = 0
            realized_present_total = 0
            realized_visitors_total = 0
            last_date = None
            for r in gr:
                present_count = sum(1 for a in r.attendances.all() if a.present)
                present_total += present_count
                visitors_total += (r.visitors_count or 0)
                if r.status == GrowthGroupMeetingReport.Status.REALIZADO:
                    realized_count += 1
                    realized_present_total += present_count
                    realized_visitors_total += (r.visitors_count or 0)
                if last_date is None or r.meeting_date > last_date:
                    last_date = r.meeting_date
            results.append({
                'group_id': g.id,
                'group_name': g.name,
                'leader_name': g.leader.name if g.leader_id else '',
                'reports_count': len(gr),
                'present_total': present_total,
                'visitors_total': visitors_total,
                'realized_count': realized_count,
                'realized_present_total': realized_present_total,
                'present_average': round(realized_present_total / realized_count, 1) if realized_count else 0,
                'visitor_average': round(realized_visitors_total / realized_count, 1) if realized_count else 0,
                'last_report_date': last_date,
                'sent': len(gr) > 0,
                'reminder_whatsapp_url': (
                    self._reminder_url(g, m, y) if can_remind and not gr else None
                ),
            })
        return Response({'month': f'{y:04d}-{m:02d}', 'results': results})


class GrowthGroupNoticeViewSet(viewsets.ModelViewSet):
    serializer_class = GrowthGroupNoticeSerializer
    permission_classes = [GrowthGroupNoticePermission]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return GrowthGroupNotice.objects.none()
        qs = GrowthGroupNotice.objects.filter(church=church).annotate(read_count=Count('reads', distinct=True))
        if self.action == 'list':
            active = (self.request.query_params.get('active') or '').strip()
            if active != '0':
                now = timezone.now()
                qs = qs.filter(is_active=True).filter(Q(expires_at__isnull=True) | Q(expires_at__gte=now))
        return qs.order_by('-pinned', '-created_at')

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        return serializer

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        own = resolve_own_member(request.user)
        my_reads = set()
        if own:
            my_reads = set(GrowthGroupNoticeRead.objects.filter(notice__in=qs, member=own).values_list('notice_id', flat=True))
        data = []
        for obj in qs:
            obj._my_reads = obj.id in my_reads
            data.append(self.get_serializer(obj).data)
        return Response(data)

    def retrieve(self, request, *args, **kwargs):
        obj = self.get_object()
        own = resolve_own_member(request.user)
        obj._my_reads = GrowthGroupNoticeRead.objects.filter(notice=obj, member=own).exists() if own else False
        return Response(self.get_serializer(obj).data)

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['church'] = self.request.user.church
        return ctx

    @action(detail=True, methods=['post'])
    def ack(self, request, pk=None):
        notice = self.get_object()
        own = resolve_own_member(request.user)
        if own is None:
            raise PermissionDenied('Conta sem membro vinculado.')
        GrowthGroupNoticeRead.objects.get_or_create(notice=notice, member=own)
        return Response({'ok': True})

    @action(detail=True, methods=['get'])
    def reads(self, request, pk=None):
        notice = self.get_object()
        # only managers (permission checked) - but enforce:
        role = request.user.get_role_for(request.user.church)
        if not (is_admin(request.user) or role in ('PASTOR','ADMIN_TECNICO','SECRETARIA','LIDER_GERAL_GC')):
            raise PermissionDenied('Ação não permitida.')
        reads = GrowthGroupNoticeRead.objects.filter(notice=notice).select_related('member').order_by('member__name')
        total_leaders = Member.objects.filter(church=request.user.church, linked_growth_groups__is_active=True).distinct().count()
        return Response({
            'total_leaders': total_leaders,
            'read_count': reads.count(),
            'reads': [{'member_id': r.member_id, 'member_name': r.member.name, 'read_at': r.read_at} for r in reads],
        })

class GrowthGroupPublicView(APIView):
    """Mapa público de Grupos de Crescimento da igreja.

    Lista os GCs ativos da igreja (com link público habilitado) para o
    frontend do mapa. Segue o mesmo fluxo de `PublicChurchLinksView`: aceita
    o slug amigável e retorna 404 quando o recurso não existe ou a página
    pública está desabilitada.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, slug):
        church = (
            Church.objects.select_related('parent_church')
            .filter(slug=slug, public_links_enabled=True)
            .first()
        )
        if church is None:
            raise NotFound('Página não encontrada.')
        groups = church.growth_groups.filter(is_active=True).order_by('weekday', 'name')
        return Response(
            {
                'church': {
                    'name': church.name,
                    'city': church.city,
                    'neighborhood': church.neighborhood,
                    'state': church.state,
                    'theme_color': church.theme_color,
                    'logo': services.cloudinary_url(church.logo),
                },
                'growth_groups': GrowthGroupPublicSerializer(groups, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class MemberSubmissionsView(APIView):
    """Lista as submissões (pendências de revisão) da igreja ativa.

    PASTOR/SECRETARIA. `?status=PENDING|APPROVED|REJECTED` filtra.

    Retorna um array quando chamada sem paginação, e
    `{count, next, previous, results}` (25 por página, `page`/`page_size`)
    quando `?paginate=1`.
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]
    pagination_class = None

    def get(self, request):
        church = request.user.church
        if church is None:
            return Response([])
        qs = (
            MemberSubmission.objects.filter(church=church)
            .select_related('member')
            .order_by('-created_at')
        )
        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)
        context = {
            'member_analysis_index': services.build_member_analysis_index(
                Member.objects.filter(church=church).exclude(is_sentinel=True)
            )
        }
        if request.query_params.get('paginate') == '1':
            paginator = MemberListPagination()
            page = paginator.paginate_queryset(qs, request)
            serializer = MemberSubmissionSerializer(page, many=True, context=context)
            return paginator.get_paginated_response(serializer.data)
        return Response(MemberSubmissionSerializer(qs, many=True, context=context).data)


class MemberSubmissionReviewView(APIView):
    """Aprova ou rejeita uma submissão (aplica os dados ou arquiva)."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO', 'LIDER')]

    def post(self, request, pk):
        submission = MemberSubmission.objects.filter(
            pk=pk, church=request.user.church,
        ).first()
        if submission is None:
            raise NotFound('Submissão não encontrada.')
        if submission.status != MemberSubmission.Status.PENDING:
            raise ValidationError(
                {'detail': 'Esta submissão já foi revisada.'}
            )
        action = request.data.get('action', '')
        notes = (request.data.get('notes') or '').strip()
        if action == 'approve':
            self._apply(submission, request.user)
        elif action == 'reject':
            submission.notes = notes
        else:
            raise ValidationError(
                {'detail': "Informe 'action' = 'approve' ou 'reject'."}
            )
        submission.status = (
            MemberSubmission.Status.APPROVED
            if action == 'approve'
            else MemberSubmission.Status.REJECTED
        )
        submission.reviewed_at = timezone.now()
        submission.reviewed_by = request.user
        submission.save()
        context = {
            'member_analysis_index': services.build_member_analysis_index(
                Member.objects.filter(church=submission.church).exclude(is_sentinel=True)
            )
        }
        return Response(MemberSubmissionSerializer(submission, context=context).data)

    def _apply(self, submission, reviewer):
        """Aplica os dados da submissão: atualiza o membro ou cria o candidato."""
        data = dict(submission.data)
        for date_field in ('birth_date', 'baptism_date', 'marriage_date'):
            if data.get(date_field) in (None, ''):
                data[date_field] = None
        photo_raw = (data.get('photo') or '')
        photo_file = services.data_url_to_file(photo_raw, 'member_photo.png')
        relatives = data.get('relatives') or []
        if not isinstance(relatives, list):
            relatives = []

        if submission.member is not None:
            services.apply_public_member_data(submission.member, data)
            submission.notes = 'Dados aplicados ao membro existente.'
            return
        member_kwargs = {k: v for k, v in data.items() if k in (
            'name', 'phone', 'email', 'birth_date', 'baptism_date', 'cpf', 'rg',
            'born_in_city', 'born_in_state', 'profession', 'gender',
            'ministerial_role', 'administrative_role',
            'is_leader', 'leader_area_other',
            'education_level', 'marital_status', 'marriage_date',
            'father_name', 'mother_name', 'church_entry',
            'church_entry_other', 'street', 'number', 'complement',
            'neighborhood', 'city', 'state', 'cep', 'notes',
        )}
        if 'leader_area' in data:
            member_kwargs['leader_area_id'] = data['leader_area']
        if photo_file is not None:
            member_kwargs['photo'] = photo_file
        submission.member = Member.objects.create(
            church=submission.church,
            status=Member.Status.ACTIVE,
            **member_kwargs,
        )
        submission.member.card_number = services.next_member_card_number(submission.church)
        submission.member.save(update_fields=['card_number'])
        self._create_relatives(submission.member, relatives)
        services.geocode_member_and_save(submission.member)
        submission.notes = 'Candidato criado a partir do formulário público.'

    @staticmethod
    def _create_relatives(member, relatives):
        for rel in relatives:
            name = (rel.get('name') or '').strip()
            birth_date = rel.get('birth_date') or None
            created = MemberRelative.objects.create(
                member=member,
                name=name,
                kinship=rel.get('kinship'),
                birth_date=birth_date,
                phone=(rel.get('phone') or '').strip(),
                linked_member=services.find_member_for_relative(
                    member.church,
                    name,
                    birth_date,
                    exclude_member_id=member.id,
                ),
            )
            if created.linked_member_id:
                try:
                    services.sync_reciprocal_relative(created)
                except ValueError:
                    # FILHO sem escolha explícita: mantém o vínculo para foto,
                    # mas não cria a relação recíproca ambígua.
                    pass


class MemberSubmissionUpdateView(APIView):
    """Edita os dados de uma submissão pendente sem concluir a revisão."""

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'TESOUREIRO')]

    def _update(self, request, pk):
        submission = MemberSubmission.objects.filter(
            pk=pk, church=request.user.church
        ).first()
        if submission is None:
            raise NotFound('Submissão não encontrada.')
        if submission.status != MemberSubmission.Status.PENDING:
            return Response(
                {'detail': ['Somente submissões pendentes podem ser editadas.']},
                status=status.HTTP_400_BAD_REQUEST,
            )
        payload = request.data
        if not isinstance(payload, dict):
            return Response(
                {'data': ['Dados inválidos.']},
                status=status.HTTP_400_BAD_REQUEST,
            )
        inner = payload.get('data', payload)
        serializer = PublicSubmissionSerializer(
            data={'data': inner},
            context={'church': request.user.church},
        )
        serializer.is_valid(raise_exception=True)
        submission.data = serializer.validated_data['data']
        submission.save(update_fields=['data', 'updated_at'])
        context = {
            'member_analysis_index': services.build_member_analysis_index(
                Member.objects.filter(church=request.user.church).exclude(is_sentinel=True)
            )
        }
        return Response(MemberSubmissionSerializer(submission, context=context).data)

    def patch(self, request, pk):
        return self._update(request, pk)

    def put(self, request, pk):
        return self._update(request, pk)


class BirthdayMembersView(APIView):
    """Aniversariantes da igreja ativa por mês.

    Por padrão retorna os membros ATIVOS do mês (1-12) ordenados pelo dia,
    com a idade calculada. `?status=INACTIVE` filtra inativos; `?status=ALL`
    inclui ambos. Usuários sem igreja recebem lista vazia.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from django.utils import timezone  # noqa: PLC0415

        church = request.user.church
        if church is None:
            return Response([])

        month_param = request.query_params.get('month')
        if month_param is None:
            month = timezone.localdate().month
        else:
            try:
                month = int(month_param)
            except (TypeError, ValueError):
                raise ValidationError({'month': 'Mês inválido (1 a 12).'})
            if not 1 <= month <= 12:
                raise ValidationError({'month': 'Mês inválido (1 a 12).'})

        status_filter = (request.query_params.get('status') or '').strip().upper()
        qs = Member.objects.filter(
            church=church, birth_date__isnull=False, birth_date__month=month,
        )
        if status_filter in {Member.Status.ACTIVE, Member.Status.INACTIVE}:
            qs = qs.filter(status=status_filter)
        elif status_filter and status_filter != 'ALL':
            raise ValidationError({'status': 'Status inválido.'})
        elif not status_filter:
            qs = qs.filter(status=Member.Status.ACTIVE)

        qs = qs.order_by('birth_date__day', 'name')
        return Response([
            {
                'id': m.id,
                'name': m.name,
                'birth_date': m.birth_date.isoformat(),
                'day': m.birth_date.day,
                'age': services.member_age(m.birth_date),
                'phone': m.phone,
                'email': m.email,
            }
            for m in qs
        ])


class SecretaryActionsView(APIView):
    """Ações recomendadas para o painel da Secretaria (envio via WhatsApp).

    Restrito a PASTOR/SECRETARIA. Retorna listas de membros acionáveis:
    aniversariantes do dia, membros sob cuidado pastoral sem contato há >15
    dias, visitantes/em integração sem contato há >7 dias e membros com a
    carteirinha a vencer (janela de 30 dias, mesma dos alertas).
    """

    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            actions = {
                'birthdays_today': [],
                'absent_pending_contact': [],
                'new_visitors': [],
                'cards_expiring': [],
            }
        else:
            actions = services.compute_secretary_actions(church)
        return Response({
            'generated_at': timezone.now().isoformat(),
            **actions,
        })


class AlertsView(APIView):
    """Alertas computados da igreja ativa (polling).

    Disponível para qualquer usuário autenticado com igreja ativa: aniversariantes
    (hoje e próximos 7 dias), validade da carteirinha (vence em <=30 dias ou já
    vencida), devoluções de empréstimos (hoje, próximos 7 dias ou atrasadas —
    estes últimos somente para PASTOR/SECRETARIA/ADMIN, que acessam o inventário)
    e acompanhamento de visitantes (SLA crítico >= 6 dias e visitantes sem
    responsável). Os alertas de visitante vão para toda a equipe da igreja e,
    quando o usuário é MEMBRO, são restritos aos visitantes sob sua
    responsabilidade. Usuários sem igreja recebem lista vazia.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from django.utils import timezone  # noqa: PLC0415

        church = request.user.church
        if church is None:
            return Response({
                'alerts': [],
                'generated_at': timezone.now().isoformat(),
            })

        role = request.user.get_role_for(church)
        include_loans = (
            request.user.is_staff
            or role in ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER')
        )
        include_library_loans = include_loans
        # A secretaria acompanha todos os visitantes da igreja; o membro comum
        # recebe SLA crítico e "sem responsável" só dos próprios visitantes,
        # para não ser inundado por redistribuições alheias.
        sees_all_visitors = (
            request.user.is_staff or role in MEMBER_OPS_ROLES
        )

        alerts = services.compute_church_alerts(
            church,
            include_loans=include_loans,
            visitor_scope=True,
            include_library_loans=include_library_loans,
        )
        alerts = self._scope_visitor_alerts(alerts, request, sees_all_visitors)
        sees_card_links = (
            request.user.is_staff
            or role in ('PASTOR', 'ADMIN_TECNICO', 'SECRETARIA')
        )
        if not sees_card_links:
            card_alert_types = {
                'card_link_blocked',
                'card_config_changed',
                'card_member_changed',
                'card_config_info_changed',
            }
            alerts = [
                alert for alert in alerts
                if alert.get('type') not in card_alert_types
            ]
        return Response({
            'alerts': alerts,
            'generated_at': timezone.now().isoformat(),
        })

    def _scope_visitor_alerts(self, alerts, request, sees_all_visitors):
        """Filtra os alertas de visitante conforme o papel de quem consulta.

        Aniversariantes, carteirinha e empréstimos seguem o escopo já existente
        e não são tocados aqui.
        """
        if sees_all_visitors:
            return alerts

        own = resolve_own_member(request.user)
        if own is None:
            return [a for a in alerts if not a['type'].startswith('visitor_')]

        return [
            alert for alert in alerts
            if not alert['type'].startswith('visitor_')
            or alert.get('discipler_id') == own.id
        ]


# --------------------------------------------------------------------------- #
# Painel Admin (nacional) legado — mantido para ADMIN (staff/superuser).
# --------------------------------------------------------------------------- #
class AdminChurchesView(APIView):
    """Lista todas as igrejas (todas os status) para o painel admin (apenas staff)."""

    permission_classes = [IsStaffPermission]

    def get(self, request):
        churches = (
            Church.objects.select_related('parent_church')
            .order_by('name', 'id')
        )
        serializer = PendingChurchSerializer(churches, many=True)
        return Response(serializer.data)


class AdminPendingChurchesView(APIView):
    """Lista as igrejas pendentes de aprovação (apenas staff)."""

    permission_classes = [IsStaffPermission]

    def get(self, request):
        # Apenas Igrejas Independentes caem na fila de aprovação do Admin:
        # congregações são aprovadas pela Sede na Central de Aprovação.
        churches = Church.objects.filter(
            status='PENDING',
            church_type=Church.ChurchType.INDEPENDENT,
        ).order_by('created_at')
        serializer = PendingChurchSerializer(churches, many=True)
        return Response(serializer.data)


class AdminApproveChurchView(APIView):
    """Aprova a igreja e ativa o usuário vinculado (apenas staff)."""

    permission_classes = [IsStaffPermission]

    @transaction.atomic
    def post(self, request, pk):
        church = get_object_or_404(Church, pk=pk)
        if church.church_type == Church.ChurchType.CONGREGATION:
            raise PermissionDenied(
                'Congregações são aprovadas pela Igreja Sede na Central de Aprovação.'
            )
        if church.status != 'PENDING':
            return Response(
                {'detail': f'Igreja já está com status {church.status}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        church.status = 'ACTIVE'
        church.is_approved = True
        church.save(update_fields=['status', 'is_approved'])

        user = church.responsible_user
        if user is not None:
            user.is_active = True
            user.save(update_fields=['is_active'])
            ChurchMembership.objects.get_or_create(
                user=user, church=church, defaults={'role': 'PASTOR'},
            )
            services.send_approval_notification(
                email=user.email,
                church_name=church.name,
                account_name=user.name,
            )

        # Semeia os eventos padrão do calendário financeiro.
        try:
            from finance.services import seed_default_calendar_events
            seed_default_calendar_events(church)
        except Exception:  # noqa: BLE001
            pass

        return Response(
            {
                'detail': 'Igreja aprovada e usuário ativado com sucesso.',
                'church': PendingChurchSerializer(church).data,
            }
        )


class AdminRejectChurchView(APIView):
    """Rejeita a igreja (apenas staff)."""

    permission_classes = [IsStaffPermission]

    def post(self, request, pk):
        church = get_object_or_404(Church, pk=pk)
        church.status = 'REJECTED'
        church.save()
        user = church.responsible_user
        if user is not None:
            services.send_rejection_notification(
                email=user.email,
                church_name=church.name,
                account_name=user.name,
            )
        return Response(
            {
                'detail': 'Igreja rejeitada.',
                'church': PendingChurchSerializer(church).data,
            }
        )


class ProfileView(APIView):
    """Consulta e atualização dos dados da congregação do usuário."""

    permission_classes = [permissions.IsAuthenticated]

    def _get_church(self, request):
        church = request.user.church
        if church is None:
            return None
        return church

    def get(self, request):
        church = self._get_church(request)
        if church is None:
            return Response(
                {'detail': 'Usuário sem igreja vinculada.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(ChurchProfileSerializer(church).data)

    def put(self, request, partial=False):
        church = self._get_church(request)
        if church is None:
            return Response(
                {'detail': 'Usuário sem igreja vinculada.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = ChurchProfileSerializer(church, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def patch(self, request):
        return self.put(request, partial=True)


class AdminChurchProfileView(APIView):
    """Consulta e atualização do perfil de uma igreja específica (apenas staff)."""

    permission_classes = [IsStaffPermission]

    def _church(self, pk):
        return get_object_or_404(Church, pk=pk)

    def get(self, request, pk):
        church = self._church(pk)
        return Response(ChurchProfileSerializer(church).data)

    def put(self, request, pk, partial=False):
        church = self._church(pk)
        serializer = ChurchProfileSerializer(church, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def patch(self, request, pk):
        return self.put(request, pk, partial=True)


class ChurchProfileManageView(APIView):
    """Perfil de uma igreja específica para quem a gerencia (Sede Pastor, ativa).

    Mesmo formato do AdminChurchProfileView, mas autoriado por
    CanAccessTargetChurch: a Sede (PASTOR) opera o perfil das suas
    congregações, e usuários operam o perfil da própria igreja ativa.
    """

    permission_classes = [CanAccessTargetChurch]

    def _church(self, pk):
        return get_object_or_404(Church, pk=pk)

    def get(self, request, pk):
        church = self._church(pk)
        return Response(ChurchProfileSerializer(church).data)

    def put(self, request, pk, partial=False):
        church = self._church(pk)
        serializer = ChurchProfileSerializer(church, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def patch(self, request, pk):
        return self.put(request, pk, partial=True)


def _validate_new_password(password) -> Response | None:
    """Valida a nova senha. Retorna None quando válida, ou uma Response 400."""
    if not isinstance(password, str) or not password:
        return Response(
            {'detail': 'Informe a nova senha.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if (
        len(password) < 6
        or not any(c.isalpha() for c in password)
        or not any(c.isdigit() for c in password)
    ):
        return Response(
            {'detail': 'A senha deve ter ao menos 6 caracteres, com letras e números.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return None


def _set_new_user_password(user, new_password, church_name):
    """Define a nova senha do usuário e envia o e-mail (sem quebrar em erro)."""
    user.set_password(new_password)
    user.save(update_fields=['password'])
    try:
        services.send_password_reset(
            email=user.email,
            password=new_password,
            church_name=church_name,
            account_name=user.name,
        )
    except Exception:  # noqa: BLE001 — envio de e-mail não pode quebrar o reset
        pass


def _reset_church_user_password(church, new_password) -> Response | None:
    """Define a nova senha do login responsável e envia e-mail. Retorna Response 400 se não houver usuário."""
    user = church.responsible_user
    if user is None:
        return Response(
            {'detail': 'Esta igreja não possui um login responsável vinculado.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    _set_new_user_password(user, new_password, church.name)
    return None


class ResetOwnPasswordView(APIView):
    """Reset da senha do próprio usuário autenticado."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.church is None and not is_admin(user):
            return Response(
                {'detail': 'Usuário sem igreja vinculada.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        new_password = request.data.get('new_password', '')
        error = _validate_new_password(new_password)
        if error is not None:
            return error
        church_name = user.church.name if user.church else user.name
        _set_new_user_password(user, new_password, church_name)
        return Response({'detail': 'Senha redefinida com sucesso.'}, status=status.HTTP_200_OK)


class AdminChurchResetPasswordView(APIView):
    """Reset da senha do login responsável de uma igreja (apenas staff)."""

    permission_classes = [IsStaffPermission]

    def post(self, request, pk):
        church = get_object_or_404(Church, pk=pk)
        new_password = request.data.get('new_password', '')
        error = _validate_new_password(new_password)
        if error is not None:
            return error
        result = _reset_church_user_password(church, new_password)
        if result is not None:
            return result
        return Response({'detail': 'Senha redefinida com sucesso.'}, status=status.HTTP_200_OK)


class AdminChurchClearDataView(APIView):
    """Apaga todos os dados financeiros de uma igreja (apenas staff).

    Mantém o perfil da igreja e a conta vinculada; remove entradas, saídas,
    dizimistas, registros de dízimo, fechamentos e eventos do calendário.
    """

    permission_classes = [IsStaffPermission]

    @transaction.atomic
    def post(self, request, pk):
        church = get_object_or_404(Church, pk=pk)
        from finance.models import (
            CalendarEvent,
            FinancialEntry,
            FinancialExit,
            MonthlyClosing,
            Tither,
            TitheRecord,
        )

        counts = {}
        counts['entries'] = FinancialEntry.objects.filter(church=church).count()
        counts['exits'] = FinancialExit.objects.filter(church=church).count()
        counts['tithers'] = Tither.objects.filter(church=church).count()
        counts['tithe_records'] = TitheRecord.objects.filter(
            tither__church=church
        ).count()
        counts['closings'] = MonthlyClosing.objects.filter(church=church).count()
        counts['calendar_events'] = CalendarEvent.objects.filter(church=church).count()

        FinancialEntry.objects.filter(church=church).delete()
        FinancialExit.objects.filter(church=church).delete()
        # Tither/TitheRecord se excluem em cascata por tither.
        Tither.objects.filter(church=church).delete()
        MonthlyClosing.objects.filter(church=church).delete()
        CalendarEvent.objects.filter(church=church).delete()

        # Re-semeia os eventos padrão do calendário.
        from finance.services import seed_default_calendar_events
        seed_default_calendar_events(church)

        return Response(
            {
                'detail': 'Todos os dados financeiros foram apagados com sucesso.',
                'deleted': counts,
            }
        )


class CertificateTemplateViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    """CRUD de modelos de certificados da igreja ativa (PASTOR / SECRETARIA).

    A igreja pode cadastrar molduras em imagem (media_storage) ou documentos
    base em PDF (raw_storage), além do layout padrão do sistema.
    """

    serializer_class = CertificateTemplateSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return CertificateTemplate.objects.none()
        return CertificateTemplate.objects.filter(church=church).order_by(
            '-created_at'
        )

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    def perform_destroy(self, instance):
        for field in ('background_image', 'base_pdf'):
            file = getattr(instance, field, None)
            if file and file.name:
                file.delete(save=False)
        super().perform_destroy(instance)


class EcclesiasticalCertificateViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    """Registro e emissão de certificados eclesiais (PASTOR / SECRETARIA).

    Recebe o PDF gerado no frontend (modos standard/moldura) via multipart ou
    compila o documento base (modo BASE_PDF) no backend com reportlab+pypdf.
    """

    serializer_class = EcclesiasticalCertificateSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'LIDER')]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return EcclesiasticalCertificate.objects.none()
        qs = EcclesiasticalCertificate.objects.filter(church=church)
        params = self.request.query_params
        cert_type = params.get('type')
        if cert_type in dict(CertificateTemplate.CertificateType.choices):
            qs = qs.filter(certificate_type=cert_type)
        year = (params.get('year') or '').strip()
        if year.isdigit():
            qs = qs.filter(event_date__year=year)
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(recipient_name__icontains=search)
                | Q(member__name__icontains=search)
            )
        return qs.select_related('template', 'member').order_by('-created_at')

    def create(self, request, *args, **kwargs):
        from django.core.files.base import ContentFile

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        church = request.user.church
        template = serializer.validated_data.get('template')
        attachment = request.FILES.get('generated_pdf')

        if attachment:
            certificate = serializer.save(
                church=church,
                created_by=request.user,
                generated_pdf=attachment,
            )
            return Response(
                self.get_serializer(certificate).data,
                status=status.HTTP_201_CREATED,
            )

        if (
            template is not None
            and template.church_id == church.id
            and template.layout_mode == CertificateTemplate.LayoutMode.BASE_PDF
        ):
            certificate = serializer.save(church=church, created_by=request.user)
            try:
                payload = services.build_base_pdf_certificate(certificate)
            except (ValueError, OSError) as exc:
                certificate.delete()
                raise ValidationError({'generated_pdf': [str(exc)]}) from exc
            filename = (
                f'certificado_{certificate.pk}_{slugify(certificate.recipient_name)[:40]}.pdf'
            )
            certificate.generated_pdf.save(filename, ContentFile(payload))
            certificate.save(update_fields=['generated_pdf'])
            return Response(
                self.get_serializer(certificate).data,
                status=status.HTTP_201_CREATED,
            )

        raise ValidationError(
            {
                'generated_pdf': [
                    'Envie o PDF gerado ou utilize um modelo com documento base em PDF.'
                ]
            }
        )

    @action(detail=True, methods=['get'], url_path='pdf')
    def download_pdf(self, request, pk=None):
        """Reimpressão/download do PDF emitido."""
        certificate = self.get_object()
        if not certificate.generated_pdf:
            return Response(
                {'detail': 'Este certificado não possui PDF emitido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return FileResponse(
            certificate.generated_pdf.open('rb'),
            as_attachment=True,
            filename=os.path.basename(
                certificate.generated_pdf.name or 'certificado.pdf'
            ),
        )

    def perform_destroy(self, instance):
        if instance.generated_pdf and instance.generated_pdf.name:
            instance.generated_pdf.delete(save=False)
        super().perform_destroy(instance)


class PastoralVisitViewSet(viewsets.ModelViewSet):
    """Planejamento e execução de visitas pastorais (mapa de visitação).

    Acesso a PASTOR, SECRETARIA e INTERCESSAO (ADMIN sempre passa via
    `IsChurchRole`). Filtros por competência (`year`/`month`), `status` e
    `type` atuam sobre a igreja ativa. O resumo mensal (`summary`) alimenta
    os indicadores da tela.
    """

    serializer_class = PastoralVisitSerializer
    permission_classes = [IsChurchRole('PASTOR', 'SECRETARIA', 'INTERCESSAO', 'LIDER')]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return PastoralVisit.objects.none()
        qs = PastoralVisit.objects.filter(church=church).select_related('member')
        params = self.request.query_params
        if params.get('year'):
            try:
                qs = qs.filter(competence_year=int(params['year']))
            except ValueError:
                raise ValidationError({'year': 'Ano inválido.'})
        if params.get('month'):
            try:
                qs = qs.filter(competence_month=int(params['month']))
            except ValueError:
                raise ValidationError({'month': 'Mês inválido.'})
        if params.get('status'):
            qs = qs.filter(status=params['status'].upper())
        if params.get('type'):
            qs = qs.filter(visit_type=params['type'].upper())
        return qs

    def perform_create(self, serializer):
        visit = serializer.save(
            church=self.request.user.church,
            created_by=self.request.user,
        )
        if visit.prayer_request_id:
            prayer = PrayerRequest.objects.filter(pk=visit.prayer_request_id).first()
            if prayer and prayer.church_id == visit.church_id:
                if prayer.status == PrayerRequest.Status.PENDING:
                    prayer.status = PrayerRequest.Status.VISIT_SCHEDULED
                    prayer.save(update_fields=['status'])

    def perform_destroy(self, instance):
        super().perform_destroy(instance)

    def _snapshot_from_member(self, data):
        """Quando a visita é de um membro cadastrado, leva o endereço do
        membro como ponto de partida caso a tela não envie os campos."""
        member_id = data.get('member')
        if not member_id:
            return
        member = Member.objects.filter(pk=member_id).first()
        if member is None:
            return
        for source, target in (
            ('street', 'street'),
            ('number', 'number'),
            ('neighborhood', 'neighborhood'),
            ('city', 'city'),
            ('state', 'state'),
            ('cep', 'cep'),
            ('phone', 'target_phone'),
        ):
            if not (data.get(target) or '').strip() and getattr(member, source, ''):
                data[target] = getattr(member, source)

    @action(detail=False, methods=['post'], url_path='snapshot-member')
    def snapshot_member(self, request):
        """Devolve endereço/telefone do membro para o agendamento da visita."""
        payload = request.data or {}
        member_id = payload.get('member')
        if not member_id:
            raise ValidationError({'member': ['Informe o membro.']})
        member = get_object_or_404(
            Member.objects.filter(church=request.user.church), pk=member_id
        )
        return Response({
            'id': member.id,
            'name': member.name,
            'phone': member.phone,
            'street': member.street,
            'number': member.number,
            'neighborhood': member.neighborhood,
            'city': member.city,
            'state': member.state,
            'cep': member.cep,
        })

    @action(detail=True, methods=['post'], url_path='complete')
    def complete(self, request, pk=None):
        """Registra a realização da visita com relatório pastoral."""
        visit = self.get_object()
        if visit.status == PastoralVisit.Status.COMPLETED:
            raise ValidationError({'detail': 'Visita já realizada.'})
        data = request.data or {}
        completed_at = None
        raw_completed_at = data.get('completed_at')
        if raw_completed_at:
            parsed = parse_datetime(str(raw_completed_at))
            if parsed is None:
                raise ValidationError({'completed_at': ['Data/hora inválida.']})
            completed_at = parsed
            if timezone.is_naive(completed_at):
                completed_at = timezone.make_aware(completed_at)
        visit.status = PastoralVisit.Status.COMPLETED
        visit.completed_at = completed_at or timezone.now()
        if data.get('visited_by'):
            visit.visited_by = str(data['visited_by']).strip()
        if data.get('notes'):
            visit.notes = str(data['notes']).strip()
        visit.needs_followup = bool(data.get('needs_followup'))
        visit.save(update_fields=[
            'status', 'completed_at', 'visited_by', 'notes', 'needs_followup', 'updated_at',
        ])
        return Response(PastoralVisitSerializer(visit).data)

    @action(detail=True, methods=['post'], url_path='cancel')
    def cancel(self, request, pk=None):
        """Cancela uma visita ainda planejada."""
        visit = self.get_object()
        if visit.status != PastoralVisit.Status.PLANNED:
            raise ValidationError({'detail': 'Apenas visitas planejadas podem ser canceladas.'})
        visit.status = PastoralVisit.Status.CANCELLED
        visit.save(update_fields=['status', 'updated_at'])
        return Response(PastoralVisitSerializer(visit).data)

    @action(detail=False, methods=['get'], url_path='summary')
    def summary(self, request):
        """Totais do mês de competência informado (padrão: mês atual)."""
        today = timezone.now().date()
        year = int(request.query_params.get('year') or today.year)
        month = int(request.query_params.get('month') or today.month)
        church = request.user.church
        if church is None:
            return Response(self._empty_summary(year, month))
        qs = PastoralVisit.objects.filter(
            church=church, competence_year=year, competence_month=month
        )
        completed = qs.filter(status=PastoralVisit.Status.COMPLETED)
        top_neighborhoods = (
            completed.filter(neighborhood__isnull=False)
            .exclude(neighborhood='')
            .values('neighborhood')
            .annotate(count=Count('id'))
            .order_by('-count')[:5]
        )
        return Response({
            'year': year,
            'month': month,
            'total': qs.count(),
            'planned': qs.filter(status=PastoralVisit.Status.PLANNED).count(),
            'completed': completed.count(),
            'cancelled': qs.filter(status=PastoralVisit.Status.CANCELLED).count(),
            'needs_followup': completed.filter(needs_followup=True).count(),
            'top_neighborhoods': [
                {'neighborhood': row['neighborhood'], 'count': row['count']}
                for row in top_neighborhoods
            ],
        })

    @staticmethod
    def _empty_summary(year, month):
        return {
            'year': year,
            'month': month,
            'total': 0,
            'planned': 0,
            'completed': 0,
            'cancelled': 0,
            'needs_followup': 0,
            'top_neighborhoods': [],
        }


class PrayerRequestViewSet(viewsets.ModelViewSet):
    """Triagem administrativa dos Pedidos de Oração (Intercessão/Pastoral).

    Permite listar, editar status/responsável/notas e gerar o Caderno de
    Oração em PDF. A captação pública (sem login) acontece na rota
    `public/churches/<slug>/prayer-requests/`.
    """

    serializer_class = PrayerRequestSerializer
    permission_classes = [IsChurchRole('INTERCESSAO', 'PASTOR', 'SECRETARIA', 'LIDER')]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return PrayerRequest.objects.none()
        qs = PrayerRequest.objects.filter(church=church).select_related('assigned_to')
        params = self.request.query_params
        status_value = params.get('status', '').upper()
        if status_value in PrayerRequest.Status.values:
            qs = qs.filter(status=status_value)
        else:
            # Arquivados são histórico: ficam fora das listagens e só voltam
            # quando o filtro de status é explicitamente "Arquivado".
            qs = qs.exclude(status=PrayerRequest.Status.ARCHIVED)
        if params.get('category'):
            category = params['category'].upper()
            if category in PrayerRequest.Category.values:
                qs = qs.filter(category=category)
        if params.get('wants_visit') in ('1', 'true', 'True'):
            qs = qs.filter(wants_visit=True)
        if params.get('preferred_period'):
            period = params['preferred_period'].upper()
            if period in PrayerRequest.PreferredPeriod.values:
                qs = qs.filter(preferred_period=period)
        search = params.get('q', '').strip()
        if search:
            qs = qs.filter(
                Q(requester_name__icontains=search)
                | Q(requester_phone__icontains=search)
                | Q(description__icontains=search)
                | Q(neighborhood__icontains=search)
            )
        return qs

    def list(self, request, *args, **kwargs):
        if request.query_params.get('paginate') != '1':
            return super().list(request, *args, **kwargs)
        self.pagination_class = MemberListPagination
        return super().list(request, *args, **kwargs)

    @action(detail=True, methods=['post'], url_path='prepare-whatsapp')
    def prepare_whatsapp(self, request, pk=None):
        """Gera link wa.me com saudação pastoral para contato imediato."""
        from urllib.parse import quote

        request_obj = self.get_object()
        phone = (request_obj.requester_phone or '').strip()
        if not phone:
            raise ValidationError({'detail': 'Solicitação sem telefone cadastrado.'})
        data = PrayerRequestSerializer(request_obj).data
        url = data.get('whatsapp_url')
        if not url:
            raise ValidationError({'detail': 'Número de WhatsApp inválido.'})
        return Response({'id': request_obj.id, 'url': url, 'phone': phone})

    @action(detail=False, methods=['get'], url_path='assignable-users')
    def assignable_users(self, request):
        """Usuários elegíveis para assumir um pedido de oração (Intercessão/Pastoral).

        O endpoint de membros da igreja é restrito a PASTOR/SECRETARIA; a
        INTERCESSÃO precisa apenas da lista de quem pode ser responsável.
        """
        church = request.user.church
        if church is None:
            return Response([])
        memberships = (
            ChurchMembership.objects.filter(
                church=church,
                user__is_active=True,
                role__in=[
                    ChurchMembership.Role.INTERCESSAO,
                    ChurchMembership.Role.PASTOR,
                    ChurchMembership.Role.SECRETARIA,
                ],
            )
            .select_related('user')
            .order_by('user__name')
        )
        return Response([
            {'id': m.user_id, 'name': m.user.name, 'role': m.role}
            for m in memberships
        ])

    @action(detail=False, methods=['get'], url_path='print-sheet')
    def print_sheet(self, request):
        """Caderno de Oração em PDF (motivos ativos da igreja)."""
        active = (
            PrayerRequest.objects.filter(
                church=request.user.church,
            )
            .exclude(status=PrayerRequest.Status.ARCHIVED)
            .order_by('created_at')
        )
        pdf = services.build_prayer_book_pdf(request.user.church, active)
        filename = f'caderno-oracao-{timezone.localdate().isoformat()}.pdf'
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class PublicPrayerRequestView(APIView):
    """Captação pública de pedidos de oração via agregador de links (/p/<slug>)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, slug):
        church = (
            Church.objects.filter(slug=slug, public_links_enabled=True).first()
            or Church.objects.filter(links_hash=slug, public_links_enabled=True).first()
        )
        if church is None:
            raise NotFound('Página não encontrada.')
        serializer = PublicPrayerRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        prayer_request = serializer.save(
            church=church,
            status=PrayerRequest.Status.PENDING,
        )
        return Response(
            PublicPrayerRequestSerializer(prayer_request).data,
            status=status.HTTP_201_CREATED,
        )


class PublicVisitorView(APIView):
    """Cadastro público de visitantes via agregador de links (/p/<slug>/visitante)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'public_visitor'

    def _resolve_church(self, slug):
        church = (
            Church.objects.filter(slug=slug, public_links_enabled=True).first()
            or Church.objects.filter(links_hash=slug, public_links_enabled=True).first()
        )
        if church is None:
            raise NotFound('Página não encontrada.')
        return church

    def get(self, request, slug):
        church = self._resolve_church(slug)
        return Response({
            'church_name': church.name,
            'church_city': church.city or '',
            'church_state': church.state or '',
        })

    def post(self, request, slug):
        church = self._resolve_church(slug)
        serializer = PublicVisitorCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        member = Member.objects.create(
            church=church,
            name=data['name'],
            phone=data['phone'],
            how_known=data.get('how_known') or '',
            wants_visit=bool(data.get('wants_visit')),
            cep=data.get('cep') or '',
            street=data.get('street') or '',
            number=data.get('number') or '',
            complement=data.get('complement') or '',
            neighborhood=data.get('neighborhood') or '',
            city=data.get('city') or '',
            state=data.get('state') or '',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
            status=Member.Status.ACTIVE,
        )
        services.geocode_member_and_save(member)
        return Response(
            {'id': member.id, 'name': member.name},
            status=status.HTTP_201_CREATED,
        )


class SundaySchoolClassViewSet(viewsets.ModelViewSet):
    """CRUD das classes de EBD da igreja ativa (Secretaria/Pastor/Professor EBD)."""

    serializer_class = SundaySchoolClassSerializer
    permission_classes = [IsChurchRole('SECRETARIA', 'PASTOR', 'PROFESSOR_EBD', 'LIDER')]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return SundaySchoolClass.objects.none()
        today = timezone.localdate()
        try:
            year = int(self.request.query_params.get('year') or today.year)
            month = int(self.request.query_params.get('month') or today.month)
        except (TypeError, ValueError):
            year, month = today.year, today.month
        month_sessions = SundaySchoolSession.objects.filter(
            sunday_school_class=OuterRef('pk'),
            date__year=year,
            date__month=month,
        )
        month_att = SundaySchoolAttendance.objects.filter(
            session__sunday_school_class=OuterRef('pk'),
            session__date__year=year,
            session__date__month=month,
        )
        return SundaySchoolClass.objects.filter(church=church).annotate(
            enrollment_count=Count(
                'enrollments', filter=Q(enrollments__is_active=True), distinct=True,
            ),
            month_sessions_count=Coalesce(
                Subquery(
                    month_sessions.values('sunday_school_class')
                    .annotate(c=Count('id')).values('c')[:1],
                    output_field=IntegerField(),
                ),
                0,
            ),
            month_present_count=Coalesce(
                Subquery(
                    month_att.filter(is_present=True)
                    .values('session__sunday_school_class')
                    .annotate(c=Count('id')).values('c')[:1],
                    output_field=IntegerField(),
                ),
                0,
            ),
            month_total_count=Coalesce(
                Subquery(
                    month_att.values('session__sunday_school_class')
                    .annotate(c=Count('id')).values('c')[:1],
                    output_field=IntegerField(),
                ),
                0,
            ),
        ).annotate(
            month_presence_percent=Case(
                When(
                    month_total_count__gt=0,
                    then=ExpressionWrapper(
                        100.0 * F('month_present_count') / F('month_total_count'),
                        output_field=FloatField(),
                    ),
                ),
                default=0.0,
                output_field=FloatField(),
            ),
        ).order_by('name')

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    @action(detail=False, methods=['get'], url_path='summary')
    def summary(self, request):
        church = request.user.church
        if church is None:
            return Response({'active_classes': 0, 'enrolled_total': 0, 'present_today': 0})
        today = timezone.localdate()
        try:
            year = int(request.query_params.get('year') or today.year)
            month = int(request.query_params.get('month') or today.month)
        except (TypeError, ValueError):
            year, month = today.year, today.month
        classes_qs = SundaySchoolClass.objects.filter(church=church)
        active_classes = classes_qs.filter(is_active=True).count()
        enrolled_total = SundaySchoolEnrollment.objects.filter(
            sunday_school_class__church=church, is_active=True,
        ).count()
        present_today = SundaySchoolAttendance.objects.filter(
            session__sunday_school_class__church=church,
            session__date__year=year,
            session__date__month=month,
            is_present=True,
        ).count()
        return Response({
            'active_classes': active_classes,
            'enrolled_total': enrolled_total,
            'present_today': present_today,
        })

    @action(detail=True, methods=['get', 'post', 'patch', 'delete'], url_path='students')
    def students(self, request, pk=None):
        """Alunos da classe: lista (GET), matricula (POST), edita (PATCH) e remove (DELETE).

        Para o PATCH, informe `enrollment_id` no corpo junto com os campos
        a atualizar (ex.: `{"enrollment_id": 7, "student_name": "..."}`).

        Para o DELETE, informe `enrollment_id` no corpo (`{"enrollment_id": 7}`)
        ou na query string `?enrollment_id=7`.
        """
        sunday_class = self.get_object()
        if request.method == 'GET':
            qs = sunday_class.enrollments.select_related('member', 'sunday_school_class').annotate(
                total_sessions=Count('attendances', distinct=True),
                present_count=Count(
                    'attendances', filter=Q(attendances__is_present=True), distinct=True,
                ),
                last_presence_date=Max(
                    'attendances__session__date',
                    filter=Q(attendances__is_present=True),
                ),
            )
            search = (request.query_params.get('q') or '').strip()
            if search:
                qs = qs.filter(
                    Q(student_name__icontains=search) | Q(phone__icontains=search)
                )
            return Response(
                SundaySchoolEnrollmentSerializer(
                    qs, many=True, context={'request': request}
                ).data
            )
        if request.method == 'POST':
            data = {
                **(request.data or {}),
                'sunday_school_class': sunday_class.id,
            }
            serializer = SundaySchoolEnrollmentSerializer(
                data=data, context={'request': request}
            )
            serializer.is_valid(raise_exception=True)
            serializer.save(sunday_school_class=sunday_class)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        if request.method == 'PATCH':
            payload = request.data or {}
            enrollment_id = payload.get('enrollment_id')
            enrollment = get_object_or_404(sunday_class.enrollments, pk=enrollment_id)
            serializer = SundaySchoolEnrollmentSerializer(
                enrollment, data=payload, partial=True, context={'request': request}
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)

        payload = request.data or {}
        enrollment_id = payload.get('enrollment_id') or request.query_params.get('enrollment_id')
        enrollment = get_object_or_404(sunday_class.enrollments, pk=enrollment_id)
        enrollment.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='prepare-whatsapp')
    def prepare_whatsapp(self, request, pk=None):
        """Gera os links `wa.me` do aviso de aula para todos os alunos da turma.

        Aceita `kind` (categoria do template EBD) e `topic` (tema da próxima
        aula). Cada aluno com telefone válido recebe um link pronto para envio.
        """
        kind = (request.data or {}).get('kind') or MessageTemplate.Category.EBD_CLASS_ANNOUNCEMENT
        if kind not in MessageTemplate.Category.values:
            raise ValidationError({'kind': 'Categoria de mensagem inválida.'})
        topic = (request.data or {}).get('topic') or ''
        sunday_class = self.get_object()
        rows = []
        for enrollment in sunday_class.enrollments.filter(is_active=True).select_related(
            'sunday_school_class'
        ):
            url = services.build_sunday_school_whatsapp_url(
                kind, enrollment, sunday_class.church, topic=topic,
            )
            if url:
                rows.append({
                    'enrollment_id': enrollment.id,
                    'student_name': enrollment.student_name,
                    'phone': enrollment.phone or '',
                    'url': url,
                })
        return Response({
            'class_id': sunday_class.id,
            'class_name': sunday_class.name,
            'rows': rows,
        })


class SundaySchoolSessionViewSet(viewsets.ModelViewSet):
    """Aulas EBD: lista por classe/data, prepara a folha de chamada e salva."""

    serializer_class = SundaySchoolSessionSerializer
    permission_classes = [IsChurchRole('SECRETARIA', 'PASTOR', 'PROFESSOR_EBD', 'LIDER')]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        church = self.request.user.church
        context['sunday_school_templates'] = dict(
            MessageTemplate.objects.filter(
                church=church,
                is_active=True,
                category=MessageTemplate.Category.EBD_ABSENCE_RESCUE,
            ).values_list('category', 'content')
        ) if church is not None else {}
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return SundaySchoolSession.objects.none()
        qs = SundaySchoolSession.objects.filter(
            sunday_school_class__church=church,
        ).select_related(
            'sunday_school_class', 'registered_by',
        ).annotate(
            present_count=Count(
                'attendances', filter=Q(attendances__is_present=True),
            ),
        ).prefetch_related(
            Prefetch(
                'attendances',
                queryset=SundaySchoolAttendance.objects.select_related(
                    'enrollment__sunday_school_class',
                    'session__sunday_school_class__church',
                ),
            ),
        )
        class_id = self.request.query_params.get('class_id')
        if class_id:
            qs = qs.filter(sunday_school_class_id=class_id)
        year = self.request.query_params.get('year')
        month = self.request.query_params.get('month')
        if year and month:
            try:
                qs = qs.filter(date__year=int(year), date__month=int(month))
            except (TypeError, ValueError):
                pass
        return qs

    def list(self, request, *args, **kwargs):
        """Com `class_id` + `date` devolve a folha completa; senão, o histórico."""
        params = request.query_params
        class_id = params.get('class_id')
        date_value = params.get('date')
        if class_id and date_value:
            session_date = parse_date(date_value)
            if session_date is None:
                raise ValidationError({'date': 'Data inválida. Use YYYY-MM-DD.'})
            sunday_class = get_object_or_404(
                SundaySchoolClass.objects.filter(church=request.user.church),
                pk=class_id,
            )
            session, _ = self._prepare_or_get(sunday_class, session_date)
            serializer = SundaySchoolSessionSerializer(
                session, context={'request': request}
            )
            return Response(serializer.data)
        return super().list(request, *args, **kwargs)

    def _prepare_or_get(self, sunday_class, session_date):
        """Busca a aula e garante que a folha de chamada cubra as matrículas ativas.

        A folha é *reconciliada* em toda abertura, não só na criação: matrículas
        feitas depois de a aula ter sido aberta pela primeira vez não existiriam
        em `SundaySchoolAttendance` e ficariam invisíveis na chamada. Linhas já
        existentes nunca são removidas, para preservar presenças de matrículas
        desativadas depois da aula.
        """
        with transaction.atomic():
            session, created = SundaySchoolSession.objects.get_or_create(
                sunday_school_class=sunday_class,
                date=session_date,
                defaults={'registered_by': self.request.user},
            )
            active_ids = set(
                sunday_class.enrollments.filter(is_active=True).values_list('id', flat=True)
            )
            if active_ids:
                existing_ids = set(
                    session.attendances.filter(
                        enrollment_id__in=active_ids,
                    ).values_list('enrollment_id', flat=True)
                )
                missing = active_ids - existing_ids
                if missing:
                    SundaySchoolAttendance.objects.bulk_create(
                        [
                            SundaySchoolAttendance(session=session, enrollment_id=enrollment_id)
                            for enrollment_id in missing
                        ],
                        ignore_conflicts=True,
                    )
        return session, created

    def create(self, request, *args, **kwargs):
        """Consolida a aula: salva resumo + presenças em transação atômica."""
        payload = request.data or {}
        church = request.user.church
        class_id = payload.get('sunday_school_class')
        date_value = payload.get('date')
        if not class_id or not date_value:
            raise ValidationError({'detail': 'Informe sunday_school_class e date.'})
        if church is None:
            raise NotFound('Igreja não definida.')
        sunday_class = get_object_or_404(
            SundaySchoolClass.objects.filter(church=church), pk=class_id,
        )
        session_date = parse_date(str(date_value))
        if session_date is None:
            raise ValidationError({'date': 'Data inválida. Use YYYY-MM-DD.'})

        from decimal import Decimal  # noqa: PLC0415

        with transaction.atomic():
            session, _ = SundaySchoolSession.objects.update_or_create(
                sunday_school_class=sunday_class,
                date=session_date,
                defaults={
                    'topic': (payload.get('topic') or '').strip(),
                    'bibles_count': int(payload.get('bibles_count') or 0),
                    'magazines_count': int(payload.get('magazines_count') or 0),
                    'visitors_count': int(payload.get('visitors_count') or 0),
                    'offering_amount': Decimal(str(payload.get('offering_amount') or '0.00')),
                    'notes': (payload.get('notes') or '').strip(),
                    'registered_by': request.user,
                },
            )
            active_enrollments = sunday_class.enrollments.filter(is_active=True)
            class_enrollment_ids = set(
                sunday_class.enrollments.values_list('id', flat=True)
            )
            for row in payload.get('attendance') or []:
                enrollment_id = row.get('enrollment_id')
                enrollment = active_enrollments.filter(pk=enrollment_id).first()
                if enrollment is None:
                    # Matrícula de outra classe é erro de payload. Matrícula da
                    # própria classe que ficou inativa depois da aula só mantém a
                    # presença já registrada, então a linha é ignorada em vez de
                    # derrubar o salvamento inteiro da folha.
                    if enrollment_id in class_enrollment_ids:
                        continue
                    raise ValidationError({
                        'attendance': f'Matrícula inválida ou inativa: {enrollment_id}',
                    })
                SundaySchoolAttendance.objects.update_or_create(
                    session=session,
                    enrollment=enrollment,
                    defaults={
                        'is_present': bool(row.get('is_present', False)),
                        'brought_bible': bool(row.get('brought_bible', False)),
                        'brought_magazine': bool(row.get('brought_magazine', False)),
                    },
                )

        serializer = SundaySchoolSessionSerializer(
            session, context={'request': request}
        )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class SundaySchoolMonthlyReportView(APIView):
    """Relatório mensal de EBD (matriz aluno × domingos + totais por classe)."""

    permission_classes = [IsChurchRole('SECRETARIA', 'PASTOR', 'PROFESSOR_EBD', 'LIDER')]

    def get(self, request):
        church = request.user.church
        if church is None:
            raise NotFound('Igreja não definida.')
        params = request.query_params
        year = int(params.get('year') or timezone.localdate().year)
        month = int(params.get('month') or timezone.localdate().month)
        if month < 1 or month > 12:
            raise ValidationError({'month': 'Mês inválido.'})
        class_id = params.get('class_id')
        report = services.build_sunday_school_monthly_report(
            church, year, month, int(class_id) if class_id else None,
        )
        return Response(report)


class SundaySchoolMonthlyReportPdfView(SundaySchoolMonthlyReportView):
    """Exporta o Relatório Mensal de EBD em PDF (xhtml2pdf)."""

    def get(self, request):
        church = request.user.church
        params = request.query_params
        year = int(params.get('year') or timezone.localdate().year)
        month = int(params.get('month') or timezone.localdate().month)
        class_id = params.get('class_id')
        report = services.build_sunday_school_monthly_report(
            church, year, month, int(class_id) if class_id else None,
        )
        pdf = services.build_sunday_school_report_pdf(church, report)
        filename = f'relatorio-ebd-{year}-{month:02d}.pdf'
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MemberInviteViewSet(viewsets.ModelViewSet):
    """Convites de visitante gerados pelo membro logado.

    Cada membro enxerga e gerencia apenas os próprios convites; `?all=1` abre a
    lista da igreja inteira para quem já pode ver todos os membros.
    """

    serializer_class = MemberInviteSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return MemberInvite.objects.none()
        qs = MemberInvite.objects.filter(church=church).select_related(
            'church', 'inviter',
        )
        if self.request.query_params.get('all') and can_view_all_members(
            self.request.user
        ):
            return qs.order_by('-created_at')
        own = resolve_own_member(self.request.user)
        if own is None:
            return MemberInvite.objects.none()
        return qs.filter(inviter=own).order_by('-created_at')

    def perform_create(self, serializer):
        own = resolve_own_member(self.request.user)
        church = self.request.user.church
        if own is None or church is None:
            raise PermissionDenied(
                'Sua conta não está vinculada a um membro desta igreja.'
            )
        serializer.save(church=church, inviter=own, created_by=self.request.user)

    @action(detail=True, methods=['post'])
    def regenerate(self, request, pk=None):
        """Emite um novo token; o link anterior deixa de funcionar."""
        invite = self.get_object()
        invite.regenerate_token()
        return Response(self.get_serializer(invite).data)

    @action(detail=True, methods=['post'])
    def toggle(self, request, pk=None):
        """Ativa ou pausa o convite sem apagar o histórico de usos."""
        invite = self.get_object()
        invite.is_active = not invite.is_active
        invite.save(update_fields=['is_active', 'updated_at'])
        return Response(self.get_serializer(invite).data)


class PublicInviteView(APIView):
    """Página pública de convite (`/convite/{token}`).

    Sem autenticação. GET devolve os dados de apresentação; POST cria o
    visitante já atribuído a quem convidou. O throttle é por IP para conter
    spam de cadastro.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'public_invite'

    def _resolve(self, token):
        return (
            MemberInvite.objects.select_related('church', 'inviter')
            .filter(token=token)
            .first()
        )

    def get(self, request, token):
        invite = self._resolve(token)
        if invite is None:
            raise NotFound('Convite não encontrado.')
        meta = {
            'church_name': invite.church.name,
            'church_city': invite.church.city or '',
            'church_state': invite.church.state or '',
            'church_phone': invite.church.phone or '',
            'inviter_name': invite.inviter.name,
            'inviter_photo': services.cloudinary_url(invite.inviter.photo),
            'status': invite.status,
        }
        return Response(PublicInviteMetaSerializer(meta).data)

    def post(self, request, token):
        invite = self._resolve(token)
        if invite is None:
            raise NotFound('Convite não encontrado.')
        if not invite.is_usable:
            raise ValidationError({'token': 'Este convite não está mais ativo.'})

        serializer = PublicInviteCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # A reserva de vaga é atômica: o update condicional garante que
        # requisições simultâneas não ultrapassem `max_uses`.
        with transaction.atomic():
            reserved = (
                MemberInvite.objects.filter(pk=invite.pk, is_active=True)
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
                .filter(Q(max_uses__isnull=True) | Q(uses_count__lt=F('max_uses')))
                .update(uses_count=F('uses_count') + 1)
            )
            if not reserved:
                raise ValidationError({'token': 'Este convite não está mais ativo.'})

            member = Member.objects.create(
                church=invite.church,
                name=data['name'],
                phone=data['phone'],
                birth_date=data.get('birth_date'),
                notes=data.get('notes') or '',
                lifecycle_stage=Member.LifecycleStage.VISITOR,
                discipler=invite.inviter,
                source_hash=invite.token,
            )

        return Response(
            {
                'member_id': member.id,
                'inviter_name': invite.inviter.name,
                'church_name': invite.church.name,
            },
            status=status.HTTP_201_CREATED,
        )
