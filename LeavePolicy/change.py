"""v1.80.4 (#210) – a leave policy change that moves the employees' leave goes through the change wizard's questions.

When the days a year (or the accrual) of a policy line change, or a line is added or removed, for a policy that already has
employees, the save is refused until it carries the answer to "how is the balance treated" and the token of a preview made with
that answer (`change`: {leave_mode: keep | prorate | recalc, preview_token}). The preview lists, per employee and leave type, the
days a year before → after, the balance on the date, the adjustment and the year-end balance now and with the change. The answer
is posted as leave adjustment lines dated the change's date (the "effective from" day of a dated change, else today).

Same answers as the Employee transfer (HRActions.figures):
  yearly leave:  keep 0 · prorate (new − old) × rest of the leave year · recalc (new − old)
  monthly leave: keep 0 · prorate 0 (it earns at the new rate from the date) · recalc (new − old) × the part of the year gone
"""
import hashlib
import json
from datetime import timedelta

from django.apps import apps

try:
    from Translations.i18n import tr as _tr
except ImportError:   # pragma: no cover
    def _tr(x, *a):
        return x.format(*a) if a else x

M = apps.get_model
MODES = [
    ('keep', 'Keep the balance as it is',
     'No adjustment. Monthly leave earns at the new rate from the date; yearly leave gets the new days from the next leave year.'),
    ('prorate', 'Adjust for the rest of this leave year',
     'Yearly leave: the difference in days for the part of the year from the date is added or taken off. Monthly leave earns at the new rate from the date.'),
    ('recalc', 'Recalculate the whole leave year with the new policy',
     'As if the new policy applied from the start of this leave year: the days already earned are worked out again at the new rate.'),
]
NO_BALANCE = ('per_event', 'none', 'earned')


class PreviewNeeded(Exception):
    def __init__(self, preview):
        super().__init__('preview')
        self.preview = preview


def change_day():
    try:
        from PayrollPlus.effective import requested_date
        d = requested_date()
    except Exception:   # noqa: BLE001
        d = None
    if d is None:
        from zeo.tz import today
        d = today()
    return d


def employees_on(policy):
    from LeavePolicy.engine import _policy_for
    E = M('EmpManagement', 'emp_master')
    return [e for e in E.objects.filter(is_active=True).select_related('emp_ctgry_id') if getattr(_policy_for(e), 'pk', None) == policy.pk]


def _days(days, accrual):
    return None if accrual in NO_BALANCE or days is None else float(days or 0)


def plan(changes, on=None):
    """changes = [(policy, leave_type_id, (days, accrual) before or None, (days, accrual) after or None)] → the preview"""
    from LeavePolicy import engine as E
    on = on or change_day()
    LT = M('calendars', 'leave_type')
    rows = []
    for policy, lt_id, old, new in changes:
        a = _days(*old) if old else None
        b = _days(*new) if new else None
        if (a or 0) == (b or 0):
            continue
        acc = (new or old)[1]
        name = LT.objects.filter(pk=lt_id).values_list('name', flat=True).first() or f'#{lt_id}'
        for emp in employees_on(policy):
            y0, y1 = E.leave_year(policy, on, emp)
            rest = max(0.0, min(1.0, ((y1 - on).days + 1) / ((y1 - y0).days + 1)))
            bal = float(E.balance_as_of(emp.pk, lt_id, on - timedelta(days=1)))
            a0, b0 = a or 0.0, b or 0.0
            if acc == 'yearly':
                adj = {'keep': 0.0, 'prorate': (b0 - a0) * rest, 'recalc': b0 - a0}
                end_now = bal
                end_new = {k: bal + v for k, v in adj.items()}
            else:
                adj = {'keep': 0.0, 'prorate': 0.0, 'recalc': (b0 - a0) * (1 - rest)}
                end_now = bal + a0 * rest
                end_new = {k: bal + b0 * rest + v for k, v in adj.items()}
            r2 = lambda x: round(x, 2)
            rows.append({'policy_id': policy.pk, 'policy': policy.name, 'employee_id': emp.pk, 'employee': f'{emp.emp_first_name or ""} {emp.emp_last_name or ""}'.strip(),
                         'code': emp.emp_code, 'leave_type_id': lt_id, 'leave_type': name, 'accrual': acc, 'days_before': a, 'days_after': b,
                         'balance': r2(bal), 'year_end_now': r2(end_now), 'year_end_new': {k: r2(v) for k, v in end_new.items()},
                         'adjust': {k: r2(v) for k, v in adj.items()}, 'year': [y0.isoformat(), y1.isoformat()]})
    out = {'date': on.isoformat(), 'rows': rows, 'employees': len({r['employee_id'] for r in rows}),
           'question': {'key': 'leave_mode', 'title': _tr('Leave balance with the changed policy'),
                        'choices': [{'value': v, 'label': _tr(l), 'detail': _tr(d)} for v, l, d in MODES]}}
    return out


def token(preview, mode):
    raw = json.dumps({'p': preview.get('rows'), 'd': preview.get('date'), 'm': mode}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def check(changes, change):
    """None when nothing moves an employee's leave; else (preview, mode) when the answer and the token match – raises
    PreviewNeeded (with the preview and a token per answer) otherwise"""
    p = plan(changes)
    if not p['rows']:
        return None
    p['tokens'] = {v: token(p, v) for v, _l, _d in MODES}
    mode = (change or {}).get('leave_mode')
    if mode not in p['tokens'] or (change or {}).get('preview_token') != p['tokens'][mode]:
        raise PreviewNeeded(p)
    return p, mode


def apply(p, mode, user=None, note=''):
    from LeavePolicy import engine as E
    from datetime import date as _date
    on = _date.fromisoformat(p['date'])
    label = dict((v, l) for v, l, _d in MODES)[mode]
    n = 0
    for r in p['rows']:
        days = float(r['adjust'].get(mode) or 0)
        if abs(days) < 0.005:
            continue
        E.post(r['employee_id'], r['leave_type_id'], on, 'adjustment', days,
               note=(note or f'Policy change {r["policy"]}: {r["leave_type"]} {r["days_before"] or 0:g} → {r["days_after"] or 0:g} days')[:200] + f' – {label}',
               user_id=getattr(user, 'pk', None), move_balance=True)
        n += 1
    return n


def response(p):
    return {'code': 'preview_needed', 'detail': _tr('This change moves the leave of {0} employee(s): check the current and new balances, choose how the balance is treated, then save again.', p['employees']),
            'preview': p}
