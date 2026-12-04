"""v1.106.13 (QA 5/16 – data and transactions): a billing record that becomes void reverses its entry in Accounting, whatever voided it.

The Void button reversed the entry (uae.py), but the other ways a bill is voided did not: cancelling a sale contract, amending a lease,
terminating a lease (the first version), settling a move-out (the first version). The demo company's two voided sale bills (3,537.50)
stayed in the tenant receivable and in revenue. Now the change of status itself reverses: once only (a reversed journal is not
posted any more), inside the same transaction – if Accounting refuses (a closed period), the void is refused with its reason.
"""
from django.db.models.signals import post_save, pre_save


def _before(sender, instance, raw=False, **kwargs):
    if raw or not instance.pk:
        instance._zeo_was = None
        return
    instance._zeo_was = sender.objects.filter(pk=instance.pk).values_list('status', flat=True).first()


def _after(sender, instance, created=False, raw=False, **kwargs):
    if raw or created or instance.status != 'void' or getattr(instance, '_zeo_was', None) in (None, 'void'):
        return
    from .uae import reverse_posted
    user = None
    try:
        from Chatter.tracking import current_request
        r = current_request()
        u = getattr(r, 'user', None) if r is not None else None
        user = u if (u is not None and getattr(u, 'is_authenticated', False)) else None
    except Exception:   # noqa: BLE001
        pass
    try:
        reverse_posted('prop_bill', instance.pk, user)
    except Exception as e:   # noqa: BLE001
        from zeo.appkit.engine import AppError
        raise AppError(f'{instance.number}: its entry in Accounting could not be reversed, so it stays as it was – '
                       f'{getattr(e, "message", e)}')


def install():
    from .models import Bill
    pre_save.connect(_before, sender=Bill, dispatch_uid='zeo_prop_bill_void_before')
    post_save.connect(_after, sender=Bill, dispatch_uid='zeo_prop_bill_void_after')
