"""Acesso do aluno (convite e senha), isolamento de conta externa e início por perfil."""

import logging

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMultiAlternatives
from django.db.models import Count, Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import User

from .models import (
    AvaliacaoCFO,
    CFOAttendance,
    CFOEnrollment,
    CFOLesson,
    TurmaDisciplinaCFO,
)

logger = logging.getLogger(__name__)

# Conta de aluno sem vínculo com igreja não alcança os demais módulos
EXTERNAL_STUDENT_PATHS = ('/api/cfo/', '/api/accounts/me/', '/api/accounts/profile/reset-password/')


def is_external_student(user) -> bool:
    if user.is_staff or user.is_superuser or user.church_memberships.exists():
        return False
    return user.cfo_enrollments.exists()


def invite_student(enrollment) -> str:
    """Cria/vincula a conta do aluno e envia o e-mail. Devolve o resultado."""
    email = (enrollment.email or '').strip().lower()
    if not email:
        return 'no_email'
    user = enrollment.user or User.objects.filter(email__iexact=email).first()
    if user is None:
        user = User(
            email=email, name=enrollment.full_name[:150],
            church=enrollment.church, is_active=True,
        )
        user.set_unusable_password()
        user.save()
    elif not user.is_active:
        # Conta desativada de propósito não é reativada por um convite
        return 'inactive'
    if user.church_id is None:
        user.church = enrollment.church
        user.save(update_fields=['church'])
    if enrollment.user_id != user.id:
        enrollment.user = user
        enrollment.save(update_fields=['user', 'updated_at'])

    base = settings.FRONTEND_URL.rstrip('/')
    needs_password = not user.has_usable_password()
    if needs_password:
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        url = f'{base}/cfo/definir-senha/{uid}/{default_token_generator.make_token(user)}'
    else:
        url = f'{base}/login'
    html = render_to_string('cfo/invite_email.html', {
        'name': enrollment.full_name, 'church': enrollment.church.name,
        'turma': enrollment.turma.name, 'email': user.email,
        'url': url, 'needs_password': needs_password,
    })
    text = f'Sua matrícula no CFO foi deferida. Acesse: {url} (e-mail: {user.email})'
    try:
        message = EmailMultiAlternatives(
            'Seu acesso ao CFO', text,
            settings.DEFAULT_FROM_EMAIL or settings.EMAIL_HOST_USER, [user.email],
        )
        message.attach_alternative(html, 'text/html')
        message.send()
    except Exception:
        logger.exception('Falha ao enviar convite CFO da matrícula %s', enrollment.pk)
        return 'email_failed'
    return 'sent'


class CFOSetPasswordView(APIView):
    """Define a senha pelo link do convite (uso único, expira)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'cfo_set_password'

    def post(self, request):
        try:
            pk = force_str(urlsafe_base64_decode(str(request.data.get('uid', ''))))
            user = User.objects.filter(pk=int(pk), is_active=True).first()
        except (ValueError, TypeError, OverflowError):
            user = None
        token = str(request.data.get('token', ''))
        if (
            user is None
            or not user.cfo_enrollments.exists()
            or not default_token_generator.check_token(user, token)
        ):
            raise ValidationError({'detail': 'Link inválido ou expirado. Peça um novo convite.'})
        password = str(request.data.get('password', ''))
        try:
            validate_password(password, user)
        except DjangoValidationError as error:
            raise ValidationError({'password': error.messages})
        user.set_password(password)
        user.save(update_fields=['password'])
        return Response({'email': user.email})


def _student_home(user, church):
    from . import permissions, services

    items = []
    enrollments = CFOEnrollment.objects.filter(
        permissions.own_enrollments_q(user), church=church,
        status__in=[CFOEnrollment.Status.DEFERIDO, CFOEnrollment.Status.CONCLUIDO],
    ).select_related('turma')
    for enrollment in enrollments:
        records = CFOAttendance.objects.filter(
            enrollment=enrollment, lesson__is_cancelled=False,
        )
        total = records.count()
        present = records.filter(status__in=[
            CFOAttendance.Status.PRESENTE, CFOAttendance.Status.ATRASO,
        ]).count()
        bulletin = services.student_bulletin(enrollment, published_only=True)
        items.append({
            'id': enrollment.id,
            'turma_name': enrollment.turma.name,
            'attendance_rate': round(present * 100 / total) if total else None,
            'lessons_recorded': total,
            'grades': [
                {
                    'disciplina': d['disciplina_name'],
                    'average': d['average'],
                    'status': d['status_display'],
                }
                for d in bulletin['disciplines']
            ],
        })
    return items


def _professor_home(user, church):
    offerings = TurmaDisciplinaCFO.objects.filter(
        church=church, is_active=True,
        professor__user=user, professor__is_active=True,
    ).select_related('turma', 'disciplina')
    today = timezone.localdate()
    lessons = CFOLesson.objects.filter(
        Q(teacher__user=user) | Q(teacher__isnull=True, turma__in=offerings.values('turma')),
        church=church, is_cancelled=False, date__lte=today, attendances__isnull=True,
    ).select_related('turma').order_by('date')

    pending_grades = []
    students = dict(
        CFOEnrollment.objects.filter(
            church=church, status=CFOEnrollment.Status.DEFERIDO,
        ).values_list('turma').annotate(total=Count('id'))
    )
    assessments = AvaliacaoCFO.objects.filter(
        Q(date__isnull=True) | Q(date__lte=today), turma_disciplina__in=offerings,
    ).select_related('turma_disciplina__turma', 'turma_disciplina__disciplina')
    for assessment in assessments:
        offering = assessment.turma_disciplina
        graded = assessment.notas.filter(
            enrollment__status=CFOEnrollment.Status.DEFERIDO,
        ).count()
        missing = students.get(offering.turma_id, 0) - graded
        if missing > 0 or (graded and not assessment.is_published):
            pending_grades.append({
                'id': assessment.id,
                'title': assessment.title,
                'turma_name': offering.turma.name,
                'disciplina': offering.disciplina.name,
                'missing': max(missing, 0),
                'unpublished': not assessment.is_published,
            })
    return {
        'pending_calls': [
            {'id': x.id, 'title': x.title, 'date': x.date, 'turma_name': x.turma.name}
            for x in lessons[:20]
        ],
        'pending_grades': pending_grades[:20],
    }


class CFOHomeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from . import permissions

        church = getattr(request.user, 'church', None)
        if church is None or not permissions.has_cfo_access(request.user, church):
            raise PermissionDenied('Você não tem acesso ao módulo CFO.')
        return Response({
            'professor': _professor_home(request.user, church),
            'student': _student_home(request.user, church),
        })
