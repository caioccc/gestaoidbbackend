from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import Member

from .models import CFOMembership


@receiver(post_save, sender=Member)
def sync_member_user_to_cfo_memberships(sender, instance, **kwargs):
    if kwargs.get('raw') or instance.user_id is None:
        return
    update_fields = kwargs.get('update_fields')
    if update_fields is not None and 'user' not in update_fields:
        return
    CFOMembership.objects.filter(
        member_id=instance.pk,
        user__isnull=True,
    ).update(user_id=instance.user_id)
