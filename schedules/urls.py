from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register('departments', views.DepartmentViewSet, basename='department')
router.register('teams', views.DepartmentTeamViewSet, basename='department-team')
router.register('roles', views.ScheduleRoleViewSet, basename='schedule-role')
router.register('members', views.DepartmentMemberViewSet, basename='department-member')
router.register('activities', views.ScheduleActivityViewSet, basename='schedule-activity')
router.register('schedules', views.ScheduleViewSet, basename='schedule')
router.register('allocations', views.ScheduleAllocationViewSet, basename='schedule-allocation')
router.register('swaps', views.ScheduleSwapViewSet, basename='schedule-swap')
router.register('unavailabilities', views.UnavailabilityViewSet, basename='unavailability')
router.register('revisions', views.ScheduleRevisionViewSet, basename='schedule-revision')
router.register(
    'notifications', views.ScheduleNotificationViewSet,
    basename='schedule-notification',
)

urlpatterns = [
    path(
        'recurrence/',
        views.ScheduleRecurrenceView.as_view(),
        name='schedule-recurrence',
    ),
    path(
        'reports/attendance/',
        views.ScheduleAttendanceReportView.as_view(),
        name='schedule-attendance-report',
    ),
    path('', include(router.urls)),
]
