"""Backfill conservador de responsáveis legais (PAI/MAE de menores)."""
from django.db import migrations
from django.utils import timezone


def _minor_cutoff(today):
    try:
        return today.replace(year=today.year - 18)
    except ValueError:  # 29 de fevereiro
        return today.replace(year=today.year - 18, month=2, day=28)


def backfill(apps, schema_editor):
    """Marca como responsável apenas PAI/MAE de membros menores de 18 anos.

    A secretaria revisa os demais vínculos (avó/tio/outros) de forma
    operacional; não há marcação automática para eles.
    """
    MemberRelative = apps.get_model('accounts', 'MemberRelative')
    cutoff = _minor_cutoff(timezone.localdate())
    MemberRelative.objects.filter(
        member__birth_date__isnull=False,
        member__birth_date__gt=cutoff,
        kinship__in=['PAI', 'MAE'],
        is_guardian=False,
    ).update(is_guardian=True)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0058_card_links_foundation'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
