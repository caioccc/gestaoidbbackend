"""Testes do papel Administrador(a) Técnico(a) no vínculo usuário–igreja.

Cobre `data-model.md` §1.1 (`ChurchMembership.role`).
"""
from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.factories import add_membership, make_church, make_congregation, make_user
from accounts.models import ChurchMembership


class AdminTecnicoRoleTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Teste')
        self.congregation = make_congregation(self.sede)
        self.user = make_user('tecnico@exemplo.invalid', church=self.congregation)

    def test_role_exists_with_readable_label(self):
        self.assertEqual(
            ChurchMembership.Role.ADMIN_TECNICO,
            'ADMIN_TECNICO',
        )
        self.assertEqual(
            ChurchMembership.Role.ADMIN_TECNICO.label,
            'Administrador(a) Técnico(a)',
        )

    def test_role_is_part_of_choices(self):
        self.assertIn(
            ChurchMembership.Role.ADMIN_TECNICO,
            ChurchMembership.Role.values,
        )

    def test_membership_role_is_local_to_the_church(self):
        add_membership(
            self.user, self.congregation, ChurchMembership.Role.ADMIN_TECNICO,
        )

        self.assertEqual(
            self.user.get_role_for(self.congregation),
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.assertIsNone(self.user.get_role_for(self.sede))

    def test_role_is_inherited_by_daughters_from_the_sede(self):
        tecnico_na_sede = make_user('tecnico-sede@exemplo.invalid', church=self.sede)
        add_membership(
            tecnico_na_sede, self.sede, ChurchMembership.Role.ADMIN_TECNICO,
        )

        self.assertEqual(
            tecnico_na_sede.get_role_for(self.congregation),
            ChurchMembership.Role.ADMIN_TECNICO,
        )

    def test_local_membership_takes_precedence_over_inheritance(self):
        tecnico_na_sede = make_user('tecnico-sede2@exemplo.invalid', church=self.sede)
        add_membership(
            tecnico_na_sede, self.sede, ChurchMembership.Role.ADMIN_TECNICO,
        )
        add_membership(
            tecnico_na_sede,
            self.congregation,
            ChurchMembership.Role.SECRETARIA,
        )

        self.assertEqual(
            tecnico_na_sede.get_role_for(self.congregation),
            ChurchMembership.Role.SECRETARIA,
        )

    def test_user_keeps_a_single_membership_per_church(self):
        add_membership(
            self.user, self.congregation, ChurchMembership.Role.ADMIN_TECNICO,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                add_membership(
                    self.user,
                    self.congregation,
                    ChurchMembership.Role.SECRETARIA,
                )
