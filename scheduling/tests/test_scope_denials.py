"""Testes de negação, autopromoção e isolamento de escopos (US6, T130).

Ninguém altera o próprio escopo (nem ADMIN); usuário sem permissão recebe
403 auditado; consultas nunca cruzam igrejas.
"""
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import make_user, make_user_with_membership
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import DepartmentRole, SectorRole
from scheduling.tests.factories import (
    make_department,
    make_department_user,
    make_scheduling_church,
    make_sector,
)

DEPARTMENT_ROLES_URL = '/api/scheduling/department-roles/'
SECTOR_ROLES_URL = '/api/scheduling/sector-roles/'


class ScopeDenialTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Negação US6')
        self.other_church = make_scheduling_church('Outra Igreja Negação US6')
        self.sector = make_sector(self.church, name='Comunicação')
        self.media = make_department(self.church, name='Mídia')
        self.sound = make_department(self.church, name='Som')
        self.other_department = make_department(
            self.other_church, name='Mídia Externa',
        )

        self.admin = make_user(
            'admin.negacao@exemplo.invalid',
            name='Admin Negação',
            church=self.church,
            is_staff=True,
        )
        self.pastor = make_user_with_membership(
            'pastor.negacao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Negação',
        )
        self.secretaria = make_user_with_membership(
            'secretaria.negacao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Negação',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.negacao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Negação',
        )
        self.leader = make_department_user(
            'lider.negacao@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Negação',
        )
        self.volunteer = make_user_with_membership(
            'voluntario.negacao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Voluntário Negação',
        )
        self.target = make_user_with_membership(
            'alvo.negacao@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Alvo Negação',
        )
        self.other_admin = make_user(
            'admin.negacao.outro@exemplo.invalid',
            name='Admin Outra Igreja',
            church=self.other_church,
            is_staff=True,
        )
        self.client = APIClient()

    def _post(self, user, url, payload):
        self.client.force_authenticate(user=user)
        return self.client.post(url, payload, format='json')

    def _patch(self, user, url, payload):
        self.client.force_authenticate(user=user)
        return self.client.patch(url, payload, format='json')

    def _delete(self, user, url):
        self.client.force_authenticate(user=user)
        return self.client.delete(url)

    def _assert_denied_audited(self, actor, response, *, church=None):
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(response.data['code'], 'scheduling.scope_denied')
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=actor,
                result=AuditEvent.Result.DENIED,
                entity_type=AuditEvent.EntityType.SCOPE,
            ).exists(),
        )

    def test_no_profile_can_change_own_scope(self):
        profiles = [
            self.admin,
            self.pastor,
            self.secretaria,
            self.admin_tecnico,
        ]
        for actor in profiles:
            response = self._post(
                actor,
                DEPARTMENT_ROLES_URL,
                {
                    'department': self.sound.id,
                    'user': actor.id,
                    'role': 'LEADER',
                },
            )
            self._assert_denied_audited(actor, response)
            self.assertFalse(
                DepartmentRole.objects.filter(
                    user=actor, department=self.sound,
                ).exists(),
            )

            sector_response = self._post(
                actor,
                SECTOR_ROLES_URL,
                {'sector': self.sector.id, 'user': actor.id, 'role': 'LEADER'},
            )
            self._assert_denied_audited(actor, sector_response)
            self.assertFalse(
                SectorRole.objects.filter(user=actor, sector=self.sector).exists(),
            )

    def test_self_scope_cannot_be_patched_or_removed(self):
        roles = {
            self.admin: DepartmentRole.objects.create(
                department=self.media, user=self.admin, role='LEADER',
            ),
            self.pastor: DepartmentRole.objects.create(
                department=self.media, user=self.pastor, role='COORDINATOR',
            ),
            self.secretaria: SectorRole.objects.create(
                sector=self.sector, user=self.secretaria, role='LEADER',
            ),
            self.admin_tecnico: DepartmentRole.objects.create(
                department=self.sound, user=self.admin_tecnico, role='LEADER',
            ),
        }
        for actor, role in roles.items():
            model = type(role)
            base = (
                SECTOR_ROLES_URL
                if model is SectorRole else DEPARTMENT_ROLES_URL
            )
            patched = self._patch(
                actor, f'{base}{role.id}/', {'is_active': False},
            )
            self._assert_denied_audited(actor, patched)
            role.refresh_from_db()
            self.assertTrue(role.is_active)

            deleted = self._delete(actor, f'{base}{role.id}/')
            self._assert_denied_audited(actor, deleted)
            self.assertTrue(model.objects.filter(pk=role.id).exists())

    def test_user_without_permission_is_denied_and_audited(self):
        for actor in (self.leader, self.volunteer):
            own_existing = DepartmentRole.objects.filter(user=self.target).first()
            self.assertIsNone(own_existing)
            created = self._post(
                actor,
                DEPARTMENT_ROLES_URL,
                {
                    'department': self.media.id,
                    'user': self.target.id,
                    'role': 'LEADER',
                },
            )
            self._assert_denied_audited(actor, created)

            self.client.force_authenticate(user=actor)
            listing = self.client.get(DEPARTMENT_ROLES_URL)
            self.assertEqual(listing.status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(listing.data['code'], 'scheduling.scope_denied')

            sector_created = self._post(
                actor,
                SECTOR_ROLES_URL,
                {'sector': self.sector.id, 'user': self.target.id, 'role': 'LEADER'},
            )
            self._assert_denied_audited(actor, sector_created)

        self.assertFalse(DepartmentRole.objects.filter(user=self.target).exists())
        self.assertFalse(SectorRole.objects.filter(user=self.target).exists())

    def test_cross_church_roles_are_invisible_and_immutable(self):
        foreign_role = DepartmentRole.objects.create(
            department=self.other_department,
            user=self.target,
            role='LEADER',
        )
        foreign_sector_role = SectorRole.objects.create(
            sector=make_sector(self.other_church, name='Setor Externo'),
            user=self.target,
            role='LEADER',
        )

        self.client.force_authenticate(user=self.admin)
        listing = self.client.get(DEPARTMENT_ROLES_URL)
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertNotIn(foreign_role.id, [row['id'] for row in listing.data])

        patched = self._patch(
            self.admin,
            f'{DEPARTMENT_ROLES_URL}{foreign_role.id}/',
            {'is_active': False},
        )
        self.assertEqual(patched.status_code, status.HTTP_404_NOT_FOUND)
        foreign_role.refresh_from_db()
        self.assertTrue(foreign_role.is_active)

        deleted = self._delete(
            self.admin, f'{DEPARTMENT_ROLES_URL}{foreign_role.id}/',
        )
        self.assertEqual(deleted.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(DepartmentRole.objects.filter(pk=foreign_role.id).exists())

        sector_patched = self._patch(
            self.admin,
            f'{SECTOR_ROLES_URL}{foreign_sector_role.id}/',
            {'is_active': False},
        )
        self.assertEqual(sector_patched.status_code, status.HTTP_404_NOT_FOUND)
        foreign_sector_role.refresh_from_db()
        self.assertTrue(foreign_sector_role.is_active)

        cross = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {
                'department': self.other_department.id,
                'user': self.target.id,
                'role': 'LEADER',
            },
        )
        self.assertEqual(cross.status_code, status.HTTP_400_BAD_REQUEST)

    def test_other_church_admin_only_sees_own_church_roles(self):
        own_role = DepartmentRole.objects.create(
            department=self.media, user=self.target, role='LEADER',
        )
        foreign_department = make_department(self.other_church, name='Louvor')
        foreign_role = DepartmentRole.objects.create(
            department=foreign_department,
            user=self.other_admin,
            role='LEADER',
        )
        self.client.force_authenticate(user=self.other_admin)
        listing = self.client.get(DEPARTMENT_ROLES_URL)
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['id'] for row in listing.data], [foreign_role.id],
        )
        self.assertNotIn(own_role.id, [row['id'] for row in listing.data])

    def test_denied_audit_has_no_pii(self):
        response = self._post(
            self.leader,
            DEPARTMENT_ROLES_URL,
            {
                'department': self.media.id,
                'user': self.target.id,
                'role': 'LEADER',
            },
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=self.leader,
        ).latest('id')
        self.assertEqual(event.result, AuditEvent.Result.DENIED)
        allowed_keys = {
            'source', 'reason_code', 'channel', 'count', 'scope_type',
        }
        self.assertTrue(set(event.metadata).issubset(allowed_keys))
        self.assertNotIn('alvo.negacao@exemplo.invalid', str(event.metadata))
        self.assertNotIn('Alvo Negação', str(event.metadata))
        self.assertNotIn('Mídia', str(event.metadata))
