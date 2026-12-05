"""v1.106.16 (QA 2/16, field rules) – numbers no screen can mean.

The older HR / payroll / organisation screens saved 999,999,999,999,999,999,999 in a leave balance, an opening balance, an accrual
rate, credited days, a family member's company expense or a previous salary (FloatField: no limit), and in the latitude and longitude of
a branch geofence; and a phone "abc" in a candidate, a training provider, a trainer or a location. Before such a record is saved: a number field holds less than 1,000,000,000,000 (and is a real number); a
latitude is between -90 and 90, a longitude between -180 and 180; a phone, mobile or fax that was changed has digits, spaces and
+ ( ) - only (the same rule as the app kit and the employee's mobile number). The screens show the message on the field (a ValidationError
becomes a 400 in zeo/exceptions.py). Records of the app kit are left to its own checks (zeo/appkit/engine.py)."""
import math
import re
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import pre_save

LIMIT = 10 ** 12
_kit = None


def _kit_models():
    global _kit
    if _kit is None:
        try:
            from zeo.appkit.engine import REGISTRY
            _kit = {r.model for a in REGISTRY.values() for r in a.regs.values()}
        except Exception:   # noqa: BLE001
            return set()
    return _kit


def _label(f):
    return str(getattr(f, 'verbose_name', '') or f.name).replace('_', ' ').strip().capitalize()


def check_numbers(sender, instance, raw=False, **kw):
    if raw or sender in _kit_models():
        return
    errors = {}
    for f in sender._meta.concrete_fields:
        if not isinstance(f, (models.FloatField, models.DecimalField)):
            continue
        v = getattr(instance, f.attname, None)
        if v is None or isinstance(v, str):
            continue
        try:
            x = float(v) if not isinstance(v, Decimal) else float(v)
        except (TypeError, ValueError):
            continue
        n = f.name.lower()
        if math.isnan(x) or math.isinf(x) or abs(x) >= LIMIT:
            errors[f.name] = f'{_label(f)}: enter a number below 1,000,000,000,000.'
        elif n.endswith('latitude') or n in ('lat',):
            if abs(x) > 90:
                errors[f.name] = f'{_label(f)}: a latitude is between -90 and 90.'
        elif n.endswith('longitude') or n in ('lng', 'lon'):
            if abs(x) > 180:
                errors[f.name] = f'{_label(f)}: a longitude is between -180 and 180.'
    for f in sender._meta.concrete_fields:
        if not isinstance(f, models.CharField) or f.choices or not _PHONE.search(f.name.lower()):
            continue
        v = (getattr(instance, f.attname, None) or '').strip() if isinstance(getattr(instance, f.attname, None), str) else ''
        if not v or _phone_ok(v):
            continue
        if instance.pk is not None:   # a value saved before this check stays as it is: only a changed phone is checked
            try:
                old = sender._default_manager.filter(pk=instance.pk).values_list(f.attname, flat=True).first()
            except Exception:   # noqa: BLE001
                old = None
            if (old or '').strip() == v:
                continue
        errors[f.name] = f'{_label(f)}: enter a valid phone number (digits, spaces, + and -).'
    if errors:
        raise ValidationError(errors)


_PHONE = re.compile(r'(^|_)(phone|mobile|tel|telephone|fax|whatsapp)(_|$|\d)')


def _phone_ok(v):
    return bool(re.fullmatch(r'[+]?[\d\s().\-/]{5,}(\s*(x|ext\.?)\s*\d{1,6})?', v, re.I)) and len(re.sub(r'\D', '', v)) >= 5


def connect():
    pre_save.connect(check_numbers, dispatch_uid='zeo_number_guard')
