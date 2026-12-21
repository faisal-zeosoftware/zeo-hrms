"""v1.106.13 (QA 16/16 – year-end) numbering that restarts every financial year.

Until now the numbers of Accounting, Sales, Purchase, Inventory, Manufacturing, POS, Garage, Job Costing and the other apps ran on one
counter for ever (GJ-00004 in 2020 was followed by GJ-00005 in 2021). With the company option "Restart numbering every financial year"
each financial year gets its own counter and the year is part of the number:  INV-2026-00001, GJ-2027-00001.

* The year is the financial year of the DOCUMENT's date (Accounting setup › financial year start), not today: an invoice dated
  28 December 2026 and posted on 3 January 2027 is INV-2026-…. Records without a date of their own take today's date.
* New companies have the option on. Companies that already issued numbers keep their running numbers (the option is off) until an
  administrator switches it on – best at the start of a financial year – so numbers never change in the middle of a year.
* Numbers already issued are never changed. HR and Payroll keep their own yearly restart (Settings › Document numbering pattern).

Only the documents of the accounting and operations apps restart (APPS); master records keep running codes – items, customers and
suppliers, warehouses, bills of materials, vehicles, members – and so do contracts that run over several years (leases, loans,
fixed deposits) (MASTER_KINDS).

The option is the CompanyOption "yearly_numbering" ({"on": bool, "since": date, "by": user id}); no table changes.
"""
import logging
from datetime import date, datetime

log = logging.getLogger(__name__)
KEY = 'yearly_numbering'
APPS = {'ZeoLedger', 'ZeoSales', 'ZeoPurchase', 'ZeoInventory', 'ZeoMfg', 'ZeoPOS', 'ZeoGarage'}
MASTER_KINDS = {'ZeoInventory': {'warehouse', 'countplan', 'container'}, 'ZeoMfg': {'bom'}, 'ZeoPOS': {'member', 'partner'},
                'ZeoGarage': {'vehicle'}, 'ZeoLedger': {'LSE', 'LN', 'FD'}}


def applies(label, kind):
    """True when the counter `kind` of the app `label` restarts every year (a document, not a master record)."""
    return label in APPS and kind not in MASTER_KINDS.get(label, ())


def _option():
    from .models import CompanyOption
    o = CompanyOption.objects.filter(key=KEY).first()
    if o is None:   # first use after the upgrade: on for a new company, off for one that already issued numbers
        o, _ = CompanyOption.objects.get_or_create(key=KEY, defaults={'value': {'on': not _issued_numbers(), 'since': date.today().isoformat(),
                                                                                   'auto': True}})
    return o


def _issued_numbers():
    """True when an app of the company already gave out a number (its counters are not all at 0)."""
    try:
        from zeo.appkit.engine import REGISTRY
        for label, app in REGISTRY.items():
            m = getattr(app, 'sequence_model', None)
            if label not in APPS or m is None:
                continue
            for kind in m.objects.filter(last__gt=0).values_list('kind', flat=True):
                if applies(label, kind.split('@')[0]):
                    return True
    except Exception:
        log.exception('yearly numbering: counters')
        return True   # when in doubt keep the running numbers
    return False


def is_on():
    try:
        return bool((_option().value or {}).get('on'))
    except Exception:
        log.exception('yearly numbering: option')
        return False


def state():
    o = _option()
    v = o.value or {}
    return {'on': bool(v.get('on')), 'since': v.get('since'), 'changed_at': o.changed_at.isoformat() if o.changed_at else None,
            'example': example()}


def set_on(on, user=None):
    from .models import CompanyOption
    o = _option()
    v = dict(o.value or {})
    if bool(v.get('on')) != bool(on):
        v.update({'on': bool(on), 'since': date.today().isoformat(), 'by': getattr(user, 'pk', None), 'auto': False})
        from django.utils import timezone as _tz   # v1.106.16 (QA 1, B15-06) update() skips auto_now: the screen showed the first time, not the last change
        CompanyOption.objects.filter(pk=o.pk).update(value=v, changed_at=_tz.now())
    return state()


def _fy_start():
    """(month, day) of the financial year start – Accounting setup, January 1st without Accounting."""
    try:
        from ZeoLedger.models import LedgerSettings
        s = LedgerSettings.objects.order_by('pk').first()
        if s is not None:
            return int(s.fy_start_month or 1), max(1, min(28, int(s.fy_start_day or 1)))
    except Exception:
        pass
    return 1, 1


def year_of(on=None):
    """The financial year of a date, named by the calendar year it starts in (2026 for 1 Apr 2026 – 31 Mar 2027)."""
    # v1.106.15 fix (QA 16 retest): a document without a date takes the COMPANY's day (zeo.tz.today), not the server's UTC day –
    # an order made at 01:30 on 1 January in Dubai (21:30 UTC on 31 December) is numbered in the new year. A date-time is read in the
    # company's zone, and a date that cannot be read falls back to the company's day instead of dropping the yearly number.
    try:
        if isinstance(on, str):
            on = date.fromisoformat(on[:10])
        if isinstance(on, datetime):
            from zeo import tz
            on = on.astimezone(tz.zone(tz.current_zone_name())).date() if on.tzinfo else on.date()
    except Exception:
        on = None
    if not isinstance(on, date):
        try:
            from zeo import tz
            on = tz.today()
        except Exception:
            on = date.today()
    # v1.107.2 (N4): the company's own financial years first (Accounting › Financial years) – a company keeping Dec–Nov years got
    # INV-2025-00001 on 1 January and its December documents went on in the old year's series
    try:
        from ZeoLedger.models import FiscalYear
        fy = FiscalYear.objects.filter(start__lte=on, end__gte=on).order_by('start').values_list('start', flat=True).first()
        if fy is not None:
            return fy.year
    except Exception:   # noqa: BLE001 – no Accounting
        pass
    m, d = _fy_start()
    return on.year if (on.month, on.day) >= (m, d) else on.year - 1


def seq_kind(kind, on=None):
    """The counter key: `kind` as before, `kind@2026` when numbers restart every year."""
    suffix = f'@{year_of(on)}'
    if len(kind) + len(suffix) <= 30:
        return f'{kind}{suffix}'
    # v1.106.16 a long series name: shortened with a short fingerprint of the whole name, so two long names that start alike
    # keep counters of their own (before: cut at 25 characters – they could share one counter and leave gaps in each other)
    import hashlib
    tag = hashlib.sha1(kind.encode()).hexdigest()[:6]
    return f'{kind[:30 - len(suffix) - 7]}~{tag}{suffix}'


def legacy_seq_kind(kind, on=None):
    """The 1.106.15 counter key (cut at 30 characters) – still used by a long series that already counts under it."""
    suffix = f'@{year_of(on)}'
    return f'{kind[:30 - len(suffix)]}{suffix}'


def number(prefix, n, on=None, digits=5):
    return f'{prefix}-{year_of(on)}-{n:0{digits}d}'


def example():
    return number('INV', 1) if is_on() else 'INV-00001'
