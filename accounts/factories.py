"""Helpers de teste para usuários, igrejas e vínculos.

Somente dados fictícios. Nunca use dados reais de fiéis em testes.
"""
from django.contrib.auth import get_user_model

from .models import Church, ChurchMembership, Member

User = get_user_model()

DEFAULT_PASSWORD = 'S3nh@segura'


def make_church(
    name='Igreja Teste',
    *,
    church_type=Church.ChurchType.INDEPENDENT,
    parent_church=None,
    status='ACTIVE',
    is_approved=True,
    city='Campina Grande',
    state='PB',
    **extra,
):
    """Cria uma igreja fictícia (Sede por padrão)."""
    return Church.objects.create(
        name=name,
        church_type=church_type,
        parent_church=parent_church,
        status=status,
        is_approved=is_approved,
        city=city,
        state=state,
        **extra,
    )


def make_congregation(parent_church, name='Congregação Teste', **kwargs):
    """Cria uma congregação aprovada vinculada à Sede informada."""
    defaults = {
        'church_type': Church.ChurchType.CONGREGATION,
        'parent_church': parent_church,
        'accounting_category': 'DIZIMO',
    }
    defaults.update(kwargs)
    return make_church(name=name, **defaults)


def make_member(
    church,
    name='Membro Teste',
    *,
    birth_date=None,
    phone='',
    email='',
    cpf='',
    card_number=None,
    **extra,
):
    """Cria um membro fictício da igreja informada."""
    return Member.objects.create(
        church=church,
        name=name,
        birth_date=birth_date,
        phone=phone,
        email=email,
        cpf=cpf,
        card_number=card_number,
        **extra,
    )


def make_user(
    email,
    *,
    name='Usuário de Teste',
    church=None,
    is_staff=False,
    is_active=True,
    password=DEFAULT_PASSWORD,
):
    """Cria uma conta fictícia com senha conhecida."""
    user = User.objects.create(
        email=email,
        name=name,
        church=church,
        is_staff=is_staff,
        is_active=is_active,
    )
    user.set_password(password)
    user.save(update_fields=['password'])
    return user


def add_membership(user, church, role):
    """Vincula o usuário à igreja com o papel informado."""
    return ChurchMembership.objects.create(user=user, church=church, role=role)


def make_user_with_membership(
    email,
    church,
    role,
    *,
    name='Usuário de Teste',
    is_staff=False,
    is_active=True,
):
    """Atalho: cria a conta já vinculada à igreja com o papel."""
    user = make_user(
        email,
        name=name,
        church=church,
        is_staff=is_staff,
        is_active=is_active,
    )
    add_membership(user, church, role)
    return user
