"""Migrações: mudança aditiva, sem conversão ou atribuição automática."""
from importlib import import_module

from django.db import migrations
from django.test import TestCase

from accounts.models import ChurchMembership


class AuditAndRoleMigrationTests(TestCase):
    def _operations(self, module_path):
        module = import_module(module_path)
        return module.Migration.operations

    def test_role_migration_only_changes_choices(self):
        operations = self._operations(
            'accounts.migrations.0056_alter_churchmembership_role'
        )

        self.assertEqual(len(operations), 1)
        self.assertIsInstance(operations[0], migrations.AlterField)
        self.assertEqual(operations[0].name, 'role')

    def test_audit_migration_only_creates_the_table(self):
        operations = self._operations('accounts.migrations.0057_auditevent')

        self.assertEqual(len(operations), 1)
        self.assertIsInstance(operations[0], migrations.CreateModel)

    def test_new_role_is_not_assigned_automatically(self):
        self.assertEqual(
            ChurchMembership.objects.filter(
                role=ChurchMembership.Role.ADMIN_TECNICO,
            ).count(),
            0,
        )

    def test_all_existing_roles_remain_valid_choices(self):
        expected = {
            'MEMBRO', 'PASTOR', 'SECRETARIA', 'TESOUREIRO',
            'INTERCESSAO', 'LOUVOR', 'MUSICO', 'PROFESSOR_EBD',
            'ADMIN_TECNICO', 'LIDER_GERAL_GC', 'LIDER_GC',
            'PROFESSOR_CFO', 'LIDER_CFO', 'LIDER',
        }

        self.assertEqual(set(ChurchMembership.Role.values), expected)
