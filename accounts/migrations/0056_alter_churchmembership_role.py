from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0055_member_card_digital_received_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='churchmembership',
            name='role',
            field=models.CharField(
                choices=[
                    ('MEMBRO', 'Membro / Discipulador'),
                    ('PASTOR', 'Pastor(a)'),
                    ('SECRETARIA', 'Secretário(a)'),
                    ('TESOUREIRO', 'Tesoureiro(a)'),
                    ('INTERCESSAO', 'Intercessão & Visitação'),
                    ('LOUVOR', 'Líder de Louvor & Música'),
                    ('MUSICO', 'Músico / Voluntário'),
                    ('PROFESSOR_EBD', 'Professor(a) de EBD'),
                    ('ADMIN_TECNICO', 'Administrador(a) Técnico(a)'),
                ],
                max_length=20,
                verbose_name='Papel',
            ),
        ),
    ]
