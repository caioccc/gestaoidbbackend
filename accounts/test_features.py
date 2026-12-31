"""Testes dos módulos por igreja."""

from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Church, ChurchMembership, User


class ChurchFeaturesTests(APITestCase):
    def setUp(self):
        self.church = Church.objects.create(name='Sede', state='PB', city='Campina Grande')
        self.other = Church.objects.create(name='Outra', state='PE', city='Recife')
        self.url = reverse('church-features', args=[self.church.pk])
        self.pastor = User.objects.create_user(email='p@x.com', password='x')
        ChurchMembership.objects.create(
            user=self.pastor, church=self.church, role=ChurchMembership.Role.PASTOR,
        )
        self.pastor.church = self.church
        self.pastor.save()
        self.admin = User.objects.create_user(email='a@x.com', password='x')
        self.admin.is_staff = True
        self.admin.save()

    def test_only_admin_changes_and_only_the_target_church(self):
        data = {'disabled_features': ['cfo']}
        self.client.force_authenticate(self.pastor)
        self.assertEqual(self.client.put(self.url, data, format='json').status_code, 403)

        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.put(self.url, data, format='json').status_code, 200)

        self.church.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.church.disabled_features, ['cfo'])
        self.assertEqual(self.other.disabled_features, [])

    def test_member_reads_own_church_only_and_session_exposes_flags(self):
        self.church.disabled_features = ['music']
        self.church.save()
        self.client.force_authenticate(self.pastor)

        me = self.client.get(reverse('me'))
        self.assertEqual(me.data['user']['church']['disabled_features'], ['music'])
        self.assertEqual(self.client.get(self.url).status_code, 200)
        other = reverse('church-features', args=[self.other.pk])
        self.assertEqual(self.client.get(other).status_code, 403)

    def test_unknown_key_is_rejected(self):
        self.client.force_authenticate(self.admin)
        response = self.client.put(
            self.url, {'disabled_features': ['settings']}, format='json',
        )
        self.assertEqual(response.status_code, 400)
