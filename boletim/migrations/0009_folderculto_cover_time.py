from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('boletim', '0008_backfill_folderculto_service_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='folderculto',
            name='cover_show_time',
            field=models.BooleanField(
                default=True,
                help_text='Exibe o horrio na capa (apenas folders mensais).',
                verbose_name='Mostrar horrio na capa',
            ),
        ),
        migrations.AddField(
            model_name='folderculto',
            name='cover_time',
            field=models.CharField(
                blank=True,
                default='',
                help_text='Horrio exibido na capa (HH:MM). Vazio usa o primeiro culto.',
                max_length=5,
                verbose_name='Horrio da capa',
            ),
        ),
    ]
