"""Viewsets e endpoints do módulo CFO."""

from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import Member

from .access import invite_student
from . import services
from .models import (
    AvaliacaoCFO,
    CFOAttendance,
    CFOCertificate,
    CFOCertificateTemplate,
    CFOEnrollment,
    CFOEnrollmentLink,
    CFOLesson,
    CFOMaterial,
    CFOMembership,
    CFONotice,
    CFONoticeRead,
    CursoCFO,
    DisciplinaCFO,
    NotaCFO,
    PoloCFO,
    TurmaCFO,
    TurmaDisciplinaCFO,
)
from .permissions import (
    can_access_turma,
    can_manage_cfo,
    own_enrollments_q,
    can_manage_offering,
    get_cfo_roles,
    has_church_cfo_admin,
    has_cfo_access,
    is_cfo_staff,
    user_polos,
    user_turmas,
)
from .serializers import (
    AvaliacaoCFOSerializer,
    CFOAttendanceSerializer,
    CFOCertificateBatchIssueSerializer,
    CFOCertificateIssueSerializer,
    CFOCertificatePublicSerializer,
    CFOCertificateSerializer,
    CFOCertificateTemplateSerializer,
    CFOEnrollmentSerializer,
    CFOPublicEnrollmentCreateSerializer,
    CFOPublicTurmaSerializer,
    CFOLessonSerializer,
    CFOMaterialSerializer,
    CFOMembershipSerializer,
    CFONoticeReadSerializer,
    CFONoticeSerializer,
    CursoCFOSerializer,
    DisciplinaCFOSerializer,
    NotaCFOSerializer,
    PoloCFOSerializer,
    TurmaCFOSerializer,
    TurmaDisciplinaCFOSerializer,
    build_certificate_from_enrollment,
)


class CFOPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class CFOOptionalPaginationMixin:
    """Pagina por padrão; `?paginate=0` devolve a lista plana (pickers)."""

    pagination_class = CFOPagination

    def list(self, request, *args, **kwargs):
        paginate = request.query_params.get('paginate', '1').lower()
        self.pagination_class = None if paginate in ('0', 'false', 'no') else CFOPagination
        return super().list(request, *args, **kwargs)


class CFOChurchMixin:
    permission_classes = [IsAuthenticated]

    def get_church(self):
        church = getattr(self.request.user, 'church', None)
        if church is None:
            raise PermissionDenied('Sua conta não está vinculada a nenhuma igreja.')
        return church

    def require_cfo(self):
        if not has_cfo_access(self.request.user, self.get_church()):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        return self.get_church()

    def require_staff(self):
        church = self.require_cfo()
        if not is_cfo_staff(self.request.user, church) and not has_church_cfo_admin(
            self.request.user, church
        ):
            raise PermissionDenied('Apenas a equipe do CFO pode executar esta ação.')
        return church

    def require_manager(self):
        church = self.require_cfo()
        if not can_manage_cfo(self.request.user, church):
            raise PermissionDenied('Apenas a direção/liderança do CFO pode executar esta ação.')
        return church

    def get_queryset(self):
        queryset = super().get_queryset()
        church = getattr(self.request.user, 'church', None)
        if church is None:
            return queryset.none()
        return queryset.filter(church=church)


def _apply_search(queryset, term, fields):
    term = (term or '').strip()
    if not term:
        return queryset
    query = Q()
    for field in fields:
        query |= Q(**{f'{field}__icontains': term})
    return queryset.filter(query)


def _query_int(params, key):
    value = params.get(key)
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _filter_turmas_by_year(queryset, year):
    if year is None:
        return queryset
    return queryset.filter(
        Q(start_date__year=year)
        | Q(end_date__year=year)
        | Q(start_date__isnull=True, created_at__year=year)
    ).distinct()


def _apply_year(queryset, params, field):
    year = _query_int(params, 'year')
    if year is None:
        return queryset
    return queryset.filter(**{f'{field}__year': year})


def _apply_year_month(queryset, params, field):
    queryset = _apply_year(queryset, params, field)
    month = _query_int(params, 'month')
    if month is None or not 1 <= month <= 12:
        return queryset
    return queryset.filter(**{f'{field}__month': month})


class PoloCFOViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = PoloCFOSerializer
    queryset = PoloCFO.objects.all()

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = queryset.annotate(turma_count=Count('turmas', distinct=True))
        queryset = _apply_search(queryset, self.request.query_params.get('search'), ['name', 'city'])
        is_active = self.request.query_params.get('is_active')
        if is_active in ('0', 'false'):
            queryset = queryset.filter(is_active=False)
        elif is_active in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        if not can_manage_cfo(self.request.user, self.get_church()):
            queryset = queryset.filter(
                pk__in=user_polos(self.request.user).values_list('pk', flat=True)
            )
        return queryset.order_by('name', 'id')

    def perform_create(self, serializer):
        self.require_manager()
        serializer.save(church=self.get_church())

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()


class CursoCFOViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CursoCFOSerializer
    queryset = CursoCFO.objects.all()

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = queryset.annotate(turma_count=Count('turmas', distinct=True))
        queryset = _apply_search(queryset, self.request.query_params.get('search'), ['name'])
        level = self.request.query_params.get('level')
        if level:
            queryset = queryset.filter(level=level)
        is_active = self.request.query_params.get('is_active')
        if is_active in ('0', 'false'):
            queryset = queryset.filter(is_active=False)
        elif is_active in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        return queryset.order_by('name', 'id')

    def perform_create(self, serializer):
        self.require_manager()
        serializer.save(church=self.get_church())

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()

    @action(detail=False, methods=['post'], url_path='seed-defaults')
    def seed_defaults(self, request):
        church = self.require_manager()
        created = services.seed_default_courses(church)
        return Response({'created': len(created)})


class TurmaCFOViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = TurmaCFOSerializer
    queryset = TurmaCFO.objects.select_related('polo', 'curso')

    def get_queryset(self):
        queryset = super().get_queryset()
        church = self.get_church()
        user = self.request.user
        if can_manage_cfo(user, church):
            pass
        elif is_cfo_staff(user, church):
            queryset = queryset.filter(pk__in=user_turmas(user, church))
        else:
            queryset = queryset.filter(
                enrollments__in=CFOEnrollment.objects.filter(own_enrollments_q(user)),
                enrollments__status__in=[
                    CFOEnrollment.Status.PENDENTE,
                    CFOEnrollment.Status.DEFERIDO,
                    CFOEnrollment.Status.CONCLUIDO,
                ],
            ).distinct()
        queryset = queryset.annotate(
            enrollment_count=Count('enrollments', distinct=True),
            lesson_count=Count('lessons', distinct=True),
        )
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['name', 'curso__name', 'polo__name'])
        if params.get('polo'):
            queryset = queryset.filter(polo_id=params['polo'])
        if params.get('curso'):
            queryset = queryset.filter(curso_id=params['curso'])
        if params.get('status'):
            queryset = queryset.filter(status=params['status'])
        queryset = _filter_turmas_by_year(queryset, _query_int(params, 'year'))
        return queryset.order_by('-created_at', '-id')

    def perform_create(self, serializer):
        self.require_manager()
        serializer.save(church=self.get_church(), created_by=self.request.user)

    def create(self, request, *args, **kwargs):
        self.require_manager()
        return super().create(request, *args, **kwargs)

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()


class DisciplinaCFOViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = DisciplinaCFOSerializer
    queryset = DisciplinaCFO.objects.select_related('curso')

    def get_queryset(self):
        self.require_staff()
        queryset = super().get_queryset().annotate(
            offering_count=Count('ofertas', distinct=True)
        )
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['name', 'curso__name'])
        if params.get('curso'):
            queryset = queryset.filter(curso_id=params['curso'])
        is_active = params.get('is_active')
        if is_active in ('0', 'false'):
            queryset = queryset.filter(is_active=False)
        elif is_active in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        return queryset.order_by('curso__name', 'name', 'id')

    def perform_create(self, serializer):
        self.require_manager()
        serializer.save(church=self.get_church())

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        if instance.ofertas.exists():
            raise ValidationError(
                'Remova as ofertas desta disciplina antes de excluí-la.'
            )
        instance.delete()


class TurmaDisciplinaCFOViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = TurmaDisciplinaCFOSerializer
    queryset = TurmaDisciplinaCFO.objects.select_related(
        'turma', 'turma__polo', 'turma__curso', 'disciplina',
        'professor', 'professor__member', 'professor__user',
    )

    def get_queryset(self):
        church = self.require_staff()
        queryset = super().get_queryset().annotate(
            assessment_count=Count('avaliacoes', distinct=True)
        )
        if not can_manage_cfo(self.request.user, church):
            queryset = queryset.filter(
                professor__user=self.request.user, professor__is_active=True
            )
        params = self.request.query_params
        queryset = _apply_search(
            queryset, params.get('search'),
            ['disciplina__name', 'turma__name', 'professor__member__name',
             'professor__user__name'],
        )
        if params.get('turma'):
            queryset = queryset.filter(turma_id=params['turma'])
        if params.get('disciplina'):
            queryset = queryset.filter(disciplina_id=params['disciplina'])
        if params.get('professor'):
            queryset = queryset.filter(professor_id=params['professor'])
        if params.get('curso'):
            queryset = queryset.filter(turma__curso_id=params['curso'])
        is_active = params.get('is_active')
        if is_active in ('0', 'false'):
            queryset = queryset.filter(is_active=False)
        elif is_active in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        return queryset.order_by('turma__name', 'disciplina__name', 'id')

    def perform_create(self, serializer):
        church = self.require_manager()
        serializer.save(church=church, created_by=self.request.user)

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        if instance.avaliacoes.exists():
            raise ValidationError(
                'Remova as avaliações desta oferta antes de excluí-la.'
            )
        instance.delete()

    @action(detail=True, methods=['post'], url_path='config')
    def config(self, request, pk=None):
        offering = self.get_object()
        if not can_manage_offering(request.user, offering):
            raise PermissionDenied('Sem permissão para configurar esta oferta.')
        method = request.data.get('calculation_method', offering.calculation_method)
        if method not in dict(TurmaDisciplinaCFO.CalculationMethod.choices):
            raise ValidationError(
                {'calculation_method': 'Método de cálculo inválido.'}
            )
        raw_passing = request.data.get('passing_grade', offering.passing_grade)
        try:
            passing = Decimal(str(raw_passing)).quantize(Decimal('0.01'))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError({'passing_grade': 'Nota mínima inválida.'})
        if not passing.is_finite() or passing < 0 or passing > 10:
            raise ValidationError(
                {'passing_grade': 'A nota mínima deve estar entre 0 e 10.'}
            )
        offering.calculation_method = method
        offering.passing_grade = passing
        offering.save(update_fields=['calculation_method', 'passing_grade', 'updated_at'])
        return Response(self.get_serializer(offering).data)


class AvaliacaoCFOViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = AvaliacaoCFOSerializer
    queryset = AvaliacaoCFO.objects.select_related(
        'turma_disciplina', 'turma_disciplina__turma',
        'turma_disciplina__turma__curso', 'turma_disciplina__disciplina',
        'turma_disciplina__professor', 'turma_disciplina__professor__member',
        'turma_disciplina__professor__user',
    )

    def get_queryset(self):
        church = self.require_staff()
        queryset = super().get_queryset().annotate(
            grade_count=Count('notas', distinct=True)
        )
        if not can_manage_cfo(self.request.user, church):
            queryset = queryset.filter(
                turma_disciplina__professor__user=self.request.user,
                turma_disciplina__professor__is_active=True,
            )
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['title'])
        if params.get('turma_disciplina'):
            queryset = queryset.filter(turma_disciplina_id=params['turma_disciplina'])
        if params.get('turma'):
            queryset = queryset.filter(turma_disciplina__turma_id=params['turma'])
        if params.get('disciplina'):
            queryset = queryset.filter(
                turma_disciplina__disciplina_id=params['disciplina']
            )
        if params.get('type'):
            queryset = queryset.filter(type=params['type'])
        is_published = params.get('is_published')
        if is_published in ('0', 'false'):
            queryset = queryset.filter(is_published=False)
        elif is_published in ('1', 'true'):
            queryset = queryset.filter(is_published=True)
        queryset = _apply_year_month(queryset, params, 'date')
        return queryset.order_by('date', 'id')

    def _check_offering(self, serializer):
        offering = serializer.validated_data.get(
            'turma_disciplina',
            getattr(serializer.instance, 'turma_disciplina', None),
        )
        if offering is None or not can_manage_offering(self.request.user, offering):
            raise PermissionDenied('Sem permissão para gerenciar esta avaliação.')
        return offering

    def perform_create(self, serializer):
        self.require_staff()
        offering = self._check_offering(serializer)
        serializer.save(church=offering.church, created_by=self.request.user)

    def perform_update(self, serializer):
        self.require_staff()
        self._check_offering(serializer)
        serializer.save()

    def perform_destroy(self, instance):
        self.require_staff()
        if not can_manage_offering(self.request.user, instance.turma_disciplina):
            raise PermissionDenied('Sem permissão para excluir esta avaliação.')
        if instance.notas.exists():
            raise ValidationError(
                'Remova as notas desta avaliação antes de excluí-la.'
            )
        instance.delete()

    def _set_published(self, assessment, published):
        assessment.is_published = published
        assessment.published_at = timezone.now() if published else None
        assessment.save(update_fields=['is_published', 'published_at', 'updated_at'])

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        self.require_staff()
        assessment = self.get_object()
        if not can_manage_offering(request.user, assessment.turma_disciplina):
            raise PermissionDenied('Sem permissão para publicar esta avaliação.')
        self._set_published(assessment, True)
        return Response(self.get_serializer(assessment).data)

    @action(detail=True, methods=['post'])
    def unpublish(self, request, pk=None):
        self.require_staff()
        assessment = self.get_object()
        if not can_manage_offering(request.user, assessment.turma_disciplina):
            raise PermissionDenied('Sem permissão para despublicar esta avaliação.')
        self._set_published(assessment, False)
        return Response(self.get_serializer(assessment).data)

    def _grade_records(self, assessment):
        enrollments = (
            assessment.turma_disciplina.turma.enrollments.filter(
                status__in=[
                    CFOEnrollment.Status.DEFERIDO,
                    CFOEnrollment.Status.CONCLUIDO,
                ]
            )
            .select_related('member')
            .order_by('full_name')
        )
        existing = {nota.enrollment_id: nota for nota in assessment.notas.all()}
        records = []
        for enrollment in enrollments:
            nota = existing.get(enrollment.id)
            records.append({
                'enrollment': enrollment.id,
                'enrollment_name': enrollment.full_name,
                'value': str(nota.value) if nota else None,
                'has_grade': nota is not None,
                'updated_at': nota.updated_at if nota else None,
            })
        return records

    @action(detail=True, methods=['get', 'post'], url_path='notas')
    def notas(self, request, pk=None):
        self.require_staff()
        assessment = self.get_object()
        if not can_manage_offering(request.user, assessment.turma_disciplina):
            raise PermissionDenied('Sem permissão para gerenciar notas.')
        if request.method.lower() == 'get':
            return Response({
                'assessment': self.get_serializer(assessment).data,
                'records': self._grade_records(assessment),
            })

        records = request.data.get('records') or []
        if not isinstance(records, list):
            raise ValidationError({'records': 'Envie uma lista de notas.'})
        eligible = {
            enrollment.id: enrollment
            for enrollment in assessment.turma_disciplina.turma.enrollments.filter(
                status__in=[
                    CFOEnrollment.Status.DEFERIDO,
                    CFOEnrollment.Status.CONCLUIDO,
                ]
            )
        }
        values = {}
        to_delete = set()
        for item in records:
            if not isinstance(item, dict):
                raise ValidationError({'records': 'Registro de nota inválido.'})
            try:
                enrollment_id = int(item.get('enrollment'))
            except (TypeError, ValueError):
                raise ValidationError({'records': 'Matrícula inválida.'})
            if enrollment_id not in eligible:
                raise ValidationError({
                    'records': (
                        'A matrícula informada não pertence à turma ou não está ativa.'
                    )
                })
            raw_value = item.get('value')
            if raw_value in (None, ''):
                to_delete.add(enrollment_id)
                values.pop(enrollment_id, None)
                continue
            try:
                value = Decimal(str(raw_value)).quantize(Decimal('0.01'))
            except (InvalidOperation, TypeError, ValueError):
                raise ValidationError({'records': 'Nota inválida.'})
            if not value.is_finite() or value < 0 or value > 10:
                raise ValidationError({'records': 'A nota deve estar entre 0 e 10.'})
            to_delete.discard(enrollment_id)
            values[enrollment_id] = value

        with transaction.atomic():
            if to_delete:
                NotaCFO.objects.filter(
                    avaliacao=assessment, enrollment_id__in=to_delete
                ).delete()
            for enrollment_id, value in values.items():
                NotaCFO.objects.update_or_create(
                    avaliacao=assessment,
                    enrollment=eligible[enrollment_id],
                    defaults={
                        'church': assessment.church,
                        'value': value,
                        'recorded_by': request.user,
                    },
                )
        return Response({
            'saved': len(values),
            'records': self._grade_records(assessment),
        })


class CFOMembershipViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFOMembershipSerializer
    queryset = CFOMembership.objects.select_related('user', 'member')

    def get_queryset(self):
        self.require_manager()
        queryset = super().get_queryset()
        params = self.request.query_params
        queryset = _apply_search(
            queryset, params.get('search'), ['user__name', 'user__email', 'member__name']
        )
        if params.get('role'):
            queryset = queryset.filter(role=params['role'])
        is_active = params.get('is_active')
        if is_active in ('0', 'false'):
            queryset = queryset.filter(is_active=False)
        elif is_active in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        return queryset.prefetch_related('scope_polos', 'scope_turmas')

    def perform_create(self, serializer):
        self.require_manager()
        serializer.save(church=self.get_church())

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    @action(detail=False, methods=['get'], url_path='options')
    def options(self, request):
        church = self.require_manager()
        user_model = get_user_model()
        users = (
            user_model.objects.filter(
                Q(church=church) | Q(church_memberships__church=church),
                is_active=True,
            )
            .select_related('member_profile')
            .distinct()
            .order_by('name', 'email')
        )
        users_data = []
        for item in users:
            profile = getattr(item, 'member_profile', None)
            has_local_profile = (
                profile is not None
                and profile.church_id == church.id
                and not profile.is_sentinel
            )
            users_data.append({
                'id': item.id,
                'name': item.name or item.email,
                'email': item.email,
                'member_id': profile.id if has_local_profile else None,
                'member_name': profile.name if has_local_profile else '',
            })
        members = (
            Member.objects.filter(church=church, is_sentinel=False)
            .select_related('user')
            .order_by('name')
        )
        members_data = [
            {'id': item.id, 'name': item.name, 'user_id': item.user_id}
            for item in members
        ]
        return Response({'users': users_data, 'members': members_data})


class CFOEnrollmentViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    BATCH_REPORT_MAX_ITEMS = 300
    serializer_class = CFOEnrollmentSerializer
    parser_classes = [JSONParser, FormParser, MultiPartParser]
    queryset = CFOEnrollment.objects.select_related(
        'turma', 'turma__polo', 'turma__curso', 'member'
    ).prefetch_related('attachments')

    def _scope_queryset(self, queryset):
        church = self.require_cfo()
        user = self.request.user
        if not is_cfo_staff(user, church) and not has_church_cfo_admin(user, church):
            return queryset.filter(own_enrollments_q(user))
        if not can_manage_cfo(user, church):
            turma_ids = user_turmas(user, church).values_list('pk', flat=True)
            assigned_turma_ids = TurmaDisciplinaCFO.objects.filter(
                church=church,
                professor__user=user,
                professor__is_active=True,
            ).values_list('turma_id', flat=True)
            return queryset.filter(
                Q(turma_id__in=turma_ids) | Q(turma_id__in=assigned_turma_ids)
            )
        return queryset

    def get_queryset(self):
        queryset = self._scope_queryset(super().get_queryset())
        params = self.request.query_params
        queryset = _apply_search(
            queryset, params.get('search'), ['full_name', 'cpf', 'phone', 'email']
        )
        if params.get('status'):
            queryset = queryset.filter(status=params['status'])
        if params.get('turma'):
            queryset = queryset.filter(turma_id=params['turma'])
        if params.get('polo'):
            queryset = queryset.filter(turma__polo_id=params['polo'])
        if params.get('curso'):
            queryset = queryset.filter(turma__curso_id=params['curso'])
        queryset = _apply_year(queryset, params, 'enrolled_at')
        return queryset.order_by('full_name', 'id')

    def perform_create(self, serializer):
        church = self.require_staff()
        enrollment = serializer.save(church=church)
        if enrollment.status == CFOEnrollment.Status.DEFERIDO:
            invite_student(enrollment)

    def perform_update(self, serializer):
        church = self.require_staff()
        previous_email = (serializer.instance.email or '').lower()
        turma = serializer.validated_data.get('turma', serializer.instance.turma)
        if not can_access_turma(self.request.user, turma):
            raise PermissionDenied('Você não tem acesso a esta turma.')
        enrollment = serializer.save(church=church)
        # E-mail corrigido: a conta antiga deixa de acessar esta matrícula
        if enrollment.user_id and (enrollment.email or '').lower() != previous_email:
            enrollment.user = None
            enrollment.save(update_fields=['user', 'updated_at'])
            if enrollment.status == CFOEnrollment.Status.DEFERIDO:
                invite_student(enrollment)

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()

    @action(detail=False, methods=['get'], url_path='public-link')
    def public_link(self, request):
        church = self.require_staff()
        link = CFOEnrollmentLink.for_church(church)
        return Response({
            'token': link.token,
            'url': f'/cfo/requerimento/{link.token}',
        })

    @action(
        detail=True,
        methods=['get'],
        url_path=r'attachments/(?P<attachment_id>\d+)/download',
    )
    def download_attachment(self, request, pk=None, attachment_id=None):
        self.require_staff()
        enrollment = self.get_object()
        attachment = enrollment.attachments.filter(pk=attachment_id).first()
        if attachment is None or not attachment.file:
            raise NotFound('Anexo não encontrado.')
        filename = attachment.original_name or attachment.file.name.rsplit('/', 1)[-1]
        try:
            response = FileResponse(
                attachment.file.open('rb'),
                as_attachment=True,
                filename=filename,
            )
        except Exception:
            raise NotFound('Anexo não encontrado.')
        if attachment.mime_type:
            response['Content-Type'] = attachment.mime_type
        return response

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        self.require_staff()
        enrollment = self.get_object()
        enrollment.status = CFOEnrollment.Status.DEFERIDO
        enrollment.approved_at = timezone.now()
        enrollment.approved_by = request.user
        enrollment.status_reason = ''
        enrollment.save(update_fields=['status', 'approved_at', 'approved_by', 'status_reason', 'updated_at'])
        result = invite_student(enrollment)
        return Response({**self.get_serializer(enrollment).data, 'invite': result})

    @action(detail=True, methods=['post'])
    def invite(self, request, pk=None):
        """Envia ou reenvia o acesso de um aluno deferido/concluído."""
        self.require_staff()
        enrollment = self.get_object()
        if enrollment.status not in (
            CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO,
        ):
            raise ValidationError({'detail': 'Defira a matrícula antes de convidar.'})
        result = invite_student(enrollment)
        return Response({**self.get_serializer(enrollment).data, 'invite': result})

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        self.require_staff()
        enrollment = self.get_object()
        reason = (request.data.get('reason') or '').strip()
        if not reason:
            raise ValidationError({'reason': 'Informe o motivo do indeferimento.'})
        enrollment.status = CFOEnrollment.Status.INDEFERIDO
        enrollment.status_reason = reason
        enrollment.approved_at = timezone.now()
        enrollment.approved_by = request.user
        enrollment.save()
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def lock(self, request, pk=None):
        self.require_staff()
        enrollment = self.get_object()
        enrollment.status = CFOEnrollment.Status.TRANCADO
        enrollment.save(update_fields=['status', 'updated_at'])
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def conclude(self, request, pk=None):
        self.require_manager()
        enrollment = self.get_object()
        enrollment.status = CFOEnrollment.Status.CONCLUIDO
        enrollment.save(update_fields=['status', 'updated_at'])
        return Response(self.get_serializer(enrollment).data)

    @action(detail=False, methods=['get'], url_path='me')
    def my_enrollments(self, request):
        church = self.require_cfo()
        queryset = CFOEnrollment.objects.filter(
            own_enrollments_q(request.user), church=church,
        )
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='boletim')
    def boletim(self, request, pk=None):
        church = self.require_cfo()
        enrollment = self.get_object()
        staff = is_cfo_staff(request.user, church) or has_church_cfo_admin(
            request.user, church
        )
        if staff:
            is_assigned_professor = enrollment.turma.disciplinas_ofertadas.filter(
                professor__user=request.user,
                professor__is_active=True,
            ).exists()
            if not can_access_turma(request.user, enrollment.turma) and not is_assigned_professor:
                raise PermissionDenied('Você não tem acesso a esta turma.')
        published_only = not staff
        data = services.student_bulletin(
            enrollment, published_only=published_only
        )
        return Response({
            'enrollment': self.get_serializer(enrollment).data,
            **data,
        })

    @action(detail=False, methods=['get'], url_path='relatorio-lote-pdf')
    def relatorio_lote_pdf(self, request):
        church = self.require_staff()
        mode = (request.query_params.get('mode') or 'academic').strip()
        if mode not in services.BATCH_REPORT_MODES:
            raise ValidationError({'mode': 'Escolha um modelo de relatório válido.'})

        scoped_queryset = self._scope_queryset(super().get_queryset())
        raw_ids = (request.query_params.get('ids') or '').strip()
        if raw_ids and raw_ids.lower() != 'all':
            raw_parts = [
                part.strip() for part in raw_ids.split(',') if part.strip()
            ]
            try:
                requested_ids = list(
                    dict.fromkeys(int(part) for part in raw_parts)
                )
            except ValueError:
                raise ValidationError({'ids': 'Informe IDs de matrícula válidos.'})
            if not requested_ids:
                raise ValidationError({'ids': 'Selecione ao menos um aluno.'})
            allowed_ids = set(
                scoped_queryset.filter(pk__in=requested_ids).values_list(
                    'pk', flat=True
                )
            )
            if len(allowed_ids) != len(requested_ids):
                raise ValidationError({
                    'ids': 'Uma ou mais matrículas não estão disponíveis no seu escopo.'
                })
            queryset = scoped_queryset.filter(pk__in=requested_ids)
        else:
            queryset = self.get_queryset()

        count = queryset.count()
        if count == 0:
            raise ValidationError(
                'Nenhuma matrícula encontrada para gerar o relatório.'
            )
        if count > self.BATCH_REPORT_MAX_ITEMS:
            raise ValidationError(
                f'Gere no máximo {self.BATCH_REPORT_MAX_ITEMS} matrículas por PDF ou filtre por turma.'
            )

        pdf = services.build_cfo_students_batch_report_pdf(
            church, queryset, mode=mode
        )
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = (
            'attachment; filename="relatorio-alunos-cfo.pdf"'
        )
        return response


class CFOPublicEnrollmentView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'public_cfo_enrollment'

    def get_throttles(self):
        if self.request.method == 'GET':
            self.throttle_scope = 'public_cfo_enrollment_form'
        else:
            self.throttle_scope = 'public_cfo_enrollment'
        return super().get_throttles()

    def _response(self, data, status_code=status.HTTP_200_OK):
        response = Response(data, status=status_code)
        response['Cache-Control'] = 'no-store'
        response['Referrer-Policy'] = 'no-referrer'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def _resolve(self, token):
        link = (
            CFOEnrollmentLink.objects.select_related('church')
            .filter(token=token)
            .first()
        )
        if link is None:
            raise NotFound('Requerimento não encontrado.')
        return link

    def get(self, request, token):
        link = self._resolve(token)
        church = link.church
        turmas = (
            TurmaCFO.objects.filter(church=church, status=TurmaCFO.Status.ABERTA)
            .select_related('polo', 'curso')
            .order_by('name')
        )
        return self._response({
            'church_name': church.name,
            'church_city': church.city,
            'church_state': church.state,
            'church_phone': church.phone,
            'turmas': CFOPublicTurmaSerializer(turmas, many=True).data,
            'documents': [],
        })

    def post(self, request, token):
        link = self._resolve(token)
        church = link.church
        serializer = CFOPublicEnrollmentCreateSerializer(
            data=request.data,
            context={'request': request, 'church': church},
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            enrollment = serializer.save(
                church=church,
                member=None,
                status=CFOEnrollment.Status.PENDENTE,
                documents={},
            )
        return self._response(
            {'id': enrollment.id, 'status': enrollment.status},
            status_code=status.HTTP_201_CREATED,
        )


class CFOLessonViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFOLessonSerializer
    queryset = CFOLesson.objects.select_related('turma', 'teacher', 'teacher__member')
    ordering_options = {
        'date_desc': ('-date', '-start_time', '-id'),
        'date_asc': ('date', 'start_time', 'id'),
        'title_asc': ('title', 'date', 'start_time', 'id'),
        'title_desc': ('-title', 'date', 'start_time', '-id'),
        'attendance_desc': ('-attendance_count', '-date', '-start_time', '-id'),
    }

    def get_queryset(self):
        church = self.require_cfo()
        user = self.request.user
        queryset = super().get_queryset()
        if not can_manage_cfo(user, church):
            queryset = queryset.filter(
                turma_id__in=user_turmas(user, church).values_list('pk', flat=True)
            )
        queryset = queryset.annotate(
            attendance_count=Count('attendances', distinct=True)
        )
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['title', 'topic'])
        if params.get('turma'):
            queryset = queryset.filter(turma_id=params['turma'])
        if params.get('date_from'):
            queryset = queryset.filter(date__gte=params['date_from'])
        if params.get('date_to'):
            queryset = queryset.filter(date__lte=params['date_to'])
        queryset = _apply_year_month(queryset, params, 'date')
        ordering = self.ordering_options.get(params.get('ordering') or 'date_desc')
        if ordering:
            queryset = queryset.order_by(*ordering)
        return queryset

    def perform_create(self, serializer):
        church = self.require_staff()
        turma = serializer.validated_data.get('turma')
        if not can_access_turma(self.request.user, turma):
            raise PermissionDenied('Você não tem acesso a esta turma.')
        serializer.save(church=church, created_by=self.request.user)

    def perform_update(self, serializer):
        self.require_staff()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_staff()
        instance.delete()

    def attendance_payload(self, turma, lesson=None):
        enrollments = turma.enrollments.filter(
            status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO]
        ).select_related('member')
        existing = (
            {item.enrollment_id: item for item in lesson.attendances.all()}
            if lesson is not None
            else {}
        )
        payload = []
        for enrollment in enrollments:
            record = existing.get(enrollment.id)
            payload.append({
                'enrollment': enrollment.id,
                'enrollment_name': enrollment.full_name,
                'phone': enrollment.phone,
                'status': record.status if record else CFOAttendance.Status.PRESENTE,
                'status_display': record.get_status_display() if record else 'Presente',
                'justification': record.justification if record else '',
            })
        return payload

    @action(detail=False, methods=['get'], url_path='roster')
    def roster(self, request):
        church = self.require_staff()
        turma_id = request.query_params.get('turma')
        if not turma_id:
            raise ValidationError({'turma': 'Informe a turma.'})
        turma = get_object_or_404(TurmaCFO, pk=turma_id, church=church)
        if not can_access_turma(request.user, turma):
            raise PermissionDenied('Você não tem acesso a esta turma.')
        return Response({'records': self.attendance_payload(turma)})

    @action(detail=True, methods=['get', 'post'], url_path='attendance')
    def attendance(self, request, pk=None):
        lesson = self.get_object()
        church = self.require_staff()
        if lesson.church_id != church.id:
            raise PermissionDenied('Aula de outra igreja.')
        if request.method.lower() == 'get':
            return Response({
                'lesson': CFOLessonSerializer(lesson).data,
                'records': self.attendance_payload(lesson.turma, lesson),
            })

        records = request.data.get('records') or []
        if not isinstance(records, list):
            raise ValidationError({'records': 'Envie uma lista de presenças.'})
        saved = []
        with transaction.atomic():
            for item in records:
                enrollment_id = item.get('enrollment')
                enrollment = lesson.turma.enrollments.filter(pk=enrollment_id).first()
                if enrollment is None:
                    continue
                status_value = item.get('status') or CFOAttendance.Status.PRESENTE
                if status_value not in dict(CFOAttendance.Status.choices):
                    continue
                record, _ = CFOAttendance.objects.update_or_create(
                    lesson=lesson,
                    enrollment=enrollment,
                    defaults={
                        'status': status_value,
                        'justification': item.get('justification', '') or '',
                        'recorded_by': request.user,
                    },
                )
                saved.append(record)
        return Response({
            'saved': len(saved),
            'records': CFOAttendanceSerializer(saved, many=True).data,
        })


class CFOAttendanceViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFOAttendanceSerializer
    queryset = CFOAttendance.objects.select_related('lesson', 'enrollment')

    def get_queryset(self):
        church = self.require_staff()
        queryset = self.queryset.all().filter(lesson__church=church)
        params = self.request.query_params
        if params.get('lesson'):
            queryset = queryset.filter(lesson_id=params['lesson'])
        if params.get('enrollment'):
            queryset = queryset.filter(enrollment_id=params['enrollment'])
        return queryset.order_by('enrollment__full_name', 'id')

    def perform_create(self, serializer):
        self.require_staff()
        serializer.save(recorded_by=self.request.user)

    def perform_update(self, serializer):
        self.require_staff()
        serializer.save(recorded_by=self.request.user)


class CFOMaterialViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFOMaterialSerializer
    queryset = CFOMaterial.objects.select_related('curso', 'turma', 'lesson', 'created_by')

    def get_queryset(self):
        church = self.require_cfo()
        user = self.request.user
        queryset = super().get_queryset()
        if not is_cfo_staff(user, church) and not has_church_cfo_admin(user, church):
            turma_ids = CFOEnrollment.objects.filter(
                own_enrollments_q(user),
                church=church,
                status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO],
            ).values_list('turma_id', flat=True)
            queryset = queryset.filter(is_published=True).filter(
                Q(turma_id__in=turma_ids) | Q(turma__isnull=True)
            )
        elif not can_manage_cfo(user, church):
            queryset = queryset.filter(
                Q(turma_id__in=user_turmas(user, church).values_list('pk', flat=True))
                | Q(turma__isnull=True)
            )
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['title', 'description'])
        if params.get('curso'):
            queryset = queryset.filter(curso_id=params['curso'])
        if params.get('turma'):
            queryset = queryset.filter(turma_id=params['turma'])
        if params.get('lesson'):
            queryset = queryset.filter(lesson_id=params['lesson'])
        if params.get('is_published') in ('0', 'false'):
            queryset = queryset.filter(is_published=False)
        elif params.get('is_published') in ('1', 'true'):
            queryset = queryset.filter(is_published=True)
        queryset = _apply_year(queryset, params, 'created_at')
        return queryset

    def perform_create(self, serializer):
        church = self.require_staff()
        file = serializer.validated_data.get('file')
        serializer.save(
            church=church,
            created_by=self.request.user,
            file_size=getattr(file, 'size', 0),
            mime_type=getattr(file, 'content_type', '') or 'application/pdf',
        )

    def perform_update(self, serializer):
        self.require_staff()
        file = serializer.validated_data.get('file')
        extra = {}
        if file is not None:
            extra = {
                'file_size': getattr(file, 'size', 0),
                'mime_type': getattr(file, 'content_type', '') or 'application/pdf',
            }
        serializer.save(**extra)

    def perform_destroy(self, instance):
        self.require_staff()
        instance.delete()


class CFONoticeViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFONoticeSerializer
    queryset = CFONotice.objects.select_related('author', 'polo', 'turma')

    def get_queryset(self):
        church = self.require_cfo()
        user = self.request.user
        queryset = super().get_queryset()
        if not is_cfo_staff(user, church) and not has_church_cfo_admin(user, church):
            enrollments = CFOEnrollment.objects.filter(
                own_enrollments_q(user), church=church,
            ).select_related('turma')
            turma_ids = [e.turma_id for e in enrollments]
            polo_ids = [e.turma.polo_id for e in enrollments]
            queryset = queryset.filter(
                Q(audience=CFONotice.Audience.GERAL)
                | Q(audience=CFONotice.Audience.TURMA, turma_id__in=turma_ids)
                | Q(audience=CFONotice.Audience.POLO, polo_id__in=polo_ids)
            )
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['title', 'body'])
        if params.get('audience'):
            queryset = queryset.filter(audience=params['audience'])
        if params.get('priority'):
            queryset = queryset.filter(priority=params['priority'])
        if params.get('is_pinned') in ('1', 'true'):
            queryset = queryset.filter(is_pinned=True)
        if params.get('active') in ('1', 'true'):
            queryset = queryset.filter(
                Q(expires_at__isnull=True) | Q(expires_at__gte=timezone.now())
            )
        queryset = _apply_year(queryset, params, 'published_at')
        queryset = queryset.annotate(reads_count=Count('reads', distinct=True))
        return queryset.order_by('-is_pinned', '-published_at', '-id')

    def perform_create(self, serializer):
        church = self.require_staff()
        serializer.save(church=church, author=self.request.user)

    def perform_update(self, serializer):
        self.require_staff()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()

    @action(detail=True, methods=['post'], url_path='read')
    def mark_read(self, request, pk=None):
        notice = self.get_object()
        read, created = CFONoticeRead.objects.get_or_create(
            notice=notice, user=request.user
        )
        return Response(CFONoticeReadSerializer(read).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='reads')
    def reads(self, request, pk=None):
        self.require_manager()
        notice = self.get_object()
        queryset = notice.reads.select_related('user').all()
        payload = [
            {
                'id': item.id,
                'user': item.user_id,
                'user_name': getattr(item.user, 'name', '') or getattr(item.user, 'email', ''),
                'read_at': item.read_at,
            }
            for item in queryset
        ]
        return Response(payload)


class CFOCertificateTemplateViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFOCertificateTemplateSerializer
    queryset = CFOCertificateTemplate.objects.all()

    def get_queryset(self):
        church = self.require_cfo()
        queryset = super().get_queryset()
        params = self.request.query_params
        queryset = _apply_search(queryset, params.get('search'), ['name'])
        if params.get('is_active') in ('0', 'false'):
            queryset = queryset.filter(is_active=False)
        elif params.get('is_active') in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        return queryset

    def perform_create(self, serializer):
        self.require_manager()
        serializer.save(church=self.get_church())

    def perform_update(self, serializer):
        self.require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()


class CFOCertificateViewSet(CFOChurchMixin, CFOOptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = CFOCertificateSerializer
    queryset = CFOCertificate.objects.select_related(
        'template', 'enrollment', 'member'
    )

    def get_queryset(self):
        church = self.require_cfo()
        user = self.request.user
        queryset = super().get_queryset()
        if not is_cfo_staff(user, church) and not has_church_cfo_admin(user, church):
            queryset = queryset.filter(enrollment__in=CFOEnrollment.objects.filter(
                own_enrollments_q(user),
            ))
        params = self.request.query_params
        queryset = _apply_search(
            queryset, params.get('search'), ['student_name', 'course_name', 'validation_code']
        )
        if params.get('turma'):
            queryset = queryset.filter(enrollment__turma_id=params['turma'])
        if params.get('status'):
            queryset = queryset.filter(status=params['status'])
        queryset = _apply_year(queryset, params, 'issued_at')
        return queryset

    def create(self, request, *args, **kwargs):
        self.require_staff()
        serializer = CFOCertificateIssueSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)
        enrollment = serializer.validated_data['enrollment']
        if not can_access_turma(request.user, enrollment.turma):
            raise PermissionDenied('Você não tem acesso a esta turma.')
        if enrollment.certificates.filter(status=CFOCertificate.Status.EMITIDO).exists():
            raise ValidationError({'enrollment': 'Esta matrícula já possui certificado emitido.'})
        certificate = build_certificate_from_enrollment(
            enrollment,
            template=serializer.validated_data.get('template'),
            director_name=serializer.validated_data.get('director_name', ''),
            verse=serializer.validated_data.get('verse', ''),
            completion_date=serializer.validated_data.get('completion_date'),
            issued_by=request.user,
        )
        return Response(
            self.get_serializer(certificate).data, status=status.HTTP_201_CREATED
        )

    def update(self, request, *args, **kwargs):
        self.require_staff()
        return super().update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        self.require_manager()
        instance.delete()

    @action(detail=False, methods=['post'], url_path='batch-issue')
    def batch_issue(self, request):
        church = self.require_manager()
        serializer = CFOCertificateBatchIssueSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        template = serializer.validated_data.get('template')
        director_name = serializer.validated_data.get('director_name', '')
        completion_date = serializer.validated_data.get('completion_date')
        created = []
        skipped = []
        with transaction.atomic():
            enrollments = CFOEnrollment.objects.filter(
                church=church, pk__in=serializer.validated_data['enrollments']
            ).select_related('turma', 'turma__curso', 'turma__polo')
            for enrollment in enrollments:
                if enrollment.certificates.filter(
                    status=CFOCertificate.Status.EMITIDO
                ).exists():
                    skipped.append({'enrollment': enrollment.id, 'reason': 'já emitido'})
                    continue
                created.append(
                    build_certificate_from_enrollment(
                        enrollment,
                        template=template,
                        director_name=director_name,
                        completion_date=completion_date,
                        issued_by=request.user,
                    )
                )
        return Response({
            'created': self.get_serializer(created, many=True).data,
            'skipped': skipped,
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        self.require_manager()
        certificate = self.get_object()
        certificate.status = CFOCertificate.Status.CANCELADO
        certificate.save(update_fields=['status'])
        return Response(self.get_serializer(certificate).data)


class CFOCertificateValidateView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, code):
        certificate = CFOCertificate.objects.filter(validation_code__iexact=code).first()
        if certificate is None:
            return Response(
                {'detail': 'Certificado não encontrado.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(CFOCertificatePublicSerializer(certificate).data)


class CFODashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = getattr(request.user, 'church', None)
        if church is None or not has_cfo_access(request.user, church):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        if can_manage_cfo(request.user, church):
            turma_ids = None
        else:
            turma_ids = list(user_turmas(request.user, church).values_list('id', flat=True))
        year = _query_int(request.query_params, 'year') or timezone.localdate().year
        stats = services.dashboard_stats(church, turma_ids, year=year)
        today = timezone.localdate()
        lessons = CFOLesson.objects.filter(
            church=church, date__gte=today, date__year=year, is_cancelled=False
        ).select_related('turma', 'turma__polo', 'turma__curso')
        if turma_ids is not None:
            lessons = lessons.filter(turma_id__in=turma_ids)
        upcoming = [
            {
                'id': item.id,
                'title': item.title,
                'date': item.date,
                'start_time': item.start_time,
                'turma': item.turma.name,
                'polo': item.turma.polo.name,
                'curso': item.turma.curso.name,
            }
            for item in lessons.order_by('date', 'start_time')[:6]
        ]
        alerts = services.evasion_alerts(church, turma_ids, year=year)
        return Response({
            'stats': stats,
            'year': year,
            'upcoming_lessons': upcoming,
            'alerts': alerts[:8],
            'roles': sorted(get_cfo_roles(request.user, church)),
        })


class CFOReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = getattr(request.user, 'church', None)
        if church is None or not has_cfo_access(request.user, church):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        if not is_cfo_staff(request.user, church) and not has_church_cfo_admin(
            request.user, church
        ):
            raise PermissionDenied('Relat��rios dispon��veis apenas para a equipe do CFO.')
        year = _query_int(request.query_params, 'year') or timezone.localdate().year
        turma_id = request.query_params.get('turma')
        turma = None
        if turma_id:
            turma = TurmaCFO.objects.filter(church=church, pk=turma_id).first()
            if turma is None:
                raise ValidationError({'turma': 'Turma nǜo encontrada.'})
        if turma is not None:
            turma_ids = [turma.id]
        elif can_manage_cfo(request.user, church):
            turma_ids = None
        else:
            turma_ids = list(user_turmas(request.user, church).values_list('id', flat=True))
        turmas = TurmaCFO.objects.filter(church=church).select_related('curso', 'polo')
        if turma_ids is not None:
            turmas = turmas.filter(pk__in=turma_ids)
        turmas = _filter_turmas_by_year(turmas, year)
        rows = []
        for item in turmas:
            enrollments = item.enrollments.filter(
                status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO]
            )
            total_lessons = item.lessons.filter(is_cancelled=False).count()
            rows.append({
                'id': item.id,
                'name': item.name,
                'polo': item.polo.name,
                'curso': item.curso.name,
                'status': item.status,
                'status_display': item.get_status_display(),
                'students': enrollments.count(),
                'lessons': total_lessons,
                'certificates': item.enrollments.filter(
                    certificates__status=CFOCertificate.Status.EMITIDO
                ).count(),
            })
        active_statuses = [CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO]
        enrollments_qs = CFOEnrollment.objects.filter(church=church)
        if turma_ids is not None:
            enrollments_qs = enrollments_qs.filter(turma_id__in=turma_ids)
        else:
            enrollments_qs = enrollments_qs.filter(turma__in=turmas)
        by_status = list(
            enrollments_qs.values('status').annotate(total=Count('id')).order_by('status')
        )
        materials = _apply_year(CFOMaterial.objects.filter(church=church), request.query_params, 'created_at')
        notices = _apply_year(CFONotice.objects.filter(church=church), request.query_params, 'published_at')
        return Response({
            'year': year,
            'rows': rows,
            'totals': {
                'students': enrollments_qs.filter(status__in=active_statuses).count(),
                'certificates': services.certificate_report(
                    church, turma_ids, turma, year=year
                )['total'],
                'materials': materials.count(),
                'notices': notices.count(),
            },
            'enrollments_by_status': by_status,
            'alerts': services.evasion_alerts(church, turma_ids, year=year),
            'certificates': services.certificate_report(
                church, turma_ids, turma, year=year
            ),
        })


class CFOReportPDFView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = getattr(request.user, 'church', None)
        if church is None or not has_cfo_access(request.user, church):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        if not is_cfo_staff(request.user, church) and not has_church_cfo_admin(
            request.user, church
        ):
            raise PermissionDenied('Relat��rios dispon��veis apenas para a equipe do CFO.')
        year = _query_int(request.query_params, 'year') or timezone.localdate().year
        turma_id = request.query_params.get('turma')
        turma = None
        if turma_id:
            turma = get_object_or_404(TurmaCFO, church=church, pk=turma_id)
        if turma is not None:
            turma_ids = [turma.id]
        elif can_manage_cfo(request.user, church):
            turma_ids = None
        else:
            turma_ids = list(user_turmas(request.user, church).values_list('id', flat=True))
        pdf = services.build_cfo_report_pdf(
            church, turma=turma, turma_ids=turma_ids, year=year,
            report_type=request.query_params.get('type', 'geral'),
        )
        response = HttpResponse(pdf, content_type='application/pdf')
        filename = 'relatorio-cfo.pdf'
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class CFOStudentReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, enrollment_id):
        church = getattr(request.user, 'church', None)
        if church is None or not has_cfo_access(request.user, church):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        if not is_cfo_staff(request.user, church) and not has_church_cfo_admin(
            request.user, church
        ):
            raise PermissionDenied('Relatórios disponíveis apenas para a equipe do CFO.')
        enrollment = get_object_or_404(
            CFOEnrollment.objects.select_related(
                'turma', 'turma__polo', 'turma__curso', 'member'
            ),
            church=church,
            pk=enrollment_id,
        )
        if not can_access_turma(request.user, enrollment.turma):
            raise PermissionDenied('Você não tem acesso a esta turma.')
        report = services.student_report(enrollment)
        certificates = enrollment.certificates.select_related('template').order_by(
            '-issued_at'
        )
        return Response({
            'enrollment': CFOEnrollmentSerializer(
                enrollment, context={'request': request}
            ).data,
            'report': report,
            'certificates': CFOCertificateSerializer(certificates, many=True).data,
            'generated_at': timezone.now(),
        })


class CFOStudentReportPDFView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, enrollment_id):
        church = getattr(request.user, 'church', None)
        if church is None or not has_cfo_access(request.user, church):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        if not is_cfo_staff(request.user, church) and not has_church_cfo_admin(
            request.user, church
        ):
            raise PermissionDenied('Relatórios disponíveis apenas para a equipe do CFO.')
        enrollment = get_object_or_404(
            CFOEnrollment.objects.select_related(
                'turma', 'turma__polo', 'turma__curso', 'member'
            ),
            church=church,
            pk=enrollment_id,
        )
        if not can_access_turma(request.user, enrollment.turma):
            raise PermissionDenied('Você não tem acesso a esta turma.')
        pdf = services.build_cfo_student_report_pdf(church, enrollment)
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = (
            f'attachment; filename="relatorio-aluno-{enrollment.id}.pdf"'
        )
        return response
