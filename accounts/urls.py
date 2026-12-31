from django.urls import path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from . import features, member_verification, viewsets

router = DefaultRouter()
router.register('churches', viewsets.ChurchViewSet, basename='church')
router.register('members', viewsets.MemberSelfViewSet, basename='member-self')
router.register('ministry-areas', viewsets.MinistryAreaViewSet, basename='ministry-area')
router.register('storage-locations', viewsets.StorageLocationViewSet, basename='storage-location')
router.register('materials', viewsets.MaterialItemViewSet, basename='material')
router.register('loans', viewsets.LoanViewSet, basename='loan')
router.register('cultos', viewsets.WorshipServiceViewSet, basename='worship')
router.register('minutes', viewsets.ChurchMinutesViewSet, basename='minutes')
router.register('church-links', viewsets.ChurchPublicLinkViewSet, basename='church-link')
router.register('growth-groups', viewsets.GrowthGroupViewSet, basename='growth-group')
router.register('gc-materials', viewsets.GrowthGroupMaterialViewSet, basename='gc-material')
router.register('gc-meeting-reports', viewsets.GrowthGroupMeetingReportViewSet, basename='gc-meeting-report')
router.register('gc-notices', viewsets.GrowthGroupNoticeViewSet, basename='gc-notice')
router.register('member-invites', viewsets.MemberInviteViewSet, basename='member-invite')
router.register('message-templates', viewsets.MessageTemplateViewSet, basename='message-template')
router.register('certificate-templates', viewsets.CertificateTemplateViewSet, basename='certificate-template')
router.register('certificates', viewsets.EcclesiasticalCertificateViewSet, basename='certificate')
router.register('pastoral-visits', viewsets.PastoralVisitViewSet, basename='pastoral-visit')
router.register('prayer-requests', viewsets.PrayerRequestViewSet, basename='prayer-request')
router.register('sunday-school/classes', viewsets.SundaySchoolClassViewSet, basename='sunday-school-class')
router.register('sunday-school/sessions', viewsets.SundaySchoolSessionViewSet, basename='sunday-school-session')

router.register(
    'consultation-links', member_verification.ConsultationLinkViewSet,
    basename='consultation-link',
)

urlpatterns = [
    path('login/', viewsets.LoginView.as_view(), name='login'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token-refresh'),
    path('register/', viewsets.RegisterView.as_view(), name='register'),
    path('profile/', viewsets.ProfileView.as_view(), name='profile'),
    path('me/', viewsets.MeView.as_view(), name='me'),
    path('switch-church/', viewsets.SwitchChurchView.as_view(), name='switch-church'),
    path(
        'churches/search-parents/',
        viewsets.SearchParentChurchesView.as_view(),
        name='search-parent-churches',
    ),
    path(
        'public/card-links/exchange/',
        viewsets.PublicCardLinkExchangeView.as_view(),
        name='public-card-link-exchange',
    ),
    path(
        'public/card-links/confirm/',
        viewsets.PublicCardLinkConfirmView.as_view(),
        name='public-card-link-confirm',
    ),
    path(
        'public/card-links/session/',
        viewsets.PublicCardLinkSessionView.as_view(),
        name='public-card-link-session',
    ),
    path(
        'public/card-links/close/',
        viewsets.PublicCardLinkCloseView.as_view(),
        name='public-card-link-close',
    ),
    path(
        'churches/<int:church_pk>/users/',
        viewsets.ChurchUsersView.as_view(),
        name='church-users',
    ),
    path(
        'churches/<int:church_pk>/users/<int:membership_pk>/',
        viewsets.ChurchUserDetailView.as_view(),
        name='church-user-detail',
    ),
    path(
        'churches/<int:church_pk>/users/<int:membership_pk>/permissions/',
        viewsets.MembershipPermissionsView.as_view(),
        name='church-user-permissions',
    ),
    path(
        'churches/<int:church_pk>/members/',
        viewsets.ChurchMembersViewSet.as_view(
            {'get': 'list', 'post': 'create'}
        ),
        name='church-members-list',
    ),
    path(
        'churches/<int:church_pk>/members/<int:pk>/',
        viewsets.ChurchMembersViewSet.as_view(
            {'get': 'retrieve', 'put': 'update', 'patch': 'partial_update', 'delete': 'destroy'}
        ),
        name='church-members-detail',
    ),
    path(
        'churches/<int:church_pk>/members/<int:pk>/card-link/options/',
        viewsets.MemberCardLinkOptionsView.as_view(),
        name='church-member-card-link-options',
    ),
    path(
        'churches/<int:church_pk>/members/<int:pk>/card-link/',
        viewsets.MemberCardLinkCreateView.as_view(),
        name='church-member-card-link-create',
    ),
    path(
        'members/<int:pk>/card-link/options/',
        viewsets.MemberCardLinkOptionsView.as_view(),
        name='member-card-link-options',
    ),
    path(
        'members/<int:pk>/card-link/',
        viewsets.MemberCardLinkCreateView.as_view(),
        name='member-card-link-create',
    ),
    path(
        'card-links/<int:pk>/mark-sent/',
        viewsets.CardLinkMarkSentView.as_view(),
        name='member-card-link-send',
    ),
    path(
        'card-links/<int:pk>/revoke/',
        viewsets.CardLinkRevokeView.as_view(),
        name='member-card-link-revoke',
    ),
    path(
        'churches/<int:church_pk>/ministry-areas/',
        viewsets.ChurchMinistryAreasViewSet.as_view(
            {'get': 'list', 'post': 'create'}
        ),
        name='church-ministry-areas-list',
    ),
    path(
        'churches/<int:church_pk>/ministry-areas/<int:pk>/',
        viewsets.ChurchMinistryAreasViewSet.as_view(
            {'get': 'retrieve', 'put': 'update', 'patch': 'partial_update', 'delete': 'destroy'}
        ),
        name='church-ministry-areas-detail',
    ),
    path(
        'churches/<int:pk>/features/',
        features.ChurchFeaturesView.as_view(),
        name='church-features',
    ),
    path(
        'churches/<int:pk>/profile/',
        viewsets.ChurchProfileManageView.as_view(),
        name='church-manage-profile',
    ),
    path(
        'pending-congregations/',
        viewsets.PendingCongregationsView.as_view(),
        name='pending-congregations',
    ),
    path(
        'pending-congregations/<int:pk>/approve/',
        viewsets.ApproveCongregationView.as_view(),
        name='approve-congregation',
    ),
    path(
        'pending-congregations/<int:pk>/reject/',
        viewsets.RejectCongregationView.as_view(),
        name='reject-congregation',
    ),
    path(
        'accounting-categories/',
        viewsets.AccountingCategoriesView.as_view(),
        name='accounting-categories',
    ),
    path(
        'profile/reset-password/',
        viewsets.ResetOwnPasswordView.as_view(),
        name='reset-own-password',
    ),
    path(
        'members/import-inspect/',
        viewsets.MemberImportInspectView.as_view(),
        name='member-import-inspect',
    ),
    path(
        'members/import/',
        viewsets.MemberImportView.as_view(),
        name='member-import',
    ),
    path(
        'members/locations/',
        viewsets.MemberLocationsView.as_view(),
        name='member-locations',
    ),
    path(
        'members/locations/geocode/',
        viewsets.MemberLocationsGeocodeView.as_view(),
        name='member-locations-geocode',
    ),
    path(
        'members/<int:pk>/geocode/',
        viewsets.MemberGeocodeView.as_view(),
        name='member-geocode',
    ),
    path(
        'church/geocode/',
        viewsets.ChurchGeocodeView.as_view(),
        name='church-geocode',
    ),
    path(
        'members/<int:pk>/declaration/',
        viewsets.MemberDeclarationView.as_view(),
        name='member-declaration',
    ),
    path(
        'members/<int:pk>/documents/',
        viewsets.MemberDocumentsView.as_view(),
        name='member-documents',
    ),
    path(
        'documents/<int:pk>/',
        viewsets.MemberDocumentDetailView.as_view(),
        name='member-document-detail',
    ),
    path(
        'documents/<int:pk>/download/',
        viewsets.MemberDocumentDownloadView.as_view(),
        name='member-document-download',
    ),
    path(
        'members/report/',
        viewsets.MemberReportPdfView.as_view(),
        name='member-report',
    ),
    path(
        'birthdays/',
        viewsets.BirthdayMembersView.as_view(),
        name='birthday-members',
    ),
    path(
        'transfers/',
        viewsets.MemberTransferView.as_view(),
        name='member-transfers',
    ),
    path(
        'transfers/incoming/',
        viewsets.IncomingMemberTransfersView.as_view(),
        name='member-transfers-incoming',
    ),
    path(
        'transfers/<int:pk>/receive/',
        viewsets.ReceiveMemberTransferView.as_view(),
        name='member-transfer-receive',
    ),
    path(
        'transfers/<int:pk>/cancel/',
        viewsets.CancelMemberTransferView.as_view(),
        name='member-transfer-cancel',
    ),
    path(
        'churches/search-transfers/',
        viewsets.TransferTargetChurchesView.as_view(),
        name='transfer-target-churches',
    ),
    path(
        'alerts/',
        viewsets.AlertsView.as_view(),
        name='alerts',
    ),
    path(
        'secretary-actions/',
        viewsets.SecretaryActionsView.as_view(),
        name='secretary-actions',
    ),
    path(
        'public/qr/<str:code>/validate/',
        viewsets.PublicQrValidationView.as_view(),
        name='public-qr-validation',
    ),
    path(
        'public/forms/<str:hash>/',
        viewsets.PublicMemberFormView.as_view(),
        name='public-member-form',
    ),
    path(
        'members/form/public-link/',
        viewsets.ChurchMemberFormLinkView.as_view(),
        name='member-form-public-link',
    ),
    path(
        'members/<int:pk>/form-completion-link/',
        viewsets.MemberFormCompletionLinkView.as_view(),
        name='member-form-completion-link',
    ),
    path(
        'members/<int:pk>/qr/regenerate/',
        viewsets.MemberQrRegenerateView.as_view(),
        name='member-qr-regenerate',
    ),
    path(
        'member-submissions/',
        viewsets.MemberSubmissionsView.as_view(),
        name='member-submissions',
    ),
    path(
        'member-submissions/<int:pk>/',
        viewsets.MemberSubmissionUpdateView.as_view(),
        name='member-submission-update',
    ),
    path(
        'member-submissions/<int:pk>/review/',
        viewsets.MemberSubmissionReviewView.as_view(),
        name='member-submission-review',
    ),
    path(
        'public/minutes/<str:hash>/',
        viewsets.PublicMinutesView.as_view(),
        name='public-minutes',
    ),
    path(
        'public/minutes/<str:hash>/pdf/',
        viewsets.PublicMinutesPdfView.as_view(),
        name='public-minutes-pdf',
    ),
    path(
        'public/churches/links-sitemap/',
        viewsets.PublicChurchLinksSitemapView.as_view(),
        name='public-church-links-sitemap',
    ),
    path(
        'public/churches/<str:slug>/links/',
        viewsets.PublicChurchLinksView.as_view(),
        name='public-church-links',
    ),
    path(
        'public/churches/<str:slug>/prayer-requests/',
        viewsets.PublicPrayerRequestView.as_view(),
        name='public-church-prayer-requests',
    ),
    path(
        'public/churches/<str:slug>/visitantes/',
        viewsets.PublicVisitorView.as_view(),
        name='public-church-visitors',
    ),
    path(
        'public/churches/<str:slug>/growth-groups/',
        viewsets.GrowthGroupPublicView.as_view(),
        name='public-church-growth-groups',
    ),

    path(
        'public/gc-materials/<str:code>/',
        viewsets.PublicGrowthGroupMaterialView.as_view(),
        name='public-gc-material',
    ),
    path(
        'public/invite/<str:token>/',
        viewsets.PublicInviteView.as_view(),
        name='public-invite',
    ),
    path(
        'sunday-school/monthly-report/',
        viewsets.SundaySchoolMonthlyReportView.as_view(),
        name='sunday-school-monthly-report',
    ),
    path(
        'sunday-school/monthly-report/pdf/',
        viewsets.SundaySchoolMonthlyReportPdfView.as_view(),
        name='sunday-school-monthly-report-pdf',
    ),
    path(
        'public/links/<int:pk>/click/',
        viewsets.PublicChurchLinkClickView.as_view(),
        name='public-church-link-click',
    ),
    path(
        'calendar/public-link/',
        viewsets.CalendarPublicLinkView.as_view(),
        name='calendar-public-link',
    ),
    path(
        'calendar/public-link/regenerate/',
        viewsets.CalendarPublicLinkRegenerateView.as_view(),
        name='calendar-public-link-regenerate',
    ),
    path(
        'admin/churches/',
        viewsets.AdminChurchesView.as_view(),
        name='admin-churches',
    ),
    path(
        'admin/pending-churches/',
        viewsets.AdminPendingChurchesView.as_view(),
        name='admin-pending-churches',
    ),
    path(
        'admin/churches/<int:pk>/approve/',
        viewsets.AdminApproveChurchView.as_view(),
        name='admin-approve-church',
    ),
    path(
        'admin/churches/<int:pk>/reject/',
        viewsets.AdminRejectChurchView.as_view(),
        name='admin-reject-church',
    ),
    path(
        'admin/churches/<int:pk>/profile/',
        viewsets.AdminChurchProfileView.as_view(),
        name='admin-church-profile',
    ),
    path(
        'admin/churches/<int:pk>/reset-password/',
        viewsets.AdminChurchResetPasswordView.as_view(),
        name='admin-church-reset-password',
    ),
    path(
        'admin/churches/<int:pk>/clear-data/',
        viewsets.AdminChurchClearDataView.as_view(),
        name='admin-church-clear-data',
    ),
] + router.urls
