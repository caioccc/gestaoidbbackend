"""Testes da Análise Cadastral."""

from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Church, ChurchMembership, ConsultationLink, User


class MemberVerificationTests(APITestCase):
    def setUp(self):
        self.church = Church.objects.create(name='Sede', state='PB', city='Campina Grande')

    def _login(self, role):
        church = self.church
        user = User.objects.create_user(
            email=f'{role}{church.pk}@x.com', password='x',
        )
        ChurchMembership.objects.create(user=user, church=church, role=role)
        user.church = church
        user.save()
        self.client.force_authenticate(user)

    def test_other_roles_are_blocked(self):
        self._login('MEMBRO')
        response = self.client.get(reverse('consultation-link-list'))
        self.assertEqual(response.status_code, 403)

    def test_links_are_seeded_and_reject_unsafe_urls(self):
        self._login('PASTOR')
        url = reverse('consultation-link-list')

        self.assertEqual(len(self.client.get(url).data), 6)
        response = self.client.post(url, {'title': 'x', 'url': 'javascript:alert(1)'})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(ConsultationLink.objects.filter(church=self.church).count(), 6)
