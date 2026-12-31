# Limpeza da revisão de escopo US4 (2026-12-27, T103): remove o fluxo de
# convite/aceite/aprovação de cobertura e campos sem uso.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        (
            'accounts',
            '0075_alter_auditevent_action_alter_auditevent_entity_type',
        ),
        (
            'scheduling',
            '0014_remove_department_sched_unique_department_church_name_and_more',
        ),
    ]

    operations = [
        migrations.DeleteModel(
            name='CoverageInvite',
        ),
        migrations.DeleteModel(
            name='Coverage',
        ),
        migrations.RemoveIndex(
            model_name='absencenotice',
            name='sched_absence_status_deadline',
        ),
        migrations.RemoveField(
            model_name='absencenotice',
            name='acknowledged_at',
        ),
        migrations.RemoveField(
            model_name='absencenotice',
            name='acknowledged_by',
        ),
        migrations.RemoveField(
            model_name='absencenotice',
            name='deadline',
        ),
        migrations.RemoveField(
            model_name='department',
            name='substitution_approval_required',
        ),
        migrations.RemoveField(
            model_name='schedulingsettings',
            name='allow_admin_technician_reason_access',
        ),
        migrations.RemoveField(
            model_name='schedulingsettings',
            name='substitution_approval_required_default',
        ),
    ]
