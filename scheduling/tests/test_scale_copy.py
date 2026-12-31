"""Reuso de escala entre atividades — "Repetir a última escala" (FR-020/FR-116).

Cobre as bordas da cópia (função excluída/inativa, pessoa excluída/inativa,
conflito de horário, funções de culto duplicadas, ordem, permissão e
auditoria) e o contrato novo de prévia, candidatas e cópia incremental.
"""
from datetime import date, time
from unittest.mock import patch

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.factories import (
    add_membership,
    make_member,
    make_user,
    make_user_with_membership,
)
from accounts.models import AuditEvent, ChurchMembership

from scheduling.models import (
    AbsenceNotice,
    Activity,
    ActivityDepartment,
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    DepartmentAssignment,
    DepartmentFunction,
    GroupAssignment,
    Participation,
    Scale,
    ScaleSection,
    TeamRole,
)
from scheduling.tests.factories import (
    make_activity,
    make_collaborator,
    make_department,
    make_department_user,
    make_function,
    make_scheduling_church,
    make_team,
)


def preview_url(activity_id):
    return (
        f'/api/scheduling/activities/{activity_id}/scale/copy-preview/'
    )


def candidates_url(activity_id):
    return (
        f'/api/scheduling/activities/{activity_id}/scale/copy-candidates/'
    )


def copy_url(target_id, source_id):
    return (
        f'/api/scheduling/activities/{target_id}/scale/copy-from/{source_id}/'
    )


class ScaleCopyBase(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Cópia Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Cópia')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.media_leader = make_department_user(
            'lider.copia@exemplo.invalid', self.church, self.media,
            name='Liderança Mídia Fictícia',
        )
        self.worship_leader = make_department_user(
            'lider.louvor.copia@exemplo.invalid',
            self.church,
            self.worship,
            name='Liderança Louvor Fictícia',
        )
        self.secretaria = make_user_with_membership(
            'secretaria.copia@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.admin = make_user(
            'admin.copia@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.team_camera = make_team(self.media, name='Câmera')
        self.team_sound = make_team(self.media, name='Som')
        self.fn_photo = make_function(
            self.media, name='Fotografia', team=self.team_camera,
        )
        self.fn_sound = make_function(
            self.media, name='Operador de som', team=self.team_sound,
        )
        self.fn_support = make_function(self.media, name='Apoio')
        self.source = make_activity(
            self.church,
            title='Culto da Manhã',
            occurrence_date=date(2026, 12, 7),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        self.target = make_activity(
            self.church,
            title='Culto da Manhã Seguinte',
            occurrence_date=date(2026, 12, 14),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        ActivityDepartment.objects.create(
            activity=self.target, department=self.media,
        )
        self.source_scale = Scale.objects.create(
            activity=self.source, status=Scale.Status.PUBLISHED, version=1,
        )
        self.source_section = ScaleSection.objects.create(
            scale=self.source_scale, department=self.media,
        )
        self.client = APIClient()

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _position(
        self,
        function=None,
        *,
        team=None,
        required_count=1,
        sort_order=0,
        notes='',
        function_name='',
        activity=None,
        department=None,
    ):
        return ActivityPosition.objects.create(
            activity=activity or self.source,
            department=department or self.media,
            function=function,
            function_name=function_name,
            team=team,
            required_count=required_count,
            sort_order=sort_order,
            notes=notes,
        )

    def _participation(
        self,
        position,
        collaborator=None,
        *,
        status=Participation.Status.PENDING,
        collaborator_name='',
        section=None,
        scale=None,
        **extra,
    ):
        return Participation.objects.create(
            scale=scale or self.source_scale,
            scale_section=section or self.source_section,
            position=position,
            collaborator=collaborator,
            collaborator_name=collaborator_name,
            status=status,
            **extra,
        )

    def _member_collaborator(self, department=None, name='Pessoa Fictícia 1'):
        member = make_member(self.church, name=name)
        return make_collaborator(department or self.media, member=member)

    def _manual_collaborator(self, department=None, name='Pessoa Manual'):
        return make_collaborator(
            department or self.media, manual_name=name,
        )

    def _source_photo_position(self, required_count=1):
        position = self._position(
            self.fn_photo,
            team=self.team_camera,
            required_count=required_count,
        )
        collaborator = self._member_collaborator()
        participation = self._participation(position, collaborator)
        return position, collaborator, participation

    def _auth(self, user):
        self.client.force_authenticate(user)

    def _audit_event(self, action):
        return AuditEvent.objects.filter(
            action=action,
            church=self.church,
        ).order_by('-id').first()


class ScaleCopyPreviewTests(ScaleCopyBase):
    def test_previsao_ultima_traz_origem_itens_e_pulados(self):
        position, active, _ = self._source_photo_position(required_count=2)
        inactive = self._member_collaborator(name='Pessoa Inativa')
        inactive.is_active = False
        inactive.save(update_fields=['is_active'])
        self._participation(position, inactive)
        self._participation(
            position, None, collaborator_name='Pessoa Removida',
        )
        conflict = self._member_collaborator(name='Pessoa Conflitante')
        self._participation(position, conflict)
        other = make_activity(
            self.church,
            title='Outro Culto no Mesmo Horário',
            occurrence_date=self.target.occurrence_date,
            start_time=time(9, 30),
            end_time=time(10, 30),
        )
        other_scale = Scale.objects.create(activity=other)
        other_section = ScaleSection.objects.create(
            scale=other_scale, department=self.media,
        )
        other_position = self._position(
            self.fn_support, activity=other, department=self.media,
        )
        Participation.objects.create(
            scale=other_scale,
            scale_section=other_section,
            position=other_position,
            collaborator=conflict,
        )
        gone_function = make_function(self.media, name='Som Antigo')
        gone_position = self._position(
            gone_function, team=self.team_sound,
        )
        gone_function.delete()
        gone_position.refresh_from_db()
        gone_position.function_name = 'Som Antigo'
        gone_position.save(update_fields=['function_name'])
        inactive_team = make_team(self.media, name='Grupo Inativo')
        GroupAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            team=inactive_team,
        )
        inactive_team.is_active = False
        inactive_team.save(update_fields=['is_active'])
        member = make_member(self.church, name='Dirigente Fictício')
        ActivityServiceRole.objects.create(
            activity=self.source,
            name='Dirigente',
            member=member,
        )

        self._auth(self.media_leader)
        response = self.client.get(preview_url(self.target.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.data
        self.assertTrue(data['has_previous'])
        self.assertEqual(data['source']['id'], self.source.id)
        self.assertEqual(data['previous']['id'], self.source.id)
        self.assertTrue(data['can_manage_service_roles'])
        self.assertEqual(len(data['service_roles']), 1)
        self.assertEqual(data['service_roles'][0]['name'], 'Dirigente')
        self.assertTrue(data['has_copyable'])
        department = data['departments'][0]
        self.assertEqual(department['id'], self.media.id)
        camera = next(
            item for item in department['items']
            if item['kind'] == 'team' and item['team'] == self.team_camera.id
        )
        self.assertFalse(camera['already_present'])
        self.assertEqual(camera['positions_count'], 1)
        self.assertEqual(camera['people_count'], 1)
        self.assertEqual(
            camera['positions'][0]['function_name'], 'Fotografia',
        )
        self.assertEqual(
            camera['positions'][0]['people'], ['Pessoa Fictícia 1'],
        )
        skipped_types = {entry['type'] for entry in data['skipped']}
        self.assertIn('person_inactive', skipped_types)
        self.assertIn('person_conflict', skipped_types)
        self.assertIn('function_missing', skipped_types)
        self.assertIn('group_inactive', skipped_types)
        skipped_names = {entry['name'] for entry in data['skipped']}
        self.assertIn('Pessoa Inativa', skipped_names)
        self.assertIn('Pessoa Removida', skipped_names)
        self.assertIn('Som Antigo', skipped_names)
        self.assertIn('Pessoa Conflitante', skipped_names)
        self.assertIn('Grupo Inativo', skipped_names)

    def test_previsao_sem_anterior_usa_codigo_estavel(self):
        self._auth(self.media_leader)
        response = self.client.get(preview_url(self.target.id))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['code'], 'no_previous_scale')
        self.assertFalse(response.data['has_previous'])
        self.assertIsNone(response.data['previous'])
        self.assertIsNone(response.data['source'])
        self.assertEqual(response.data['departments'], [])
        self.assertFalse(response.data['has_copyable'])

    def test_previsao_marca_item_ja_presente_no_destino(self):
        self._source_photo_position()
        target_scale = Scale.objects.create(activity=self.target)
        target_section = ScaleSection.objects.create(
            scale=target_scale, department=self.media,
        )
        ActivityPosition.objects.create(
            activity=self.target,
            department=self.media,
            function=self.fn_photo,
            team=self.team_camera,
            required_count=3,
        )
        self.assertTrue(target_section)
        self._auth(self.media_leader)
        response = self.client.get(preview_url(self.target.id))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        camera = response.data['departments'][0]['items'][0]
        self.assertEqual(camera['team'], self.team_camera.id)
        self.assertTrue(camera['already_present'])
        self.assertFalse(response.data['has_copyable'])

    def test_previsao_limita_escopo_da_lideranca_de_grupo(self):
        self._source_photo_position()
        sound_position = self._position(
            self.fn_sound, team=self.team_sound,
        )
        self._participation(
            sound_position, self._manual_collaborator(name='Pessoa do Som'),
        )
        group_leader = make_user(
            'lider.grupo.som.copia@exemplo.invalid',
            name='Liderança do Som',
            church=self.church,
        )
        add_membership(
            group_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(team=self.team_sound, user=group_leader)
        ActivityServiceRole.objects.create(
            activity=self.source,
            name='Ofertório',
            department=self.media,
        )

        self._auth(group_leader)
        response = self.client.get(preview_url(self.target.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        items = [
            item
            for department in response.data['departments']
            for item in department['items']
        ]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['team'], self.team_sound.id)
        self.assertEqual(response.data['service_roles'], [])

    def test_previsao_origem_de_outra_igreja_e_404(self):
        foreign = make_activity(
            self.other_church,
            title='Culto Externo',
            occurrence_date=date(2026, 12, 7),
        )
        self._auth(self.media_leader)
        response = self.client.get(
            preview_url(self.target.id), {'source': foreign.id},
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_previsao_sem_escopo_retorna_403_auditado_sem_pii(self):
        self._source_photo_position()
        member = make_member(self.church, name='Pessoa Sem Escopo')
        user = make_user(
            'sem.escopo.copia@exemplo.invalid',
            name='Pessoa Sem Escopo',
            church=self.church,
        )
        add_membership(user, self.church, ChurchMembership.Role.MEMBRO)
        self.assertTrue(member)
        self._auth(user)
        response = self.client.get(preview_url(self.target.id))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=user,
        ).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.metadata.get('reason_code'), 'scope_denied')
        self.assertNotIn('Pessoa', str(event.metadata))

    def test_previsao_bloqueia_destino_cancelado_sem_escala_e_realizado(self):
        self._source_photo_position()
        self._auth(self.media_leader)
        self.target.status = Activity.Status.CANCELLED
        self.target.save(update_fields=['status'])
        cancelled = self.client.get(preview_url(self.target.id))
        self.assertEqual(cancelled.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(cancelled.data['code'], 'scheduling.activity_cancelled')

        self.target.status = Activity.Status.ACTIVE
        self.target.requires_scale = False
        self.target.save(update_fields=['status', 'requires_scale'])
        no_scale = self.client.get(preview_url(self.target.id))
        self.assertEqual(
            no_scale.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(
            no_scale.data['code'], 'scheduling.activity_not_requiring_scale',
        )

        self.target.requires_scale = True
        self.target.save(update_fields=['requires_scale'])
        from datetime import datetime
        from scheduling.services.activity_time import SAO_PAULO
        after = datetime(2026, 12, 15, 12, 0, tzinfo=SAO_PAULO)
        with patch(
            'scheduling.services.activity_time.local_now',
            return_value=after,
        ):
            occurred = self.client.get(preview_url(self.target.id))
        self.assertEqual(occurred.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            occurred.data['code'], 'scheduling.activity_already_occurred',
        )

    def test_previsao_sem_pessoas_nao_lista_pulados_de_pessoa(self):
        position, _, _ = self._source_photo_position()
        inactive = self._member_collaborator(name='Pessoa Inativa')
        inactive.is_active = False
        inactive.save(update_fields=['is_active'])
        self._participation(position, inactive)
        member = make_member(self.church, name='Dirigente Fictício')
        ActivityServiceRole.objects.create(
            activity=self.source, name='Dirigente', member=member,
        )
        self._auth(self.secretaria)
        response = self.client.get(
            preview_url(self.target.id), {'include_people': 'false'},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        skipped_types = {entry['type'] for entry in response.data['skipped']}
        self.assertNotIn('person_inactive', skipped_types)
        self.assertTrue(response.data['service_roles'][0]['people_only'])


class ScaleCopyCandidatesTests(ScaleCopyBase):
    def test_candidatas_trazem_anteriores_mais_recentes_e_ultima(self):
        self._source_photo_position()
        newer = make_activity(
            self.church,
            title='Culto Mais Recente',
            occurrence_date=date(2026, 12, 10),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        newer_scale = Scale.objects.create(activity=newer)
        newer_section = ScaleSection.objects.create(
            scale=newer_scale, department=self.media,
        )
        newer_position = self._position(
            self.fn_support, activity=newer, department=self.media,
        )
        self._participation(
            newer_position,
            self._manual_collaborator(name='Pessoa Recente'),
            section=newer_section,
            scale=newer_scale,
        )
        worship_only = make_activity(
            self.church,
            title='Culto Só Louvor',
            occurrence_date=date(2026, 12, 11),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        worship_scale = Scale.objects.create(activity=worship_only)
        worship_section = ScaleSection.objects.create(
            scale=worship_scale, department=self.worship,
        )
        worship_position = self._position(
            make_function(self.worship, name='Vocal'),
            activity=worship_only,
            department=self.worship,
        )
        self._participation(
            worship_position,
            self._manual_collaborator(
                department=self.worship, name='Pessoa do Louvor',
            ),
            section=worship_section,
            scale=worship_scale,
        )
        cancelled = make_activity(
            self.church,
            title='Culto Cancelado',
            occurrence_date=date(2026, 12, 12),
            status=Activity.Status.CANCELLED,
        )
        cancelled_scale = Scale.objects.create(activity=cancelled)
        ScaleSection.objects.create(
            scale=cancelled_scale, department=self.media,
        )

        self._auth(self.media_leader)
        response = self.client.get(candidates_url(self.target.id))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = [item['id'] for item in response.data['results']]
        self.assertEqual(ids, [newer.id, self.source.id])
        self.assertEqual(response.data['latest_id'], newer.id)
        self.assertTrue(response.data['results'][0]['is_latest'])
        self.assertFalse(response.data['results'][1]['is_latest'])
        self.assertEqual(response.data['results'][1]['positions'], 1)
        self.assertEqual(response.data['results'][1]['people'], 1)

        self._auth(self.secretaria)
        all_response = self.client.get(candidates_url(self.target.id))
        self.assertEqual(
            [item['id'] for item in all_response.data['results']],
            [worship_only.id, newer.id, self.source.id],
        )

        month_response = self.client.get(
            candidates_url(self.target.id), {'month': '2026-11'},
        )
        self.assertEqual(month_response.status_code, status.HTTP_200_OK)
        self.assertEqual(month_response.data['results'], [])


class ScaleCopyFromEdgeTests(ScaleCopyBase):
    def test_copiar_pula_funcao_excluida_e_inativa_e_nunca_recria(self):
        active_position = self._position(
            self.fn_photo, team=self.team_camera,
        )
        self._participation(
            active_position, self._member_collaborator(),
        )
        inactive_function = make_function(self.media, name='Luz Inativa')
        inactive_function.is_active = False
        inactive_function.save(update_fields=['is_active'])
        self._position(inactive_function, team=self.team_sound)
        deleted_function = make_function(self.media, name='Som Antigo')
        deleted_function_id = deleted_function.id
        deleted_position = self._position(
            deleted_function, team=self.team_sound,
        )
        deleted_function.delete()
        deleted_position.refresh_from_db()
        deleted_position.function_name = 'Som Antigo'
        deleted_position.save(update_fields=['function_name'])
        functions_before = DepartmentFunction.objects.filter(
            department=self.media,
        ).count()

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        target_positions = ActivityPosition.objects.filter(
            activity=self.target,
        )
        self.assertEqual(target_positions.count(), 1)
        self.assertEqual(target_positions.first().function_id, self.fn_photo.id)
        self.assertFalse(
            DepartmentFunction.objects.filter(
                department=self.media, name='Som Antigo',
            ).exists(),
        )
        self.assertFalse(
            DepartmentFunction.objects.filter(pk=deleted_function_id).exists(),
        )
        inactive_function.refresh_from_db()
        self.assertFalse(inactive_function.is_active)
        self.assertEqual(
            DepartmentFunction.objects.filter(department=self.media).count(),
            functions_before,
        )
        skipped_names = {
            entry['name'] for entry in response.data['skipped']
            if entry['type'] == 'function_missing'
        }
        self.assertIn('Luz Inativa', skipped_names)
        self.assertIn('Som Antigo', skipped_names)

    def test_copiar_pula_pessoa_inativa_removida_e_conflito(self):
        position = self._position(
            self.fn_photo,
            team=self.team_camera,
            required_count=4,
        )
        active = self._member_collaborator(name='Pessoa Ativa')
        self._participation(position, active)
        inactive = self._member_collaborator(name='Pessoa Inativa')
        inactive.is_active = False
        inactive.save(update_fields=['is_active'])
        self._participation(position, inactive)
        self._participation(position, None, collaborator_name='Pessoa Removida')
        conflicting = self._member_collaborator(name='Pessoa Conflitante')
        self._participation(position, conflicting)
        other = make_activity(
            self.church,
            title='Outro Culto Conflitante',
            occurrence_date=self.target.occurrence_date,
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        other_scale = Scale.objects.create(activity=other)
        other_section = ScaleSection.objects.create(
            scale=other_scale, department=self.media,
        )
        other_position = self._position(
            self.fn_support, activity=other, department=self.media,
        )
        Participation.objects.create(
            scale=other_scale,
            scale_section=other_section,
            position=other_position,
            collaborator=conflicting,
        )

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        target_position = ActivityPosition.objects.get(activity=self.target)
        self.assertEqual(target_position.required_count, 4)
        copied = Participation.objects.filter(
            scale__activity=self.target,
        )
        self.assertEqual(
            list(copied.values_list('collaborator_id', flat=True)),
            [active.id],
        )
        self.assertEqual(copied.first().status, Participation.Status.PENDING)
        skipped = {
            (entry['type'], entry['name'])
            for entry in response.data['skipped']
        }
        self.assertIn(('person_inactive', 'Pessoa Inativa'), skipped)
        self.assertIn(('person_inactive', 'Pessoa Removida'), skipped)
        self.assertIn(('person_conflict', 'Pessoa Conflitante'), skipped)

    def test_copiar_pula_pessoa_ja_na_atividade_destino(self):
        position, collaborator, _ = self._source_photo_position()
        target_scale = Scale.objects.create(activity=self.target)
        target_section = ScaleSection.objects.create(
            scale=target_scale, department=self.media,
        )
        target_position = self._position(
            self.fn_support, team=self.team_sound,
            activity=self.target, department=self.media,
        )
        Participation.objects.create(
            scale=target_scale,
            scale_section=target_section,
            position=target_position,
            collaborator=collaborator,
        )

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(
            Participation.objects.filter(
                scale__activity=self.target,
                position__function=self.fn_photo,
            ).exists(),
        )
        skipped = response.data['skipped']
        self.assertTrue(any(
            entry['type'] == 'person_conflict'
            and entry['name'] == 'Pessoa Fictícia 1'
            for entry in skipped
        ))

    def test_copiar_pula_grupo_inativo_com_aviso(self):
        inactive_team = make_team(self.media, name='Grupo Inativo')
        GroupAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            team=inactive_team,
        )
        inactive_team.is_active = False
        inactive_team.save(update_fields=['is_active'])
        active_team = make_team(self.media, name='Grupo Ativo')
        GroupAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            team=active_team,
        )

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied = GroupAssignment.objects.filter(scale__activity=self.target)
        self.assertEqual(
            list(copied.values_list('team_id', flat=True)),
            [active_team.id],
        )
        self.assertTrue(any(
            entry['type'] == 'group_inactive'
            and entry['name'] == 'Grupo Inativo'
            for entry in response.data['skipped']
        ))

    def test_copiar_copia_grupo_unidade_e_departamento_responsavel_pendentes(self):
        active_team = make_team(self.media, name='Grupo Ativo')
        GroupAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            team=active_team,
            status=GroupAssignment.Status.CONFIRMED,
        )
        DepartmentAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            department=self.media,
            status=DepartmentAssignment.Status.CONFIRMED,
        )

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied_group = GroupAssignment.objects.get(
            scale__activity=self.target,
        )
        self.assertEqual(copied_group.status, GroupAssignment.Status.PENDING)
        self.assertIsNone(copied_group.confirmed_by_id)
        copied_department = DepartmentAssignment.objects.get(
            scale__activity=self.target,
        )
        self.assertEqual(
            copied_department.status, DepartmentAssignment.Status.PENDING,
        )

    def test_copiar_nao_copia_respostas_ausencias_motivos_nem_historico(self):
        position, collaborator, source_participation = (
            self._source_photo_position()
        )
        source_participation.status = Participation.Status.CONFIRMED
        source_participation.source = Participation.Source.LEADER
        source_participation.confirmed_by = self.media_leader
        source_participation.confirmed_at = self.source.created_at
        source_participation.save()
        AbsenceNotice.objects.create(
            participation=source_participation,
            requested_by=self.media_leader,
            owner=self.media_leader,
            reason_text='Motivo pessoal confidencial',
        )

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied = Participation.objects.get(scale__activity=self.target)
        self.assertEqual(copied.collaborator_id, collaborator.id)
        self.assertEqual(copied.status, Participation.Status.PENDING)
        self.assertEqual(copied.source, Participation.Source.APP)
        self.assertIsNone(copied.confirmed_by_id)
        self.assertIsNone(copied.confirmed_at)
        self.assertEqual(
            AbsenceNotice.objects.filter(
                participation__scale__activity=self.target,
            ).count(),
            0,
        )

    def test_copiar_funcao_inexistente_nao_duplica_vaga_com_mesma_funcao(self):
        self._source_photo_position()
        sound_position = self._position(
            self.fn_sound, team=self.team_sound,
        )
        self._participation(
            sound_position, self._manual_collaborator(name='Pessoa do Som'),
        )
        target_scale = Scale.objects.create(activity=self.target)
        ScaleSection.objects.create(
            scale=target_scale, department=self.media,
        )
        target_position = self._position(
            self.fn_sound,
            team=None,
            activity=self.target,
            department=self.media,
        )
        self.assertTrue(target_position)
        self.assertEqual(
            Participation.objects.filter(position__activity=self.target).count(),
            0,
        )
        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            ActivityPosition.objects.filter(
                activity=self.target, function=self.fn_sound,
            ).count(),
            1,
        )
        self.assertEqual(
            ActivityPosition.objects.filter(
                activity=self.target, function=self.fn_photo,
            ).count(),
            1,
        )

    def test_copiar_destino_realizado_cancelado_e_origem_invalida(self):
        self._source_photo_position()
        self._auth(self.media_leader)

        self.target.status = Activity.Status.CANCELLED
        self.target.save(update_fields=['status'])
        cancelled_dest = self.client.post(
            copy_url(self.target.id, self.source.id),
        )
        self.assertEqual(cancelled_dest.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            cancelled_dest.data['code'], 'scheduling.activity_cancelled',
        )
        self.target.status = Activity.Status.ACTIVE
        self.target.save(update_fields=['status'])

        self.target.requires_scale = False
        self.target.save(update_fields=['requires_scale'])
        no_scale_dest = self.client.post(
            copy_url(self.target.id, self.source.id),
        )
        self.assertEqual(
            no_scale_dest.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(
            no_scale_dest.data['code'],
            'scheduling.activity_not_requiring_scale',
        )
        self.target.requires_scale = True
        self.target.save(update_fields=['requires_scale'])

        self.source.status = Activity.Status.CANCELLED
        self.source.save(update_fields=['status'])
        cancelled_source = self.client.post(
            copy_url(self.target.id, self.source.id),
        )
        self.assertEqual(cancelled_source.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            cancelled_source.data['code'], 'scheduling.activity_cancelled',
        )
        self.source.status = Activity.Status.ACTIVE
        self.source.save(update_fields=['status'])

        future_source = make_activity(
            self.church,
            title='Culto Futuro',
            occurrence_date=date(2026, 12, 20),
        )
        not_previous = self.client.post(
            copy_url(self.target.id, future_source.id),
        )
        self.assertEqual(
            not_previous.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(
            not_previous.data['code'], 'scheduling.source_not_previous',
        )
        no_scale_source = self.client.post(
            copy_url(self.target.id, future_source.id),
        )
        self.assertEqual(no_scale_source.status_code, 422)
        self.assertEqual(
            no_scale_source.data['code'], 'scheduling.source_not_previous',
        )

        from datetime import datetime
        from scheduling.services.activity_time import SAO_PAULO
        with patch(
            'scheduling.services.activity_time.local_now',
            return_value=datetime(2026, 12, 15, 12, 0, tzinfo=SAO_PAULO),
        ):
            occurred = self.client.post(
                copy_url(self.target.id, self.source.id),
            )
        self.assertEqual(occurred.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            occurred.data['code'], 'scheduling.activity_already_occurred',
        )

    def test_copiar_escopo_da_lideranca_de_grupo(self):
        self._source_photo_position()
        sound_position = self._position(
            self.fn_sound, team=self.team_sound,
        )
        self._participation(
            sound_position, self._manual_collaborator(name='Pessoa do Som'),
        )
        group_leader = make_user(
            'lider.grupo.copia@exemplo.invalid',
            name='Liderança do Som',
            church=self.church,
        )
        add_membership(
            group_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(team=self.team_sound, user=group_leader)

        self._auth(group_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied_positions = ActivityPosition.objects.filter(
            activity=self.target,
        )
        self.assertEqual(copied_positions.count(), 1)
        self.assertEqual(copied_positions.first().team_id, self.team_sound.id)

    def test_copiar_sem_escopo_no_conteudo_da_origem_e_negado_auditado(self):
        target_worship = make_activity(
            self.church,
            title='Culto Louvor Destino',
            occurrence_date=date(2026, 12, 21),
        )
        self._source_photo_position()
        self._auth(self.worship_leader)
        response = self.client.post(
            copy_url(target_worship.id, self.source.id),
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
            actor=self.worship_leader,
        ).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.metadata.get('reason_code'), 'scope_denied')


class ScaleCopyFromMergeTests(ScaleCopyBase):
    def test_copiar_cria_rascunho_e_audita_sem_pii(self):
        position, _, _ = self._source_photo_position()
        self._participation(position, None, collaborator_name='Pessoa Removida')
        self._auth(self.media_leader)

        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], Scale.Status.DRAFT)
        self.assertEqual(response.data['version'], 0)
        self.assertEqual(response.data['source']['id'], self.source.id)
        self.assertTrue(response.data['applied']['created'])
        self.assertEqual(response.data['applied']['positions'], 1)
        event = self._audit_event(AuditEvent.Action.SCHEDULE_CREATED)
        self.assertIsNotNone(event)
        self.assertEqual(event.metadata.get('source'), 'copy')
        self.assertEqual(event.metadata.get('source_activity_id'), self.source.id)
        self.assertEqual(event.metadata.get('count'), 1)
        self.assertIs(event.metadata.get('include_people'), True)
        self.assertEqual(event.metadata.get('skipped_count'), 1)
        self.assertNotIn('Pessoa', str(event.metadata))
        self.assertNotIn('Fictícia', str(event.metadata))

    def test_copiar_acrescenta_so_o_que_falta_sem_sobrescrever_e_idempotente(self):
        self._source_photo_position(required_count=2)
        sound_position = self._position(
            self.fn_sound, team=self.team_sound, sort_order=1,
        )
        self._participation(
            sound_position, self._manual_collaborator(name='Pessoa do Som'),
        )
        target_scale = Scale.objects.create(
            activity=self.target, status=Scale.Status.PUBLISHED, version=1,
        )
        target_section = ScaleSection.objects.create(
            scale=target_scale, department=self.media,
        )
        existing_position = ActivityPosition.objects.create(
            activity=self.target,
            department=self.media,
            function=self.fn_photo,
            team=self.team_camera,
            required_count=5,
            notes='Ajustado à mão',
        )
        existing_collaborator = self._manual_collaborator(name='Pessoa Já Escalada')
        existing_participation = Participation.objects.create(
            scale=target_scale,
            scale_section=target_section,
            position=existing_position,
            collaborator=existing_collaborator,
            status=Participation.Status.CONFIRMED,
            source=Participation.Source.LEADER,
            confirmed_by=self.media_leader,
            confirmed_at=self.target.created_at,
        )

        self._auth(self.media_leader)
        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        existing_position.refresh_from_db()
        self.assertEqual(existing_position.required_count, 5)
        self.assertEqual(existing_position.notes, 'Ajustado à mão')
        existing_participation.refresh_from_db()
        self.assertEqual(
            existing_participation.status, Participation.Status.CONFIRMED,
        )
        self.assertFalse(response.data['applied']['created'])
        self.assertEqual(response.data['applied']['positions'], 1)
        self.assertEqual(response.data['version'], 2)
        self.assertEqual(response.data['status'], Scale.Status.PUBLISHED)
        self.assertEqual(
            ActivityPosition.objects.filter(activity=self.target).count(), 2,
        )
        event = self._audit_event(AuditEvent.Action.SCHEDULE_UPDATED)
        self.assertIsNotNone(event)
        self.assertEqual(event.metadata.get('source'), 'copy')
        self.assertEqual(event.metadata.get('source_activity_id'), self.source.id)

        again = self.client.post(copy_url(self.target.id, self.source.id))
        self.assertEqual(
            again.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(again.data['code'], 'scheduling.nothing_to_copy')
        self.assertEqual(
            ActivityPosition.objects.filter(activity=self.target).count(), 2,
        )
        self.assertEqual(
            Participation.objects.filter(scale__activity=self.target).count(),
            2,
        )

    def test_copiar_selecao_por_equipe_e_validacao_de_escopo(self):
        self._source_photo_position()
        sound_position = self._position(
            self.fn_sound, team=self.team_sound,
        )
        self._participation(
            sound_position, self._manual_collaborator(name='Pessoa do Som'),
        )
        self._auth(self.media_leader)

        response = self.client.post(
            copy_url(self.target.id, self.source.id),
            {
                'selection': {
                    'team_ids': [self.team_sound.id],
                },
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied = ActivityPosition.objects.filter(activity=self.target)
        self.assertEqual(copied.count(), 1)
        self.assertEqual(copied.first().team_id, self.team_sound.id)

        target2 = make_activity(
            self.church,
            title='Outro Destino',
            occurrence_date=date(2026, 12, 21),
        )
        worship_team = make_team(self.worship, name='Vocal')
        denied = self.client.post(
            copy_url(target2.id, self.source.id),
            {'selection': {'team_ids': [worship_team.id]}},
            format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=self.media_leader,
                entity_id=self.source.id,
            ).exists() or AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_ACCESS_DENIED,
                actor=self.media_leader,
            ).exists(),
        )

        denied_roles = self.client.post(
            copy_url(target2.id, self.source.id),
            {'selection': {'service_role_names': ['Dirigente']}},
            format='json',
        )
        self.assertEqual(denied_roles.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Scale.objects.filter(activity=target2).exists())

    def test_copiar_sem_pessoas_copia_estrutura_e_funcoes_estruturais(self):
        position = self._position(
            self.fn_photo,
            team=self.team_camera,
            required_count=2,
            notes='Trazer câmera',
        )
        self._participation(position, self._member_collaborator())
        active_team = make_team(self.media, name='Grupo Ativo')
        GroupAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            team=active_team,
        )
        DepartmentAssignment.objects.create(
            scale=self.source_scale,
            scale_section=self.source_section,
            department=self.media,
        )
        person_role = ActivityServiceRole.objects.create(
            activity=self.source,
            name='Dirigente',
            member=make_member(self.church, name='Dirigente Fictício'),
        )
        department_role = ActivityServiceRole.objects.create(
            activity=self.source,
            name='Ofertório',
            department=self.media,
            notes='palavra no ofertório',
            in_worship_order=False,
        )
        self.assertTrue(person_role)

        self._auth(self.secretaria)
        response = self.client.post(
            copy_url(self.target.id, self.source.id),
            {'include_people': False},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        copied_position = ActivityPosition.objects.get(activity=self.target)
        self.assertEqual(copied_position.required_count, 2)
        self.assertEqual(copied_position.notes, 'Trazer câmera')
        self.assertEqual(
            Participation.objects.filter(scale__activity=self.target).count(),
            0,
        )
        self.assertTrue(
            GroupAssignment.objects.filter(scale__activity=self.target).exists(),
        )
        self.assertTrue(
            DepartmentAssignment.objects.filter(
                scale__activity=self.target,
            ).exists(),
        )
        roles = list(ActivityServiceRole.objects.filter(activity=self.target))
        self.assertEqual([role.name for role in roles], ['Ofertório'])
        self.assertEqual(roles[0].department_id, self.media.id)
        self.assertIsNone(roles[0].member_id)
        self.assertIsNone(roles[0].assigned_member_id)
        self.assertEqual(roles[0].manual_name, '')
        self.assertEqual(roles[0].notes, 'palavra no ofertório')
        self.assertFalse(roles[0].in_worship_order)
        self.assertTrue(any(
            entry['type'] == 'service_role_people_only'
            and entry['name'] == 'Dirigente'
            for entry in response.data['skipped']
        ))

    def test_copiar_funcoes_de_culto_mescla_por_nome_sem_integrity_error(self):
        self._source_photo_position()
        existing_member = make_member(self.church, name='Dirigente Existente')
        ActivityServiceRole.objects.create(
            activity=self.target, name='Dirigente', member=existing_member,
        )
        source_member = make_member(self.church, name='Dirigente Novo')
        ActivityServiceRole.objects.create(
            activity=self.source, name='Dirigente', member=source_member,
        )
        ActivityServiceRole.objects.create(
            activity=self.source,
            name='Ofertório',
            department=self.media,
            sort_order=1,
        )
        self._auth(self.secretaria)

        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        roles = {
            role.name: role
            for role in ActivityServiceRole.objects.filter(
                activity=self.target,
            )
        }
        self.assertEqual(set(roles), {'Dirigente', 'Ofertório'})
        self.assertEqual(roles['Dirigente'].member_id, existing_member.id)
        self.assertEqual(roles['Ofertório'].department_id, self.media.id)

    def test_copiar_funcoes_de_culto_sem_permissao_nao_copia(self):
        sound_position = self._position(
            self.fn_sound, team=self.team_sound,
        )
        self._participation(
            sound_position,
            self._manual_collaborator(name='Pessoa do Som'),
        )
        ActivityServiceRole.objects.create(
            activity=self.source,
            name='Ofertório',
            department=self.media,
        )
        group_leader = make_user(
            'lider.grupo.som.funcoes.copia@exemplo.invalid',
            name='Liderança do Som Fictícia',
            church=self.church,
        )
        add_membership(
            group_leader, self.church, ChurchMembership.Role.MEMBRO,
        )
        TeamRole.objects.create(team=self.team_sound, user=group_leader)
        self._auth(group_leader)

        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(
            ActivityServiceRole.objects.filter(activity=self.target).exists(),
        )

    def test_copiar_funcoes_de_culto_com_lideranca_de_departamento(self):
        self._source_photo_position()
        ActivityServiceRole.objects.create(
            activity=self.source,
            name='Ofertório',
            department=self.media,
        )
        self._auth(self.media_leader)

        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            ActivityServiceRole.objects.filter(
                activity=self.target, name='Ofertório',
            ).exists(),
        )

    def test_copiar_ordem_dos_momentos_quando_possivel(self):
        photo_position = self._position(
            self.fn_photo, team=self.team_camera, sort_order=0,
        )
        self._participation(
            photo_position, self._member_collaborator(),
        )
        sound_position = self._position(
            self.fn_sound, team=self.team_sound, sort_order=1,
        )
        self.assertTrue(sound_position)
        role = ActivityServiceRole.objects.create(
            activity=self.source,
            name='Ofertório',
            department=self.media,
        )
        ActivityOrderItem.objects.create(
            scale=self.source_scale,
            kind=ActivityOrderItem.Kind.TEAM,
            team=self.team_sound,
            label='Som',
            sort_order=0,
        )
        ActivityOrderItem.objects.create(
            scale=self.source_scale,
            kind=ActivityOrderItem.Kind.SERVICE_ROLE,
            service_role=role,
            label='Ofertório',
            sort_order=1,
        )
        ActivityOrderItem.objects.create(
            scale=self.source_scale,
            kind=ActivityOrderItem.Kind.TEAM,
            team=self.team_camera,
            label='Câmera',
            sort_order=2,
        )
        self._auth(self.secretaria)

        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['applied']['order_copied'])
        target_scale = Scale.objects.get(activity=self.target)
        rows = list(
            ActivityOrderItem.objects.filter(scale=target_scale).order_by(
                'sort_order',
            )
        )
        self.assertEqual(
            [(row.kind, row.team_id, row.service_role_id) for row in rows],
            [
                (ActivityOrderItem.Kind.TEAM, self.team_sound.id, None),
                (ActivityOrderItem.Kind.SERVICE_ROLE, None, response.data[
                    'service_roles'
                ][0]['id']),
                (ActivityOrderItem.Kind.TEAM, self.team_camera.id, None),
            ],
        )

    def test_copiar_ordem_recai_na_ordem_padrao_quando_item_nao_existe(self):
        photo_position = self._position(
            self.fn_photo, team=self.team_camera, sort_order=0,
        )
        self._participation(photo_position, self._member_collaborator())
        worship_team = make_team(self.worship, name='Vocal')
        worship_function = make_function(self.worship, name='Vocal')
        worship_section = ScaleSection.objects.create(
            scale=self.source_scale, department=self.worship,
        )
        worship_position = self._position(
            worship_function,
            team=worship_team,
            activity=self.source,
            department=self.worship,
            sort_order=0,
        )
        self._participation(
            worship_position,
            self._manual_collaborator(
                department=self.worship, name='Pessoa do Louvor',
            ),
            section=worship_section,
        )
        ActivityOrderItem.objects.create(
            scale=self.source_scale,
            kind=ActivityOrderItem.Kind.TEAM,
            team=worship_team,
            label='Vocal',
            sort_order=0,
        )
        ActivityOrderItem.objects.create(
            scale=self.source_scale,
            kind=ActivityOrderItem.Kind.TEAM,
            team=self.team_camera,
            label='Câmera',
            sort_order=1,
        )
        self._auth(self.media_leader)

        response = self.client.post(copy_url(self.target.id, self.source.id))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['applied']['order_copied'])
        target_scale = Scale.objects.get(activity=self.target)
        rows = list(ActivityOrderItem.objects.filter(scale=target_scale))
        self.assertEqual(
            [(row.kind, row.team_id) for row in rows],
            [(ActivityOrderItem.Kind.TEAM, self.team_camera.id)],
        )

    def test_copiar_selecao_so_com_itens_ja_presentes_retorna_nothing_to_copy(self):
        self._source_photo_position()
        target_scale = Scale.objects.create(activity=self.target)
        ScaleSection.objects.create(
            scale=target_scale, department=self.media,
        )
        ActivityPosition.objects.create(
            activity=self.target,
            department=self.media,
            function=self.fn_photo,
            team=self.team_camera,
        )
        self._auth(self.media_leader)
        response = self.client.post(
            copy_url(self.target.id, self.source.id),
            {'selection': {'team_ids': [self.team_camera.id]}},
            format='json',
        )
        self.assertEqual(
            response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
        self.assertEqual(response.data['code'], 'scheduling.nothing_to_copy')
