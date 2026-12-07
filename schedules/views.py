"""Views da Central de Escalas.

Todos os recursos são escopados pela igreja ativa. A leitura é liberada para
membros da igreja; a escrita é decidida por objeto (gestor do departamento ou
o próprio colaborador, quando aplicável).
"""
from datetime import date

from django.db import models as django_models
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import recurrence, reports, services, whatsapp
from .models import (
    Department,
    DepartmentMember,
    DepartmentTeam,
    Schedule,
    ScheduleActivity,
    ScheduleAllocation,
    ScheduleNotification,
    ScheduleRevision,
    ScheduleRole,
    ScheduleSwap,
    Unavailability,
)
from .permissions import (
    IsAllocationOwnerOrManager,
    IsNotificationRecipient,
    IsSwapParticipantOrManager,
    IsUnavailabilityOwnerOrManager,
    SchedulesAccessPermission,
    is_manager,
    member_profile,
    owns_allocation,
)
from .serializers import (
    AttendanceStatusSerializer,
    ConfirmationStatusSerializer,
    DepartmentMemberSerializer,
    DepartmentSerializer,
    DepartmentTeamSerializer,
    ScheduleActivitySerializer,
    ScheduleAllocationSerializer,
    ScheduleNotificationSerializer,
    ScheduleRevisionSerializer,
    ScheduleRoleSerializer,
    ScheduleSerializer,
    ScheduleSwapSerializer,
    SwapNoteSerializer,
    UnavailabilitySerializer,
)


def _active_church(request):
    return getattr(request.user, 'church', None)


def _filter_by_month(qs, query_params, field):
    month = query_params.get('month')
    if month and len(month) == 7 and month[4] == '-':
        year, _, month_num = month.partition('-')
        try:
            return qs.filter(
                **{f'{field}__year': int(year), f'{field}__month': int(month_num)},
            )
        except (TypeError, ValueError):
            return qs
    return qs


class DepartmentViewSet(viewsets.ModelViewSet):
    serializer_class = DepartmentSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return Department.objects.none()
        qs = Department.objects.filter(church=church).annotate(
            schedule_count=django_models.Count('schedules'),
        )
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(pk=department)
        if self.request.query_params.get('active') in ('1', 'true', 'True'):
            qs = qs.filter(is_active=True)
        return qs.prefetch_related('teams', 'roles')

    def perform_create(self, serializer):
        serializer.save(church=_active_church(self.request))


class DepartmentTeamViewSet(viewsets.ModelViewSet):
    serializer_class = DepartmentTeamSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return DepartmentTeam.objects.none()
        qs = DepartmentTeam.objects.filter(department__church=church)
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(department_id=department)
        return qs.select_related('department')


class ScheduleRoleViewSet(viewsets.ModelViewSet):
    serializer_class = ScheduleRoleSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return ScheduleRole.objects.none()
        qs = ScheduleRole.objects.filter(department__church=church)
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(department_id=department)
        return qs.select_related('department')


class DepartmentMemberViewSet(viewsets.ModelViewSet):
    serializer_class = DepartmentMemberSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return DepartmentMember.objects.none()
        qs = DepartmentMember.objects.filter(
            department__church=church,
        ).select_related('department', 'member').prefetch_related('teams')
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(department_id=department)
        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param)
        level = self.request.query_params.get('level')
        if level:
            qs = qs.filter(level=level)
        team = self.request.query_params.get('team')
        if team:
            qs = qs.filter(teams__id=team)
        search = self.request.query_params.get('q')
        if search:
            qs = qs.filter(
                django_models.Q(member__name__icontains=search)
                | django_models.Q(member__email__icontains=search),
            )
        return qs.distinct()


class ScheduleActivityViewSet(viewsets.ModelViewSet):
    serializer_class = ScheduleActivitySerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return ScheduleActivity.objects.none()
        qs = ScheduleActivity.objects.filter(
            department__church=church,
        ).select_related('department', 'calendar_event')
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(department_id=department)
        qs = _filter_by_month(qs, self.request.query_params, 'start_at')
        search = self.request.query_params.get('q')
        if search:
            qs = qs.filter(title__icontains=search)
        return qs


class ScheduleViewSet(viewsets.ModelViewSet):
    serializer_class = ScheduleSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return Schedule.objects.none()
        qs = Schedule.objects.filter(church=church).select_related(
            'department', 'activity',
        ).prefetch_related(
            'allocations__department_member__member', 'allocations__role',
        )
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(department_id=department)
        activity = self.request.query_params.get('activity')
        if activity:
            qs = qs.filter(activity_id=activity)
        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param)
        qs = _filter_by_month(qs, self.request.query_params, 'period_start')
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        schedule = serializer.save()
        services.revise_published_schedule(
            schedule,
            self.request.user,
            reason='Atualização da escala',
            request=self.request,
        )

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        """Publica a escala e grava uma revisão imutável."""
        schedule = self.get_object()
        reason = (request.data.get('reason') or '').strip()
        revision = services.publish_schedule(
            schedule, request.user, reason=reason, request=request,
        )
        return Response(
            ScheduleRevisionSerializer(revision).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=['get'], url_path='whatsapp-links')
    def whatsapp_links(self, request, pk=None):
        """Links wa.me para avisar os escalados pelo WhatsApp (gestor)."""
        schedule = self.get_object()
        if not is_manager(request.user, schedule.department):
            raise PermissionDenied(
                'Apenas gestores do departamento geram links de WhatsApp.',
            )
        return Response({'links': whatsapp.schedule_whatsapp_links(schedule)})


class ScheduleAllocationViewSet(viewsets.ModelViewSet):
    serializer_class = ScheduleAllocationSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_permissions(self):
        if self.action == 'confirm':
            return [IsAllocationOwnerOrManager()]
        return [SchedulesAccessPermission()]

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return ScheduleAllocation.objects.none()
        qs = ScheduleAllocation.objects.filter(
            schedule__church=church,
        ).select_related(
            'schedule__activity', 'schedule__department',
            'department_member__member', 'role',
        )
        if self.request.query_params.get('include_superseded') not in (
            '1', 'true', 'True',
        ):
            qs = qs.filter(superseded_by__isnull=True)
        schedule = self.request.query_params.get('schedule')
        if schedule:
            qs = qs.filter(schedule_id=schedule)
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(schedule__department_id=department)
        department_member = self.request.query_params.get('department_member')
        if department_member:
            qs = qs.filter(department_member_id=department_member)
        confirmation = self.request.query_params.get('confirmation_status')
        if confirmation:
            qs = qs.filter(confirmation_status=confirmation)
        attendance = self.request.query_params.get('attendance_status')
        if attendance:
            qs = qs.filter(attendance_status=attendance)
        upcoming = self.request.query_params.get('upcoming')
        if upcoming in ('1', 'true', 'True'):
            qs = qs.filter(schedule__activity__start_at__gte=timezone.now())
        return qs

    def perform_create(self, serializer):
        allocation = serializer.save()
        if allocation.schedule.status == Schedule.Status.PUBLISHED:
            services.revise_published_schedule(
                allocation.schedule,
                self.request.user,
                reason='Nova alocação',
                request=self.request,
                affected_allocation_ids=[allocation.pk],
            )

    def perform_destroy(self, instance):
        schedule = instance.schedule
        allocation_id = instance.pk
        instance.delete()
        if schedule.status == Schedule.Status.PUBLISHED:
            services.revise_published_schedule(
                schedule,
                self.request.user,
                reason='Alocação removida',
                request=self.request,
                affected_allocation_ids=[allocation_id],
            )

    @action(detail=False, methods=['get'])
    def mine(self, request):
        """Alocações ativas do próprio colaborador."""
        member = member_profile(request.user)
        if member is None:
            return Response([])
        qs = self.filter_queryset(self.get_queryset()).filter(
            department_member__member=member,
        )
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        allocation = self.get_object()
        payload = ConfirmationStatusSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        services.set_allocation_confirmation(
            allocation,
            payload.validated_data['status'],
            request.user,
            request=request,
        )
        return Response(self.get_serializer(allocation).data)

    @action(detail=True, methods=['post'])
    def attendance(self, request, pk=None):
        """Registro de presença: exclusivo de gestores do departamento."""
        allocation = self.get_object()
        if not is_manager(request.user, allocation.schedule.department):
            return Response(
                {'detail': 'Apenas gestores registram presença.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = AttendanceStatusSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        services.set_allocation_attendance(
            allocation,
            payload.validated_data['status'],
            request.user,
            request=request,
        )
        return Response(self.get_serializer(allocation).data)

    @action(detail=True, methods=['get'])
    def conflicts(self, request, pk=None):
        allocation = self.get_object()
        department = allocation.schedule.department
        if not (
            is_manager(request.user, department)
            or owns_allocation(request.user, allocation)
        ):
            return Response(
                {'detail': 'Sem permissão para consultar conflitos.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        items = services.collect_conflicts(
            allocation.department_member,
            allocation.schedule.activity,
            exclude_allocation=allocation,
        )
        return Response({
            'conflicts': items,
            'has_blocking': services.has_blocking(items),
        })


class ScheduleSwapViewSet(viewsets.ModelViewSet):
    serializer_class = ScheduleSwapSerializer
    permission_classes = [IsSwapParticipantOrManager]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return ScheduleSwap.objects.none()
        qs = ScheduleSwap.objects.filter(
            allocation__schedule__church=church,
        ).select_related(
            'allocation__schedule', 'allocation__department_member__member',
            'substitute__member', 'requested_by', 'resolved_by',
        )
        state_param = self.request.query_params.get('state')
        if state_param:
            qs = qs.filter(state=state_param)
        allocation = self.request.query_params.get('allocation')
        if allocation:
            qs = qs.filter(allocation_id=allocation)
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(allocation__schedule__department_id=department)
        if not is_manager(self.request.user):
            member = member_profile(self.request.user)
            condition = django_models.Q(requested_by=self.request.user)
            if member is not None:
                condition |= django_models.Q(
                    allocation__department_member__member=member,
                )
                condition |= django_models.Q(substitute__member=member)
            qs = qs.filter(condition)
        else:
            mine = self.request.query_params.get('mine')
            if mine in ('1', 'true', 'True'):
                member = member_profile(self.request.user)
                condition = django_models.Q(requested_by=self.request.user)
                if member is not None:
                    condition |= django_models.Q(
                        allocation__department_member__member=member,
                    )
                    condition |= django_models.Q(substitute__member=member)
                qs = qs.filter(condition)
        return qs.distinct()

    def _note(self, request):
        payload = SwapNoteSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        return payload.validated_data.get('note', '')

    @action(detail=True, methods=['post'])
    def accept(self, request, pk=None):
        swap = self.get_object()
        department = swap.allocation.schedule.department
        member = member_profile(request.user)
        is_substitute = bool(
            swap.substitute is not None
            and member is not None
            and swap.substitute.member_id == member.id
        )
        if not (is_substitute or is_manager(request.user, department)):
            return Response(
                {'detail': 'Apenas o substituto pode aceitar.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if swap.substitute is None:
            return Response(
                {'detail': 'A troca ainda não tem substituto definido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if swap.state not in (
            ScheduleSwap.State.PENDING,
            ScheduleSwap.State.AWAITING_SUBSTITUTE,
            ScheduleSwap.State.AWAITING_APPROVAL,
        ):
            return Response(
                {'detail': 'Esta troca não pode mais ser aceita.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        swap, conflicts = services.approve_swap(
            swap, request.user, note=self._note(request), request=request,
        )
        return Response({
            'swap': self.get_serializer(swap).data,
            'conflicts': conflicts,
        })

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        """Aprovação por gestor, sobrescrevendo conflitos bloqueantes."""
        swap = self.get_object()
        department = swap.allocation.schedule.department
        if not is_manager(request.user, department):
            return Response(
                {'detail': 'Apenas gestores aprovam trocas.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if swap.substitute is None:
            return Response(
                {'detail': 'Defina um substituto antes de aprovar.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if swap.state == ScheduleSwap.State.APPROVED:
            return Response(
                {'detail': 'Troca já aprovada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        swap, conflicts = services.approve_swap(
            swap, request.user, note=self._note(request),
            request=request, force=True,
        )
        return Response({
            'swap': self.get_serializer(swap).data,
            'conflicts': conflicts,
        })

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        swap = self.get_object()
        department = swap.allocation.schedule.department
        member = member_profile(request.user)
        is_substitute = bool(
            swap.substitute is not None
            and member is not None
            and swap.substitute.member_id == member.id
        )
        if not (is_substitute or is_manager(request.user, department)):
            return Response(
                {'detail': 'Apenas o substituto pode recusar.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if swap.state in (
            ScheduleSwap.State.APPROVED,
            ScheduleSwap.State.DECLINED,
            ScheduleSwap.State.CANCELLED,
        ):
            return Response(
                {'detail': 'Esta troca já foi encerrada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        services.close_swap(
            swap, ScheduleSwap.State.DECLINED, request.user,
            note=self._note(request), request=request,
        )
        return Response(self.get_serializer(swap).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        swap = self.get_object()
        department = swap.allocation.schedule.department
        if not (
            swap.requested_by_id == request.user.id
            or is_manager(request.user, department)
        ):
            return Response(
                {'detail': 'Apenas o solicitante pode cancelar.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if swap.state in (
            ScheduleSwap.State.APPROVED,
            ScheduleSwap.State.CANCELLED,
        ):
            return Response(
                {'detail': 'Esta troca já foi encerrada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        services.close_swap(
            swap, ScheduleSwap.State.CANCELLED, request.user,
            note=self._note(request), request=request,
        )
        return Response(self.get_serializer(swap).data)


class UnavailabilityViewSet(viewsets.ModelViewSet):
    serializer_class = UnavailabilitySerializer
    permission_classes = [IsUnavailabilityOwnerOrManager]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return Unavailability.objects.none()
        qs = Unavailability.objects.filter(
            department_member__department__church=church,
        ).select_related('department_member__member', 'created_by')
        department = self.request.query_params.get('department')
        if department:
            qs = qs.filter(department_member__department_id=department)
        department_member = self.request.query_params.get('department_member')
        if department_member:
            qs = qs.filter(department_member_id=department_member)
        qs = _filter_by_month(qs, self.request.query_params, 'start_at')
        return qs


class ScheduleRecurrenceView(APIView):
    """Gera atividades + escalas recorrentes (rascunho) para um departamento."""

    permission_classes = [SchedulesAccessPermission]

    def post(self, request):
        church = _active_church(request)
        department_id = request.data.get('department')
        department = get_object_or_404(
            Department, pk=department_id, church=church,
        )
        if not is_manager(request.user, department):
            raise PermissionDenied(
                'Apenas gestores do departamento geram recorrências.',
            )
        try:
            start_date = date.fromisoformat(request.data.get('start_date', ''))
            end_date = date.fromisoformat(request.data.get('end_date', ''))
        except (TypeError, ValueError):
            raise ValidationError({
                'start_date': 'Informe datas válidas (AAAA-MM-DD).',
            })
        weekdays = request.data.get('weekdays') or []
        try:
            report = recurrence.generate_recurring_schedules(
                department,
                title=request.data.get('title', ''),
                start_date=start_date,
                end_date=end_date,
                weekdays=weekdays,
                start_time=request.data.get('start_time') or '10:00',
                duration_minutes=request.data.get('duration_minutes') or 0,
                location=request.data.get('location') or '',
                actor=request.user,
                dry_run=bool(request.data.get('dry_run')),
            )
        except ValueError as exc:
            raise ValidationError({'detail': str(exc)})
        return Response(report, status=status.HTTP_201_CREATED)


class ScheduleAttendanceReportView(APIView):
    """Relatório de presença/participação por departamento e mês.

    `?export=json|csv|pdf` (padrão JSON). Restrito a gestores do departamento.
    """

    permission_classes = [SchedulesAccessPermission]

    def get(self, request):
        church = _active_church(request)
        department_id = request.query_params.get('department')
        if not department_id:
            raise ValidationError({'department': 'Informe o departamento.'})
        department = get_object_or_404(
            Department, pk=department_id, church=church,
        )
        if not is_manager(request.user, department):
            raise PermissionDenied(
                'Apenas gestores do departamento acessam relatórios.',
            )
        month = request.query_params.get('month') or None
        fmt = (request.query_params.get('export') or 'json').lower()
        rows = reports.attendance_rows(department, month)
        suffix = month or 'geral'
        if fmt == 'csv':
            response = HttpResponse(
                reports.render_csv(rows),
                content_type='text/csv; charset=utf-8',
            )
            response['Content-Disposition'] = (
                f'attachment; filename="presenca-{department.id}-{suffix}.csv"'
            )
            return response
        if fmt == 'pdf':
            response = HttpResponse(
                reports.render_pdf(department, month, rows),
                content_type='application/pdf',
            )
            response['Content-Disposition'] = (
                f'attachment; filename="presenca-{department.id}-{suffix}.pdf"'
            )
            return response
        return Response({
            'department': department.id,
            'department_name': department.name,
            'month': month or '',
            'rows': rows,
            'totals': reports.summary_totals(rows),
        })


class ScheduleRevisionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ScheduleRevisionSerializer
    permission_classes = [SchedulesAccessPermission]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None:
            return ScheduleRevision.objects.none()
        qs = ScheduleRevision.objects.filter(
            schedule__church=church,
        ).select_related('schedule', 'created_by')
        schedule = self.request.query_params.get('schedule')
        if schedule:
            qs = qs.filter(schedule_id=schedule)
        return qs


class ScheduleNotificationViewSet(viewsets.ReadOnlyModelViewSet):
    """Notificações persistentes do próprio usuário na igreja ativa."""

    serializer_class = ScheduleNotificationSerializer
    permission_classes = [IsNotificationRecipient]
    pagination_class = None

    def get_queryset(self):
        church = _active_church(self.request)
        if church is None or not self.request.user.is_authenticated:
            return ScheduleNotification.objects.none()
        qs = ScheduleNotification.objects.filter(
            recipient=self.request.user,
            church=church,
        ).select_related('schedule', 'allocation')
        unread = self.request.query_params.get('unread')
        if unread in ('1', 'true', 'True'):
            qs = qs.filter(read_at__isnull=True)
        notification_type = self.request.query_params.get('type')
        if notification_type:
            qs = qs.filter(notification_type=notification_type)
        schedule = self.request.query_params.get('schedule')
        if schedule:
            qs = qs.filter(schedule_id=schedule)
        return qs

    @action(detail=False, methods=['get'], url_path='unread-count')
    def unread_count(self, request):
        count = self.get_queryset().filter(read_at__isnull=True).count()
        return Response({'count': count})

    @action(detail=True, methods=['post'])
    def read(self, request, pk=None):
        notification = self.get_object()
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=['read_at'])
        return Response(self.get_serializer(notification).data)

    @action(detail=False, methods=['post'], url_path='read-all')
    def read_all(self, request):
        updated = self.get_queryset().filter(read_at__isnull=True).update(
            read_at=timezone.now(),
        )
        return Response({'updated': updated})
