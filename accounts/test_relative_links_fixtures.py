"""Fixtures anonimizadas para os testes de vínculo de parentes.

Nunca use dados reais de fiéis. As funções abaixo só criam pessoas fictícias.
"""
from datetime import date

from rest_framework.test import APIClient

from accounts.factories import make_church, make_member, make_user_with_membership
from accounts.models import ChurchMembership


class RelativeLinkTestMixin:
    """Cenário base: igreja, secretaria autenticada e membro adulto."""

    def setUp(self):
        self.church = make_church(
            'Igreja Parentes Fictícios',
            card_valid_until=date(2027, 12, 31),
        )
        self.staff = make_user_with_membership(
            'secretaria.parentes@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.member = make_member(
            self.church,
            name='Ana Fictícia',
            birth_date=date(1990, 5, 10),
            phone='(83) 90000-0001',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.staff)

    def make_member(self, name, *, birth_date=None, phone='', **extra):
        return make_member(
            self.church,
            name=name,
            birth_date=birth_date,
            phone=phone,
            **extra,
        )

    def patch_relatives(self, relatives, member=None):
        member = member or self.member
        return self.client.patch(
            f'/api/accounts/members/{member.id}/',
            {'relatives': relatives},
            format='json',
        )

    def post_member(self, name, relatives=None, **extra):
        payload = {
            'name': name,
            'birth_date': extra.pop('birth_date', '1991-02-03'),
            'phone': extra.pop('phone', '(83) 90000-0099'),
            'relatives': relatives or [],
        }
        payload.update(extra)
        return self.client.post('/api/accounts/members/', payload, format='json')
