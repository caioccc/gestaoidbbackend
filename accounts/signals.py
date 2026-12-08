"""Sinais de atualização do estado de entrega da carteirinha.

Também mantêm os parentes vinculados sincronizados com os dados cadastrais do
membro, sem salvar o outro lado nem disparar alertas de carteirinha.
"""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .card_delivery import refresh_church_card_state, refresh_member_card_state
from .card_fields import CARD_CHURCH_ATTRS, CARD_CHURCH_KEY_BY_ATTR
from .models import Church, Member

LINKED_RELATIVE_SYNC_FIELDS = ('name', 'birth_date', 'phone')


@receiver(pre_save, sender=Member)
def capture_member_link_fields(sender, instance, **kwargs):
    """Guarda os dados anteriores para saber se a sincronização é necessária."""
    if kwargs.get('raw') or not instance.pk:
        return
    instance._previous_linked_relative_values = (
        Member.objects.filter(pk=instance.pk)
        .values(*LINKED_RELATIVE_SYNC_FIELDS)
        .first()
    )


@receiver(post_save, sender=Member)
def propagate_linked_relative_fields(sender, instance, **kwargs):
    """Propaga nome, nascimento e telefone aos parentes vinculados.

    O serviço usa queryset.update() de propósito: não salva os membros do outro
    lado e, portanto, não aciona `refresh_member_card_state` nem gera
    alerta/reenvio para quem apenas mantém o parentesco.
    """
    if kwargs.get('raw'):
        return
    previous = getattr(instance, '_previous_linked_relative_values', None)
    if hasattr(instance, '_previous_linked_relative_values'):
        del instance._previous_linked_relative_values
    if previous is None:
        return
    changed = any(
        getattr(instance, field) != previous.get(field)
        for field in LINKED_RELATIVE_SYNC_FIELDS
    )
    if not changed:
        return
    from .services import sync_linked_relative_fields  # noqa: PLC0415

    sync_linked_relative_fields(instance)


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
