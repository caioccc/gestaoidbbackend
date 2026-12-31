"""Rotas do módulo de escalas."""
from django.urls import path
from rest_framework.routers import DefaultRouter

from .viewsets import (
    AbsenceNoticeReasonView,
    AbsenceNoticesView,
    ActivityViewSet,
    CollaboratorViewSet,
    DepartmentAssignmentViewSet,
    DepartmentFunctionViewSet,
    DepartmentRoleViewSet,
    DepartmentViewSet,
    ExportPdfView,
    ExportPreviewView,
    ExportTextView,
    GroupAssignmentViewSet,
    HealthView,
    LegacyViewSet,
    MyScheduleExportView,
    MyScheduleView,
    OverviewView,
    ParticipationViewSet,
    ScopeUsersView,
    SectorRoleViewSet,
    SectorViewSet,
    ServiceRolePeopleView,
    SettingsView,
    TeamViewSet,
)

app_name = 'scheduling'

router = DefaultRouter()
router.register('activities', ActivityViewSet, basename='activity')
router.register('departments', DepartmentViewSet, basename='department')
router.register('sectors', SectorViewSet, basename='sector')
router.register(
    'department-roles', DepartmentRoleViewSet, basename='department-role',
)
router.register('sector-roles', SectorRoleViewSet, basename='sector-role')
router.register('legacy', LegacyViewSet, basename='legacy')
router.register('teams', TeamViewSet, basename='team')
router.register('functions', DepartmentFunctionViewSet, basename='function')
router.register('collaborators', CollaboratorViewSet, basename='collaborator')
router.register('participations', ParticipationViewSet, basename='participation')
router.register(
    'group-assignments', GroupAssignmentViewSet, basename='group-assignment',
)
router.register(
    'department-assignments',
    DepartmentAssignmentViewSet,
    basename='department-assignment',
)

urlpatterns = [
    path('health/', HealthView.as_view(), name='health'),
    path('overview/', OverviewView.as_view(), name='overview'),
    path(
        'service-role-people/',
        ServiceRolePeopleView.as_view(),
        name='service-role-people',
    ),
    path('my-schedule/', MyScheduleView.as_view(), name='my-schedule'),
    path(
        'my-schedule/export/',
        MyScheduleExportView.as_view(),
        name='my-schedule-export',
    ),
    path(
        'absence-notices/',
        AbsenceNoticesView.as_view(),
        name='absence-notice-list',
    ),
    path(
        'absence-notices/<int:pk>/reason/',
        AbsenceNoticeReasonView.as_view(),
        name='absence-notice-reason',
    ),
    path('settings/', SettingsView.as_view(), name='settings'),
    path('scope-users/', ScopeUsersView.as_view(), name='scope-users'),
    path(
        'exports/monthly/preview/',
        ExportPreviewView.as_view(),
        name='export-preview',
    ),
    path(
        'exports/monthly/pdf/',
        ExportPdfView.as_view(),
        name='export-pdf',
    ),
    path(
        'exports/monthly/text/',
        ExportTextView.as_view(),
        name='export-text',
    ),
] + router.urls
