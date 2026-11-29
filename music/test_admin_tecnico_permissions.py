"""Paridade de música do Administrador(a) Técnico(a), sem herança de Sede."""
from types import SimpleNamespace

from django.test import TestCase

from accounts.factories import (
    make_church,
    make_congregation,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from music.permissions import (
    _inherits_pastor,
    can_edit_setlist,
    can_edit_song,
    can_govern_setlist,
)
from music.views import MANAGER_ROLES, SETLIST_GOVERNANCE_ROLES


class AdminTecnicoMusicParityTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Música')
        self.congregation = make_congregation(self.sede)
        self.tecnico = make_user_with_membership(
            'tecnico@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.song_de_outro = SimpleNamespace(created_by_id=999)
        self.setlist_de_outro = SimpleNamespace(created_by_id=999)

    def test_governance_roles_include_admin_tecnico(self):
        self.assertIn('ADMIN_TECNICO', SETLIST_GOVERNANCE_ROLES)
        self.assertIn('ADMIN_TECNICO', MANAGER_ROLES)

    def test_admin_tecnico_governs_songs_and_setlists(self):
        self.assertTrue(can_edit_song(self.tecnico, self.song_de_outro))
        self.assertTrue(can_govern_setlist(self.tecnico))
        self.assertTrue(can_edit_setlist(self.tecnico, self.setlist_de_outro))

    def test_admin_tecnico_in_sede_does_not_inherit_pastor_governance(self):
        tecnico_sede = make_user_with_membership(
            'tecnico-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        tecnico_sede.church = self.congregation
        tecnico_sede.save(update_fields=['church'])

        self.assertFalse(_inherits_pastor(tecnico_sede))

    def test_pastor_in_sede_keeps_inheritance(self):
        pastor_sede = make_user_with_membership(
            'pastor-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.PASTOR,
        )
        pastor_sede.church = self.congregation
        pastor_sede.save(update_fields=['church'])

        self.assertTrue(_inherits_pastor(pastor_sede))
