"""Backfill dos links legados de carteirinha a partir de Member.public_hash."""
import hashlib
from datetime import timedelta

from django.db import migrations
from django.utils import timezone

BATCH_SIZE = 500
TTL_DAYS = 7


def _minor_cutoff(today):
    try:
        return today.replace(year=today.year - 18)
    except ValueError:  # 29 de fevereiro
        return today.replace(year=today.year - 18, month=2, day=28)


def _is_minor(birth_date, today):
    if not birth_date:
        return False
    return birth_date > _minor_cutoff(today)


def backfill(apps, schema_editor):
    """Cria um CardAccessLink LEGACY por public_hash, de forma idempotente.

    O token em claro é o próprio public_hash antigo; só o SHA-256 é
    persistido. O link legado não tem telefone e expira em 7 dias a partir
    da execução desta migração.
    """
    Member = apps.get_model('accounts', 'Member')
    CardAccessLink = apps.get_model('accounts', 'CardAccessLink')

    now = timezone.now()
    today = timezone.localdate(now)
    expires_at = now + timedelta(days=TTL_DAYS)

    existing_hashes = set(
        CardAccessLink.objects.filter(
            link_type='LEGACY',
        ).values_list('token_hash', flat=True)
    )
    members = Member.objects.filter(
        is_sentinel=False,
    ).exclude(
        public_hash__isnull=True,
    ).exclude(public_hash='').only(
        'pk', 'church_id', 'public_hash', 'birth_date', 'name',
    )

    batch = []
    for member in members.iterator(chunk_size=BATCH_SIZE):
        token_hash = hashlib.sha256(
            member.public_hash.encode('utf-8'),
        ).hexdigest()
        if token_hash in existing_hashes:
            continue
        existing_hashes.add(token_hash)
        batch.append(
            CardAccessLink(
                church_id=member.church_id,
                anchor_member_id=member.pk,
                guardian_relative=None,
                link_type='LEGACY',
                recipient_phone=None,
                token_hash=token_hash,
                state='ACTIVE',
                expires_at=expires_at,
                attempts=0,
                max_attempts=3 if _is_minor(member.birth_date, today) else 5,
                created_by=None,
            )
        )
        if len(batch) >= BATCH_SIZE:
            CardAccessLink.objects.bulk_create(batch, ignore_conflicts=True)
            batch = []

    if batch:
        CardAccessLink.objects.bulk_create(batch, ignore_conflicts=True)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0059_backfill_is_guardian'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
