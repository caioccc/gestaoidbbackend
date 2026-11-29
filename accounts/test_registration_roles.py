"""FR-022: o papel não é oferecido nem aceito no cadastro público/responsável."""
from django.test import TestCase
from django.urls import reverse

from accounts.factories import (
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from accounts.serializers import (
    ChurchCreateSerializer,
    ChurchUpdateSerializer,
    RegisterSerializer,
)


class RegistrationRoleChoicesTests(TestCase):
    def test_public_registration_offers_only_pastor_and_treasurer(self):
        self.assertEqual(
            list(RegisterSerializer.ROLE_CHOICES),
            [
                ChurchMembership.Role.PASTOR,
                ChurchMembership.Role.TESOUREIRO,
            ],
        )

    def test_public_registration_rejects_admin_tecnico(self):
        response = self.client.post(
            reverse('register'),
            {
                'email': 'cadastro@exemplo.invalid',
                'password': 'S3nh@forte',
                'name': 'Pessoa Fictícia',
                'church_name': 'Igreja Fictícia',
                'church_type': 'INDEPENDENT',
                'role': 'ADMIN_TECNICO',
                'city': 'Campina Grande',
                'state': 'PB',
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('role', response.data)


class ResponsibleUserRoleTests(TestCase):
    def _create_payload(self, role):
        return {
            'name': 'Congregação Fictícia',
            'church_type': 'CONGREGATION',
            'accounting_category': 'DIZIMO',
            'city': 'Campina Grande',
            'state': 'PB',
            'responsible_user': {
                'email': 'responsavel@exemplo.invalid',
                'name': 'Responsável',
                'role': role,
            },
        }

    def test_create_serializer_rejects_admin_tecnico(self):
        serializer = ChurchCreateSerializer(data=self._create_payload('ADMIN_TECNICO'))

        self.assertFalse(serializer.is_valid())
        self.assertIn('responsible_user', serializer.errors)

    def test_create_serializer_keeps_current_options(self):
        for role in ('PASTOR', 'TESOUREIRO', 'SECRETARIA'):
            with self.subTest(role=role):
                serializer = ChurchCreateSerializer(
                    data=self._create_payload(role),
                )
                self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_update_serializer_rejects_admin_tecnico(self):
        user = make_user('existente@exemplo.invalid')
        serializer = ChurchUpdateSerializer(data={
            'name': 'Congregação',
            'city': 'Campina Grande',
            'state': 'PB',
            'responsible_user': {'user_id': user.id, 'role': 'ADMIN_TECNICO'},
        })

        self.assertFalse(serializer.is_valid())
        self.assertIn('responsible_user', serializer.errors)

    def test_responsible_user_prioritizes_pastor(self):
        sede = make_church('Sede Responsável')
        congregation = make_congregation(sede)
        make_user_with_membership(
            'tecnico@exemplo.invalid',
            congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        pastor = make_user_with_membership(
            'pastor@exemplo.invalid',
            congregation,
            ChurchMembership.Role.PASTOR,
        )

        self.assertEqual(congregation.responsible_user, pastor)

    def test_responsible_fallback_rule_is_unchanged(self):
        # Decisão C: sem Pastor vinculado, permanece o primeiro vínculo criado.
        sede = make_church('Sede Sem Pastor')
        congregation = make_congregation(sede)
        first_user = make_user_with_membership(
            'primeiro@exemplo.invalid',
            congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        make_user_with_membership(
            'segunda@exemplo.invalid',
            congregation,
            ChurchMembership.Role.SECRETARIA,
        )

        self.assertEqual(congregation.responsible_user, first_user)
