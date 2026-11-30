"""Paridade de boletim do Administrador(a) Técnico(a)."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership


class AdminTecnicoBoletimParityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Boletim')
        self.congregation = make_congregation(self.sede)
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )

    def test_folder_list_is_available(self):
        client = APIClient()
        client.force_authenticate(user=self.tecnico)

        response = client.get(reverse('folder-list'))

        self.assertEqual(response.status_code, 200)
