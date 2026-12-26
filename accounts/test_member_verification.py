"""Testes da Análise Cadastral."""

from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Church, ChurchMembership, ConsultationLink, Member, User


class MemberVerificationTests(APITestCase):
    def setUp(self):
        self.church = Church.objects.create(name='Sede', state='PB', city='Campina Grande')
        self.other = Church.objects.create(name='Outra', state='PE', city='Recife')
        self.member = Member.objects.create(church=self.church, name='Maria')
        self.url = reverse('member-verification', args=[self.member.pk])

    def _login(self, role, church=None):
        church = church or self.church
        user = User.objects.create_user(
            email=f'{role}{church.pk}@x.com', password='x',
        )
        ChurchMembership.objects.create(user=user, church=church, role=role)
        user.church = church
        user.save()
        self.client.force_authenticate(user)

    def test_save_records_status_and_history_once_per_view(self):
        self._login('SECRETARIA')
        self.assertEqual(self.client.get(self.url).data['status'], 'PENDENTE')
        self.assertEqual(len(self.client.get(self.url).data['history']), 1)

        response = self.client.put(
            self.url, {'status': 'VERIFICADO', 'cpf_checked': True}, format='json',
        )

        self.assertEqual(response.data['status'], 'VERIFICADO')
        self.assertEqual(response.data['history'][0]['summary'], 'Verificado: CPF')
        self.assertEqual(
            response.data['history'][0]['actor_role'],
            ChurchMembership.Role.SECRETARIA.label,
        )

    def test_other_roles_and_other_churches_are_blocked(self):
        self._login('MEMBRO')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self._login('SECRETARIA', self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_links_are_seeded_and_reject_unsafe_urls(self):
        self._login('PASTOR')
        url = reverse('consultation-link-list')

        self.assertEqual(len(self.client.get(url).data), 6)
        response = self.client.post(url, {'title': 'x', 'url': 'javascript:alert(1)'})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(ConsultationLink.objects.filter(church=self.church).count(), 6)
