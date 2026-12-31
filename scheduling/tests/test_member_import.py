"""Testes da importação assistida de membros (US2 / T061)."""
from accounts.factories import make_member, make_user
from accounts.models import AuditEvent, Member, MinistryArea

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from scheduling.models import Collaborator
from scheduling.tests.factories import (
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_team,
)

IMPORT_URL = '/api/scheduling/departments/{department_id}/import-members/'


class MemberImportTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Importação Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Importação')
        self.media = make_department(self.church, name='Mídia')
        self.leader = make_department_user(
            'lider.importacao@exemplo.invalid', self.church, self.media,
        )
        self.area = MinistryArea.objects.create(
            church=self.church, name='Mídia Fictícia',
        )
        self.media.ministry_areas.add(self.area)
        self.photography = make_function(self.media, name='Fotografia')
        self.client = APIClient()

    def _url(self, suffix):
        return f'{IMPORT_URL.format(department_id=self.media.id)}{suffix}'

    def _active_member(self, name, *, has_account=False):
        account = None
        if has_account:
            account = make_user(
                f'{name.lower().replace(" ", ".")}@exemplo.invalid',
                name=name,
                church=self.church,
            )
        member = make_member(self.church, name=name, user=account)
        member.ministry_areas.add(self.area)
        return member

    def test_commit_auto_preenche_grupo_pela_funcao_sugerida(self):
        team = make_team(self.media, name='Câmera')
        group_function = make_function(
            self.media, name='Transmissão', team=team,
        )
        member = self._active_member('Pessoa do Grupo')
        self.client.force_authenticate(self.leader)

        response = self.client.post(
            self._url('commit/'),
            {
                'member_ids': [member.id],
                'functions_by_member': {
                    str(member.id): [group_function.id],
                },
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        collaborator = Collaborator.objects.get(
            department=self.media, member=member,
        )
        self.assertEqual(collaborator.team_id, team.id)

    def test_preview_conta_ativos_com_e_sem_conta_e_vinculados(self):
        available = self._active_member('Pessoa Disponível')
        with_account = self._active_member('Pessoa Com Conta', has_account=True)
        linked = self._active_member('Pessoa Vinculada')
        make_collaborator(self.media, member=linked)

        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('preview/'),
            {'ministry_areas': [self.area.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['active_members'], 3)
        self.assertEqual(response.data['with_account'], 1)
        self.assertEqual(response.data['without_account'], 2)
        self.assertEqual(response.data['already_linked'], 1)
        suggested_ids = {
            item['member_id'] for item in response.data['suggested']
        }
        self.assertIn(available.id, suggested_ids)
        self.assertIn(with_account.id, suggested_ids)
        self.assertNotIn(linked.id, suggested_ids)
        rows = {row['member_id']: row for row in response.data['rows']}
        self.assertEqual(set(rows), {available.id, with_account.id, linked.id})
        self.assertTrue(rows[linked.id]['already_linked'])
        self.assertFalse(rows[available.id]['already_linked'])
        self.assertIn('area', rows[available.id])
        self.assertFalse(
            Collaborator.objects.filter(
                department=self.media, member=available,
            ).exists(),
        )

    def test_preview_inclui_photo_url_das_pessoas(self):
        with_photo = self._active_member('Pessoa Com Foto')
        with_photo.photo.name = 'membros/foto-importacao-ficticia.png'
        with_photo.save(update_fields=['photo'])
        without_photo = self._active_member('Pessoa Sem Foto')

        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('preview/'),
            {'ministry_areas': [self.area.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = {row['member_id']: row for row in response.data['rows']}
        self.assertIn(
            'foto-importacao-ficticia.png',
            rows[with_photo.id]['photo_url'],
        )
        self.assertIsNone(rows[without_photo.id]['photo_url'])
        suggested = {
            item['member_id']: item for item in response.data['suggested']
        }
        self.assertIn(
            'foto-importacao-ficticia.png',
            suggested[with_photo.id]['photo_url'],
        )
        self.assertIsNone(suggested[without_photo.id]['photo_url'])

    def test_preview_exclui_inativos_visitantes_e_outra_igreja(self):
        inactive = make_member(
            self.church, name='Pessoa Inativa',
            status=Member.Status.INACTIVE,
        )
        inactive.ministry_areas.add(self.area)
        visitor = make_member(
            self.church, name='Pessoa Visitante',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
        )
        visitor.ministry_areas.add(self.area)
        outsider = make_member(self.other_church, name='Pessoa Externa')
        outsider.ministry_areas.add(self.area)

        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('preview/'),
            {'ministry_areas': [self.area.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['active_members'], 0)
        self.assertEqual(response.data['suggested'], [])

    def test_preview_usa_as_areas_do_departamento_por_padrao(self):
        member = self._active_member('Pessoa Padrão')
        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('preview/'),
            {},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        suggested_ids = {
            item['member_id'] for item in response.data['suggested']
        }
        self.assertIn(member.id, suggested_ids)

    def test_commit_cria_vinculos_e_funcoes_e_e_idempotente(self):
        first = self._active_member('Pessoa Primeira')
        second = self._active_member('Pessoa Segunda')
        self.client.force_authenticate(self.leader)
        payload = {
            'member_ids': [first.id, second.id],
            'functions_by_member': {
                str(first.id): [self.photography.id],
            },
        }
        response = self.client.post(
            self._url('commit/'), payload, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['created'], 2)
        self.assertEqual(response.data['skipped'], 0)
        collaborator = Collaborator.objects.get(
            department=self.media, member=first,
        )
        self.assertTrue(collaborator.functions.filter(
            function=self.photography,
        ).exists())
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_SCOPE_CHANGED,
                actor=self.leader,
                entity_type=AuditEvent.EntityType.DEPARTMENT,
                entity_id=self.media.id,
            ).exists(),
        )

        again = self.client.post(
            self._url('commit/'), payload, format='json',
        )
        self.assertEqual(again.status_code, status.HTTP_200_OK)
        self.assertEqual(again.data['created'], 0)
        self.assertEqual(again.data['skipped'], 2)
        self.assertEqual(
            Collaborator.objects.filter(department=self.media).count(), 2,
        )

    def test_commit_reativa_vinculo_inativo_sem_duplicar(self):
        member = self._active_member('Pessoa Retorno')
        existing = make_collaborator(
            self.media, member=member, is_active=False,
        )
        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('commit/'),
            {'member_ids': [member.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['created'], 1)
        existing.refresh_from_db()
        self.assertTrue(existing.is_active)
        self.assertEqual(
            Collaborator.objects.filter(
                department=self.media, member=member,
            ).count(),
            1,
        )

    def test_commit_ignora_inativos_e_visitantes(self):
        inactive = make_member(
            self.church, name='Pessoa Inativa',
            status=Member.Status.INACTIVE,
        )
        visitor = make_member(
            self.church, name='Pessoa Visitante',
            lifecycle_stage=Member.LifecycleStage.VISITOR,
        )
        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('commit/'),
            {'member_ids': [inactive.id, visitor.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['created'], 0)
        self.assertEqual(response.data['skipped'], 2)
        self.assertFalse(
            Collaborator.objects.filter(department=self.media).exists(),
        )

    def test_commit_recusa_membro_de_outra_igreja(self):
        outsider = make_member(self.other_church, name='Pessoa Externa')
        self.client.force_authenticate(self.leader)
        response = self.client.post(
            self._url('commit/'),
            {'member_ids': [outsider.id]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            Collaborator.objects.filter(department=self.media).exists(),
        )

    def test_importacao_fora_do_escopo_e_negada(self):
        other_department = make_department(
            self.church, name='Louvor',
        )
        self.client.force_authenticate(self.leader)
        response = self.client.post(
            f'/api/scheduling/departments/{other_department.id}'
            '/import-members/preview/',
            {},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
