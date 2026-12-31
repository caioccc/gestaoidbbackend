"""Testes da fundação compartilhada: saúde, erros, auditoria e bases escopadas."""
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from accounts.factories import make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling import exceptions
from scheduling.models import Department
from scheduling.serializers import ChurchScopedModelSerializer
from scheduling.services import audit
from scheduling.tests.factories import make_department, make_scheduling_church
from scheduling.viewsets import ChurchScopedModelViewSet


class DepartmentTestSerializer(ChurchScopedModelSerializer):
    class Meta:
        model = Department
        fields = ['id', 'name', 'church']


class DepartmentTestViewSet(ChurchScopedModelViewSet):
    queryset = Department.objects.all()
    serializer_class = DepartmentTestSerializer


def _raising_view(error_class):
    class RaisingView(APIView):
        permission_classes = [AllowAny]

        def get(self, request):
            raise error_class()

    return RaisingView.as_view()


class HealthEndpointTests(TestCase):
    def test_health_is_public_and_has_no_personal_data(self):
        response = APIClient().get('/api/scheduling/health/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['status'], 'ok')
        self.assertEqual(response.json()['module'], 'scheduling')
        self.assertNotIn('members', response.json())
        self.assertNotIn('users', response.json())

    def test_health_url_is_namespaced(self):
        self.assertEqual(reverse('scheduling:health'), '/api/scheduling/health/')


class BusinessErrorEnvelopeTests(TestCase):
    CASES = (
        (exceptions.ScopeDenied, 403, 'scheduling.scope_denied'),
        (exceptions.ActivityDuplicate, 409, 'scheduling.activity_duplicate'),
        (exceptions.PositionConflict, 409, 'scheduling.position_conflict'),
        (exceptions.TimeConflict, 409, 'scheduling.time_conflict'),
        (exceptions.ScaleNotPublished, 422, 'scheduling.scale_not_published'),
        (exceptions.AbsenceAlreadyOpen, 409, 'scheduling.absence_already_open'),
        (
            exceptions.NoPendingToAcknowledge,
            409,
            'scheduling.no_pending_to_acknowledge',
        ),
        (exceptions.ReasonForbidden, 403, 'scheduling.reason_forbidden'),
        (exceptions.ExportStale, 409, 'scheduling.export_stale'),
        (exceptions.ActiveChurchRequired, 400, 'scheduling.active_church_required'),
    )

    def test_each_business_error_exposes_code_and_safe_message(self):
        request = APIRequestFactory().get('/api/scheduling/test/')

        for error_class, expected_status, expected_code in self.CASES:
            with self.subTest(code=expected_code):
                response = _raising_view(error_class)(request)

                self.assertEqual(response.status_code, expected_status)
                self.assertEqual(response.data['code'], expected_code)
                self.assertTrue(response.data['detail'])
                self.assertNotIn('reason', response.data)
                self.assertNotIn('phone', response.data)


class AuditFacadeTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Auditoria Fictícia')
        self.user = make_user_with_membership(
            'auditoria.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.request = APIRequestFactory().get('/api/scheduling/activities/')
        force_authenticate(self.request, user=self.user)

    def test_record_event_keeps_only_allowed_metadata(self):
        event = audit.record_event(
            action=AuditEvent.Action.SCHEDULE_CREATED,
            actor=self.user,
            church=self.church,
            entity_type=AuditEvent.EntityType.SCHEDULE,
            entity_id=42,
            metadata={
                'source': 'app',
                'count': 2,
                'reason_code': 'duplicate_warning',
                'reason_text': 'Texto pessoal que não pode ser auditado',
                'phone': '(83) 90000-0000',
                'cpf': '000.000.000-00',
                'email': 'pessoa@exemplo.invalid',
                'token': 'token-secreto',
                'unknown_key': 'valor',
            },
            request=self.request,
        )

        self.assertEqual(event.action, AuditEvent.Action.SCHEDULE_CREATED)
        self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.church, self.church)
        self.assertEqual(event.entity_type, AuditEvent.EntityType.SCHEDULE)
        self.assertEqual(event.entity_id, 42)
        self.assertEqual(
            event.metadata,
            {'source': 'app', 'count': 2, 'reason_code': 'duplicate_warning'},
        )

    def test_record_scope_denied_uses_department_entity(self):
        department = make_department(self.church)

        event = audit.record_scope_denied(
            actor=self.user,
            department=department,
            request=self.request,
        )

        self.assertEqual(event.action, AuditEvent.Action.SCHEDULE_ACCESS_DENIED)
        self.assertEqual(event.result, AuditEvent.Result.DENIED)
        self.assertEqual(event.entity_type, AuditEvent.EntityType.DEPARTMENT)
        self.assertEqual(event.entity_id, department.id)
        self.assertEqual(event.metadata, {'reason_code': 'scope_denied'})

    def test_invalid_metadata_is_discarded(self):
        event = audit.record_event(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            actor=self.user,
            church=self.church,
            metadata='texto que não é um dicionário',
        )

        self.assertEqual(event.metadata, {})

    def test_audit_failure_never_breaks_the_business_action(self):
        with mock.patch(
            'scheduling.services.audit.record_audit_event',
            side_effect=RuntimeError('auditoria indisponível'),
        ):
            with self.assertLogs('scheduling.services.audit', level='ERROR'):
                result = audit.record_event(
                    action=AuditEvent.Action.SCHEDULE_PUBLISHED,
                    actor=self.user,
                    church=self.church,
                )

        self.assertIsNone(result)


class ChurchScopedViewSetTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Base Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Base')
        self.department = make_department(self.church, name='Mídia Base')
        make_department(self.church, name='Som Base')
        self.external = make_department(
            self.other_church, name='Mídia Externa',
        )
        self.user = make_user_with_membership(
            'membro.base@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        self.admin = make_user(
            'admin.base@exemplo.invalid', church=self.church, is_staff=True,
        )
        self.external_user = make_user_with_membership(
            'membro.externo@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.MEMBRO,
        )

    def _list(self, user):
        request = APIRequestFactory().get('/api/scheduling/departments/')
        force_authenticate(request, user=user)
        return DepartmentTestViewSet.as_view({'get': 'list'})(request)

    def test_list_only_returns_the_active_church(self):
        response = self._list(self.user)
        ids = {row['id'] for row in response.data['results']}

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            ids,
            set(Department.objects.filter(church=self.church).values_list(
                'id', flat=True,
            )),
        )
        self.assertNotIn(self.external.id, ids)

    def test_admin_is_also_limited_to_the_active_church(self):
        response = self._list(self.admin)
        ids = {row['id'] for row in response.data['results']}

        self.assertNotIn(self.external.id, ids)

    def test_create_assigns_the_active_church(self):
        request = APIRequestFactory().post(
            '/api/scheduling/departments/',
            {'name': 'Novo Departamento Fictício'},
            format='json',
        )
        force_authenticate(request, user=self.user)

        response = DepartmentTestViewSet.as_view({'post': 'create'})(request)

        self.assertEqual(
            response.status_code, status.HTTP_201_CREATED, response.data,
        )
        created = Department.objects.get(name='Novo Departamento Fictício')
        self.assertEqual(created.church, self.church)

    def test_cannot_move_department_to_another_church(self):
        request = APIRequestFactory().patch(
            f'/api/scheduling/departments/{self.department.id}/',
            {'church': self.other_church.id},
            format='json',
        )
        force_authenticate(request, user=self.user)

        response = DepartmentTestViewSet.as_view(
            {'patch': 'partial_update'},
        )(request, pk=str(self.department.id))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.department.refresh_from_db()
        self.assertEqual(self.department.church, self.church)

    def test_cross_church_retrieve_is_not_found(self):
        request = APIRequestFactory().get(
            f'/api/scheduling/departments/{self.department.id}/',
        )
        force_authenticate(request, user=self.external_user)

        response = DepartmentTestViewSet.as_view(
            {'get': 'retrieve'},
        )(request, pk=str(self.department.id))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_user_without_active_church_gets_business_error(self):
        user = make_user('sem.igreja.base@exemplo.invalid')
        response = self._list(user)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data['code'], 'scheduling.active_church_required')

    def test_serializer_rejects_cross_church_payload(self):
        serializer = DepartmentTestSerializer(
            data={'name': 'Tentativa', 'church': self.other_church.id},
            context={'request': self.request_for(self.user)},
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('church', serializer.errors)

    def test_serializer_without_request_context_does_not_inject_church(self):
        serializer = DepartmentTestSerializer(data={'name': 'Sem contexto'})

        attrs = serializer.to_internal_value({'name': 'Sem contexto'})

        self.assertNotIn('church', attrs)

    def request_for(self, user):
        request = APIRequestFactory().post('/api/scheduling/departments/')
        force_authenticate(request, user=user)
        return Request(request)
