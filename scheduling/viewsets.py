"""Viewsets e views do módulo de escalas.

A autorização é aplicada aqui, no servidor: papéis de igreja leem a visão
ampla; a liderança de departamento lê e edita apenas no seu escopo; ADMIN
passa. Toda negação é auditada. Nenhum payload de leitura inclui telefone,
e-mail, CPF ou motivo de ausência.
"""
from datetime import date, time

from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
import re

from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import AuditEvent, ChurchMembership, Member, User
from accounts.permissions import is_admin

from scheduling.exceptions import (
    AbsenceAlreadyOpen,
    ActivityAlreadyOccurred,
    ActiveChurchRequired,
    CollaboratorMustBeInactive,
    DepartmentAssignmentNotConfirmed,
    DepartmentMustBeInactive,
    FunctionMustBeInactive,
    GroupAssignmentNotConfirmed,
    ParticipationNotConfirmed,
    ScaleNotPublished,
    ScopeDenied,
    TeamFunctionNameConflict,
    TeamMustBeInactive,
)
from scheduling.models import (
    AbsenceNotice,
    Activity,
    ActivityDepartment,
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    CollaboratorFunction,
    Department,
    DepartmentAssignment,
    DepartmentFunction,
    DepartmentRole,
    ExportSnapshot,
    GroupAssignment,
    LegacyScale,
    Participation,
    Scale,
    ScaleGroupOrder,
    SchedulingSettings,
    Sector,
    SectorRole,
    Team,
    TeamRole,
)
from scheduling.permissions import (
    _record_activity_denied,
    can_manage_absence_notice,
    can_manage_church_activities,
    can_manage_department_assignment,
    can_manage_department_people,
    can_manage_group_assignment,
    can_reorder_activity_groups,
    can_manage_participation,
    can_manage_pending_acknowledgment,
    can_edit_activity_service_roles,
    can_manage_schedule,
    can_manage_scale,
    can_manage_team,
    can_read_church,
    get_activity_scale_scope,
    get_department_team_scope,
    get_manageable_departments,
    get_scale_coordinator_department_ids,
    get_team_manage_scope,
    is_activity_scale_coordinator,
    is_scale_coordinator_in_church,
    get_visible_activity_queryset,
    get_visible_departments,
    require_activity_manage,
    require_activity_read,
    require_create_activity,
    require_department_scope,
    require_scale_manage,
    require_team_manage,
)
from scheduling.serializers import (
    AbsenceNoticeListSerializer,
    AbsenceNoticeResponseSerializer,
    ActivityDetailSerializer,
    ActivityOrderResponseSerializer,
    ActivityOrderWriteSerializer,
    ActivityWriteSerializer,
    CollaboratorSerializer,
    CollaboratorUpdateSerializer,
    CollaboratorWriteSerializer,
    DepartmentDetailSerializer,
    DepartmentFunctionSerializer,
    DepartmentRoleSerializer,
    DepartmentSummarySerializer,
    DepartmentAssignmentStatusSerializer,
    DepartmentTeamSerializer,
    DepartmentWriteSerializer,
    ExportPreviewSerializer,
    GroupAssignmentStatusSerializer,
    GroupOrderResponseSerializer,
    GroupOrderWriteSerializer,
    ImportCommitRequestSerializer,
    ImportPreviewRequestSerializer,
    LegacyScaleSerializer,
    MyScheduleItemSerializer,
    OverviewSerializer,
    ParticipationStatusSerializer,
    PendingAcknowledgmentResponseSerializer,
    PendingAcknowledgmentWriteSerializer,
    RotationSuggestionRequestSerializer,
    ScaleCopyWriteSerializer,
    ScaleSerializer,
    ScaleWriteSerializer,
    SectorRoleSerializer,
    SectorSerializer,
    SettingsSerializer,
    absence_notice_reason_payload,
    get_active_church,
    settings_payload,
)
from scheduling.services import audit
from scheduling.services.activity_time import activity_has_occurred
from scheduling.services import members as member_service
from scheduling.services.audit import record_scope_denied
from scheduling.services import pending as pending_service
from scheduling.services import rotation as rotation_service
from scheduling.services import scale_copy as scale_copy_service
from scheduling.services import scales as scale_service
from scheduling.services.alerts import (
    build_activity_detail,
    build_overview,
    iso_utc,
    load_activity_rows,
    member_photo_url,
)
from scheduling.services.calendar import month_range, month_start_from_value
from scheduling.services.exports import (
    build_export,
    build_my_schedule_export,
    build_pdf,
    build_preview_payload,
    build_text,
    record_export,
)


def _require_activity_not_occurred(activity):
    """Bloqueia novos registros em atividades que já aconteceram."""
    if activity_has_occurred(activity):
        raise ActivityAlreadyOccurred()


def _parse_month(request):
    raw = request.query_params.get('month')
    if not raw:
        raise ValidationError({
            'month': 'Informe o mês no formato AAAA-MM.',
        })
    try:
        return month_start_from_value(raw)
    except ValueError as exc:
        raise ValidationError({
            'month': 'Informe o mês no formato AAAA-MM.',
        }) from exc


def _parse_department_id(raw):
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError({
            'department': 'Informe um departamento válido.',
        }) from exc


def _record_scope_denied(user, church, request, entity_id=None):
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=user,
        church=church,
        entity_type=(
            AuditEvent.EntityType.DEPARTMENT
            if entity_id is not None else AuditEvent.EntityType.NONE
        ),
        entity_id=entity_id,
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


def _department_in_church(church, department_id, request, user):
    department = Department.objects.filter(
        pk=department_id, church=church, deleted_at__isnull=True,
    ).first()
    if department is None:
        _record_scope_denied(user, church, request, entity_id=department_id)
        raise ScopeDenied()
    require_department_scope(user, department, request=request)
    return department


def _can_manage_activity(user, activity):
    """Capacidade de editar a programação da atividade (sem levantar erro)."""
    church = activity.church
    if can_manage_church_activities(user, church):
        return True
    manageable = get_manageable_departments(user, church)
    return (
        activity.departments.filter(department__in=manageable).exists()
        or activity.positions.filter(department__in=manageable).exists()
    )


def _explicit_department_id(request):
    """Departamento pedido por `scope=department:<id>` ou `department=<id>`."""
    scope = request.query_params.get('scope')
    if scope and scope not in ('church',) and not scope.startswith(
        'department:',
    ):
        raise ValidationError({
            'scope': 'Use church ou department:<id>.',
        })
    if scope and scope.startswith('department:'):
        return _parse_department_id(scope.split(':', 1)[1])
    raw_department = request.query_params.get('department')
    if raw_department:
        return _parse_department_id(raw_department)
    return None


def _scale_scope_args(user, church, visible_department_ids, activity=None):
    """Argumentos de escopo para payload de escala (departamento ou grupo)."""
    scope = (
        get_activity_scale_scope(user, activity)
        if activity is not None
        else get_team_manage_scope(user, church)
    )
    if scope:
        return {
            'visible_department_ids': None,
            'team_scope': scope,
        }
    return {
        'visible_department_ids': visible_department_ids,
        'team_scope': None,
    }


def _sync_team_leaders(team, leader_ids, request):
    """Atualiza lideranças ativas do grupo; exige gestão do departamento."""
    if leader_ids is None:
        return
    if not can_manage_schedule(request.user, team.department):
        raise ScopeDenied()
    unique_ids = list(dict.fromkeys(int(value) for value in leader_ids))
    church = team.department.church
    eligible_ids = set(
        User.objects.filter(
            id__in=unique_ids,
            is_active=True,
            church_memberships__church=church,
        ).values_list('id', flat=True),
    )
    if eligible_ids != set(unique_ids):
        raise ValidationError({
            'leader_ids': (
                'Escolha pessoas com acesso ativo à igreja.'
            ),
        })
    existing = {
        role.user_id: role
        for role in TeamRole.objects.filter(
            team=team, role=TeamRole.Role.LEADER,
        )
    }
    for user_id, role in existing.items():
        if user_id not in unique_ids and role.is_active:
            role.is_active = False
            role.save(update_fields=['is_active', 'updated_at'])
    for user_id in unique_ids:
        role = existing.get(user_id)
        if role is None:
            TeamRole.objects.create(
                team=team, user_id=user_id,
                role=TeamRole.Role.LEADER,
            )
        elif not role.is_active:
            role.is_active = True
            role.save(update_fields=['is_active', 'updated_at'])


def _participation_payload(participation):
    return {
        'id': participation.id,
        'status': participation.status,
        'status_label': participation.get_status_display(),
        'source': participation.source,
        'confirmed_at': iso_utc(participation.confirmed_at),
        'confirmed_by_name': (
            participation.confirmed_by.name
            if participation.confirmed_by_id
            and participation.confirmed_by
            else ''
        ),
    }


def _group_assignment_payload(assignment):
    return {
        'id': assignment.id,
        'status': assignment.status,
        'status_label': assignment.get_status_display(),
        'source': assignment.source,
        'confirmed_at': iso_utc(assignment.confirmed_at),
        'confirmed_by_name': (
            assignment.confirmed_by.name
            if assignment.confirmed_by_id and assignment.confirmed_by
            else ''
        ),
    }


def _record_group_assignment_denied(user, assignment, request):
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=user,
        church=(
            assignment.scale.activity.church
            if assignment is not None else None
        ),
        entity_type=AuditEvent.EntityType.GROUP_ASSIGNMENT,
        entity_id=getattr(assignment, 'pk', None),
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


def _department_assignment_payload(assignment):
    return {
        'id': assignment.id,
        'status': assignment.status,
        'status_label': assignment.get_status_display(),
        'source': assignment.source,
        'confirmed_at': iso_utc(assignment.confirmed_at),
        'confirmed_by_name': (
            assignment.confirmed_by.name
            if assignment.confirmed_by_id and assignment.confirmed_by
            else ''
        ),
    }


def _record_department_assignment_denied(user, assignment, request):
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=user,
        church=(
            assignment.scale.activity.church
            if assignment is not None else None
        ),
        entity_type=AuditEvent.EntityType.DEPARTMENT_ASSIGNMENT,
        entity_id=getattr(assignment, 'pk', None),
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


def _record_participation_denied(user, participation, request):
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
        result=AuditEvent.Result.DENIED,
        actor=user,
        church=(
            participation.scale.activity.church
            if participation is not None else None
        ),
        entity_type=AuditEvent.EntityType.PARTICIPATION,
        entity_id=getattr(participation, 'pk', None),
        metadata={'reason_code': 'scope_denied'},
        request=request,
    )


class ChurchScopedModelViewSet(viewsets.ModelViewSet):
    """ModelViewSet que sempre filtra pela igreja ativa do usuário.

    Models com campo `church` são filtrados automaticamente. Models aninhados
    (sem `church` direto) devem sobrescrever `get_queryset` usando `get_church()`
    a partir do pai, jamais aceitando IDs de outra igreja.
    """

    permission_classes = [IsAuthenticated]

    def get_church(self):
        church = getattr(self.request.user, 'church', None)
        if church is None:
            raise ActiveChurchRequired()
        return church

    def get_queryset(self):
        queryset = super().get_queryset()
        model = queryset.model
        if any(field.name == 'church' for field in model._meta.fields):
            return queryset.filter(church=self.get_church())
        return queryset

    def perform_create(self, serializer):
        meta = getattr(serializer, 'Meta', None)
        model = getattr(meta, 'model', None)
        if model is not None and any(
            field.name == 'church' for field in model._meta.fields
        ):
            serializer.save(church=self.get_church())
        else:
            serializer.save()


class HealthView(APIView):
    """Healthcheck do módulo; sem dados sensíveis."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({'status': 'ok', 'module': 'scheduling'})


class OverviewView(APIView):
    """Visão mensal da igreja ou de um departamento."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = get_active_church(request)
        month = _parse_month(request)
        department_id = _explicit_department_id(request)
        visible_department_ids = None

        if department_id is not None:
            _department_in_church(church, department_id, request, request.user)
        elif request.query_params.get('scope') == 'church':
            if not can_read_church(request.user, church):
                _record_scope_denied(request.user, church, request)
                raise ScopeDenied()
        coordinator_activity_ids = None
        if department_id is None and not can_read_church(
            request.user, church,
        ):
            visible_department_ids = set(
                get_visible_departments(
                    request.user, church,
                ).values_list('id', flat=True),
            )
            if not visible_department_ids:
                _record_scope_denied(request.user, church, request)
                raise ScopeDenied()
        if department_id is None and not can_read_church(
            request.user, church,
        ):
            coordinator_departments = get_scale_coordinator_department_ids(
                request.user, church,
            )
            if coordinator_departments:
                coordinator_activity_ids = set(
                    ActivityServiceRole.objects.filter(
                        activity__church=church,
                        department_id__in=coordinator_departments,
                    ).values_list('activity_id', flat=True),
                )

        payload = build_overview(
            church,
            month,
            visible_department_ids=visible_department_ids,
            department_id=department_id,
            coordinator_activity_ids=coordinator_activity_ids,
            request=request,
        )
        return Response(OverviewSerializer(payload).data)


class ServiceRolePeopleView(APIView):
    """Busca leve de pessoas da igreja para funções de culto (B4/D4).

    Somente para quem pode editar as funções de culto da atividade: membros
    ativos da igreja (inclusive visitantes cadastrados), resposta mínima
    (`id`, `name`, `photo_url`, `is_visitor`), limite de 20. O termo de busca
    nunca é registrado em auditoria ou logs.
    """

    permission_classes = [IsAuthenticated]
    MAX_RESULTS = 20

    def get(self, request):
        church = get_active_church(request)
        raw_activity = request.query_params.get('activity')
        if not raw_activity or not re.fullmatch(r'[0-9]+', raw_activity):
            raise ValidationError({
                'activity': 'Informe a atividade.',
            })
        activity = Activity.objects.filter(
            pk=int(raw_activity), church=church,
        ).first()
        if activity is None:
            raise Http404
        if not can_edit_activity_service_roles(request.user, activity):
            _record_activity_denied(request.user, activity, request)
            raise ScopeDenied()
        search = (request.query_params.get('search') or '').strip()
        members = Member.objects.filter(
            church=church,
            status=Member.Status.ACTIVE,
            is_sentinel=False,
        )
        if search:
            members = members.filter(name__icontains=search)
        members = members.order_by('name', 'id')[:self.MAX_RESULTS]
        rows = [
            {
                'id': member.id,
                'name': member.name,
                'photo_url': member_photo_url(member, request),
                'is_visitor': (
                    member.lifecycle_stage
                    == Member.LifecycleStage.VISITOR
                ),
            }
            for member in members
        ]
        return Response(rows)


class ActivityViewSet(viewsets.GenericViewSet):
    """Atividades do mês: leitura, criação avulsa, edição e cancelamento."""

    permission_classes = [IsAuthenticated]
    http_method_names = [
        'get', 'post', 'put', 'patch', 'head', 'options',
    ]

    def get_church(self):
        return get_active_church(self.request)

    def get_queryset(self):
        queryset = Activity.objects.filter(church=self.get_church())
        if self.action == 'list':
            return get_visible_activity_queryset(
                self.request.user, self.get_church(), queryset,
            ).order_by('occurrence_date', 'start_time', 'id')
        return queryset

    def _scoped_department_ids(self):
        """IDs visíveis para quem não lê a igreja inteira; None para leitura ampla."""
        church = self.get_church()
        if can_read_church(self.request.user, church):
            return None
        return set(
            get_visible_departments(
                self.request.user, church,
            ).values_list('id', flat=True),
        )

    def _detail_payload(self, activity):
        coordinator = is_activity_scale_coordinator(
            self.request.user, activity,
        )
        payload = build_activity_detail(
            activity,
            department_ids=(
                None if coordinator else self._scoped_department_ids()
            ),
            request=self.request,
        )
        payload['can_manage'] = _can_manage_activity(
            self.request.user, activity,
        )
        payload['can_manage_scale'] = can_manage_scale(
            self.request.user, activity,
        )
        payload['can_manage_all_scale'] = coordinator
        payload['can_manage_service_roles'] = (
            can_edit_activity_service_roles(self.request.user, activity)
        )
        payload['can_reorder_groups'] = can_reorder_activity_groups(
            self.request.user, activity,
        )
        return ActivityDetailSerializer(payload).data

    @staticmethod
    def _duplicate_warning(activity):
        duplicates = Activity.objects.filter(
            church=activity.church,
            source=Activity.Source.AVULSA,
            occurrence_date=activity.occurrence_date,
            title__iexact=activity.title,
        ).exclude(pk=activity.pk)
        if activity.start_time is None:
            duplicates = duplicates.filter(start_time__isnull=True)
        else:
            duplicates = duplicates.filter(start_time=activity.start_time)
        duplicate = duplicates.order_by('id').first()
        if duplicate is None:
            return None
        return {
            'code': 'scheduling.activity_duplicate',
            'detail': (
                'Já existe uma atividade com este título, data e horário. '
                'Confira se não é a mesma programação.'
            ),
            'activity_id': duplicate.id,
        }

    def list(self, request):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        activities = list(page if page is not None else queryset)
        payload = ActivityDetailSerializer(
            load_activity_rows(
                activities,
                department_ids=self._scoped_department_ids(),
                request=self.request,
            ),
            many=True,
        ).data
        if page is not None:
            return self.get_paginated_response(payload)
        return Response(payload)

    def retrieve(self, request, pk=None):
        activity = self.get_object()
        require_activity_read(request.user, activity, request)
        return Response(self._detail_payload(activity))

    def create(self, request):
        church = self.get_church()
        serializer = ActivityWriteSerializer(
            data=request.data, context={'request': request},
        )
        serializer.is_valid(raise_exception=True)
        require_create_activity(
            request.user,
            church,
            serializer.validated_data.get('departments', []),
            request=request,
        )
        if (
            'service_roles' in serializer.validated_data
            and not can_manage_church_activities(request.user, church)
        ):
            _record_scope_denied(request.user, church, request)
            raise ScopeDenied()
        activity = serializer.save(
            church=church, source=Activity.Source.AVULSA,
        )
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_CREATED,
            actor=request.user,
            church=church,
            entity_type=AuditEvent.EntityType.ACTIVITY,
            entity_id=activity.id,
            metadata={'source': 'app'},
            request=request,
        )
        payload = dict(self._detail_payload(activity))
        payload['duplicate_warning'] = self._duplicate_warning(activity)
        return Response(payload, status=status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        activity = self.get_object()
        if can_manage_church_activities(request.user, activity.church):
            require_activity_manage(request.user, activity, request)
        else:
            fields = (
                set(request.data.keys())
                if hasattr(request.data, 'keys') else set()
            )
            allowed_fields = fields == {'service_roles'}
            if (
                not allowed_fields
                or not can_edit_activity_service_roles(
                    request.user, activity,
                )
            ):
                _record_activity_denied(request.user, activity, request)
                raise ScopeDenied()
        _require_activity_not_occurred(activity)
        serializer = ActivityWriteSerializer(
            activity,
            data=request.data,
            partial=True,
            context={'request': request},
        )
        serializer.is_valid(raise_exception=True)
        activity = serializer.save()
        self._bump_published_version(activity, request.user)
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            actor=request.user,
            church=activity.church,
            entity_type=AuditEvent.EntityType.ACTIVITY,
            entity_id=activity.id,
            metadata={'source': 'app'},
            request=request,
        )
        return Response(self._detail_payload(activity))

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        activity = self.get_object()
        require_activity_manage(request.user, activity, request)
        _require_activity_not_occurred(activity)
        if activity.status != Activity.Status.CANCELLED:
            activity.status = Activity.Status.CANCELLED
            activity.save(update_fields=['status', 'updated_at'])
            self._bump_published_version(activity, request.user)
            audit.record_event(
                action=AuditEvent.Action.SCHEDULE_UPDATED,
                actor=request.user,
                church=activity.church,
                entity_type=AuditEvent.EntityType.ACTIVITY,
                entity_id=activity.id,
                metadata={'source': 'app', 'reason_code': 'cancelled'},
                request=request,
            )
        return Response(self._detail_payload(activity))

    @staticmethod
    def _bump_published_version(activity, actor):
        scale = Scale.objects.filter(
            activity=activity, status=Scale.Status.PUBLISHED,
        ).first()
        if scale is None:
            return
        scale.version += 1
        scale.updated_by = actor
        scale.save(update_fields=['version', 'updated_by', 'updated_at'])

    # ------------------------------------------------------------------ #
    # Escala (US2)
    # ------------------------------------------------------------------ #
    @action(detail=True, methods=['get', 'put'], url_path='scale')
    def scale(self, request, pk=None):
        activity = self.get_object()
        church = self.get_church()
        scope_args = _scale_scope_args(
            request.user,
            church,
            self._scoped_department_ids(),
            activity=activity,
        )
        if request.method == 'GET':
            require_activity_read(request.user, activity, request)
            current = Scale.objects.filter(activity=activity).first()
            payload = scale_service.build_scale_payload(
                activity,
                current,
                can_manage=can_manage_scale(request.user, activity),
                request=request,
                **scope_args,
            )
            payload['can_reorder_groups'] = can_reorder_activity_groups(
                request.user, activity,
            )
            return Response(ScaleSerializer(payload).data)

        serializer = ScaleWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        department_ids = [
            item['department'].id for item in data['departments']
        ]
        require_scale_manage(
            request.user,
            activity,
            department_ids=department_ids,
            request=request,
        )
        if (
            'service_roles' in data
            and not can_edit_activity_service_roles(request.user, activity)
        ):
            _record_activity_denied(request.user, activity, request)
            raise ScopeDenied()
        _require_activity_not_occurred(activity)
        try:
            payload = scale_service.save_scale(
                activity,
                data,
                request.user,
                request=request,
                visible_department_ids=scope_args['visible_department_ids'],
                team_scope=scope_args['team_scope'],
                partial=bool(data.get('partial')),
            )
        except ScopeDenied:
            _record_activity_denied(request.user, activity, request)
            raise
        payload['can_reorder_groups'] = can_reorder_activity_groups(
            request.user, activity,
        )
        return Response(ScaleSerializer(payload).data)

    @action(detail=True, methods=['post'], url_path='scale/publish')
    def scale_publish(self, request, pk=None):
        activity = self.get_object()
        if not Scale.objects.filter(activity=activity).exists():
            raise Http404
        require_scale_manage(request.user, activity, request=request)
        _require_activity_not_occurred(activity)
        scope_args = _scale_scope_args(
            request.user,
            self.get_church(),
            self._scoped_department_ids(),
            activity=activity,
        )
        payload = scale_service.publish_scale(
            activity,
            request.user,
            request=request,
            **scope_args,
        )
        payload['can_reorder_groups'] = can_reorder_activity_groups(
            request.user, activity,
        )
        return Response(ScaleSerializer(payload).data)

    @action(detail=True, methods=['post'], url_path='group-order')
    def group_order(self, request, pk=None):
        """Persiste a ordem de apresentação dos grupos da atividade."""
        activity = self.get_object()
        if not can_reorder_activity_groups(request.user, activity):
            _record_activity_denied(request.user, activity, request)
            raise ScopeDenied()
        _require_activity_not_occurred(activity)
        serializer = GroupOrderWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = scale_service.reorder_groups(
            activity,
            serializer.validated_data['teams'],
            request.user,
            request=request,
        )
        return Response(GroupOrderResponseSerializer(payload).data)

    @action(detail=True, methods=['post'], url_path='order')
    def activity_order(self, request, pk=None):
        """Persiste a ordem única dos momentos do culto na atividade."""
        activity = self.get_object()
        if not can_reorder_activity_groups(request.user, activity):
            _record_activity_denied(request.user, activity, request)
            raise ScopeDenied()
        _require_activity_not_occurred(activity)
        serializer = ActivityOrderWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = scale_service.reorder_moments(
            activity,
            serializer.validated_data['items'],
            request.user,
            request=request,
        )
        return Response(ActivityOrderResponseSerializer(payload).data)

    @action(detail=True, methods=['post'], url_path='rotation-suggestions')
    def rotation_suggestions(self, request, pk=None):
        """Sugere as próximas pessoas do rodízio por função (FR-118).

        Cálculo somente leitura: não grava dados nem auditoria no sucesso;
        negativas de escopo são auditadas sem PII.
        """
        activity = self.get_object()
        serializer = RotationSuggestionRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        department = data['department']
        if (
            department.church_id != activity.church_id
            or department.deleted_at is not None
        ):
            raise ValidationError({
                'department': 'Departamento inválido para esta atividade.',
            })
        for item in data['items']:
            if item['function'].department_id != department.id:
                raise ValidationError({
                    'items': (
                        'A função precisa ser do departamento informado.'
                    ),
                })
        require_scale_manage(
            request.user, activity, department_ids=[department.id],
            request=request,
        )
        _require_activity_not_occurred(activity)
        team_scope = get_department_team_scope(request.user, department)
        if is_activity_scale_coordinator(request.user, activity):
            team_scope = None
        results = []
        already_suggested = set()
        for item in data['items']:
            function = item['function']
            if team_scope is not None and (
                function.team_id is None
                or function.team_id not in team_scope
            ):
                _record_activity_denied(request.user, activity, request)
                raise ScopeDenied()
            excluded = set(item['exclude_collaborator_ids'])
            excluded |= already_suggested
            candidates = rotation_service.suggest_rotation_candidates(
                activity,
                function,
                item['count'],
                exclude_collaborator_ids=excluded,
                team_scope=team_scope,
            )
            suggested = [
                {
                    'collaborator_id': collaborator.id,
                    'name': rotation_service.collaborator_name(collaborator),
                }
                for collaborator in candidates
            ]
            already_suggested.update(
                row['collaborator_id'] for row in suggested
            )
            results.append({
                'function': function.id,
                'rotation_enabled': function.rotation_enabled,
                'suggested': suggested,
            })
        return Response({'items': results})

    @action(
        detail=True,
        methods=['post'],
        url_path='pending-acknowledgment',
    )
    def pending_acknowledgment(self, request, pk=None):
        """Registra ou desfaz a ciência de pendências conhecidas (US8)."""
        activity = self.get_object()
        if not can_manage_pending_acknowledgment(request.user, activity):
            _record_activity_denied(request.user, activity, request)
            raise ScopeDenied()
        _require_activity_not_occurred(activity)
        serializer = PendingAcknowledgmentWriteSerializer(
            data=request.data,
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        result = pending_service.record_pending_acknowledgment(
            activity,
            request.user,
            reason_category=data.get('reason_category') or '',
            undo=bool(data.get('undo')),
            request=request,
        )
        activity.refresh_from_db()
        payload = {
            'activity': self._detail_payload(activity),
            'pending_acknowledgment': result['pending_acknowledgment'],
            'version': result['version'],
        }
        return Response(
            PendingAcknowledgmentResponseSerializer(payload).data,
        )

    @action(
        detail=True,
        methods=['post'],
        url_path=r'scale/copy-from/(?P<source_activity_id>[0-9]+)',
    )
    def scale_copy_from(self, request, pk=None, source_activity_id=None):
        activity = self.get_object()
        church = self.get_church()
        source = get_object_or_404(
            Activity, pk=source_activity_id, church=church,
        )
        serializer = ScaleCopyWriteSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        scope_args = _scale_scope_args(
            request.user,
            church,
            self._scoped_department_ids(),
            activity=activity,
        )
        try:
            payload = scale_copy_service.copy_scale(
                activity,
                source,
                request.user,
                request=request,
                include_people=data.get('include_people', True),
                selection=data.get('selection'),
                **scope_args,
            )
        except ScopeDenied:
            scale_copy_service.record_copy_denied(
                request.user, activity, request,
            )
            raise
        payload['can_reorder_groups'] = can_reorder_activity_groups(
            request.user, activity,
        )
        return Response(ScaleSerializer(payload).data)

    @action(detail=True, methods=['get'], url_path='scale/copy-preview')
    def scale_copy_preview(self, request, pk=None):
        activity = self.get_object()
        raw_include = request.query_params.get('include_people', 'true')
        if raw_include.lower() not in ('true', 'false', '1', '0'):
            raise ValidationError({
                'include_people': 'Use true ou false.',
            })
        include_people = raw_include.lower() in ('true', '1')
        source_ref = request.query_params.get('source') or 'latest'
        try:
            payload = scale_copy_service.copy_preview(
                activity,
                request.user,
                source_ref=source_ref,
                include_people=include_people,
                request=request,
            )
        except ScopeDenied:
            scale_copy_service.record_copy_denied(
                request.user, activity, request,
            )
            raise
        return Response(payload)

    @action(detail=True, methods=['get'], url_path='scale/copy-candidates')
    def scale_copy_candidates(self, request, pk=None):
        activity = self.get_object()
        month = request.query_params.get('month') or None
        if month and not re.match(r'^\d{4}-(0[1-9]|1[0-2])$', month):
            raise ValidationError({
                'month': 'Informe o mês no formato AAAA-MM.',
            })
        try:
            payload = scale_copy_service.copy_candidates(
                activity, request.user, month=month,
            )
        except ScopeDenied:
            scale_copy_service.record_copy_denied(
                request.user, activity, request,
            )
            raise
        return Response(payload)

    @action(detail=True, methods=['get'], url_path='scale/use-candidates')
    def scale_use_candidates(self, request, pk=None):
        """Atividades futuras gerenciáveis para reusar esta escala (Card 3.1).

        Reutiliza a permissão de escala da atividade destino: futuras (não
        realizadas e estritamente posteriores à origem), que exigem escala,
        não canceladas, da mesma igreja e que o usuário pode montar. Resposta
        mínima, sem PII.
        """
        origin = self.get_object()
        require_activity_read(request.user, origin, request)
        church = self.get_church()
        candidates = []
        origin_key = (
            origin.occurrence_date,
            origin.start_time or time.min,
            origin.pk,
        )
        queryset = (
            Activity.objects.filter(church=church, requires_scale=True)
            .exclude(status=Activity.Status.CANCELLED)
            .exclude(pk=origin.pk)
            .order_by('occurrence_date', 'start_time', 'id')
        )
        for activity in queryset:
            candidate_key = (
                activity.occurrence_date,
                activity.start_time or time.min,
                activity.pk,
            )
            if candidate_key <= origin_key:
                continue
            if activity_has_occurred(activity):
                continue
            if not can_manage_scale(request.user, activity):
                continue
            candidates.append({
                'id': activity.id,
                'title': activity.title,
                'date': activity.occurrence_date.isoformat(),
                'start_time': (
                    activity.start_time.strftime('%H:%M')
                    if activity.start_time else None
                ),
                'end_time': (
                    activity.end_time.strftime('%H:%M')
                    if activity.end_time else None
                ),
                'status': activity.status,
            })
            if len(candidates) >= 30:
                break
        return Response(candidates)


class _ExportBaseView(APIView):
    permission_classes = [IsAuthenticated]

    def get_export(self, request):
        church = get_active_church(request)
        month = _parse_month(request)
        department_id = _explicit_department_id(request)
        department = None
        if department_id is not None:
            department = _department_in_church(
                church, department_id, request, request.user,
            )
        elif request.query_params.get('scope') == 'church':
            if not can_read_church(request.user, church):
                _record_scope_denied(request.user, church, request)
                raise ScopeDenied()
        elif not can_read_church(request.user, church):
            # A liderança exporta no escopo do departamento, nunca a igreja
            # inteira (matriz de permissões do contrato).
            _record_scope_denied(request.user, church, request)
            raise ScopeDenied()

        scope_type = (
            ExportSnapshot.ScopeType.DEPARTMENT
            if department is not None
            else ExportSnapshot.ScopeType.CHURCH
        )
        data = build_export(
            church,
            month,
            scope_type=scope_type,
            department=department,
            request=request,
        )
        return church, month, department, scope_type, data


class ExportPreviewView(_ExportBaseView):
    def get(self, request):
        _, _, _, _, data = self.get_export(request)
        return Response(
            ExportPreviewSerializer(build_preview_payload(data)).data,
        )


class ExportPdfView(_ExportBaseView):
    PDF_FORMATS = {'cards', 'matrix'}

    def get(self, request):
        pdf_format = request.query_params.get('pdf_format', 'cards')
        if pdf_format not in self.PDF_FORMATS:
            return Response(
                {'detail': 'Formato de PDF inválido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        church, month, department, scope_type, data = self.get_export(request)
        pdf_bytes = build_pdf(data, pdf_format)
        record_export(
            church=church,
            month_start=month,
            scope_type=scope_type,
            department=department,
            version=data['version'],
            actor=request.user,
            request=request,
            source='pdf',
        )
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = (
            f'attachment; filename="escala-{data["month"]}-{pdf_format}.pdf"'
        )
        return response


class ExportTextView(_ExportBaseView):
    def get(self, request):
        church, month, department, scope_type, data = self.get_export(request)
        text = build_text(data)
        record_export(
            church=church,
            month_start=month,
            scope_type=scope_type,
            department=department,
            version=data['version'],
            actor=request.user,
            request=request,
            source='text',
        )
        return Response({
            'text': text,
            'version': data['version'],
            'updated_at': data['updated_at'],
            'official_url': data['official_url'],
        })


# --------------------------------------------------------------------------- #
# Departamentos, equipes, funções e colaboradores (US2)
# --------------------------------------------------------------------------- #
def _record_department_change(department, actor, request, reason_code=None):
    metadata = {'source': 'app', 'count': 1}
    if reason_code:
        metadata['reason_code'] = reason_code
    audit.record_event(
        action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
        actor=actor,
        church=department.church,
        entity_type=AuditEvent.EntityType.DEPARTMENT,
        entity_id=department.id,
        metadata=metadata,
        request=request,
    )


def _wants_permanent_delete(request):
    raw = request.query_params.get('permanent', '')
    return str(raw).strip().lower() in {'1', 'true', 'yes'}


def _delete_department_permanently(department, request):
    """Exclui definitivamente um departamento inativo sem perder histórico.

    Grupos, funções e pessoas são removidos com snapshot dos nomes nas
    escalas (vagas, participações, grupos-unidade, funções de culto e ordem
    do culto). O departamento permanece como âncora histórica inativa
    (`deleted_at`), fora das listas e seleções, e o nome pode ser reutilizado.
    """
    with transaction.atomic():
        for team in list(Team.objects.filter(department=department)):
            ActivityPosition.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            ActivityServiceRole.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            GroupAssignment.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            ScaleGroupOrder.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            ActivityOrderItem.objects.filter(team=team).update(
                label=team.name, team=None,
            )
        for function in list(
            DepartmentFunction.objects.filter(department=department),
        ):
            CollaboratorFunction.objects.filter(function=function).delete()
            ActivityPosition.objects.filter(function=function).update(
                function_name=function.name, function=None,
            )
        collaborators = list(
            Collaborator.objects.filter(
                department=department,
            ).select_related('member'),
        )
        for collaborator in collaborators:
            display_name = _collaborator_display_name(collaborator)
            Participation.objects.filter(collaborator=collaborator).update(
                collaborator_name=display_name, collaborator=None,
            )
        ActivityDepartment.objects.filter(department=department).delete()
        DepartmentRole.objects.filter(department=department).delete()
        Team.objects.filter(department=department).delete()
        DepartmentFunction.objects.filter(department=department).delete()
        Collaborator.objects.filter(department=department).delete()
        department.ministry_areas.clear()
        department.is_active = False
        department.deleted_at = timezone.now()
        department.save(
            update_fields=['is_active', 'deleted_at', 'updated_at'],
        )
        _record_department_change(
            department,
            request.user,
            request,
            reason_code='department_deleted_permanently',
        )


def _collaborator_display_name(collaborator):
    if collaborator.member_id:
        return collaborator.member.name
    return collaborator.manual_name


def _sync_collaborator_functions(collaborator, functions):
    desired = {}
    for item in functions or []:
        desired[item['function'].id] = item
    existing = {
        link.function_id: link
        for link in collaborator.functions.all()
    }
    for function_id, item in desired.items():
        link = existing.get(function_id)
        if link is None:
            CollaboratorFunction.objects.create(
                collaborator=collaborator,
                function_id=function_id,
                is_primary=item.get('is_primary', False),
                in_rotation=item.get('in_rotation', True),
                notes=item.get('notes', ''),
            )
        else:
            link.is_primary = item.get('is_primary', link.is_primary)
            link.is_active = True
            if 'in_rotation' in item:
                link.in_rotation = item['in_rotation']
            link.notes = item.get('notes', link.notes)
            link.save(update_fields=[
                'is_primary', 'is_active', 'in_rotation', 'notes',
                'updated_at',
            ])
    for function_id, link in existing.items():
        if function_id not in desired:
            link.delete()


def _create_collaborator(department, data, actor, request):
    member = data.get('member')
    created = True
    collaborator = None
    if member is not None:
        collaborator = Collaborator.objects.filter(
            department=department, member=member,
        ).first()
        if collaborator is not None and collaborator.is_active:
            raise ValidationError({
                'member': 'Esta pessoa já está vinculada ao departamento.',
            })
        if collaborator is not None:
            collaborator.is_active = True
            collaborator.left_at = None
            collaborator.source = Collaborator.Source.MEMBER
            update_fields = ['is_active', 'left_at', 'source', 'updated_at']
            if 'team' in data:
                collaborator.team = data.get('team')
                update_fields.append('team')
            collaborator.save(update_fields=update_fields)
            created = False
    if collaborator is None:
        collaborator = Collaborator.objects.create(
            department=department,
            team=data.get('team'),
            member=member,
            manual_name=(data.get('manual_name') or '').strip(),
            manual_phone=(data.get('manual_phone') or '').strip(),
            source=(
                Collaborator.Source.MEMBER
                if member is not None else Collaborator.Source.MANUAL
            ),
            is_active=data.get('is_active', True),
        )
    elif collaborator.member_id is None:
        collaborator.manual_name = (data.get('manual_name') or '').strip()
        collaborator.manual_phone = (
            data.get('manual_phone') or ''
        ).strip()
        collaborator.save(update_fields=[
            'manual_name', 'manual_phone', 'updated_at',
        ])

    _sync_collaborator_functions(
        collaborator, data.get('functions') or [],
    )
    _record_department_change(department, actor, request)
    return collaborator, created


class DepartmentViewSet(viewsets.GenericViewSet):
    """Departamentos no escopo de leitura/gestão do usuário."""

    permission_classes = [IsAuthenticated]
    serializer_class = DepartmentSummarySerializer

    def get_church(self):
        return get_active_church(self.request)

    def _base_queryset(self):
        return Department.objects.filter(
            church=self.get_church(),
            deleted_at__isnull=True,
        ).select_related('sector').prefetch_related(
            'ministry_areas',
            'roles__user',
            'teams__roles__user',
            'functions',
            'collaborators__member',
            'collaborators__team',
            'collaborators__functions__function',
        )

    def _department(self, pk, *, manage=False):
        department = self._base_queryset().filter(pk=pk).first()
        if department is None:
            _record_scope_denied(
                self.request.user,
                self.get_church(),
                self.request,
                entity_id=pk,
            )
            raise ScopeDenied()
        if manage:
            require_department_scope(
                self.request.user,
                department,
                manage=True,
                request=self.request,
            )
        elif not is_scale_coordinator_in_church(
            self.request.user, department.church,
        ):
            require_department_scope(
                self.request.user,
                department,
                request=self.request,
            )
        return department

    def list(self, request):
        church = self.get_church()
        visible = get_visible_departments(request.user, church)
        if is_scale_coordinator_in_church(request.user, church):
            visible = Department.objects.filter(
                church=church, deleted_at__isnull=True,
            )
        if not can_read_church(request.user, church) and not visible.exists():
            _record_scope_denied(request.user, church, request)
            raise ScopeDenied()
        queryset = self._base_queryset().filter(
            pk__in=visible.values('pk'),
        ).order_by('name')
        page = self.paginate_queryset(queryset)
        items = list(page if page is not None else queryset)
        serializer = DepartmentSummarySerializer(
            items, many=True, context=self.get_serializer_context(),
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def _department_for_people(self, pk):
        """Departamento visível para quem gerencia pessoas (dept ou grupo)."""
        department = self._base_queryset().filter(pk=pk).first()
        if department is None:
            _record_scope_denied(
                self.request.user,
                self.get_church(),
                self.request,
                entity_id=pk,
            )
            raise ScopeDenied()
        if (
            not can_manage_department_people(self.request.user, department)
            and not is_scale_coordinator_in_church(
                self.request.user, department.church,
            )
        ):
            record_scope_denied(
                actor=self.request.user,
                department=department,
                request=self.request,
            )
            raise ScopeDenied()
        return department

    def retrieve(self, request, pk=None):
        department = self._department(pk)
        serializer = DepartmentDetailSerializer(
            department, context=self.get_serializer_context(),
        )
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='leader-candidates')
    def leader_candidates(self, request, pk=None):
        department = self._department(pk, manage=True)
        users = User.objects.filter(
            is_active=True,
            church_memberships__church=department.church,
        ).distinct().order_by('name', 'id')
        return Response([
            {'id': user.id, 'name': user.name or 'Usuário sem nome'}
            for user in users
        ])

    def create(self, request):
        church = self.get_church()
        if not can_manage_church_activities(request.user, church):
            _record_scope_denied(request.user, church, request)
            raise ScopeDenied()
        serializer = DepartmentWriteSerializer(
            data=request.data,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        department = serializer.save(church=church)
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            actor=request.user,
            church=church,
            entity_type=AuditEvent.EntityType.DEPARTMENT,
            entity_id=department.id,
            metadata={'source': 'app', 'reason_code': 'department_created'},
            request=request,
        )
        return Response(
            DepartmentDetailSerializer(
                department, context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, pk=None):
        department = self._department(pk, manage=True)
        if (
            'is_active' in request.data
            and not can_manage_church_activities(
                request.user, department.church,
            )
        ):
            record_scope_denied(
                actor=request.user, department=department, request=request,
            )
            raise ScopeDenied()
        serializer = DepartmentWriteSerializer(
            department,
            data=request.data,
            partial=True,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        _record_department_change(department, request.user, request)
        return Response(DepartmentDetailSerializer(
            department, context=self.get_serializer_context(),
        ).data)

    def destroy(self, request, pk=None):
        church = self.get_church()
        department = self._base_queryset().filter(pk=pk).first()
        if department is None:
            _record_scope_denied(
                request.user, church, request, entity_id=pk,
            )
            raise ScopeDenied()
        if not can_manage_church_activities(request.user, church):
            record_scope_denied(
                actor=request.user, department=department, request=request,
            )
            raise ScopeDenied()
        if _wants_permanent_delete(request):
            if department.is_active:
                raise DepartmentMustBeInactive()
            _delete_department_permanently(department, request)
            return Response(status=status.HTTP_204_NO_CONTENT)
        if department.is_active:
            department.is_active = False
            department.save(update_fields=['is_active', 'updated_at'])
            _record_department_change(
                department, request.user, request,
                reason_code='department_deactivated',
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['get'], url_path='teams')
    def teams(self, request, pk=None):
        department = self._department(pk)
        queryset = department.teams.all().order_by('sort_order', 'name')
        serializer = DepartmentTeamSerializer(
            queryset, many=True, context=self.get_serializer_context(),
        )
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='functions')
    def functions(self, request, pk=None):
        department = self._department(pk)
        queryset = department.functions.select_related(
            'team',
        ).order_by('sort_order', 'name')
        serializer = DepartmentFunctionSerializer(
            queryset, many=True, context=self.get_serializer_context(),
        )
        return Response(serializer.data)

    @action(detail=True, methods=['get', 'post'], url_path='collaborators')
    def collaborators(self, request, pk=None):
        if request.method == 'POST':
            department = self._department_for_people(pk)
            serializer = CollaboratorWriteSerializer(
                data=request.data,
                context={'request': request, 'department': department},
            )
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            team = data.get('team')
            if (
                not can_manage_schedule(request.user, department)
                and not is_scale_coordinator_in_church(
                    request.user, department.church,
                )
            ):
                if team is None or not can_manage_team(request.user, team):
                    record_scope_denied(
                        actor=request.user,
                        department=department,
                        request=request,
                    )
                    raise ScopeDenied()
                for item in data.get('functions') or []:
                    if item['function'].team_id != team.id:
                        raise ValidationError({
                            'functions': (
                                'A função deve pertencer ao seu grupo.'
                            ),
                        })
            collaborator, created = _create_collaborator(
                department, data, request.user, request,
            )
            payload = CollaboratorSerializer(
                collaborator, context=self.get_serializer_context(),
            ).data
            return Response(
                payload,
                status=(
                    status.HTTP_201_CREATED
                    if created else status.HTTP_200_OK
                ),
            )

        department = self._department(pk)
        queryset = department.collaborators.select_related(
            'member',
        ).prefetch_related('functions__function').order_by(
            'member__name', 'manual_name',
        )
        serializer = CollaboratorSerializer(
            queryset, many=True, context=self.get_serializer_context(),
        )
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='candidates')
    def candidates(self, request, pk=None):
        department = self._department_for_people(pk)
        payload = member_service.search_candidates(
            department, request.query_params.get('search', ''),
        )
        return Response(payload)

    @action(
        detail=True,
        methods=['post'],
        url_path='import-members/preview',
    )
    def import_members_preview(self, request, pk=None):
        department = self._department_for_people(pk)
        serializer = ImportPreviewRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = member_service.preview_import(
            department,
            ministry_area_ids=serializer.validated_data.get(
                'ministry_areas', [],
            ),
            include_inactive=serializer.validated_data.get(
                'include_inactive', False,
            ),
        )
        return Response(payload)

    @action(
        detail=True,
        methods=['post'],
        url_path='import-members/commit',
    )
    def import_members_commit(self, request, pk=None):
        department = self._department_for_people(pk)
        serializer = ImportCommitRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        team = data.get('team')
        if team is not None and team.department_id != department.id:
            raise ValidationError({
                'team': 'O grupo não pertence a este departamento.',
            })
        if (
            not can_manage_schedule(request.user, department)
            and not is_scale_coordinator_in_church(
                request.user, department.church,
            )
        ):
            if team is None or not can_manage_team(request.user, team):
                record_scope_denied(
                    actor=request.user,
                    department=department,
                    request=request,
                )
                raise ScopeDenied()
        payload = member_service.commit_import(
            department,
            data['member_ids'],
            data.get('functions_by_member', {}),
            request.user,
            request=request,
            team=team,
        )
        return Response(payload)


class TeamViewSet(viewsets.ModelViewSet):
    """CRUD de equipes opcionais; exclusão desativa, sem apagar histórico."""

    permission_classes = [IsAuthenticated]
    serializer_class = DepartmentTeamSerializer
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def get_church(self):
        return get_active_church(self.request)

    def get_queryset(self):
        queryset = Team.objects.filter(
            department__church=self.get_church(),
        ).select_related('department')
        if self.action == 'list':
            visible = get_visible_departments(
                self.request.user, self.get_church(),
            )
            return queryset.filter(department__in=visible).order_by(
                'department__name', 'sort_order', 'name',
            )
        return queryset

    def retrieve(self, request, pk=None):
        team = self.get_object()
        require_department_scope(
            request.user, team.department, request=request,
        )
        return Response(self.get_serializer(team).data)

    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        department = serializer.validated_data['department']
        require_department_scope(
            request.user, department, manage=True, request=request,
        )
        name = serializer.validated_data.get('name')
        existing = Team.objects.filter(
            department=department, name=name, is_active=False,
        ).first()
        if existing is not None:
            for field, value in serializer.validated_data.items():
                setattr(existing, field, value)
            existing.is_active = True
            existing.save()
            team = existing
        else:
            team = serializer.save()
        if 'leader_ids' in request.data:
            _sync_team_leaders(
                team, request.data.get('leader_ids') or [], request,
            )
        _record_department_change(department, request.user, request)
        return Response(
            self.get_serializer(team).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, pk=None):
        team = self.get_object()
        if not can_manage_schedule(request.user, team.department):
            can_reactivate = (
                can_manage_team(request.user, team)
                and set(request.data.keys()) == {'is_active'}
                and request.data.get('is_active') is True
            )
            if not can_reactivate:
                require_department_scope(
                    request.user,
                    team.department,
                    manage=True,
                    request=request,
                )
        serializer = self.get_serializer(
            team, data=request.data, partial=True,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        if 'leader_ids' in request.data:
            _sync_team_leaders(
                team, request.data.get('leader_ids') or [], request,
            )
        _record_department_change(team.department, request.user, request)
        return Response(self.get_serializer(team).data)

    def destroy(self, request, pk=None):
        team = self.get_object()
        require_department_scope(
            request.user, team.department, manage=True, request=request,
        )
        if _wants_permanent_delete(request):
            self._destroy_permanently(request, team)
            return Response(status=status.HTTP_204_NO_CONTENT)
        if team.is_active:
            team.is_active = False
            team.save(update_fields=['is_active', 'updated_at'])
            _record_department_change(
                team.department, request.user, request,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @staticmethod
    def _destroy_permanently(request, team):
        if team.is_active:
            raise TeamMustBeInactive()
        department = team.department
        functions = list(
            DepartmentFunction.objects.filter(
                department=department, team=team,
            ),
        )
        department_names = set(
            DepartmentFunction.objects.filter(
                department=department, team__isnull=True,
            ).values_list('name', flat=True),
        )
        for function in functions:
            if function.name in department_names:
                raise TeamFunctionNameConflict(
                    'Já existe uma função com este nome no departamento. '
                    'Ajuste o nome antes de excluir o grupo.',
                )
        with transaction.atomic():
            ActivityPosition.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            ActivityServiceRole.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            GroupAssignment.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            ScaleGroupOrder.objects.filter(team=team).update(
                team_name=team.name, team=None,
            )
            Collaborator.objects.filter(team=team).update(team=None)
            DepartmentFunction.objects.filter(team=team).update(team=None)
            team.delete()
            _record_department_change(
                department,
                request.user,
                request,
                reason_code='group_deleted_permanently',
            )


class DepartmentFunctionViewSet(viewsets.ModelViewSet):
    """CRUD de funções; exclusão desativa, sem apagar histórico."""

    permission_classes = [IsAuthenticated]
    serializer_class = DepartmentFunctionSerializer
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def get_church(self):
        return get_active_church(self.request)

    def get_queryset(self):
        queryset = DepartmentFunction.objects.filter(
            department__church=self.get_church(),
        ).select_related('department', 'team')
        if self.action == 'list':
            visible = get_visible_departments(
                self.request.user, self.get_church(),
            )
            return queryset.filter(department__in=visible).order_by(
                'department__name', 'sort_order', 'name',
            )
        return queryset

    def retrieve(self, request, pk=None):
        function = self.get_object()
        require_department_scope(
            request.user, function.department, request=request,
        )
        return Response(self.get_serializer(function).data)

    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        department = serializer.validated_data['department']
        team = serializer.validated_data.get('team')
        if team is not None:
            require_team_manage(request.user, team, request=request)
        else:
            require_department_scope(
                request.user, department, manage=True, request=request,
            )
        name = serializer.validated_data.get('name')
        existing_query = DepartmentFunction.objects.filter(
            department=department, name=name, is_active=False,
        )
        if team is None:
            existing_query = existing_query.filter(team__isnull=True)
        else:
            existing_query = existing_query.filter(team=team)
        existing = existing_query.first()
        if existing is not None:
            for field, value in serializer.validated_data.items():
                setattr(existing, field, value)
            existing.is_active = True
            existing.save()
            function = existing
        else:
            function = serializer.save()
        _record_department_change(department, request.user, request)
        return Response(
            self.get_serializer(function).data,
            status=status.HTTP_201_CREATED,
        )

    def _require_function_manage(self, request, function):
        if function.team_id:
            require_team_manage(request.user, function.team, request=request)
        else:
            require_department_scope(
                request.user,
                function.department,
                manage=True,
                request=request,
            )

    def partial_update(self, request, pk=None):
        function = self.get_object()
        self._require_function_manage(request, function)
        if 'team' in request.data:
            new_team = request.data.get('team')
            if new_team is None:
                require_department_scope(
                    request.user,
                    function.department,
                    manage=True,
                    request=request,
                )
            else:
                target = Team.objects.filter(
                    pk=new_team, department=function.department,
                ).first()
                if target is not None:
                    require_team_manage(
                        request.user, target, request=request,
                    )
        serializer = self.get_serializer(
            function, data=request.data, partial=True,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        _record_department_change(
            function.department, request.user, request,
        )
        return Response(serializer.data)

    def destroy(self, request, pk=None):
        function = self.get_object()
        if _wants_permanent_delete(request):
            require_department_scope(
                request.user,
                function.department,
                manage=True,
                request=request,
            )
            if function.is_active:
                raise FunctionMustBeInactive()
            with transaction.atomic():
                CollaboratorFunction.objects.filter(
                    function=function,
                ).delete()
                ActivityPosition.objects.filter(function=function).update(
                    function_name=function.name, function=None,
                )
                department = function.department
                function.delete()
                _record_department_change(
                    department,
                    request.user,
                    request,
                    reason_code='function_deleted_permanently',
                )
            return Response(status=status.HTTP_204_NO_CONTENT)
        self._require_function_manage(request, function)
        if function.is_active:
            function.is_active = False
            function.save(update_fields=['is_active', 'updated_at'])
            _record_department_change(
                function.department, request.user, request,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class CollaboratorViewSet(viewsets.ModelViewSet):
    """Colaboradores: leitura, edição de funções e desativação auditada."""

    permission_classes = [IsAuthenticated]
    serializer_class = CollaboratorSerializer
    http_method_names = ['get', 'patch', 'delete', 'head', 'options']

    def get_church(self):
        return get_active_church(self.request)

    def get_queryset(self):
        queryset = Collaborator.objects.filter(
            department__church=self.get_church(),
        ).select_related('department', 'member', 'team').prefetch_related(
            'functions__function',
        )
        if self.action == 'list':
            visible = get_visible_departments(
                self.request.user, self.get_church(),
            )
            queryset = queryset.filter(department__in=visible)
            department_id = self.request.query_params.get('department')
            if department_id:
                queryset = queryset.filter(department_id=department_id)
        return queryset

    def retrieve(self, request, pk=None):
        collaborator = self.get_object()
        require_department_scope(
            request.user, collaborator.department, request=request,
        )
        return Response(self.get_serializer(collaborator).data)

    def _require_collaborator_manage(self, request, collaborator, data=None):
        department = collaborator.department
        if can_manage_schedule(request.user, department):
            return
        if collaborator.team_id is None or not can_manage_team(
            request.user, collaborator.team,
        ):
            record_scope_denied(
                actor=request.user, department=department, request=request,
            )
            raise ScopeDenied()
        if data is not None:
            if 'team' in data:
                target_team = data.get('team')
                if target_team is None or not can_manage_team(
                    request.user, target_team,
                ):
                    record_scope_denied(
                        actor=request.user,
                        department=department,
                        request=request,
                    )
                    raise ScopeDenied()
            for item in data.get('functions') or []:
                if item['function'].team_id != collaborator.team_id:
                    raise ValidationError({
                        'functions': (
                            'A função deve pertencer ao seu grupo.'
                        ),
                    })

    def partial_update(self, request, pk=None):
        collaborator = self.get_object()
        if not can_manage_schedule(request.user, collaborator.department):
            self._require_collaborator_manage(request, collaborator)
        serializer = CollaboratorUpdateSerializer(
            data=request.data,
            context={
                'request': request,
                'department': collaborator.department,
            },
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if not can_manage_schedule(request.user, collaborator.department):
            self._require_collaborator_manage(
                request, collaborator, data,
            )

        if collaborator.member_id is None and 'manual_name' in data:
            manual_name = (data['manual_name'] or '').strip()
            if not manual_name:
                raise ValidationError({
                    'manual_name': (
                        'Informe o nome da pessoa no cadastro manual.'
                    ),
                })
            collaborator.manual_name = manual_name
        if collaborator.member_id is None and 'manual_phone' in data:
            collaborator.manual_phone = (data['manual_phone'] or '').strip()
        if 'is_active' in data:
            collaborator.is_active = data['is_active']
            collaborator.left_at = None if data['is_active'] else date.today()
        if 'team' in data:
            collaborator.team = data['team']
        if 'functions' in data:
            _sync_collaborator_functions(
                collaborator, data['functions'],
            )
        collaborator.save()
        _record_department_change(
            collaborator.department, request.user, request,
        )
        return Response(self.get_serializer(collaborator).data)

    def destroy(self, request, pk=None):
        collaborator = self.get_object()
        if _wants_permanent_delete(request):
            department = collaborator.department
            if not can_manage_schedule(request.user, department):
                record_scope_denied(
                    actor=request.user,
                    department=department,
                    request=request,
                )
                raise ScopeDenied()
            if collaborator.is_active:
                raise CollaboratorMustBeInactive()
            display_name = _collaborator_display_name(collaborator)
            with transaction.atomic():
                Participation.objects.filter(
                    collaborator=collaborator,
                ).update(
                    collaborator_name=display_name, collaborator=None,
                )
                collaborator.delete()
                _record_department_change(
                    department,
                    request.user,
                    request,
                    reason_code='collaborator_deleted_permanently',
                )
            return Response(status=status.HTTP_204_NO_CONTENT)
        self._require_collaborator_manage(request, collaborator)
        if collaborator.is_active:
            collaborator.is_active = False
            collaborator.left_at = date.today()
            collaborator.save(update_fields=[
                'is_active', 'left_at', 'updated_at',
            ])
            _record_department_change(
                collaborator.department, request.user, request,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------- #
# Minha escala e respostas pela liderança (US3 — fluxo simplificado)
# --------------------------------------------------------------------------- #
class MyScheduleView(APIView):
    """Participações publicadas da própria pessoa (consulta somente leitura)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = get_active_church(request)
        member_ids = Member.objects.filter(
            user=request.user, church=church,
        ).values_list('id', flat=True)
        participations = Participation.objects.filter(
            scale__activity__church=church,
            scale__status=Scale.Status.PUBLISHED,
            scale__activity__status=Activity.Status.ACTIVE,
            collaborator__member_id__in=member_ids,
            collaborator__is_active=True,
        ).select_related(
            'scale__activity',
            'position__department',
            'position__function',
            'position__team',
            'confirmed_by',
        ).order_by(
            'scale__activity__occurrence_date',
            'scale__activity__start_time',
            'id',
        )
        # Leitura somente leitura: sem ações de resposta (US3).
        rows = []
        for participation in participations:
            activity = participation.scale.activity
            position = participation.position
            rows.append({
                'participation': participation.id,
                'status': participation.status,
                'status_label': participation.get_status_display(),
                'source': participation.source,
                'confirmed_at': iso_utc(participation.confirmed_at),
                'activity': activity.id,
                'activity_title': activity.title,
                'date': activity.occurrence_date.isoformat(),
                'start_time': (
                    activity.start_time.strftime('%H:%M')
                    if activity.start_time else None
                ),
                'end_time': (
                    activity.end_time.strftime('%H:%M')
                    if activity.end_time else None
                ),
                'location': activity.location,
                'department_name': position.department.name,
                'function_name': (
                    position.function.name
                    if position.function_id else position.function_name
                ),
                'team_name': (
                    position.team.name if position.team_id
                    else position.team_name
                ),
            })
        return Response(MyScheduleItemSerializer(rows, many=True).data)


def _absence_notice_response_payload(notice, actor):
    """Comprovante do registro: data/hora e responsável, sem motivo/PII."""
    return {
        'id': notice.id,
        'status': notice.status,
        'status_label': notice.get_status_display(),
        'created_at': iso_utc(notice.created_at),
        'requested_by_name': getattr(actor, 'name', '') or '',
        'owner_name': (
            notice.owner.name if notice.owner_id and notice.owner else ''
        ),
    }


def _user_display_name(user):
    return getattr(user, 'name', '') or ''


def _absence_notice_target(notice):
    """Alvo legível do aviso (pessoa, grupo-unidade ou departamento)."""
    if notice.participation_id:
        participation = notice.participation
        position = participation.position
        collaborator = (
            participation.collaborator
            if participation.collaborator_id else None
        )
        if collaborator is not None:
            if collaborator.member_id and collaborator.member is not None:
                target_name = collaborator.member.name
            else:
                target_name = collaborator.manual_name or ''
        else:
            target_name = participation.collaborator_name or 'Pessoa removida'
        return {
            'target_type': 'PARTICIPATION',
            'target_id': participation.id,
            'target_name': target_name,
            'function_name': (
                position.function.name
                if position.function_id and position.function
                else position.function_name
            ),
            'team_name': (
                position.team.name
                if position.team_id and position.team
                else position.team_name
            ),
            'position_id': position.id,
            'activity': participation.scale.activity,
            'department': participation.scale_section.department,
        }
    if notice.group_assignment_id:
        assignment = notice.group_assignment
        team_name = (
            assignment.team.name
            if assignment.team_id and assignment.team
            else assignment.team_name
        )
        return {
            'target_type': 'GROUP_ASSIGNMENT',
            'target_id': assignment.id,
            'target_name': team_name,
            'function_name': '',
            'team_name': team_name,
            'position_id': None,
            'activity': assignment.scale.activity,
            'department': assignment.scale_section.department,
        }
    assignment = notice.department_assignment
    department_name = (
        assignment.department.name
        if assignment.department_id and assignment.department
        else assignment.department_name
    )
    return {
        'target_type': 'DEPARTMENT_ASSIGNMENT',
        'target_id': assignment.id,
        'target_name': department_name,
        'function_name': '',
        'team_name': '',
        'position_id': None,
        'activity': assignment.scale.activity,
        'department': assignment.scale_section.department,
    }


def _absence_notice_next_step(notice, target_type, activity=None):
    if notice.status != AbsenceNotice.Status.OPEN:
        return None
    if activity is not None and activity_has_occurred(activity):
        return None
    if target_type == 'PARTICIPATION':
        return 'CHOOSE_SUBSTITUTE'
    return 'REGISTER_ACKNOWLEDGMENT'


def _absence_notice_list_row(notice):
    target = _absence_notice_target(notice)
    activity = target['activity']
    department = target['department']
    return {
        'id': notice.id,
        'status': notice.status,
        'status_label': notice.get_status_display(),
        'created_at': iso_utc(notice.created_at),
        'closed_at': iso_utc(notice.closed_at),
        'has_reason': bool((notice.reason_text or '').strip()),
        'next_step': _absence_notice_next_step(
            notice, target['target_type'], activity,
        ),
        'target_type': target['target_type'],
        'target_id': target['target_id'],
        'target_name': target['target_name'],
        'function_name': target['function_name'],
        'team_name': target['team_name'],
        'position_id': target['position_id'],
        'activity': activity.id,
        'activity_title': activity.title,
        'activity_date': activity.occurrence_date.isoformat(),
        'activity_start_time': (
            activity.start_time.strftime('%H:%M')
            if activity.start_time else None
        ),
        'department': department.id,
        'department_name': department.name,
        'requested_by_name': _user_display_name(notice.requested_by),
        'owner_name': _user_display_name(notice.owner),
    }


class AbsenceNoticesView(APIView):
    """Lista ausências do escopo de quem gerencia a vaga/unidade (US4).

    Nunca devolve o motivo nem dados fora do escopo; cada item traz o próximo
    passo legível e a lista é paginada.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = get_active_church(request)
        user = request.user
        manage_scope = get_team_manage_scope(user, church)
        if (
            not manage_scope
            and not can_manage_church_activities(user, church)
            and not is_admin(user)
        ):
            _record_scope_denied(user, church, request)
            raise ScopeDenied()

        raw_status = request.query_params.get('status')
        if raw_status and raw_status not in AbsenceNotice.Status.values:
            raise ValidationError({
                'status': 'Informe um status válido.',
            })

        department_id = None
        raw_department = request.query_params.get('department')
        if raw_department:
            try:
                department_id = int(raw_department)
            except (TypeError, ValueError) as exc:
                raise ValidationError({
                    'department': 'Informe um departamento válido.',
                }) from exc
            department = Department.objects.filter(
                pk=department_id,
                church=church,
                deleted_at__isnull=True,
            ).first()
            if department is None:
                _record_scope_denied(
                    user, church, request, entity_id=department_id,
                )
                raise ScopeDenied()
            if department_id not in manage_scope:
                record_scope_denied(
                    actor=user, department=department, request=request,
                )
                raise ScopeDenied()

        month_range_dates = None
        raw_month = request.query_params.get('month')
        if raw_month:
            try:
                start = month_start_from_value(raw_month)
            except ValueError as exc:
                raise ValidationError({
                    'month': 'Informe o mês no formato AAAA-MM.',
                }) from exc
            month_range_dates = month_range(start)

        notices = AbsenceNotice.objects.filter(
            Q(participation__scale__activity__church=church)
            | Q(group_assignment__scale__activity__church=church)
            | Q(department_assignment__scale__activity__church=church)
        ).select_related(
            'participation__scale__activity',
            'participation__scale_section__department',
            'participation__position__function',
            'participation__position__team',
            'participation__collaborator__member',
            'group_assignment__scale__activity',
            'group_assignment__scale_section__department',
            'group_assignment__team',
            'department_assignment__scale__activity',
            'department_assignment__scale_section__department',
            'department_assignment__department',
            'requested_by',
            'owner',
        )
        if raw_status:
            notices = notices.filter(status=raw_status)
        if department_id is not None:
            notices = notices.filter(
                Q(participation__scale_section__department_id=department_id)
                | Q(
                    group_assignment__scale_section__department_id=(
                        department_id
                    ),
                )
                | Q(
                    department_assignment__scale_section__department_id=(
                        department_id
                    ),
                ),
            )
        if month_range_dates is not None:
            first, last = month_range_dates
            notices = notices.filter(
                Q(
                    participation__scale__activity__occurrence_date__range=(
                        first, last,
                    ),
                )
                | Q(
                    group_assignment__scale__activity__occurrence_date__range=(
                        first, last,
                    ),
                )
                | Q(
                    department_assignment__scale__activity__occurrence_date__range=(
                        first, last,
                    ),
                ),
            )

        rows = []
        for notice in notices.order_by('-created_at', '-id'):
            if not can_manage_absence_notice(user, notice):
                continue
            rows.append(_absence_notice_list_row(notice))
        rows.sort(key=lambda row: row['status'] != AbsenceNotice.Status.OPEN)

        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(rows, request, view=self)
        serializer = AbsenceNoticeListSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class ParticipationViewSet(viewsets.GenericViewSet):
    """Confirmação e aviso de ausência da participação pela liderança.

    Somente a gestão plena do departamento (incluindo a coordenação da
    atividade designada em função de culto) e ADMIN registram confirmação ou
    ausência em nome da pessoa (inclusive de quem não tem conta). O
    autoatendimento foi removido em 2026-12-21; toda ação é auditada sem
    expor motivo ou dados pessoais.
    """

    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'head', 'options']

    def _participation(self, pk):
        church = get_active_church(self.request)
        participation = Participation.objects.filter(
            pk=pk, scale__activity__church=church,
        ).select_related(
            'scale__activity',
            'scale_section',
            'position__department',
            'position__team',
            'position__function',
            'collaborator__member',
            'confirmed_by',
        ).first()
        if participation is None:
            raise Http404
        return participation

    def _require_leader_scope(self, participation, request):
        if not can_manage_participation(request.user, participation):
            _record_participation_denied(
                request.user, participation, request,
            )
            raise ScopeDenied()

    @staticmethod
    def _require_published(participation):
        if participation.scale.status != Scale.Status.PUBLISHED:
            raise ScaleNotPublished()

    @staticmethod
    def _require_not_occurred(participation):
        _require_activity_not_occurred(participation.scale.activity)

    @action(detail=True, methods=['post'], url_path='confirm-on-behalf')
    def confirm_on_behalf(self, request, pk=None):
        participation = self._participation(pk)
        self._require_leader_scope(participation, request)
        self._require_not_occurred(participation)
        self._require_published(participation)
        undo = bool(request.data.get('undo'))
        if undo:
            if participation.status != Participation.Status.CONFIRMED:
                raise ParticipationNotConfirmed()
            participation.status = Participation.Status.PENDING
            participation.source = Participation.Source.APP
            participation.confirmed_by = None
            participation.confirmed_at = None
        elif (
            participation.status != Participation.Status.CONFIRMED
            or participation.source != Participation.Source.LEADER
        ):
            participation.status = Participation.Status.CONFIRMED
            participation.source = Participation.Source.LEADER
            participation.confirmed_by = request.user
            participation.confirmed_at = timezone.now()
        participation.save(update_fields=[
            'status', 'source', 'confirmed_by', 'confirmed_at', 'updated_at',
        ])
        metadata = {'source': 'leader'}
        if undo:
            metadata['reason_code'] = 'undo'
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            actor=request.user,
            church=participation.scale.activity.church,
            entity_type=AuditEvent.EntityType.PARTICIPATION,
            entity_id=participation.id,
            metadata=metadata,
            request=request,
        )
        pending_service.refresh_pending_acknowledgment(
            participation.scale.activity, request=request,
        )
        return Response(
            ParticipationStatusSerializer(
                _participation_payload(participation),
            ).data,
        )

    @action(detail=True, methods=['post'])
    def absence(self, request, pk=None):
        participation = self._participation(pk)
        self._require_leader_scope(participation, request)
        self._require_not_occurred(participation)
        self._require_published(participation)
        if AbsenceNotice.objects.filter(
            participation=participation,
        ).exists():
            raise AbsenceAlreadyOpen()
        reason = (request.data.get('reason') or '').strip()
        with transaction.atomic():
            notice = AbsenceNotice.objects.create(
                participation=participation,
                requested_by=request.user,
                owner=request.user,
                reason_text=reason,
            )
            participation.status = Participation.Status.ABSENCE_NOTICED
            participation.save(update_fields=['status', 'updated_at'])
        audit.record_event(
            action=AuditEvent.Action.ABSENCE_NOTICED,
            actor=request.user,
            church=participation.scale.activity.church,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=notice.id,
            metadata={'source': 'leader'},
            request=request,
        )
        pending_service.refresh_pending_acknowledgment(
            participation.scale.activity, request=request,
        )
        payload = {
            **_absence_notice_response_payload(notice, request.user),
            'participation': _participation_payload(participation),
        }
        return Response(
            AbsenceNoticeResponseSerializer(payload).data,
            status=status.HTTP_201_CREATED,
        )


class GroupAssignmentViewSet(viewsets.GenericViewSet):
    """Confirmação e ausência de um grupo escalado como unidade.

    Somente a gestão plena do departamento (incluindo a coordenação da
    atividade designada em função de culto) e ADMIN registram em nome do
    grupo; liderança de grupo e voluntário não têm essa ação. Toda ação é
    auditada sem expor motivo ou dados pessoais.
    """

    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'head', 'options']

    def _assignment(self, pk):
        church = get_active_church(self.request)
        assignment = GroupAssignment.objects.filter(
            pk=pk, scale__activity__church=church,
        ).select_related(
            'scale__activity',
            'scale_section__department',
            'team',
            'confirmed_by',
        ).first()
        if assignment is None:
            raise Http404
        return assignment

    def _require_leader_scope(self, assignment, request):
        if not can_manage_group_assignment(request.user, assignment):
            _record_group_assignment_denied(
                request.user, assignment, request,
            )
            raise ScopeDenied()

    @staticmethod
    def _require_published(assignment):
        if assignment.scale.status != Scale.Status.PUBLISHED:
            raise ScaleNotPublished()

    @staticmethod
    def _require_not_occurred(assignment):
        _require_activity_not_occurred(assignment.scale.activity)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        assignment = self._assignment(pk)
        self._require_leader_scope(assignment, request)
        self._require_not_occurred(assignment)
        self._require_published(assignment)
        undo = bool(request.data.get('undo'))
        if undo:
            if assignment.status != GroupAssignment.Status.CONFIRMED:
                raise GroupAssignmentNotConfirmed()
            assignment.status = GroupAssignment.Status.PENDING
            assignment.source = GroupAssignment.Source.APP
            assignment.confirmed_by = None
            assignment.confirmed_at = None
        elif (
            assignment.status != GroupAssignment.Status.CONFIRMED
            or assignment.source != GroupAssignment.Source.LEADER
        ):
            assignment.status = GroupAssignment.Status.CONFIRMED
            assignment.source = GroupAssignment.Source.LEADER
            assignment.confirmed_by = request.user
            assignment.confirmed_at = timezone.now()
        assignment.save(update_fields=[
            'status', 'source', 'confirmed_by', 'confirmed_at', 'updated_at',
        ])
        metadata = {'source': 'leader'}
        if undo:
            metadata['reason_code'] = 'undo'
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            actor=request.user,
            church=assignment.scale.activity.church,
            entity_type=AuditEvent.EntityType.GROUP_ASSIGNMENT,
            entity_id=assignment.id,
            metadata=metadata,
            request=request,
        )
        pending_service.refresh_pending_acknowledgment(
            assignment.scale.activity, request=request,
        )
        return Response(
            GroupAssignmentStatusSerializer(
                _group_assignment_payload(assignment),
            ).data,
        )

    @action(detail=True, methods=['post'])
    def absence(self, request, pk=None):
        assignment = self._assignment(pk)
        self._require_leader_scope(assignment, request)
        self._require_not_occurred(assignment)
        self._require_published(assignment)
        if AbsenceNotice.objects.filter(
            group_assignment=assignment,
        ).exists():
            raise AbsenceAlreadyOpen()
        reason = (request.data.get('reason') or '').strip()
        with transaction.atomic():
            notice = AbsenceNotice.objects.create(
                group_assignment=assignment,
                requested_by=request.user,
                owner=request.user,
                reason_text=reason,
            )
            assignment.status = GroupAssignment.Status.ABSENCE_NOTICED
            assignment.save(update_fields=['status', 'updated_at'])
        audit.record_event(
            action=AuditEvent.Action.ABSENCE_NOTICED,
            actor=request.user,
            church=assignment.scale.activity.church,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=notice.id,
            metadata={'source': 'leader'},
            request=request,
        )
        pending_service.refresh_pending_acknowledgment(
            assignment.scale.activity, request=request,
        )
        payload = {
            **_absence_notice_response_payload(notice, request.user),
            'participation': None,
            'group_assignment': _group_assignment_payload(assignment),
        }
        return Response(
            AbsenceNoticeResponseSerializer(payload).data,
            status=status.HTTP_201_CREATED,
        )


class DepartmentAssignmentViewSet(viewsets.GenericViewSet):
    """Confirmação e ausência de um departamento responsável como unidade.

    Mesma regra da US3: somente gestão plena do departamento (incluindo a
    coordenação da atividade designada em função de culto) e ADMIN registram
    em nome da unidade; liderança de grupo e voluntário não têm essa ação.
    """

    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'head', 'options']

    def _assignment(self, pk):
        church = get_active_church(self.request)
        assignment = DepartmentAssignment.objects.filter(
            pk=pk, scale__activity__church=church,
        ).select_related(
            'scale__activity',
            'scale_section__department',
            'department',
            'confirmed_by',
        ).first()
        if assignment is None:
            raise Http404
        return assignment

    def _require_leader_scope(self, assignment, request):
        if not can_manage_department_assignment(request.user, assignment):
            _record_department_assignment_denied(
                request.user, assignment, request,
            )
            raise ScopeDenied()

    @staticmethod
    def _require_published(assignment):
        if assignment.scale.status != Scale.Status.PUBLISHED:
            raise ScaleNotPublished()

    @staticmethod
    def _require_not_occurred(assignment):
        _require_activity_not_occurred(assignment.scale.activity)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        assignment = self._assignment(pk)
        self._require_leader_scope(assignment, request)
        self._require_not_occurred(assignment)
        self._require_published(assignment)
        undo = bool(request.data.get('undo'))
        if undo:
            if assignment.status != DepartmentAssignment.Status.CONFIRMED:
                raise DepartmentAssignmentNotConfirmed()
            assignment.status = DepartmentAssignment.Status.PENDING
            assignment.source = DepartmentAssignment.Source.APP
            assignment.confirmed_by = None
            assignment.confirmed_at = None
        elif (
            assignment.status != DepartmentAssignment.Status.CONFIRMED
            or assignment.source != DepartmentAssignment.Source.LEADER
        ):
            assignment.status = DepartmentAssignment.Status.CONFIRMED
            assignment.source = DepartmentAssignment.Source.LEADER
            assignment.confirmed_by = request.user
            assignment.confirmed_at = timezone.now()
        assignment.save(update_fields=[
            'status', 'source', 'confirmed_by', 'confirmed_at', 'updated_at',
        ])
        metadata = {'source': 'leader'}
        if undo:
            metadata['reason_code'] = 'undo'
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_CONFIRMED_ON_BEHALF,
            actor=request.user,
            church=assignment.scale.activity.church,
            entity_type=AuditEvent.EntityType.DEPARTMENT_ASSIGNMENT,
            entity_id=assignment.id,
            metadata=metadata,
            request=request,
        )
        pending_service.refresh_pending_acknowledgment(
            assignment.scale.activity, request=request,
        )
        return Response(
            DepartmentAssignmentStatusSerializer(
                _department_assignment_payload(assignment),
            ).data,
        )

    @action(detail=True, methods=['post'])
    def absence(self, request, pk=None):
        assignment = self._assignment(pk)
        self._require_leader_scope(assignment, request)
        self._require_not_occurred(assignment)
        self._require_published(assignment)
        if AbsenceNotice.objects.filter(
            department_assignment=assignment,
        ).exists():
            raise AbsenceAlreadyOpen()
        reason = (request.data.get('reason') or '').strip()
        with transaction.atomic():
            notice = AbsenceNotice.objects.create(
                department_assignment=assignment,
                requested_by=request.user,
                owner=request.user,
                reason_text=reason,
            )
            assignment.status = (
                DepartmentAssignment.Status.ABSENCE_NOTICED
            )
            assignment.save(update_fields=['status', 'updated_at'])
        audit.record_event(
            action=AuditEvent.Action.ABSENCE_NOTICED,
            actor=request.user,
            church=assignment.scale.activity.church,
            entity_type=AuditEvent.EntityType.ABSENCE,
            entity_id=notice.id,
            metadata={'source': 'leader'},
            request=request,
        )
        pending_service.refresh_pending_acknowledgment(
            assignment.scale.activity, request=request,
        )
        payload = {
            **_absence_notice_response_payload(notice, request.user),
            'participation': None,
            'group_assignment': None,
            'department_assignment': _department_assignment_payload(
                assignment,
            ),
        }
        return Response(
            AbsenceNoticeResponseSerializer(payload).data,
            status=status.HTTP_201_CREATED,
        )


class SectorViewSet(viewsets.ReadOnlyModelViewSet):
    """Setores ativos da igreja ativa (seletor opcional do departamento)."""

    permission_classes = [IsAuthenticated]
    serializer_class = SectorSerializer

    def get_queryset(self):
        church = get_active_church(self.request)
        if not can_read_church(self.request.user, church):
            audit.record_event(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=self.request.user,
                church=church,
                entity_type=AuditEvent.EntityType.SCOPE,
                metadata={'reason_code': 'scope_denied'},
                request=self.request,
            )
            raise ScopeDenied()
        return Sector.objects.filter(
            church=church, is_active=True,
        ).order_by('name')


# --------------------------------------------------------------------------- #
# US5 — motivo da ausência e configurações da igreja
# --------------------------------------------------------------------------- #
class AbsenceNoticeReasonView(APIView):
    """Motivo da ausência somente para quem gerencia o escopo (US5).

    A leitura e a negativa são auditadas sem o texto do motivo. Só devolve
    `id`, `reason_text` e `has_reason`; nunca loga o conteúdo.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        church = get_active_church(request)
        notice = (
            AbsenceNotice.objects.filter(
                Q(participation__scale__activity__church=church)
                | Q(group_assignment__scale__activity__church=church)
                | Q(department_assignment__scale__activity__church=church),
                pk=pk,
            )
            .select_related(
                'participation__scale__activity__church',
                'participation__scale_section__department__church',
                'participation__position__department__church',
                'participation__position__activity',
                'participation__position__function__team',
                'participation__position__team',
                'group_assignment__scale__activity__church',
                'group_assignment__scale_section__department__church',
                'group_assignment__team__department__church',
                'department_assignment__scale__activity__church',
                'department_assignment__scale_section__department__church',
                'department_assignment__department__church',
            )
            .first()
        )
        if notice is None:
            raise Http404
        payload = absence_notice_reason_payload(
            notice, request.user, request=request,
        )
        return Response({
            'id': payload['id'],
            'reason_text': payload['reason_text'],
            'has_reason': payload['has_reason'],
        })


class SettingsView(APIView):
    """Configuração da igreja (US5): leitura e edição pela gestão da igreja."""

    permission_classes = [IsAuthenticated]

    def _require_management(self, request):
        church = get_active_church(request)
        if not can_manage_church_activities(request.user, church):
            audit.record_event(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=request.user,
                church=church,
                entity_type=AuditEvent.EntityType.SCOPE,
                metadata={'reason_code': 'scope_denied'},
                request=request,
            )
            raise ScopeDenied()
        return church

    def get(self, request):
        church = self._require_management(request)
        settings = SchedulingSettings.for_church(church)
        return Response(settings_payload(settings))

    def patch(self, request):
        church = self._require_management(request)
        serializer = SettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        settings = SchedulingSettings.for_church(church)
        for field, value in serializer.validated_data.items():
            setattr(settings, field, value)
        settings.updated_by = request.user
        settings.save()
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            actor=request.user,
            church=church,
            entity_type=AuditEvent.EntityType.CHURCH,
            entity_id=church.id,
            metadata={'source': 'settings'},
            request=request,
        )
        return Response(settings_payload(settings))


# --------------------------------------------------------------------------- #
# US6 — escopos de departamento e setor
# --------------------------------------------------------------------------- #
class _ScopeRoleViewSet(viewsets.ModelViewSet):
    """CRUD de escopos (DepartmentRole/SectorRole) pela gestão da igreja.

    Ninguém altera o próprio escopo (nem ADMIN); toda negação e toda mudança
    são auditadas sem PII.
    """

    permission_classes = [IsAuthenticated]
    pagination_class = None
    scope_type = ''
    church_path = ''
    model = None

    def _record_denied(self, request, church, *, entity_id=None):
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            result=AuditEvent.Result.DENIED,
            actor=request.user,
            church=church,
            entity_type=AuditEvent.EntityType.SCOPE,
            entity_id=entity_id,
            metadata={'reason_code': 'scope_denied'},
            request=request,
        )

    def _require_manager(self, request):
        church = get_active_church(request)
        if not can_manage_church_activities(request.user, church):
            self._record_denied(request, church)
            raise ScopeDenied()
        return church

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self._church = self._require_manager(request)

    def get_queryset(self):
        queryset = self.model.objects.filter(
            **{f'{self.church_path}__church': self._church},
        ).select_related(self.church_path, 'user').order_by('id')
        raw = self.request.query_params.get(self.church_path)
        if raw:
            try:
                value = int(raw)
            except (TypeError, ValueError) as exc:
                raise ValidationError({
                    self.church_path: 'Informe um valor válido.',
                }) from exc
            queryset = queryset.filter(**{f'{self.church_path}_id': value})
        return queryset

    def _role_church(self, role):
        return getattr(role, self.church_path).church

    def _record_changed(self, request, role, reason_code):
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            actor=request.user,
            church=self._role_church(role),
            entity_type=AuditEvent.EntityType.SCOPE,
            entity_id=role.pk,
            metadata={
                'scope_type': self.scope_type,
                'reason_code': reason_code,
            },
            request=request,
        )

    def _raw_user_id(self, request):
        data = getattr(request, 'data', None)
        if not isinstance(data, dict):
            return None
        raw = data.get('user')
        if isinstance(raw, bool):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def _deny_self_request(self, request):
        if self._raw_user_id(request) == request.user.pk:
            self._record_denied(request, self._church)
            raise ScopeDenied()

    def create(self, request, *args, **kwargs):
        self._deny_self_request(request)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        self._deny_self_request(request)
        instance = self.get_object()
        if instance.user_id == request.user.pk:
            self._record_denied(
                request, self._church, entity_id=instance.pk,
            )
            raise ScopeDenied()
        return super().update(request, *args, **kwargs)

    def perform_create(self, serializer):
        target_user = serializer.validated_data.get('user')
        if target_user is not None and target_user.pk == self.request.user.pk:
            self._record_denied(self.request, self._church)
            raise ScopeDenied()
        role = serializer.save()
        self._record_changed(self.request, role, 'role_granted')

    def perform_update(self, serializer):
        instance = serializer.instance
        target_user = serializer.validated_data.get(
            'user', instance.user,
        )
        if (
            instance.user_id == self.request.user.pk
            or target_user.pk == self.request.user.pk
        ):
            self._record_denied(
                self.request, self._church, entity_id=instance.pk,
            )
            raise ScopeDenied()
        role = serializer.save()
        self._record_changed(self.request, role, 'role_updated')

    def perform_destroy(self, instance):
        if instance.user_id == self.request.user.pk:
            self._record_denied(
                self.request, self._church, entity_id=instance.pk,
            )
            raise ScopeDenied()
        role_id = instance.pk
        church = self._role_church(instance)
        instance.delete()
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
            actor=self.request.user,
            church=church,
            entity_type=AuditEvent.EntityType.SCOPE,
            entity_id=role_id,
            metadata={
                'scope_type': self.scope_type,
                'reason_code': 'role_revoked',
            },
            request=self.request,
        )


class DepartmentRoleViewSet(_ScopeRoleViewSet):
    serializer_class = DepartmentRoleSerializer
    model = DepartmentRole
    scope_type = 'department'
    church_path = 'department'


class SectorRoleViewSet(_ScopeRoleViewSet):
    serializer_class = SectorRoleSerializer
    model = SectorRole
    scope_type = 'sector'
    church_path = 'sector'


class ScopeUsersView(APIView):
    """Busca pessoas ativas da igreja ativa para conceder escopos (US6).

    Busca por nome ao digitar (`?search=`), sem enumerar com busca vazia,
    limite de 20 resultados, resposta mínima (`id`, `name`, `photo_url`).
    O termo nunca é registrado em auditoria ou logs.
    """

    permission_classes = [IsAuthenticated]
    MAX_RESULTS = 20

    def get(self, request):
        church = get_active_church(request)
        if not can_manage_church_activities(request.user, church):
            audit.record_event(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                result=AuditEvent.Result.DENIED,
                actor=request.user,
                church=church,
                entity_type=AuditEvent.EntityType.SCOPE,
                metadata={'reason_code': 'scope_denied'},
                request=request,
            )
            raise ScopeDenied()
        search = (request.query_params.get('search') or '').strip()
        if not search:
            return Response([])
        users = list(
            User.objects.filter(
                Q(church_memberships__church=church)
                | Q(member_profile__church=church),
                is_active=True,
                name__icontains=search,
            )
            .distinct()
            .order_by('name', 'id')[:self.MAX_RESULTS]
        )
        members_by_user = {
            member.user_id: member
            for member in Member.objects.filter(
                church=church, user_id__in=[user.id for user in users],
            ).only('id', 'user_id', 'photo')
        }
        return Response([
            {
                'id': user.id,
                'name': user.name or 'Usuário sem nome',
                'photo_url': member_photo_url(
                    members_by_user.get(user.id), request,
                ),
            }
            for user in users
        ])


# --------------------------------------------------------------------------- #
# US7 — exportação pessoal e histórico legado
# --------------------------------------------------------------------------- #
class MyScheduleExportView(APIView):
    """Exporta a própria escala em texto e dados para PDF/imagem (US7)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        church = get_active_church(request)
        data = build_my_schedule_export(
            church, request.user, request=request,
        )
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_EXPORTED,
            actor=request.user,
            church=church,
            entity_type=AuditEvent.EntityType.EXPORT,
            metadata={
                'source': 'my_schedule',
                'channel': 'personal',
                'count': len(data['participations']),
            },
            request=request,
        )
        return Response({
            'text': data['text'],
            'version': data['version'],
            'updated_at': data['updated_at'],
            'official_url': data['official_url'],
            'church_name': data['church_name'],
            'logo_url': data['logo_url'],
            'participations': data['participations'],
        })


class LegacyViewSet(viewsets.ReadOnlyModelViewSet):
    """Histórico legado somente leitura, restrito à igreja ativa (US7)."""

    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = LegacyScaleSerializer

    def _deny(self, request, church, entity_id=None):
        audit.record_event(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            result=AuditEvent.Result.DENIED,
            actor=request.user,
            church=church,
            entity_type=AuditEvent.EntityType.SCOPE,
            entity_id=entity_id,
            metadata={'reason_code': 'scope_denied'},
            request=request,
        )

    def _visible_department_names(self, request, church):
        if can_read_church(request.user, church):
            return None
        names = list(
            get_visible_departments(request.user, church).values_list(
                'name', flat=True,
            ),
        )
        if not names:
            self._deny(request, church)
            raise ScopeDenied()
        return names

    def _department_from_query(self, request, church, raw):
        try:
            department_id = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError({
                'department': 'Informe um departamento válido.',
            }) from exc
        department = Department.objects.filter(
            pk=department_id, church=church, deleted_at__isnull=True,
        ).first()
        if department is None:
            self._deny(request, church, entity_id=department_id)
            raise ScopeDenied()
        if not can_read_church(request.user, church):
            if not get_visible_departments(
                request.user, church,
            ).filter(pk=department.id).exists():
                self._deny(request, church, entity_id=department.id)
                raise ScopeDenied()
        return department

    def get_queryset(self):
        request = self.request
        church = get_active_church(request)
        names = self._visible_department_names(request, church)
        queryset = (
            LegacyScale.objects.filter(church=church)
            .prefetch_related('assignments')
            .order_by('-date', '-id')
        )
        raw_department = request.query_params.get('department')
        if raw_department:
            department = self._department_from_query(
                request, church, raw_department,
            )
            queryset = queryset.filter(
                assignments__ministry_name__iexact=department.name,
            ).distinct()
        elif names is not None:
            queryset = queryset.filter(
                assignments__ministry_name__in=names,
            ).distinct()
        raw_month = request.query_params.get('month')
        if raw_month:
            try:
                start = month_start_from_value(raw_month)
            except ValueError as exc:
                raise ValidationError({
                    'month': 'Informe o mês no formato AAAA-MM.',
                }) from exc
            queryset = queryset.filter(
                date__year=start.year, date__month=start.month,
            )
        return queryset

    def retrieve(self, request, *args, **kwargs):
        church = get_active_church(request)
        legacy = (
            LegacyScale.objects.filter(pk=kwargs.get('pk'), church=church)
            .prefetch_related('assignments')
            .first()
        )
        if legacy is None:
            raise Http404
        names = self._visible_department_names(request, church)
        if names is not None:
            visible = {name.strip().lower() for name in names}
            matched = any(
                (assignment.ministry_name or '').strip().lower() in visible
                for assignment in legacy.assignments.all()
            )
            if not matched:
                self._deny(request, church, entity_id=legacy.id)
                raise ScopeDenied()
        return Response(self.get_serializer(legacy).data)
