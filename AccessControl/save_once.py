"""v1.107.10 (QA 5/16 – two users change the same HR record at the same moment).

The HR and payroll screens save a change with a partial update (PATCH): only the fields of the section being edited are sent.
Django REST framework read the record at the start of the request and wrote the whole row back: when two users saved different
fields of the same employee (or salary structure, leave policy …) at the same moment, the later save put back the old value of the
earlier one's field – one change was lost without anyone being told (QA 5/16 click-through on 1.107.9: the city typed by one HR user
gone when another saved the mobile number, 3 times out of 3).

Now a partial update reads the record again under a row lock, inside one transaction, after the usual permission checks: the second
of two saves at the same moment waits for the first, starts from the record as the first left it and changes only its own fields.
A full replace (PUT with every field) is unchanged – it says what the whole record must be.
"""
import logging

log = logging.getLogger(__name__)
_DONE = False


def install():
    global _DONE
    if _DONE:
        return
    from django.db import transaction
    from rest_framework import mixins

    orig = mixins.UpdateModelMixin.update

    def update(self, request, *args, **kwargs):
        if not kwargs.get('partial', False):
            return orig(self, request, *args, **kwargs)
        from rest_framework.response import Response
        with transaction.atomic():
            obj = self.get_object()   # the view's own scope and permission checks
            try:
                locked = type(obj)._base_manager.select_for_update().get(pk=obj.pk)
            except Exception:   # noqa: BLE001 – a view object that is not a plain table row: as before
                locked = None
            if locked is None:
                serializer = None
            else:
                serializer = self.get_serializer(locked, data=request.data, partial=True)
                serializer.is_valid(raise_exception=True)
                self.perform_update(serializer)   # the view's own save hooks
        if serializer is None:
            return orig(self, request, *args, **kwargs)
        # the answer is built after the lock is released, outside the transaction – as before (some answers read other tables
        # and pass over a database error of their own)
        if getattr(locked, '_prefetched_objects_cache', None):
            locked._prefetched_objects_cache = {}
        return Response(serializer.data)

    update.__doc__ = (orig.__doc__ or '') + '\n(v1.107.10 partial updates read the record again under a row lock – AccessControl.save_once)'
    mixins.UpdateModelMixin.update = update
    _DONE = True
    log.debug('save_once: partial updates lock and re-read the record')
