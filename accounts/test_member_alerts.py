from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_church, make_user_with_membership
from accounts.models import ChurchMembership, Member, MinistryArea


class MemberAlertsViewTests(TestCase):
    def setUp(self):
        self.church = make_church('Alerta Teste')
        self.user = make_user_with_membership(
            'alerts@teste.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
        )
        self.area = MinistryArea.objects.create(church=self.church, name='Coral')
        self.url = reverse('member-self-alerts')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _member(self, name, **extra):
        defaults = {
            'church': self.church,
            'name': name,
            'status': Member.Status.ACTIVE,
        }
        defaults.update(extra)
        return Member.objects.create(**defaults)

    def test_only_members_with_issues_are_returned_in_name_order(self):
        bruno = self._member(
            'Bruno Sem Foto',
            phone='(83) 99999-1111',
            cpf='11111111111',
            rg='1111111',
            latitude=-7.1,
            longitude=-34.8,
        )
        carla = self._member(
            'Carla Sem Ponto',
            phone='(83) 99999-2222',
            cpf='22222222222',
            rg='2222222',
            photo='members/carla.png',
        )
        bruno.ministry_areas.add(self.area)
        carla.ministry_areas.add(self.area)
        ana = self._member(
            'Ana Completa',
            phone='(83) 99999-3333',
            email='ana@teste.invalid',
            cpf='33333333333',
            rg='3333333',
            birth_date='1990-01-01',
            baptism_date='1991-01-01',
            born_in_city='Campina Grande',
            born_in_state='PB',
            profession='Professora',
            education_level=Member.EducationLevel.SUPERIOR,
            marital_status=Member.MaritalStatus.SOLTEIRO,
            father_name='Bruno Sem Foto',
            mother_name='Carla Sem Ponto',
            church_entry=Member.ChurchEntry.BATISMO,
            street='Rua A',
            number='10',
            neighborhood='Centro',
            city='Campina Grande',
            state='PB',
            cep='58000000',
            photo='members/ana.png',
            latitude=-7.2,
            longitude=-34.9,
        )
        ana.ministry_areas.add(self.area)

        resp = self.client.get(self.url)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['count'], 2)
        self.assertEqual(
            [row['name'] for row in resp.data['results']],
            ['Bruno Sem Foto', 'Carla Sem Ponto'],
        )

    def test_photo_location_and_area_issues_are_reported(self):
        member = self._member(
            'Sem Tudo',
            phone='(83) 99999-4444',
            cpf='44444444444',
            rg='4444444',
        )

        resp = self.client.get(self.url)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        row = next(row for row in resp.data['results'] if row['id'] == member.id)
        codes = {issue['code'] for issue in row['analysis']['issues']}
        self.assertIn('photo_missing', codes)
        self.assertIn('location_missing', codes)
        self.assertIn('ministry_area_missing', codes)

    def test_search_matches_name_cpf_and_phone_with_or_without_punctuation(self):
        member = self._member(
            'Ana Alvo',
            phone='(83) 99999-5555',
            cpf='123.456.789-09',
            rg='5555555',
        )

        for query in (
            'Ana',
            '123.456.789-09',
            '12345678909',
            '(83) 99999-5555',
            '83999995555',
        ):
            with self.subTest(query=query):
                resp = self.client.get(self.url, {'search': query})
                self.assertEqual(resp.status_code, status.HTTP_200_OK)
                self.assertEqual(resp.data['count'], 1)
                self.assertEqual(resp.data['results'][0]['id'], member.id)

    def test_pagination_is_always_on_and_ordered_by_name(self):
        for index, name in enumerate(('Carla', 'Ana', 'Bruno'), start=1):
            self._member(
                name,
                phone=f'(83) 99999-{index:04d}',
                cpf=f'{index}' * 11,
                rg=f'{index}' * 7,
            )

        resp = self.client.get(self.url, {'page_size': 2})

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['count'], 3)
        self.assertEqual(
            [row['name'] for row in resp.data['results']],
            ['Ana', 'Bruno'],
        )
        self.assertIsNotNone(resp.data['next'])

        resp2 = self.client.get(resp.data['next'])

        self.assertEqual(
            [row['name'] for row in resp2.data['results']],
            ['Carla'],
        )

    def test_duplicate_issues_are_included(self):
        self._member(
            'Ana Um',
            phone='(83) 99999-7777',
            cpf='77777777777',
            rg='7777777',
        )
        self._member(
            'Ana Dois',
            phone='(83) 99999-8888',
            cpf='77777777777',
            rg='8888888',
        )

        resp = self.client.get(self.url)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['count'], 2)
        for row in resp.data['results']:
            codes = {issue['code'] for issue in row['analysis']['issues']}
            self.assertIn('cpf_duplicate', codes)

    def test_member_role_cannot_access_alerts(self):
        member_user = make_user_with_membership(
            'membro-alerts@teste.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
        )
        client = APIClient()
        client.force_authenticate(user=member_user)

        resp = client.get(self.url)

        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_tecnico_can_access_alerts(self):
        tecnico = make_user_with_membership(
            'tecnico-alerts@teste.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        client = APIClient()
        client.force_authenticate(user=tecnico)

        resp = client.get(self.url)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
