"""v1.80.4 (#210) – a change of a salary template's items that moves its employees' salary goes through the change wizard's
questions: from which day, and the current vs new salary per employee.

When items are added to or taken off a template that has employees, the save is refused until it carries `change`:
{apply_from: 'YYYY-MM-DD', preview_token} – the token of a preview made for that day. The preview lists, per employee, the items
added (with the template's default amount) and ended (with the amount they had), and the monthly gross before → after.
The day must be after the last day already paid to every employee of the template (a paid day is never changed).
On save: an added item starts on the day (valid_from), an ended item is paid up to the day before (valid_until) – the payroll
shares the month by days when the day falls inside a pay period."""
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps

try:
    from Translations.i18n import tr as _tr
except ImportError:   # pragma: no cover
    def _tr(x, *a):
        return x.format(*a) if a else x

M = apps.get_model


class PreviewNeeded(Exception):
    def __init__(self, preview):
        super().__init__('preview')
        self.preview = preview


class BadDay(Exception):
    pass


def _today():
    from zeo.tz import today
    return today()


def last_paid(emp_id):
    from .paid import _paid
    ends = [e for _s, e in _paid(emp_id, None) if e]
    return max(ends) if ends else None


def _gross(rows):
    return sum((Decimal(str(r.amount or 0)) for r in rows if r.component.component_type == 'addition'), Decimal('0'))


def plan(st, new_ids, apply_from=None):
    """the preview of the template's employees with the items new_ids instead of the current ones"""
    from .templates import default_amount
    SC, ESS = M('PayrollManagement', 'SalaryComponent'), M('PayrollManagement', 'EmployeeSalaryStructure')
    old = set(st.components.values_list('pk', flat=True))
    new = set(new_ids)
    added = list(SC.objects.filter(pk__in=new - old).order_by('name'))
    ended = list(SC.objects.filter(pk__in=old - new).order_by('name'))
    out = {'template': st.name, 'added': [c.name for c in added], 'ended': [c.name for c in ended], 'added_ids': [c.pk for c in added],
           'ended_ids': [c.pk for c in ended], 'rows': [], 'employees': 0}
    if not (added or ended):
        return out
    emps = list(st.employees.filter(is_active=True).order_by('emp_code'))
    if not emps:
        return out
    earliest = None
    for e in emps:
        rows = list(ESS.objects.filter(employee_id=e.pk, is_active=True).select_related('component'))
        mine = {r.component_id: r for r in rows}
        before = _gross(rows)
        add = []
        for c in added:
            have = mine.get(c.pk)
            amt = Decimal(str(have.amount or 0)) if have is not None else (default_amount(st.pk, c, rows) or Decimal('0'))
            add.append({'component': c.name, 'code': c.code, 'type': c.component_type, 'amount': float(amt), 'had': have is not None})
        end = [{'component': c.name, 'code': c.code, 'type': c.component_type, 'amount': float(mine[c.pk].amount or 0) if c.pk in mine else 0.0}
               for c in ended]
        after = before + sum((Decimal(str(a['amount'])) for a in add if a['type'] == 'addition' and not a['had']), Decimal('0')) \
            - sum((Decimal(str(x['amount'])) for x in end if x['type'] == 'addition'), Decimal('0'))
        lp = last_paid(e.pk)
        first = lp + timedelta(days=1) if lp else None
        if first and (earliest is None or first > earliest):
            earliest = first
        out['rows'].append({'employee_id': e.pk, 'code': e.emp_code, 'employee': f'{e.emp_first_name or ""} {e.emp_last_name or ""}'.strip(),
                            'added': add, 'ended': end, 'gross_before': float(before), 'gross_after': float(after),
                            'last_paid': lp.isoformat() if lp else None})
    t = _today()
    suggest = earliest or t.replace(day=1)
    out['employees'] = len(out['rows'])
    out['earliest'] = earliest.isoformat() if earliest else None
    out['apply_from'] = (apply_from or suggest).isoformat()
    out['token'] = token(out)
    return out


def token(p):
    raw = json.dumps({'r': p.get('rows'), 'd': p.get('apply_from')}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def _day(v):
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def check(st, new_ids, change):
    """None when no employee's salary moves; else the preview for the answered day – raises PreviewNeeded (wrong / missing
    answer) or BadDay (a day already paid)"""
    change = change or {}
    d = _day(change.get('apply_from'))
    p = plan(st, new_ids, d)
    if not p['rows']:
        return None
    if d is None or change.get('preview_token') != p['token']:
        raise PreviewNeeded(p)
    if p['earliest'] and d < date.fromisoformat(p['earliest']):
        raise BadDay(_tr('The salary is already paid up to {0}: the change can start from {1}.',
                         (date.fromisoformat(p['earliest']) - timedelta(days=1)).strftime('%d/%m/%Y'), date.fromisoformat(p['earliest']).strftime('%d/%m/%Y')))
    return p


def apply(st, p):
    """after the items are set: added items start on the day, ended items are paid up to the day before; the defaults fill
    the new items' empty amounts"""
    from .templates import fill
    ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
    d = date.fromisoformat(p['apply_from'])
    ids = [r['employee_id'] for r in p['rows']]
    add = p.get('added_ids') or []
    if add:
        ESS.objects.filter(employee_id__in=ids, component_id__in=add).update(valid_from=d, valid_until=None, is_active=True)
        fill(st, ids)
    gone = p.get('ended_ids') or []
    if gone:
        ESS.objects.filter(employee_id__in=ids, component_id__in=gone).update(valid_until=d - timedelta(days=1), is_active=True)
    return len(ids)


def response(p):
    return {'code': 'preview_needed', 'detail': _tr('This change moves the salary of {0} employee(s): check the current and new salary, choose the day it starts, then save again.', p['employees']),
            'preview': p}
