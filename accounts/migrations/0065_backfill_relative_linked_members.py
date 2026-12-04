import unicodedata
from django.db import migrations


def normalize_name(value):
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    normalized = ''.join(c for c in normalized if not unicodedata.combining(c))
    return ' '.join(normalized.casefold().split())


def backfill_relative_linked_members(apps, schema_editor):
    Member = apps.get_model('accounts', 'Member')
    MemberRelative = apps.get_model('accounts', 'MemberRelative')
    relatives = MemberRelative.objects.filter(
        linked_member__isnull=True,
        birth_date__isnull=False,
    ).exclude(member__church_id=None)
    for relative in relatives.iterator():
        target = normalize_name(relative.name)
        if not target:
            continue
        candidates = Member.objects.filter(
            church_id=relative.member.church_id,
            status='ACTIVE',
            is_sentinel=False,
            birth_date=relative.birth_date,
        ).exclude(pk=relative.member_id).only('id', 'name')
        for candidate in candidates:
            if normalize_name(candidate.name) == target:
                relative.linked_member_id = candidate.id
                relative.save(update_fields=['linked_member'])
                break


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0064_card_link_relative_and_legacy_state'),
    ]

    operations = [
        migrations.RunPython(
            backfill_relative_linked_members,
            migrations.RunPython.noop,
        ),
    ]
