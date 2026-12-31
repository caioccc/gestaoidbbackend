"""Testes do construtor de escala (US2 / T060).

Cobre rascunho, posições, equipes, conflitos, cópia, publicação,
versionamento e autorização por escopo.
"""
from datetime import date, time

from accounts.factories import (
    make_member,
    make_user,
    make_user_with_membership,
        )
from accounts.models import AuditEvent, ChurchMembership

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    Collaborator,
    CollaboratorFunction,
    Participation,
    Scale,
    ScaleSection,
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


def scale_url(activity_id, suffix=''):
    return f'/api/scheduling/activities/{activity_id}/scale/{suffix}'


class ScaleApiTests(TestCase):
    def setUp(self):
        self.church = make_scheduling_church('Igreja Escala Fictícia')
        self.other_church = make_scheduling_church('Outra Igreja Escala')
        self.media = make_department(self.church, name='Mídia')
        self.worship = make_department(self.church, name='Louvor')
        self.media_leader = make_department_user(
            'lider.escala@exemplo.invalid', self.church, self.media,
        )
        self.worship_leader = make_department_user(
            'lider.louvor.escala@exemplo.invalid', self.church, self.worship,
        )
        self.secretaria = make_user_with_membership(
            'secretaria.escala@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.admin = make_user(
            'admin.escala@exemplo.invalid',
            name='Admin Fictício',
            church=self.church,
            is_staff=True,
        )
        self.activity = make_activity(
            self.church,
            title='Culto Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        ActivityDepartment.objects.create(
            activity=self.activity, department=self.media,
        )
        self.function = make_function(
            self.media, name='Fotografia',
        )
        self.team = make_team(self.media, name='Câmera')
        self.member = make_member(self.church, name='Pessoa Fictícia 1')
        self.collaborator = make_collaborator(
            self.media, member=self.member,
        )
        self.client = APIClient()

    def _payload(self, **extra):
        payload = {
            'departments': [
                {
                    'department': self.media.id,
                    'notes': '',
                    'positions': [
                        {
                            'function': self.function.id,
                            'team': None,
                            'required_count': 1,
                            'collaborators': [self.collaborator.id],
                        },
                    ],
                },
            ],
            'service_roles': [],
            'notes': '',
        }
        payload.update(extra)
        return payload

    def _save(self, payload=None, user=None):
        self.client.force_authenticate(user or self.media_leader)
        return self.client.put(
            scale_url(self.activity.id),
            payload if payload is not None else self._payload(),
            format='json',
        )

    def _make_other_department_collaborator(self):
        """Mesma pessoa (Member) vinculada também ao Louvor."""
        worship_collaborator = make_collaborator(
            self.worship, member=self.member,
        )
        return worship_collaborator

    # ------------------------------------------------------------------ #
    # Leitura e rascunho
    # ------------------------------------------------------------------ #
    def test_atividade_sem_escala_retorna_rascunho_vazio(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.get(scale_url(self.activity.id))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['exists'])
        self.assertIsNone(response.data['id'])
        self.assertEqual(response.data['status'], Scale.Status.DRAFT)
        self.assertEqual(response.data['sections'], [])
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())

    def test_lider_salva_rascunho_com_vaga_e_pessoa(self):
        response = self._save()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['exists'])
        self.assertEqual(response.data['status'], Scale.Status.DRAFT)
        self.assertEqual(response.data['version'], 0)
        self.assertEqual(response.data['notes'], '')
        self.assertEqual(len(response.data['sections']), 1)
        section = response.data['sections'][0]
        self.assertEqual(section['department'], self.media.id)
        position = section['positions'][0]
        self.assertEqual(position['function'], self.function.id)
        self.assertEqual(position['required_count'], 1)
        self.assertEqual(position['team'], None)
        self.assertEqual(len(position['participations']), 1)
        self.assertEqual(
            position['participations'][0]['collaborator'],
            self.collaborator.id,
        )
        self.assertEqual(position['participations'][0]['status'], 'PENDING')
        scale = Scale.objects.get(activity=self.activity)
        self.assertEqual(scale.sections.count(), 1)
        self.assertEqual(scale.participations.count(), 1)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CREATED,
                entity_type=AuditEvent.EntityType.SCHEDULE,
                entity_id=scale.id,
                actor=self.media_leader,
        ).exists(),
        )

    def test_remover_vaga_com_resposta_registrada_e_permitido(self):
        self._save()
        scale = Scale.objects.get(activity=self.activity)
        scale.status = Scale.Status.PUBLISHED
        scale.version = 1
        scale.save(update_fields=['status', 'version'])
        participation = Participation.objects.get(scale=scale)
        participation.status = Participation.Status.CONFIRMED
        participation.save(update_fields=['status'])

        response = self._save(self._payload(departments=[{
            'department': self.media.id,
            'notes': '',
            'positions': [],
        }]))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(
            ActivityPosition.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(Participation.objects.filter(scale=scale).exists())
        scale.refresh_from_db()
        self.assertEqual(scale.version, 2)
        self.assertTrue(AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_UPDATED,
            entity_type=AuditEvent.EntityType.SCHEDULE,
            entity_id=scale.id,
        ).exists())

    def test_remover_pessoa_com_resposta_registrada_da_vaga_e_permitido(self):
        self._save()
        scale = Scale.objects.get(activity=self.activity)
        participation = Participation.objects.get(scale=scale)
        participation.status = Participation.Status.CONFIRMED
        participation.save(update_fields=['status'])
        payload = self._payload()
        payload['departments'][0]['positions'][0]['collaborators'] = []

        response = self._save(payload)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            ActivityPosition.objects.filter(activity=self.activity).exists(),
        )
        self.assertFalse(Participation.objects.filter(scale=scale).exists())

    def test_salvar_novamente_nao_duplica_estrutura(self):
        first = self._save()
        second = self._save()
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(
            second.data['sections'][0]['positions'][0]['id'],
            first.data['sections'][0]['positions'][0]['id'],
        )
        self.assertEqual(
            ActivityPosition.objects.filter(activity=self.activity).count(), 1,
        )
        self.assertEqual(
            Participation.objects.filter(scale__activity=self.activity).count(),
            1,
        )

    def test_substituicao_mantem_anterior_como_substituida_e_vincula_substituto(self):
        another_member = make_member(
            self.church, name='Pessoa Fictícia 2',
        )
        another = make_collaborator(self.media, member=another_member)
        substitute_member = make_member(
            self.church, name='Pessoa Fictícia 3',
        )
        substitute = make_collaborator(
            self.media, member=substitute_member,
        )
        payload = self._payload()
        position = payload['departments'][0]['positions'][0]
        position['required_count'] = 2
        position['collaborators'] = [self.collaborator.id, another.id]
        created = self._save(payload)
        self.assertEqual(created.status_code, status.HTTP_200_OK)

        scale = Scale.objects.get(activity=self.activity)
        original = Participation.objects.get(
            scale=scale, collaborator=self.collaborator,
        )
        original.status = Participation.Status.ABSENCE_NOTICED
        original.save(update_fields=['status'])

        position['id'] = created.data['sections'][0]['positions'][0]['id']
        position['collaborators'] = [
            self.collaborator.id, another.id, substitute.id,
        ]
        position['substitutions'] = [
            {'original': self.collaborator.id, 'substitute': substitute.id},
        ]
        updated = self._save(payload)
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        rows = {
            row['collaborator']: row
            for row in updated.data['sections'][0]['positions'][0][
                'participations'
            ]
        }
        self.assertNotIn(self.collaborator.id, rows)
        self.assertEqual(rows[substitute.id]['status'], 'PENDING')
        self.assertEqual(
            rows[substitute.id]['replaces_name'], 'Pessoa Fictícia 1',
        )
        original.refresh_from_db()
        self.assertEqual(original.status, Participation.Status.SUBSTITUTED)
        self.assertEqual(
            original.substituted_by.collaborator_id, substitute.id,
        )
        self.assertEqual(original.substituted_by_name, 'Pessoa Fictícia 3')

        # Salvar de novo sem reenviar substitutions preserva o vínculo.
        payload['departments'][0]['positions'][0].pop('substitutions')
        saved_again = self._save(payload)
        self.assertEqual(saved_again.status_code, status.HTTP_200_OK)
        original.refresh_from_db()
        self.assertEqual(original.status, Participation.Status.SUBSTITUTED)
        self.assertEqual(
            original.substituted_by.collaborator_id, substitute.id,
        )

        detail = self.client.get(f'/api/scheduling/activities/{self.activity.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        people = detail.data['departments'][0]['positions'][0]['people']
        by_name = {person['name']: person for person in people}
        self.assertNotIn('Pessoa Fictícia 1', by_name)
        self.assertEqual(
            by_name['Pessoa Fictícia 3']['replaces_name'],
            'Pessoa Fictícia 1',
        )

        overview = self.client.get(
            '/api/scheduling/overview/', {'month': '2026-12'},
        )
        self.assertEqual(overview.status_code, status.HTTP_200_OK)
        overview_people = {
            person['name']
            for person in overview.data['activities'][0]['departments'][0][
                'positions'
            ][0]['people']
        }
        self.assertEqual(
            overview_people, {'Pessoa Fictícia 2', 'Pessoa Fictícia 3'},
        )

    def test_pessoa_anteriormente_substituida_pode_voltar_como_substituta(self):
        second_member = make_member(self.church, name='Pessoa Fictícia 2')
        second = make_collaborator(self.media, member=second_member)
        third_member = make_member(self.church, name='Pessoa Fictícia 3')
        third = make_collaborator(self.media, member=third_member)
        payload = self._payload()
        position = payload['departments'][0]['positions'][0]
        position['required_count'] = 2
        position['collaborators'] = [self.collaborator.id, second.id]
        created = self._save(payload)
        self.assertEqual(created.status_code, status.HTTP_200_OK)
        position['id'] = created.data['sections'][0]['positions'][0]['id']

        scale = Scale.objects.get(activity=self.activity)
        first = Participation.objects.get(
            scale=scale, collaborator=self.collaborator,
        )
        first.status = Participation.Status.ABSENCE_NOTICED
        first.save(update_fields=['status'])
        replaced = self._save({
            **payload,
            'departments': [{
                **payload['departments'][0],
                'positions': [{
                    **position,
                    'collaborators': [second.id, third.id],
                    'substitutions': [{
                        'original': self.collaborator.id,
                        'substitute': third.id,
                    }],
                }],
            }],
        })
        self.assertEqual(replaced.status_code, status.HTTP_200_OK)
        substitute = Participation.objects.get(
            scale=scale, collaborator=third,
        )
        substitute.status = Participation.Status.ABSENCE_NOTICED
        substitute.save(update_fields=['status'])

        # A pessoa antes substituída volta como substituta da substituta.
        restored = self._save({
            **payload,
            'departments': [{
                **payload['departments'][0],
                'positions': [{
                    **position,
                    'collaborators': [second.id, self.collaborator.id],
                    'substitutions': [{
                        'original': third.id,
                        'substitute': self.collaborator.id,
                    }],
                }],
            }],
        })
        self.assertEqual(restored.status_code, status.HTTP_200_OK)
        first.refresh_from_db()
        substitute.refresh_from_db()
        self.assertEqual(first.status, Participation.Status.PENDING)
        self.assertIsNone(first.substituted_by_id)
        self.assertEqual(first.substituted_by_name, '')
        self.assertEqual(substitute.status, Participation.Status.SUBSTITUTED)
        self.assertEqual(substitute.substituted_by, first)
        self.assertEqual(substitute.substituted_by_name, 'Pessoa Fictícia 1')
        rows = {
            row['collaborator']: row
            for row in restored.data['sections'][0]['positions'][0][
                'participations'
            ]
        }
        self.assertEqual(rows[self.collaborator.id]['status'], 'PENDING')
        self.assertEqual(
            rows[self.collaborator.id]['replaces_name'], 'Pessoa Fictícia 3',
        )

    def test_quantidade_menor_que_um_e_recusada(self):
        payload = self._payload()
        payload['departments'][0]['positions'][0]['required_count'] = 0
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())

    def test_funcao_de_outro_departamento_e_recusada(self):
        other_function = make_function(self.worship, name='Vocal')
        payload = self._payload()
        payload['departments'][0]['positions'][0]['function'] = (
            other_function.id
        )
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pessoa_de_outro_departamento_e_recusada(self):
        worship_collaborator = make_collaborator(self.worship)
        payload = self._payload()
        payload['departments'][0]['positions'][0]['collaborators'] = [
            worship_collaborator.id,
        ]
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pessoa_repetida_na_mesma_atividade_e_recusada(self):
        payload = self._payload()
        payload['departments'][0]['positions'][0]['collaborators'] = [
            self.collaborator.id, self.collaborator.id,
        ]
        payload['departments'][0]['positions'][0]['required_count'] = 2
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data['code'], 'scheduling.position_conflict')

    def test_quantidade_menor_que_pessoas_escaladas_e_recusada(self):
        second = make_member(self.church, name='Pessoa Fictícia 2')
        collaborator_two = make_collaborator(self.media, member=second)
        payload = self._payload()
        payload['departments'][0]['positions'][0]['collaborators'] = [
            self.collaborator.id, collaborator_two.id,
        ]
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_equipe_opcional_e_persistida_na_vaga(self):
        payload = self._payload()
        payload['departments'][0]['positions'][0]['team'] = self.team.id
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        position = ActivityPosition.objects.get(activity=self.activity)
        self.assertEqual(position.team_id, self.team.id)

    # ------------------------------------------------------------------ #
    # Conflito de horário
    # ------------------------------------------------------------------ #
    def test_funcao_sem_vinculo_ativo_nao_bloqueia_escala(self):
        response = self._save()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        scale = Scale.objects.get(activity=self.activity)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.SCHEDULE_CREATED,
            entity_id=scale.id,
        ).first()
        self.assertIsNotNone(event)
        self.assertNotEqual(
            event.metadata.get('reason_code'), 'competency_exception',
        )
        self.assertNotIn('acknowledge_competency', response.data)

    def test_conflito_de_horario_entre_atividades_bloqueia(self):
        conflicting_activity = make_activity(
            self.church,
            title='Outro Culto Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(19, 0),
            end_time=time(21, 0),
        )
        worship_collaborator = self._make_other_department_collaborator()
        worship_function = make_function(
            self.worship, name='Vocal',
        )
        Scale.objects.create(
            activity=conflicting_activity, version=1,
            status=Scale.Status.PUBLISHED,
        )
        conflicting_scale = Scale.objects.get(activity=conflicting_activity)
        conflicting_section = ScaleSection.objects.create(
            scale=conflicting_scale, department=self.worship,
        )
        conflicting_position = ActivityPosition.objects.create(
            activity=conflicting_activity,
            department=self.worship,
            function=worship_function,
        )
        Participation.objects.create(
            scale=conflicting_scale,
            scale_section=conflicting_section,
            position=conflicting_position,
            collaborator=worship_collaborator,
        )
        response = self._save()
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data['code'], 'scheduling.time_conflict')
        self.assertFalse(
            Participation.objects.filter(
                scale__activity=self.activity,
        ).exists(),
        )

    def test_atividade_sem_sobreposicao_nao_conflita(self):
        other_activity = make_activity(
            self.church,
            title='Culto de Manhã Fictício',
            occurrence_date=date(2026, 12, 13),
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        worship_collaborator = self._make_other_department_collaborator()
        worship_function = make_function(
            self.worship, name='Vocal',
        )
        other_scale = Scale.objects.create(activity=other_activity)
        other_section = ScaleSection.objects.create(
            scale=other_scale, department=self.worship,
        )
        other_position = ActivityPosition.objects.create(
            activity=other_activity,
            department=self.worship,
            function=worship_function,
        )
        Participation.objects.create(
            scale=other_scale,
            scale_section=other_section,
            position=other_position,
            collaborator=worship_collaborator,
        )
        response = self._save()
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # ------------------------------------------------------------------ #
    # Funções de culto
    # ------------------------------------------------------------------ #
    def test_funcoes_de_culto_aceitam_pessoa_equipe_departamento_e_manual(self):
        payload = self._payload(
            service_roles=[
                {'name': 'Dirigente', 'member': self.member.id},
                {'name': 'Ofertório', 'team': self.team.id},
                {
                    'name': 'Preletor',
                    'department': self.worship.id,
                    'assigned_member': self.member.id,
                },
                {'name': 'Convite', 'manual_name': 'Pr. Visitante Fictício'},
            ],
        )
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        names = [role['name'] for role in response.data['service_roles']]
        self.assertEqual(
            names, ['Dirigente', 'Ofertório', 'Preletor', 'Convite'],
        )
        department_role = response.data['service_roles'][2]
        self.assertEqual(department_role['department'], self.worship.id)
        self.assertEqual(department_role['assigned_member'], self.member.id)

    def test_funcao_de_culto_sem_alvo_e_recusada(self):
        payload = self._payload(
            service_roles=[{'name': 'Dirigente'}],
        )
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_funcao_de_culto_com_dois_alvos_e_recusada(self):
        payload = self._payload(
            service_roles=[
                {
                    'name': 'Dirigente',
                    'member': self.member.id,
                    'manual_name': 'Outra Pessoa Fictícia',
                },
            ],
        )
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    # ------------------------------------------------------------------ #
    # Publicação e versionamento
    # ------------------------------------------------------------------ #
    def test_publicar_escala_com_pendencia_avisa_e_nao_marca_tudo_pronto(self):
        self._save()
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(scale_url(self.activity.id, 'publish/'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], Scale.Status.PUBLISHED)
        self.assertEqual(response.data['version'], 1)
        self.assertIsNotNone(response.data['published_at'])
        self.assertTrue(response.data['warnings'])
        self.assertTrue(any(
            'aguardando confirmação' in warning
            for warning in response.data['warnings']
        ))
        self.assertNotIn('READY', response.data['warnings'])
        scale = Scale.objects.get(activity=self.activity)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_PUBLISHED,
                entity_id=scale.id,
                actor=self.media_leader,
        ).exists(),
        )

    def test_publicar_com_confirmacao_desligada_nao_gera_pendencia(self):
        self.media.confirmation_required = False
        self.media.save(update_fields=['confirmation_required'])
        self._save()
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(scale_url(self.activity.id, 'publish/'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['warnings'], [])

    def test_publicar_com_vaga_aberta_avisa_a_vaga(self):
        payload = self._payload()
        payload['departments'][0]['positions'][0]['required_count'] = 2
        self._save(payload)
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(scale_url(self.activity.id, 'publish/'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(any(
            'vaga' in warning for warning in response.data['warnings']
        ))

    def test_publicacao_e_idempotente(self):
        self._save()
        self.client.force_authenticate(self.media_leader)
        first = self.client.post(scale_url(self.activity.id, 'publish/'))
        second = self.client.post(scale_url(self.activity.id, 'publish/'))
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data['version'], second.data['version'])
        self.assertEqual(
            Scale.objects.get(activity=self.activity).version, 1,
        )

    def test_editar_escala_publicada_incrementa_versao(self):
        self._save()
        self.client.force_authenticate(self.media_leader)
        self.client.post(scale_url(self.activity.id, 'publish/'))
        payload = self._payload()
        payload['departments'][0]['positions'][0]['required_count'] = 3
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['version'], 2)
        self.assertEqual(response.data['status'], Scale.Status.PUBLISHED)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_UPDATED,
                entity_id=response.data['id'],
                actor=self.media_leader,
        ).exists(),
        )

    def test_publicar_sem_escala_e_recusado(self):
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(scale_url(self.activity.id, 'publish/'))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------------------------ #
    # Cópia da escala anterior
    # ------------------------------------------------------------------ #
    def test_copiar_escala_anterior_cria_rascunho_com_estrutura_e_pessoas(self):
        source = make_activity(
            self.church,
            title='Culto Anterior Fictício',
            occurrence_date=date(2026, 12, 6),
            start_time=time(18, 30),
            end_time=time(20, 30),
        )
        source_scale = Scale.objects.create(
            activity=source, status=Scale.Status.PUBLISHED, version=1,
        )
        source_section = ScaleSection.objects.create(
            scale=source_scale, department=self.media,
        )
        source_position = ActivityPosition.objects.create(
            activity=source,
            department=self.media,
            function=self.function,
            required_count=2,
        )
        Participation.objects.create(
            scale=source_scale,
            scale_section=source_section,
            position=source_position,
            collaborator=self.collaborator,
        )
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            scale_url(self.activity.id, f'copy-from/{source.id}/'),
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], Scale.Status.DRAFT)
        self.assertEqual(response.data['version'], 0)
        position = response.data['sections'][0]['positions'][0]
        self.assertEqual(position['required_count'], 2)
        self.assertEqual(
            position['participations'][0]['collaborator'],
            self.collaborator.id,
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action=AuditEvent.Action.SCHEDULE_CREATED,
                entity_id=response.data['id'],
                actor=self.media_leader,
        ).exists(),
        )

    def test_copiar_atividade_sem_escala_e_recusado(self):
        source = make_activity(
            self.church,
            title='Culto Sem Escala Fictício',
            occurrence_date=date(2026, 12, 6),
        )
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            scale_url(self.activity.id, f'copy-from/{source.id}/'),
        )
        self.assertEqual(response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)

    def test_copiar_de_atividade_fora_do_escopo_e_negado(self):
        source = make_activity(
            self.other_church,
            title='Culto Externo Fictício',
        )
        self.client.force_authenticate(self.media_leader)
        response = self.client.post(
            scale_url(self.activity.id, f'copy-from/{source.id}/'),
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------------------------ #
    # Autorização e escopo
    # ------------------------------------------------------------------ #
    def test_lider_nao_edita_departamento_fora_do_escopo(self):
        payload = self._payload()
        payload['departments'][0]['department'] = self.worship.id
        response = self._save(payload)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Scale.objects.filter(activity=self.activity).exists())

    def test_secretaria_gerencia_a_escala_da_atividade(self):
        response = self._save(user=self.secretaria)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_admin_edita_escala_de_qualquer_departamento(self):
        payload = self._payload()
        payload['departments'][0]['department'] = self.worship.id
        payload['departments'][0]['positions'][0]['function'] = (
            make_function(self.worship, name='Vocal').id
        )
        payload['departments'][0]['positions'][0]['collaborators'] = []
        response = self._save(payload, user=self.admin)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_leitura_filtra_secoes_pelo_escopo(self):
        self._save()
        self.activity.departments.create(department=self.worship)
        self.client.force_authenticate(self.worship_leader)
        response = self.client.get(scale_url(self.activity.id))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['sections'], [])
        self.assertFalse(response.data['can_manage'])

    def test_lider_do_outro_departamento_pode_adicionar_sua_secao(self):
        self._save()
        self.activity.departments.create(department=self.worship)
        worship_function = make_function(
            self.worship, name='Vocal',
        )
        worship_collaborator = make_collaborator(self.worship)
        self.client.force_authenticate(self.worship_leader)
        response = self.client.put(
            scale_url(self.activity.id),
            {
                'departments': [
                    {
                        'department': self.worship.id,
                        'positions': [
                            {
                                'function': worship_function.id,
                                'required_count': 1,
                                'collaborators': [worship_collaborator.id],
                            },
                        ],
                    },
                ],
                'service_roles': [],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['sections']), 1)
        self.assertEqual(
            response.data['sections'][0]['department'], self.worship.id,
        )
        self.assertEqual(
            ScaleSection.objects.filter(
                scale__activity=self.activity,
        ).count(),
            2,
        )

    def test_leitura_fora_do_escopo_da_atividade_e_negada(self):
        self.client.force_authenticate(
            make_user_with_membership(
                'voluntario.escala@exemplo.invalid',
                self.church,
                ChurchMembership.Role.MEMBRO,
        ),
        )
        response = self.client.get(scale_url(self.activity.id))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
