from django.db import migrations, models
from django.db.models import Q
from django.utils import timezone


def mark_legacy_deliveries_for_resend(apps, schema_editor):
    Member = apps.get_model('accounts', 'Member')
    # Só o legado sem snapshot entra; entregas do módulo novo serão
    # reavaliadas pelo snapshot (e não podem ser sobrescritas por engano).
    legacy = Member.objects.filter(
        Q(card_digital_sent=True) | Q(card_digital_received=True),
        card_digital_snapshot={},
    )
    legacy.update(
        card_digital_ever_sent=True,
        card_digital_needs_resend=True,
        card_digital_changed_fields=['legacy'],
        card_digital_needs_resend_at=timezone.now(),
    )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0063_card_delivery_reissue_relative_link'),
    ]

    operations = [
        migrations.AlterField(
            model_name='cardaccesslink',
            name='link_type',
            field=models.CharField(
                choices=[
                    ('ADULT', 'Adulto'),
                    ('MINOR_DIRECT', 'Menor direto'),
                    ('GUARDIAN', 'Responsável'),
                    ('RELATIVE', 'Parente'),
                    ('LEGACY', 'Legado'),
                ],
                max_length=20,
                verbose_name='Tipo do link',
            ),
        ),
        migrations.RunPython(
            mark_legacy_deliveries_for_resend,
            migrations.RunPython.noop,
        ),
    ]
