"""Convite do aluno externo, isolamento da conta e início por perfil."""

import re

from django.core import mail
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import ChurchMembership, User

from .models import CFOEnrollment, CFOMaterial, CFOMembership
from .tests import CFOTestCase, add_membership, make_user


class StudentAccessTests(CFOTestCase):
    def _approve(self, email):
        self.make_turma()
        turma = CFOEnrollment.objects.get(member=self.student_member).turma
        enrollment = CFOEnrollment.objects.create(
            church=self.church, turma=turma, full_name='Externo', email=email,
        )
        self.auth(self.secretaria)
        response = self.client.post(f'/api/cfo/matriculas/{enrollment.pk}/approve/')
        self.assertEqual(response.data['invite'], 'sent')
        return enrollment

    def test_invite_password_login_and_isolation(self):
        enrollment = self._approve('externo@example.invalid')
        uid, token = re.search(r'definir-senha/([^/]+)/([\w-]+)', mail.outbox[0].body).groups()
        data = {'uid': uid, 'token': token, 'password': 'Senha-Forte-2026!'}
        url = reverse('cfo-set-password')

        self.assertEqual(APIClient().post(url, data).status_code, 200)
        self.assertEqual(APIClient().post(url, data).status_code, 400)

        client = APIClient()
        login = client.post('/api/accounts/login/', {
            'email': 'externo@example.invalid', 'password': data['password'],
        })
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        user = User.objects.get(email='externo@example.invalid')
        self.assertFalse(ChurchMembership.objects.filter(user=user).exists())

        home = client.get('/api/cfo/home/')
        self.assertEqual([x['id'] for x in home.data['student']], [enrollment.pk])
        mine = client.get('/api/cfo/matriculas/me/')
        self.assertEqual([x['id'] for x in mine.data], [enrollment.pk])
        self.assertEqual(client.get('/api/accounts/members/').status_code, 403)
        self.assertEqual(client.put('/api/accounts/profile/', {}).status_code, 403)
        for path in ('equipe/', 'relatorios/', 'matriculas/public-link/'):
            self.assertEqual(client.get(f'/api/cfo/{path}').status_code, 403, path)

    def test_student_without_link_sees_nothing_of_others(self):
        self.make_turma()
        turma = CFOEnrollment.objects.get(member=self.student_member).turma
        CFOEnrollment.objects.create(church=self.church, turma=turma, full_name='Solto')
        CFOMaterial.objects.create(
            church=self.church, title='restrito', curso=turma.curso,
            turma=turma, is_published=True,
        )
        loose = make_user('solto@example.invalid', church=self.church)
        CFOMembership.objects.create(church=self.church, user=loose, role='ALUNO_CFO')
        self.auth(loose)

        response = self.client.get('/api/cfo/materiais/')

        self.assertNotIn('restrito', str(response.data))

    def test_member_without_enrollment_is_not_restricted(self):
        user = make_user('membro@example.invalid', church=self.church)
        add_membership(user, self.church, ChurchMembership.Role.MEMBRO)
        from .access import is_external_student

        self.assertFalse(is_external_student(user))
