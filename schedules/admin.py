from django.contrib import admin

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


class DepartmentTeamInline(admin.TabularInline):
    model = DepartmentTeam
    extra = 1


class ScheduleRoleInline(admin.TabularInline):
    model = ScheduleRole
    extra = 1


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('name', 'church', 'color', 'is_active', 'created_at')
    list_filter = ('is_active', 'church')
    search_fields = ('name',)
    inlines = [DepartmentTeamInline, ScheduleRoleInline]


@admin.register(DepartmentTeam)
class DepartmentTeamAdmin(admin.ModelAdmin):
    list_display = ('name', 'department', 'is_active')
    list_filter = ('is_active', 'department')
    search_fields = ('name',)


@admin.register(ScheduleRole)
class ScheduleRoleAdmin(admin.ModelAdmin):
    list_display = ('name', 'department', 'is_active')
    list_filter = ('is_active', 'department')
    search_fields = ('name',)


@admin.register(DepartmentMember)
class DepartmentMemberAdmin(admin.ModelAdmin):
    list_display = ('member', 'department', 'level', 'status', 'joined_at', 'left_at')
    list_filter = ('status', 'level', 'department')
    search_fields = ('member__name',)
    filter_horizontal = ('teams',)
    raw_id_fields = ('member',)


@admin.register(ScheduleActivity)
class ScheduleActivityAdmin(admin.ModelAdmin):
    list_display = ('title', 'department', 'start_at', 'end_at', 'location', 'is_active')
    list_filter = ('is_active', 'department')
    search_fields = ('title', 'location')
    date_hierarchy = 'start_at'
    raw_id_fields = ('calendar_event',)


class ScheduleAllocationInline(admin.TabularInline):
    model = ScheduleAllocation
    extra = 0
    raw_id_fields = ('department_member', 'original_allocation')


@admin.register(Schedule)
class ScheduleAdmin(admin.ModelAdmin):
    list_display = (
        'department', 'period_start', 'period_end', 'status',
        'published_at', 'created_by',
    )
    list_filter = ('status', 'department', 'church')
    search_fields = ('department__name', 'activity__title')
    date_hierarchy = 'period_start'
    raw_id_fields = ('activity', 'legacy_roster', 'published_by', 'created_by')
    inlines = [ScheduleAllocationInline]


@admin.register(ScheduleAllocation)
class ScheduleAllocationAdmin(admin.ModelAdmin):
    list_display = (
        'schedule', 'department_member', 'role',
        'confirmation_status', 'attendance_status', 'is_substitute',
    )
    list_filter = ('confirmation_status', 'attendance_status', 'is_substitute')
    search_fields = ('department_member__member__name', 'role__name')
    raw_id_fields = (
        'schedule', 'department_member', 'role',
        'original_allocation', 'legacy_assignment',
    )


@admin.register(ScheduleSwap)
class ScheduleSwapAdmin(admin.ModelAdmin):
    list_display = ('allocation', 'substitute', 'state', 'requested_by', 'requested_at')
    list_filter = ('state',)
    raw_id_fields = ('allocation', 'substitute', 'requested_by', 'resolved_by')


@admin.register(Unavailability)
class UnavailabilityAdmin(admin.ModelAdmin):
    list_display = ('department_member', 'start_at', 'end_at', 'created_by')
    date_hierarchy = 'start_at'
    raw_id_fields = ('department_member', 'created_by')


@admin.register(ScheduleRevision)
class ScheduleRevisionAdmin(admin.ModelAdmin):
    list_display = ('schedule', 'version', 'created_by', 'created_at')
    list_filter = ('schedule__department',)
    raw_id_fields = ('schedule', 'created_by')


@admin.register(ScheduleNotification)
class ScheduleNotificationAdmin(admin.ModelAdmin):
    list_display = ('recipient', 'notification_type', 'church', 'read_at', 'created_at')
    list_filter = ('notification_type', 'church')
    raw_id_fields = ('recipient', 'schedule', 'allocation')
