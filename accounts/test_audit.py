"""Testes do modelo de auditoria append-only (data-model.md §2, §2.2, §2.3)."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from accounts import services
from accounts.factories import make_church, make_user
from accounts.models import AuditEvent, ChurchMembership


class AuditEventModelTests(TestCase):
    def setUp(self):
        self.church = make_church('Igreja Auditoria')
        self.actor = make_user('ator@exemplo.invalid', church=self.church)
        ChurchMembership.objects.create(
            user=self.actor,
            church=self.church,
            role=ChurchMembership.Role.ADMIN_TECNICO,
        )

    def _record(self, **overrides):
        data = {
            'action': AuditEvent.Action.ACTION_PERFORMED,
            'result': AuditEvent.Result.SUCCESS,
            'actor': self.actor,
            'church': self.church,
            'method': 'POST',
            'route': 'church-users',
            'status_code': 201,
        }
        data.update(overrides)
        return services.record_audit_event(**data)

    def test_records_required_fields_and_snapshots(self):
        event = self._record(
            entity_type=AuditEvent.EntityType.MEMBERSHIP,
            entity_id=99,
            role_before=ChurchMembership.Role.MEMBRO,
            role_after=ChurchMembership.Role.ADMIN_TECNICO,
            requested_role=ChurchMembership.Role.ADMIN_TECNICO,
            metadata={'source': 'user_management'},
        )

        self.assertIsNotNone(event.pk)
        self.assertEqual(event.actor, self.actor)
        self.assertEqual(event.actor_ref, self.actor.pk)
        self.assertEqual(event.actor_role, ChurchMembership.Role.ADMIN_TECNICO)
        self.assertEqual(event.church, self.church)
        self.assertEqual(event.church_ref, self.church.pk)
        self.assertEqual(event.method, 'POST')
        self.assertEqual(event.route, 'church-users')
        self.assertEqual(event.status_code, 201)
        self.assertEqual(event.entity_id, 99)
        self.assertEqual(event.metadata, {'source': 'user_management'})
        self.assertIsNotNone(event.created_at)

    def test_metadata_rejects_unapproved_keys_and_pii(self):
        event = self._record(metadata={
            'source': 'teste',
            'email': 'pessoa@exemplo.invalid',
            'cpf': '123.456.789-00',
            'password': 'segredo',
        })

        self.assertEqual(event.metadata, {'source': 'teste'})

    def test_event_is_append_only(self):
        event = self._record()

        event.result = AuditEvent.Result.ERROR
        with self.assertRaises(TypeError):
            event.save()

        with self.assertRaises(TypeError):
            event.delete()

        with self.assertRaises(TypeError):
            AuditEvent.objects.all().update(result=AuditEvent.Result.ERROR)

        with self.assertRaises(TypeError):
            AuditEvent.objects.all().delete()

    def test_indexes_cover_investigation_queries(self):
        self.assertTrue(AuditEvent._meta.get_field('created_at').db_index)
        self.assertTrue(AuditEvent._meta.get_field('request_id').db_index)
        self.assertTrue(AuditEvent._meta.get_field('trace_id').db_index)

        indexed_fields = {
            tuple(index.fields) for index in AuditEvent._meta.indexes
        }
        self.assertIn(('church', 'created_at'), indexed_fields)
        self.assertIn(('actor', 'created_at'), indexed_fields)
        self.assertIn(('entity_type', 'entity_id'), indexed_fields)

    def test_actor_snapshot_survives_account_removal(self):
        event = self._record()
        actor_id = self.actor.pk

        self.actor.delete()
        event.refresh_from_db()

        self.assertIsNone(event.actor)
        self.assertEqual(event.actor_ref, actor_id)

    def test_records_without_actor(self):
        event = self._record(actor=None)

        self.assertIsNone(event.actor)
        self.assertIsNone(event.actor_ref)
        self.assertEqual(event.actor_role, '')

    def _age_event(self, event, days):
        past = (timezone.now() - timedelta(days=days)).strftime(
            '%Y-%m-%d %H:%M:%S'
        )
        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE accounts_auditevent SET created_at = %s WHERE id = %s',
                [past, event.pk],
            )

    def test_purge_removes_only_events_beyond_retention(self):
        old_event = self._record()
        recent_event = self._record()
        self._age_event(old_event, days=400)

        output = StringIO()
        call_command('purge_audit_events', '--dry-run', stdout=output)
        self.assertIn('1 evento', output.getvalue())

        call_command('purge_audit_events', '--yes', stdout=output)

        self.assertFalse(AuditEvent.objects.filter(pk=old_event.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(pk=recent_event.pk).exists())

    def test_purge_requires_explicit_confirmation(self):
        with self.assertRaises(CommandError):
            call_command('purge_audit_events')
