"""Inclusão de família opt-in no link de adulto."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0060_backfill_legacy_card_links'),
    ]

    operations = [
        migrations.AddField(
            model_name='cardaccesslink',
            name='include_family',
            field=models.BooleanField(
                default=False,
                help_text='Somente para link de adulto: inclui cônjuge e dependentes.',
                verbose_name='Incluir família',
            ),
        ),
    ]
