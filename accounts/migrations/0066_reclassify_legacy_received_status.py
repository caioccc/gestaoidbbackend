from django.db import migrations


def reclassify_legacy_deliveries(apps, schema_editor):
    """Preserva entregas antigas como ENVIADAS quando não há confirmação nova.

    O status ``card_digital_received`` anterior à feature era manual. Sem um
    snapshot do novo módulo não há confirmação de abertura; nesse caso ele volta
    para enviado. Se houver mudanças de campos identificáveis/snapshot, o estado
    de reenvio é mantido.
    """
    Member = apps.get_model('accounts', 'Member')
    legacy = Member.objects.filter(card_digital_needs_resend=True)
    for member in legacy.iterator():
        fields = list(member.card_digital_changed_fields or [])
        if member.card_digital_snapshot:
            # Dados do novo módulo: a confirmação/snapshot é a fonte de verdade.
            continue
        if fields and fields != ['legacy']:
            # Há mudança de campo identificável; mantém a fila de reenvio.
            continue
        Member.objects.filter(pk=member.pk).update(
            card_digital_sent=True,
            card_digital_received=False,
            card_digital_ever_sent=True,
            card_digital_needs_resend=False,
            card_digital_changed_fields=[],
            card_digital_info_fields=[],
            card_digital_needs_resend_at=None,
            card_digital_info_changed_at=None,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0065_backfill_relative_linked_members'),
    ]

    operations = [
        migrations.RunPython(
            reclassify_legacy_deliveries,
            migrations.RunPython.noop,
        ),
    ]
