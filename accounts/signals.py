"""Sinais de atualização do estado de entrega da carteirinha."""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .card_delivery import refresh_church_card_state, refresh_member_card_state
from .card_fields import CARD_CHURCH_ATTRS, CARD_CHURCH_KEY_BY_ATTR
from .models import Church, Member


@receiver(post_save, sender=Member)
def member_saved(sender, instance, **kwargs):
    if kwargs.get('raw'):
        return
    refresh_member_card_state(instance)


@receiver(pre_save, sender=Church)
def capture_changed_church_card_fields(sender, instance, **kwargs):
    if not instance.pk:
        return
    old = (
        Church.objects.filter(pk=instance.pk)
        .values(*CARD_CHURCH_ATTRS)
        .first()
    )
    if not old:
        return
    changed = [
        CARD_CHURCH_KEY_BY_ATTR[attr]
        for attr in CARD_CHURCH_ATTRS
        if getattr(instance, attr, None) != old.get(attr)
    ]
    instance._changed_card_keys = changed


@receiver(post_save, sender=Church)
def church_saved(sender, instance, **kwargs):
    if kwargs.get('raw'):
        return
    keys = getattr(instance, '_changed_card_keys', None)
    if keys:
        refresh_church_card_state(instance, changed_keys=keys)
    if hasattr(instance, '_changed_card_keys'):
        del instance._changed_card_keys
