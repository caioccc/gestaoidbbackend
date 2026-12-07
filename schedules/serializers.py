"""Serializers da Central de Escalas.

Todas as querysets relacionais são escopadas pela igreja ativa do usuário,
impedindo que um payload forjado aponte para outra igreja. A escrita é
validada com `is_manager` no departamento alvo.
"""
from rest_framework import serializers

from accounts.models import Member
from finance.models import CalendarEvent

from . import notifications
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
    is_collaborator,
    is_manager,
    member_profile,
    owns_allocation,
)


def _church(context):
    request = context.get('request')
    return getattr(getattr(request, 'user', None), 'church', None)


def _user(context):
    request = context.get('request')
    return getattr(request, 'user', None)


def _manager_error():
    raise serializers.ValidationError({
        'detail': 'Apenas gestores do departamento podem executar esta ação.',
    })


class DepartmentTeamSerializer(serializers.ModelSerializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
    )

    class Meta:
        model = DepartmentTeam
        fields = ['id', 'department', 'name', 'is_active', 'created_at']
        read_only_fields = ['created_at']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['department'].queryset = Department.objects.filter(
                church=church,
            )

    def validate(self, attrs):
        department = attrs.get('department') or getattr(
            self.instance, 'department', None,
        )
        if not is_manager(_user(self.context), department):
            _manager_error()
        return attrs


class ScheduleRoleSerializer(serializers.ModelSerializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
    )

    class Meta:
        model = ScheduleRole
        fields = ['id', 'department', 'name', 'is_active']
        read_only_fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['department'].queryset = Department.objects.filter(
                church=church,
            )

    def validate(self, attrs):
        department = attrs.get('department') or getattr(
            self.instance, 'department', None,
        )
        if not is_manager(_user(self.context), department):
            _manager_error()
        return attrs


class DepartmentSerializer(serializers.ModelSerializer):
    teams = DepartmentTeamSerializer(many=True, read_only=True)
    roles = ScheduleRoleSerializer(many=True, read_only=True)
    schedule_count = serializers.SerializerMethodField()

    class Meta:
        model = Department
        fields = [
            'id', 'church', 'name', 'color', 'is_active', 'conflict_policy',
            'teams', 'roles', 'schedule_count', 'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']

    def validate(self, attrs):
        user = _user(self.context)
        target = self.instance
        if target is None and not is_manager(user):
            _manager_error()
        if target is not None and not is_manager(user, target):
            _manager_error()
        church = _church(self.context)
        if church is None:
            raise serializers.ValidationError({'detail': 'Igreja ativa ausente.'})
        return attrs

    def create(self, validated_data):
        validated_data['church'] = _church(self.context)
        return super().create(validated_data)

    def get_schedule_count(self, obj):
        annotated = getattr(obj, 'schedule_count', None)
        if annotated is not None:
            return annotated
        return obj.schedules.count()


class DepartmentMemberSerializer(serializers.ModelSerializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
    )
    member = serializers.PrimaryKeyRelatedField(queryset=Member.objects.all())
    teams = serializers.PrimaryKeyRelatedField(
        many=True, required=False, queryset=DepartmentTeam.objects.all(),
    )
    member_name = serializers.CharField(source='member.name', read_only=True)
    member_email = serializers.CharField(source='member.email', read_only=True)
    member_status = serializers.CharField(source='member.status', read_only=True)
    level_display = serializers.CharField(
        source='get_level_display', read_only=True,
    )
    status_display = serializers.CharField(
        source='get_status_display', read_only=True,
    )

    class Meta:
        model = DepartmentMember
        fields = [
            'id', 'department', 'member', 'member_name', 'member_email',
            'member_status', 'teams', 'level', 'level_display', 'status',
            'status_display', 'joined_at', 'left_at', 'notes',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['joined_at', 'created_at', 'updated_at']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['department'].queryset = Department.objects.filter(
                church=church,
            )
            self.fields['member'].queryset = Member.objects.filter(
                church=church,
            )
            self.fields['teams'].queryset = DepartmentTeam.objects.filter(
                department__church=church,
            )

    def validate(self, attrs):
        department = attrs.get('department') or getattr(
            self.instance, 'department', None,
        )
        member = attrs.get('member') or getattr(self.instance, 'member', None)
        church = _church(self.context)
        if department is not None and church is not None:
            if department.church_id != church.id:
                raise serializers.ValidationError({
                    'department': 'Departamento de outra igreja.',
                })
        if department is not None and member is not None:
            if member.church_id != department.church_id:
                raise serializers.ValidationError({
                    'member': (
                        'Na fase atual, o colaborador precisa pertencer à '
                        'mesma igreja do departamento.'
                    ),
                })
        if not is_manager(_user(self.context), department):
            _manager_error()
        teams = attrs.get('teams')
        if teams is not None and department is not None:
            for team in teams:
                if team.department_id != department.id:
                    raise serializers.ValidationError({
                        'teams': 'Todas as equipes devem ser do departamento.',
                    })
        return attrs


class ScheduleActivitySerializer(serializers.ModelSerializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
    )
    calendar_event = serializers.PrimaryKeyRelatedField(
        queryset=CalendarEvent.objects.all(), required=False, allow_null=True,
    )
    duration_minutes = serializers.SerializerMethodField()

    class Meta:
        model = ScheduleActivity
        fields = [
            'id', 'department', 'title', 'start_at', 'end_at', 'location',
            'notes', 'calendar_event', 'is_active', 'duration_minutes',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['created_at', 'updated_at']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['department'].queryset = Department.objects.filter(
                church=church,
            )
            self.fields['calendar_event'].queryset = CalendarEvent.objects.filter(
                church=church,
            )

    def validate(self, attrs):
        department = attrs.get('department') or getattr(
            self.instance, 'department', None,
        )
        start = attrs.get('start_at') or getattr(
            self.instance, 'start_at', None,
        )
        end = attrs.get('end_at', getattr(self.instance, 'end_at', None))
        if start and end and end < start:
            raise serializers.ValidationError({
                'end_at': 'O término não pode ser anterior ao início.',
            })
        event = attrs.get('calendar_event')
        if event is not None and department is not None:
            if event.church_id != department.church_id:
                raise serializers.ValidationError({
                    'calendar_event': 'Evento de outra igreja.',
                })
        if not is_manager(_user(self.context), department):
            _manager_error()
        return attrs

    def get_duration_minutes(self, obj):
        if not obj.end_at:
            return None
        return int((obj.end_at - obj.start_at).total_seconds() // 60)


class ScheduleAllocationSerializer(serializers.ModelSerializer):
    schedule = serializers.PrimaryKeyRelatedField(
        queryset=Schedule.objects.all(),
    )
    department_member = serializers.PrimaryKeyRelatedField(
        queryset=DepartmentMember.objects.all(),
    )
    role = serializers.PrimaryKeyRelatedField(
        queryset=ScheduleRole.objects.all(),
    )
    member_name = serializers.CharField(
        source='department_member.member.name', read_only=True,
    )
    role_name = serializers.CharField(source='role.name', read_only=True)
    activity_title = serializers.CharField(
        source='schedule.activity.title', read_only=True,
    )
    activity_start_at = serializers.DateTimeField(
        source='schedule.activity.start_at', read_only=True,
    )
    confirmation_status_display = serializers.CharField(
        source='get_confirmation_status_display', read_only=True,
    )
    attendance_status_display = serializers.CharField(
        source='get_attendance_status_display', read_only=True,
    )

    class Meta:
        model = ScheduleAllocation
        fields = [
            'id', 'schedule', 'department_member', 'member_name', 'role',
            'role_name', 'activity_title', 'activity_start_at',
            'confirmation_status', 'confirmation_status_display',
            'confirmation_updated_at', 'confirmation_updated_by',
            'attendance_status', 'attendance_status_display',
            'attendance_updated_at', 'attendance_updated_by',
            'is_substitute', 'original_allocation', 'superseded_by',
            'notes', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'confirmation_status', 'confirmation_updated_at',
            'confirmation_updated_by', 'attendance_status',
            'attendance_updated_at', 'attendance_updated_by',
            'is_substitute', 'original_allocation', 'superseded_by',
            'created_at', 'updated_at',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['schedule'].queryset = Schedule.objects.filter(
                church=church,
            )
            self.fields['department_member'].queryset = (
                DepartmentMember.objects.filter(department__church=church)
            )
            self.fields['role'].queryset = ScheduleRole.objects.filter(
                department__church=church,
            )

    def validate(self, attrs):
        schedule = attrs.get('schedule') or getattr(self.instance, 'schedule', None)
        department_member = attrs.get('department_member') or getattr(
            self.instance, 'department_member', None,
        )
        role = attrs.get('role') or getattr(self.instance, 'role', None)
        church = _church(self.context)
        if schedule is not None and church is not None:
            if schedule.church_id != church.id:
                raise serializers.ValidationError({
                    'schedule': 'Escala de outra igreja.',
                })
        if schedule is not None and department_member is not None:
            if department_member.department_id != schedule.department_id:
                raise serializers.ValidationError({
                    'department_member': (
                        'O colaborador deve ser do departamento da escala.'
                    ),
                })
        if schedule is not None and role is not None:
            if role.department_id != schedule.department_id:
                raise serializers.ValidationError({
                    'role': 'A função deve ser do departamento da escala.',
                })
        if schedule is not None and not is_manager(
            _user(self.context), schedule.department,
        ):
            _manager_error()
        return attrs


class ScheduleSerializer(serializers.ModelSerializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
    )
    activity = serializers.PrimaryKeyRelatedField(
        queryset=ScheduleActivity.objects.all(),
    )
    allocations = ScheduleAllocationSerializer(many=True, read_only=True)
    department_name = serializers.CharField(
        source='department.name', read_only=True,
    )
    activity_title = serializers.CharField(
        source='activity.title', read_only=True,
    )
    revision_count = serializers.SerializerMethodField()

    class Meta:
        model = Schedule
        fields = [
            'id', 'church', 'department', 'department_name', 'activity',
            'activity_title', 'period_start', 'period_end', 'status',
            'published_at', 'published_by', 'notes', 'allocations',
            'revision_count', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'church', 'status', 'published_at', 'published_by',
            'created_at', 'updated_at',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['department'].queryset = Department.objects.filter(
                church=church,
            )
            self.fields['activity'].queryset = ScheduleActivity.objects.filter(
                department__church=church,
            )

    def validate(self, attrs):
        department = attrs.get('department') or getattr(
            self.instance, 'department', None,
        )
        activity = attrs.get('activity') or getattr(
            self.instance, 'activity', None,
        )
        period_start = attrs.get('period_start') or getattr(
            self.instance, 'period_start', None,
        )
        period_end = attrs.get('period_end') or getattr(
            self.instance, 'period_end', None,
        )
        church = _church(self.context)
        if department is not None and church is not None:
            if department.church_id != church.id:
                raise serializers.ValidationError({
                    'department': 'Departamento de outra igreja.',
                })
        if department is not None and activity is not None:
            if activity.department_id != department.id:
                raise serializers.ValidationError({
                    'activity': 'A atividade deve ser do mesmo departamento.',
                })
        if period_start and period_end and period_end < period_start:
            raise serializers.ValidationError({
                'period_end': 'O fim do período não pode ser anterior ao início.',
            })
        if not is_manager(_user(self.context), department):
            _manager_error()
        return attrs

    def create(self, validated_data):
        validated_data['church'] = _church(self.context)
        return super().create(validated_data)

    def get_revision_count(self, obj):
        return obj.revisions.count()


class ScheduleRevisionSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ScheduleRevision
        fields = [
            'id', 'schedule', 'version', 'snapshot', 'reason',
            'created_by', 'created_by_name', 'created_at',
        ]
        read_only_fields = fields

    def get_created_by_name(self, obj):
        if not obj.created_by_id:
            return ''
        return obj.created_by.name or obj.created_by.email


class UnavailabilitySerializer(serializers.ModelSerializer):
    department_member = serializers.PrimaryKeyRelatedField(
        queryset=DepartmentMember.objects.all(),
    )
    member_name = serializers.CharField(
        source='department_member.member.name', read_only=True,
    )

    class Meta:
        model = Unavailability
        fields = [
            'id', 'department_member', 'member_name', 'start_at', 'end_at',
            'reason', 'created_by', 'created_at',
        ]
        read_only_fields = ['created_by', 'created_at']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['department_member'].queryset = (
                DepartmentMember.objects.filter(department__church=church)
            )

    def validate(self, attrs):
        department_member = attrs.get('department_member') or getattr(
            self.instance, 'department_member', None,
        )
        start = attrs.get('start_at') or getattr(
            self.instance, 'start_at', None,
        )
        end = attrs.get('end_at') or getattr(self.instance, 'end_at', None)
        if start and end and end < start:
            raise serializers.ValidationError({
                'end_at': 'O término não pode ser anterior ao início.',
            })
        user = _user(self.context)
        if not is_manager(user, department_member.department):
            member = member_profile(user)
            if member is None or member.id != department_member.member_id:
                raise serializers.ValidationError({
                    'detail': 'Você só pode registrar a própria indisponibilidade.',
                })
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = _user(self.context)
        return super().create(validated_data)


class ScheduleSwapSerializer(serializers.ModelSerializer):
    allocation = serializers.PrimaryKeyRelatedField(
        queryset=ScheduleAllocation.objects.all(),
    )
    substitute = serializers.PrimaryKeyRelatedField(
        queryset=DepartmentMember.objects.all(),
        required=False,
        allow_null=True,
    )
    allocation_member_name = serializers.CharField(
        source='allocation.department_member.member.name', read_only=True,
    )
    substitute_name = serializers.CharField(
        source='substitute.member.name', read_only=True,
    )
    state_display = serializers.CharField(
        source='get_state_display', read_only=True,
    )

    class Meta:
        model = ScheduleSwap
        fields = [
            'id', 'allocation', 'allocation_member_name', 'requested_by',
            'substitute', 'substitute_name', 'state', 'state_display',
            'reason', 'resolution_note', 'requested_at', 'resolved_at',
            'resolved_by',
        ]
        read_only_fields = [
            'requested_by', 'state', 'resolved_at', 'resolved_by',
            'requested_at',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = _church(self.context)
        if church is not None:
            self.fields['allocation'].queryset = ScheduleAllocation.objects.filter(
                schedule__church=church, superseded_by__isnull=True,
            )
            self.fields['substitute'].queryset = DepartmentMember.objects.filter(
                department__church=church,
                status=DepartmentMember.Status.ACTIVE,
            )

    def validate(self, attrs):
        allocation = attrs.get('allocation') or getattr(
            self.instance, 'allocation', None,
        )
        substitute = attrs.get('substitute', getattr(
            self.instance, 'substitute', None,
        ))
        user = _user(self.context)
        if allocation is None:
            raise serializers.ValidationError({
                'allocation': 'Informe a alocação.',
            })
        department = allocation.schedule.department
        if not (is_manager(user, department) or owns_allocation(user, allocation)):
            raise serializers.ValidationError({
                'detail': 'Você só pode solicitar troca da própria alocação.',
            })
        if allocation.superseded_by_id:
            raise serializers.ValidationError({
                'allocation': 'Esta alocação já foi substituída.',
            })
        if substitute is not None:
            if substitute.department_id != department.id:
                raise serializers.ValidationError({
                    'substitute': 'O substituto deve ser do mesmo departamento.',
                })
            if substitute.id == allocation.department_member_id:
                raise serializers.ValidationError({
                    'substitute': 'Escolha um substituto diferente do alocado.',
                })
            if substitute.status != DepartmentMember.Status.ACTIVE:
                raise serializers.ValidationError({
                    'substitute': 'O substituto precisa estar ativo no departamento.',
                })
        return attrs

    def create(self, validated_data):
        user = _user(self.context)
        substitute = validated_data.get('substitute')
        validated_data['requested_by'] = user
        validated_data['state'] = (
            ScheduleSwap.State.AWAITING_SUBSTITUTE
            if substitute is not None
            else ScheduleSwap.State.PENDING
        )
        swap = super().create(validated_data)
        if substitute is not None:
            notifications.notify_swap_requested(swap, actor=user)
        return swap


class ScheduleNotificationSerializer(serializers.ModelSerializer):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = ScheduleNotification
        fields = [
            'id', 'notification_type', 'payload', 'schedule', 'allocation',
            'read_at', 'is_read', 'created_at',
        ]
        read_only_fields = fields

    def get_is_read(self, obj):
        return obj.read_at is not None


class ConfirmationStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=ScheduleAllocation.ConfirmationStatus.choices,
    )


class AttendanceStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=ScheduleAllocation.AttendanceStatus.choices,
    )


class SwapNoteSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True)
