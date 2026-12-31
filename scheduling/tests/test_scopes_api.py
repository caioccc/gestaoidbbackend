"""Testes de CRUD de escopos DepartmentRole/SectorRole (US6, T129/T134).

A gestão da igreja (ADMIN, Secretaria, Admin Técnico e Pastor) concede e
remove escopos por departamento e setor; a mudança vale na requisição
seguinte, sem privilégio residual; toda alteração é auditada sem PII.
"""
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    make_member,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import DepartmentRole, SectorRole
from scheduling.permissions import (
    get_manageable_departments,
    get_visible_departments,
)
from scheduling.tests.factories import (
    make_department,
    make_department_user,
    make_scheduling_church,
    make_sector,
    make_sector_user,
)

DEPARTMENT_ROLES_URL = '/api/scheduling/department-roles/'
SECTOR_ROLES_URL = '/api/scheduling/sector-roles/'
SCOPE_USERS_URL = '/api/scheduling/scope-users/'


class ScopesApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Escopos US6')
        self.other_church = make_scheduling_church('Outra Igreja Escopos US6')
        self.sector = make_sector(self.church, name='Comunicação')
        self.worship_sector = make_sector(self.church, name='Louvor')
        self.media = make_department(self.church, name='Mídia')
        self.ad = make_department(
            self.church, name='Comunicação Visual', sector=self.sector,
        )
        self.worship = make_department(
            self.church, name='Louvor', sector=self.worship_sector,
        )
        self.other_department = make_department(
            self.other_church, name='Mídia Externa',
        )
        self.other_sector = make_sector(self.other_church, name='Setor Externo')

        self.admin = make_user(
            'admin.escopos@exemplo.invalid',
            name='Admin Escopos',
            church=self.church,
            is_staff=True,
        )
        self.pastor = make_user_with_membership(
            'pastor.escopos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Escopos',
        )
        self.secretaria = make_user_with_membership(
            'secretaria.escopos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
            name='Secretaria Escopos',
        )
        self.admin_tecnico = make_user_with_membership(
            'tecnico.escopos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
            name='Admin Técnico Escopos',
        )
        self.target = make_user_with_membership(
            'pessoa.escopo@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa com Escopo',
        )
        self.other_user = make_user_with_membership(
            'pessoa.outra.igreja@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.MEMBRO,
            name='Pessoa de Outra Igreja',
        )
        self.leader = make_department_user(
            'lider.escopos@exemplo.invalid',
            self.church,
            self.media,
            name='Liderança Escopos',
        )
        self.sector_leader = make_sector_user(
            'lider.setor.escopos@exemplo.invalid',
            self.church,
            self.sector,
            name='Liderança do Setor',
        )
        self.volunteer = make_user_with_membership(
            'voluntario.escopos@exemplo.invalid',
            self.church,
            ChurchMembership.Role.MEMBRO,
            name='Voluntário Escopos',
        )
        self.other_pastor = make_user_with_membership(
            'pastor.escopos.outro@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.PASTOR,
            name='Pastor Outra Igreja',
        )
        self.client = APIClient()

    def _ids(self, queryset):
        return set(queryset.values_list('id', flat=True))

    def _post(self, user, url, payload):
        self.client.force_authenticate(user=user)
        return self.client.post(url, payload, format='json')

    def _patch(self, user, url, payload):
        self.client.force_authenticate(user=user)
        return self.client.patch(url, payload, format='json')

    def _delete(self, user, url):
        self.client.force_authenticate(user=user)
        return self.client.delete(url)

    def _get(self, user, url, params=None):
        self.client.force_authenticate(user=user)
        return self.client.get(url, params or {})

    @staticmethod
    def _list_rows(response):
        data = response.data
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def test_management_roles_create_and_revoke_department_role(self):
        payload = {
            'department': self.media.id,
            'user': self.target.id,
            'role': 'COORDINATOR',
        }
        for user in (
            self.admin,
            self.pastor,
            self.secretaria,
            self.admin_tecnico,
        ):
            DepartmentRole.objects.filter(
                department=self.media, user=self.target,
            ).delete()
            response = self._post(user, DEPARTMENT_ROLES_URL, payload)

            self.assertEqual(
                response.status_code, status.HTTP_201_CREATED,
                f'{user.email}: {response.data}',
            )
            self.assertEqual(
                set(response.data.keys()),
                {
                    'id', 'department', 'department_name', 'user',
                    'user_name', 'user_photo_url', 'role', 'role_label',
                    'is_active',
                },
            )
            self.assertEqual(response.data['department'], self.media.id)
            self.assertEqual(response.data['department_name'], 'Mídia')
            self.assertEqual(response.data['user'], self.target.id)
            self.assertEqual(response.data['role'], 'COORDINATOR')
            self.assertTrue(response.data['is_active'])
            role_id = response.data['id']

            event = AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
                actor=user,
                church=self.church,
                entity_type=AuditEvent.EntityType.SCOPE,
                entity_id=role_id,
            ).latest('id')
            self.assertEqual(event.result, AuditEvent.Result.SUCCESS)
            self.assertEqual(event.metadata['scope_type'], 'department')
            self.assertNotIn('pessoa.escopo@exemplo.invalid', str(event.metadata))
            self.assertNotIn('Pessoa com Escopo', str(event.metadata))

            deleted = self._delete(
                user, f'{DEPARTMENT_ROLES_URL}{role_id}/',
            )
            self.assertEqual(deleted.status_code, status.HTTP_204_NO_CONTENT)
            self.assertFalse(
                DepartmentRole.objects.filter(pk=role_id).exists(),
            )
            self.assertTrue(
                AuditEvent.objects.filter(
                    action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
                    actor=user,
                    entity_type=AuditEvent.EntityType.SCOPE,
                    entity_id=role_id,
                    metadata__reason_code='role_revoked',
                ).exists(),
            )

    def test_sector_role_crud_applies_to_departments_of_sector(self):
        response = self._post(
            self.secretaria,
            SECTOR_ROLES_URL,
            {'sector': self.sector.id, 'user': self.target.id, 'role': 'LEADER'},
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(
            set(response.data.keys()),
            {
                'id', 'sector', 'sector_name', 'user', 'user_name',
                'user_photo_url', 'role', 'role_label', 'is_active',
            },
        )
        self.assertEqual(response.data['sector_name'], 'Comunicação')
        self.assertEqual(response.data['role_label'], 'Líder')

        self.assertEqual(
            self._ids(get_visible_departments(self.target)),
            {self.ad.id},
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.target)),
            {self.ad.id},
        )

        self.client.force_authenticate(user=self.target)
        listing = self.client.get('/api/scheduling/departments/')
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['id'] for row in self._list_rows(listing)], [self.ad.id],
        )

        patched = self._patch(
            self.pastor,
            f'{SECTOR_ROLES_URL}{response.data["id"]}/',
            {'is_active': False},
        )
        self.assertEqual(patched.status_code, status.HTTP_200_OK)
        self.assertFalse(patched.data['is_active'])
        self.assertEqual(self._ids(get_visible_departments(self.target)), set())

        self.client.force_authenticate(user=self.target)
        denied = self.client.get('/api/scheduling/departments/')
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied.data['code'], 'scheduling.scope_denied')

    def test_department_role_takes_effect_on_next_request_and_no_residual(self):
        response = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {'department': self.media.id, 'user': self.target.id, 'role': 'LEADER'},
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        role_id = response.data['id']

        self.assertEqual(
            self._ids(get_visible_departments(self.target)), {self.media.id},
        )
        self.assertEqual(
            self._ids(get_manageable_departments(self.target)), {self.media.id},
        )
        self.client.force_authenticate(user=self.target)
        listing = self.client.get('/api/scheduling/departments/')
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row['id'] for row in self._list_rows(listing)], [self.media.id],
        )
        detail = self.client.get(f'/api/scheduling/departments/{self.media.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        other_detail = self.client.get(
            f'/api/scheduling/departments/{self.ad.id}/',
        )
        self.assertEqual(other_detail.status_code, status.HTTP_403_FORBIDDEN)

        deleted = self._delete(
            self.secretaria, f'{DEPARTMENT_ROLES_URL}{role_id}/',
        )
        self.assertEqual(deleted.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self._ids(get_visible_departments(self.target)), set())
        self.assertEqual(self._ids(get_manageable_departments(self.target)), set())
        self.client.force_authenticate(user=self.target)
        after = self.client.get(f'/api/scheduling/departments/{self.media.id}/')
        self.assertEqual(after.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(after.data['code'], 'scheduling.scope_denied')

    def test_person_can_have_scopes_in_multiple_departments(self):
        first = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {'department': self.media.id, 'user': self.target.id, 'role': 'LEADER'},
        )
        second = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {'department': self.ad.id, 'user': self.target.id, 'role': 'COORDINATOR'},
        )
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)

        self.assertEqual(
            self._ids(get_visible_departments(self.target)),
            {self.media.id, self.ad.id},
        )
        patched = self._patch(
            self.admin,
            f'{DEPARTMENT_ROLES_URL}{first.data["id"]}/',
            {'role': 'SECRETARIAT'},
        )
        self.assertEqual(patched.status_code, status.HTTP_200_OK)
        self.assertEqual(patched.data['role'], 'SECRETARIAT')
        self.assertEqual(patched.data['role_label'], 'Secretariado')

    def test_duplicate_role_is_rejected_with_400(self):
        payload = {
            'department': self.media.id, 'user': self.target.id, 'role': 'LEADER',
        }
        first = self._post(self.admin, DEPARTMENT_ROLES_URL, payload)
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)

        duplicate = self._post(self.admin, DEPARTMENT_ROLES_URL, payload)
        self.assertEqual(duplicate.status_code, status.HTTP_400_BAD_REQUEST)
        duplicate_text = str(duplicate.data)
        self.assertIn(
            'Esta pessoa já tem este papel neste departamento.',
            duplicate_text,
        )
        self.assertNotIn('set único', duplicate_text)
        self.assertNotIn('department, user, role', duplicate_text)

        sector_payload = {
            'sector': self.sector.id, 'user': self.target.id, 'role': 'LEADER',
        }
        self.assertEqual(
            self._post(
                self.admin, SECTOR_ROLES_URL, sector_payload,
            ).status_code,
            status.HTTP_201_CREATED,
        )
        sector_duplicate = self._post(
            self.admin, SECTOR_ROLES_URL, sector_payload,
        )
        self.assertEqual(
            sector_duplicate.status_code, status.HTTP_400_BAD_REQUEST,
        )
        self.assertIn(
            'Esta pessoa já tem este papel neste setor.',
            str(sector_duplicate.data),
        )
        self.assertNotIn('set único', str(sector_duplicate.data))

    def test_invalid_role_and_cross_church_targets_are_rejected(self):
        cases = [
            (DEPARTMENT_ROLES_URL, {
                'department': self.media.id,
                'user': self.target.id,
                'role': 'OWNER',
            }),
            (DEPARTMENT_ROLES_URL, {
                'department': self.other_department.id,
                'user': self.target.id,
                'role': 'LEADER',
            }),
            (DEPARTMENT_ROLES_URL, {
                'department': self.media.id,
                'user': self.other_user.id,
                'role': 'LEADER',
            }),
            (SECTOR_ROLES_URL, {
                'sector': self.other_sector.id,
                'user': self.target.id,
                'role': 'LEADER',
            }),
            (SECTOR_ROLES_URL, {
                'sector': self.sector.id,
                'user': self.other_user.id,
                'role': 'LEADER',
            }),
            (DEPARTMENT_ROLES_URL, {
                'department': self.media.id,
                'user': self.leader.id,
                'role': 'LEADER',
            }),
        ]
        for url, payload in cases:
            response = self._post(self.admin, url, payload)
            self.assertEqual(
                response.status_code, status.HTTP_400_BAD_REQUEST,
                f'{url} {payload}: {response.data}',
            )

        deleted_department = make_department(
            self.church,
            name='Departamento Excluído',
            deleted_at=timezone.now(),
            is_active=False,
        )
        response = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {
                'department': deleted_department.id,
                'user': self.target.id,
                'role': 'LEADER',
            },
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(DepartmentRole.objects.filter(user=self.target).count(), 0)

    def test_non_registered_church_user_cannot_receive_scope(self):
        unregistered = make_user(
            'só.igreja@exemplo.invalid',
            name='Pessoa Só da Igreja',
            church=self.church,
        )
        response = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {
                'department': self.media.id,
                'user': unregistered.id,
                'role': 'LEADER',
            },
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Pessoa inválida para a igreja ativa.', str(response.data))

        member_only_user = make_user(
            'membro.sem.vinculo@exemplo.invalid',
            name='Pessoa Membro Cadastrado',
            church=self.church,
        )
        make_member(
            self.church, name='Pessoa Membro Cadastrado', user=member_only_user,
        )
        allowed = self._post(
            self.admin,
            DEPARTMENT_ROLES_URL,
            {
                'department': self.media.id,
                'user': member_only_user.id,
                'role': 'LEADER',
            },
        )
        self.assertEqual(
            allowed.status_code, status.HTTP_201_CREATED, allowed.data,
        )

    def test_list_is_scoped_to_active_church(self):
        DepartmentRole.objects.create(
            department=self.media, user=self.target, role='LEADER',
        )
        other_role = DepartmentRole.objects.create(
            department=self.other_department,
            user=self.other_user,
            role='LEADER',
        )
        SectorRole.objects.create(
            sector=self.sector, user=self.target, role='COORDINATOR',
        )

        listing = self._get(self.secretaria, DEPARTMENT_ROLES_URL)
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {row['department'] for row in listing.data}, {self.media.id},
        )
        self.assertNotIn(other_role.id, [row['id'] for row in listing.data])

        sector_listing = self._get(self.secretaria, SECTOR_ROLES_URL)
        self.assertEqual(sector_listing.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {row['sector'] for row in sector_listing.data}, {self.sector.id},
        )

        filtered = self._get(
            self.secretaria,
            DEPARTMENT_ROLES_URL,
            {'department': self.ad.id},
        )
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(filtered.data, [])

    def test_scope_users_search_finds_active_church_users_without_pii(self):
        inactive = make_user(
            'inativo.escopo@exemplo.invalid',
            name='Pessoa Inativa',
            church=self.church,
            is_active=False,
        )
        unregistered = make_user(
            'sem.vinculo.escopo@exemplo.invalid',
            name='Pessoa Sem Vínculo',
            church=self.church,
        )
        self.assertEqual(unregistered.church, self.church)
        response = self._get(
            self.secretaria, SCOPE_USERS_URL, {'search': 'Pessoa'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        names = {row['name'] for row in response.data}
        self.assertIn('Pessoa com Escopo', names)
        self.assertNotIn('Pessoa de Outra Igreja', names)
        self.assertNotIn(inactive.name, names)
        self.assertNotIn('Liderança Escopos', names)
        self.assertNotIn('Pessoa Sem Vínculo', names)
        for row in response.data:
            self.assertEqual(set(row.keys()), {'id', 'name', 'photo_url'})
            self.assertNotIn('@', str(row))
        target_row = next(
            row for row in response.data
            if row['id'] == self.target.id
        )
        self.assertIsNone(target_row['photo_url'])

        no_results = self._get(
            self.secretaria, SCOPE_USERS_URL, {'search': 'Inexistente xyz'},
        )
        self.assertEqual(no_results.status_code, status.HTTP_200_OK)
        self.assertEqual(no_results.data, [])

        empty_search = self._get(self.secretaria, SCOPE_USERS_URL)
        self.assertEqual(empty_search.status_code, status.HTTP_200_OK)
        self.assertEqual(empty_search.data, [])

        denied = self._get(
            self.leader, SCOPE_USERS_URL, {'search': 'Pessoa'},
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
