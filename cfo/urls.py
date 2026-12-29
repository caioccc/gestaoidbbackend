"""Rotas do módulo CFO."""

from django.urls import path
from rest_framework.routers import DefaultRouter

from .access import CFOHomeView, CFOSetPasswordView
from .viewsets import (
    AvaliacaoCFOViewSet,
    CFOAttendanceViewSet,
    CFOCertificateTemplateViewSet,
    CFOCertificateValidateView,
    CFOCertificateViewSet,
    CFODashboardView,
    CFOEnrollmentViewSet,
    CFOLessonViewSet,
    CFOMaterialViewSet,
    CFOMembershipViewSet,
    CFONoticeViewSet,
    CFOPublicEnrollmentView,
    CFOReportPDFView,
    CFOReportView,
    CFOStudentReportPDFView,
    CFOStudentReportView,
    CursoCFOViewSet,
    DisciplinaCFOViewSet,
    PoloCFOViewSet,
    TurmaCFOViewSet,
    TurmaDisciplinaCFOViewSet,
)

router = DefaultRouter()
router.register('polos', PoloCFOViewSet, basename='cfo-polo')
router.register('cursos', CursoCFOViewSet, basename='cfo-curso')
router.register('turmas', TurmaCFOViewSet, basename='cfo-turma')
router.register('disciplinas', DisciplinaCFOViewSet, basename='cfo-disciplina')
router.register('ofertas', TurmaDisciplinaCFOViewSet, basename='cfo-oferta')
router.register('avaliacoes', AvaliacaoCFOViewSet, basename='cfo-avaliacao')
router.register('equipe', CFOMembershipViewSet, basename='cfo-equipe')
router.register('matriculas', CFOEnrollmentViewSet, basename='cfo-matricula')
router.register('aulas', CFOLessonViewSet, basename='cfo-aula')
router.register('presencas', CFOAttendanceViewSet, basename='cfo-presenca')
router.register('materiais', CFOMaterialViewSet, basename='cfo-material')
router.register('avisos', CFONoticeViewSet, basename='cfo-aviso')
router.register('modelos-certificado', CFOCertificateTemplateViewSet, basename='cfo-modelo-certificado')
router.register('certificados', CFOCertificateViewSet, basename='cfo-certificado')

urlpatterns = [
    path(
        'public/requerimento/<str:token>/',
        CFOPublicEnrollmentView.as_view(),
        name='cfo-public-enrollment',
    ),
    path('home/', CFOHomeView.as_view(), name='cfo-home'),
    path('public/definir-senha/', CFOSetPasswordView.as_view(), name='cfo-set-password'),
    path('dashboard/', CFODashboardView.as_view(), name='cfo-dashboard'),
    path('relatorios/', CFOReportView.as_view(), name='cfo-relatorios'),
    path('relatorios/pdf/', CFOReportPDFView.as_view(), name='cfo-relatorios-pdf'),
    path(
        'relatorios/alunos/<int:enrollment_id>/',
        CFOStudentReportView.as_view(),
        name='cfo-relatorio-aluno',
    ),
    path(
        'relatorios/alunos/<int:enrollment_id>/pdf/',
        CFOStudentReportPDFView.as_view(),
        name='cfo-relatorio-aluno-pdf',
    ),
    path(
        'certificados/validar/<str:code>/',
        CFOCertificateValidateView.as_view(),
        name='cfo-certificado-validar',
    ),
] + router.urls
