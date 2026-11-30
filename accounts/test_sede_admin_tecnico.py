"""Admin Técnico vinculado à Sede: opera as filhas, sem governança nem pastores."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_congregation,
    make_user,
    make_user_with_membership,
)
from accounts.models import Church, ChurchMembership
from accounts.permissions import (
    accessible_churches,
    can_manage_church,
)


class SedeAdminTecnicoTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Técnica')
        self.congregation = make_congregation(self.sede)
        self.sibling = make_congregation(self.sede, name='Congregação Irmã')
        self.unrelated = make_church('Igreja Sem Relação')
        self.tecnico = make_user_with_membership(
            'tecnico-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.pastor_sede = make_user_with_membership(
            'pastor-sede@exemplo.invalid',
            self.sede,
            ChurchMembership.Role.PASTOR,
        )
        self.pastor_filha = make_user_with_membership(
            'pastor-filha@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.PASTOR,
        )
        self.admin = make_user(
            'admin@exemplo.invalid', church=self.sede, is_staff=True,
        )
        self.pending = make_congregation(
            self.sede, name='Congregação Pendente', status='PENDING',
            is_approved=False,
        )

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _activate(self, church):
        self.tecnico.church = church
        self.tecnico.save(update_fields=['church'])

    def test_role_is_inherited_for_daughters(self):
        self.assertEqual(
            self.tecnico.get_role_for(self.congregation),
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.assertEqual(
            self.tecnico.get_role_for(self.sibling),
            ChurchMembership.Role.ADMIN_TECNICO,
        )

    def test_capability_flag_is_true(self):
        self.assertTrue(self.tecnico.can_access_sede_congregations)
        self.assertFalse(self.tecnico.can_manage_churches)
        self.assertFalse(self.tecnico.can_approve_congregations)

    def test_accessible_churches_cover_sede_and_approved_daughters(self):
        churches = set(accessible_churches(self.tecnico))

        self.assertEqual(churches, {self.sede, self.congregation, self.sibling})
        self.assertFalse(can_manage_church(self.tecnico, self.unrelated))

    def test_can_switch_to_a_daughter(self):
        response = self._client(self.tecnico).post(
            reverse('switch-church'),
            {'church_id': self.congregation.id},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['user']['role'], 'ADMIN_TECNICO')
        self.assertTrue(
            response.data['user']['can_access_sede_congregations']
        )

    def test_operates_local_modules_in_a_daughter(self):
        self._activate(self.congregation)
        client = self._client(self.tecnico)

        responses = {
            'members': client.get(
                reverse('church-members-list', args=[self.congregation.id]),
            ),
            'events': client.get(reverse('event-list')),
            'folders': client.get(reverse('folder-list')),
            'finance': client.get(reverse('entry-list')),
            'users': client.get(
                reverse('church-users', args=[self.congregation.id]),
            ),
        }

        for label, response in responses.items():
            with self.subTest(label=label):
                self.assertEqual(response.status_code, 200)

    def test_manages_common_users_in_a_daughter(self):
        self._activate(self.congregation)

        created = self._client(self.tecnico).post(
            reverse('church-users', args=[self.congregation.id]),
            {
                'email': 'secretaria-filha@exemplo.invalid',
                'name': 'Secretária da Filha',
                'role': 'SECRETARIA',
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )

        self.assertEqual(created.status_code, 201)

    def test_cannot_assign_or_manage_pastors_in_a_daughter(self):
        self._activate(self.congregation)
        client = self._client(self.tecnico)
        membership = ChurchMembership.objects.get(
            user=self.pastor_filha, church=self.congregation,
        )

        create_pastor = client.post(
            reverse('church-users', args=[self.congregation.id]),
            {
                'email': 'pastor-novo@exemplo.invalid',
                'name': 'Pastor Novo',
                'role': 'PASTOR',
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )
        create_tecnico = client.post(
            reverse('church-users', args=[self.congregation.id]),
            {
                'email': 'tecnico-novo@exemplo.invalid',
                'name': 'Técnico Novo',
                'role': 'ADMIN_TECNICO',
                'password': 'S3nh@forte',
                'password2': 'S3nh@forte',
            },
            format='json',
        )
        change_pastor = client.patch(
            reverse(
                'church-user-detail',
                args=[self.congregation.id, membership.id],
            ),
            {'role': 'MEMBRO'},
            format='json',
        )
        remove_pastor = client.delete(
            reverse(
                'church-user-detail',
                args=[self.congregation.id, membership.id],
            ),
        )

        self.assertEqual(create_pastor.status_code, 403)
        self.assertEqual(create_tecnico.status_code, 403)
        self.assertEqual(change_pastor.status_code, 403)
        self.assertEqual(remove_pastor.status_code, 403)

    def test_cannot_manage_pastors_in_the_sede(self):
        membership = ChurchMembership.objects.get(
            user=self.pastor_sede, church=self.sede,
        )

        response = self._client(self.tecnico).patch(
            reverse('church-user-detail', args=[self.sede.id, membership.id]),
            {'role': 'MEMBRO'},
            format='json',
        )

        self.assertEqual(response.status_code, 403)

    def test_governance_of_churches_is_denied(self):
        client = self._client(self.tecnico)

        create_church = client.post(
            reverse('church-list'),
            {
                'name': 'Nova Congregação',
                'church_type': Church.ChurchType.CONGREGATION,
                'parent_church': self.sede.id,
                'accounting_category': 'DIZIMO',
                'city': 'Campina Grande',
                'state': 'PB',
            },
            format='json',
        )
        approve = client.post(
            reverse('approve-congregation', args=[self.pending.id]),
        )
        delete_daughter = client.delete(
            reverse('church-detail', args=[self.congregation.id]),
        )

        self.assertEqual(create_church.status_code, 403)
        self.assertEqual(approve.status_code, 403)
        self.assertEqual(delete_daughter.status_code, 403)

    def test_admin_geral_keeps_full_access(self):
        self.assertTrue(can_manage_church(self.admin, self.unrelated))
        self.assertTrue(self.admin.can_access_sede_congregations)


class CongregationAdminTecnicoStaysLocalTests(TestCase):
    def setUp(self):
        self.sede = make_church('Sede Local')
        self.congregation = make_congregation(self.sede)
        self.sibling = make_congregation(self.sede, name='Congregação Irmã')
        self.tecnico = make_user_with_membership(
            'tecnico-congregacao@exemplo.invalid',
            self.congregation,
            ChurchMembership.Role.ADMIN_TECNICO,
        )

    def test_visibility_stays_strictly_local(self):
        self.assertEqual(set(accessible_churches(self.tecnico)), {self.congregation})
        self.assertFalse(can_manage_church(self.tecnico, self.sede))
        self.assertFalse(can_manage_church(self.tecnico, self.sibling))
        self.assertFalse(self.tecnico.can_access_sede_congregations)

    def test_role_is_not_inherited_from_a_parent_sede_without_membership(self):
        # Não há vínculo na Sede; a congregação vizinha não herda nada.
        self.assertIsNone(self.tecnico.get_role_for(self.sibling))
