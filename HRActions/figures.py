"""v1.80.0 (#210) Change wizard: the employee's figures before and after a change, the recalculation questions and the
compulsory preview.

Every change that moves a calculation – branch, department, designation, category, salary amounts, salary template, and
with them the payroll rule and the leave policy – goes through Employee transfer / change. The preview shows

* the salary lines now and after the change, with gross, deductions, net, basic (gratuity base), daily rates and the
  overtime pay per hour;
* per leave type: the policy, days a year, the balance on the day and the balance expected at the end of the leave year,
  for each answer to the leave question;

and asks the recalculation questions (leave balance: keep / adjust for the rest of the year / recalculate the whole
year; salary days already paid: pay the difference as arrears or not). A change is saved only with the token of a preview
made with the same answers (preview_token), so nobody can save figures they have not seen.

Direct edits of branch, department, designation and category on the employee record are refused for an employee who
already has salary, leave or payslips (lock_problem) – the record screen opens this wizard instead.
"""
import hashlib
import json
import logging
from datetime import timedelta
from decimal import Decimal

from django.apps import apps

try:
    from Translations.i18n import tr as _tr
except ImportError:   # pragma: no cover
    def _tr(x, *a):
        return x.format(*a) if a else x

log = logging.getLogger(__name__)
M = apps.get_model
D0 = Decimal('0.00')

LEAVE_MODES = [
    ('keep', 'Keep the balance as it is',
     'No adjustment. Monthly leave earns at the new rate from the date; yearly leave gets the new days from the next leave year.'),
    ('prorate', 'Adjust for the rest of this leave year',
     'Yearly leave: the difference in days for the part of the year from the date is added or taken off. Monthly leave earns at the new rate from the date.'),
    ('recalc', 'Recalculate the whole leave year with the new policy',
     'As if the new policy applied from the start of this leave year: the days already earned are worked out again at the new rate.'),
]
SALARY_PAST = [
    ('arrears', 'Pay the difference for the days already paid (arrears with the next payroll)', ''),
    ('none', 'Do not correct paid days – the new salary counts from the next payroll only', ''),
]
LOCKED_FIELDS = {'emp_branch_id': 'branch', 'emp_dept_id': 'department', 'emp_desgntn_id': 'designation', 'emp_ctgry_id': 'category'}


def q2(x):
    return Decimal(str(x or 0)).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')


# ------------------------------------------------------------------ salary
def _rows(emp):
    ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
    return list(ESS.objects.filter(employee=emp, is_active=True).select_related('component'))


def salary_after(t, emp):
    """{component id: (component, amount before or None, amount after or None)} – the template switch and the new amounts"""
    from .transfer import template_amount
    SS, SC = M('PayrollManagement', 'SalaryStructure'), M('PayrollManagement', 'SalaryComponent')
    rows = _rows(emp)
    out = {r.component_id: [r.component, q2(r.amount), q2(r.amount)] for r in rows}
    tid = (t.options or {}).get('template')
    if tid:
        tpl = SS.objects.filter(pk=tid).first()
        if tpl is not None:
            new_ids = set(tpl.components.values_list('pk', flat=True))
            old_ids = set(SS.objects.filter(employees=emp).exclude(pk=tpl.pk).values_list('components__pk', flat=True)) - {None}
            for cid, v in out.items():
                if cid in old_ids and cid not in new_ids:
                    v[2] = None
            for c in tpl.components.all():
                if c.pk not in out:
                    out[c.pk] = [c, None, q2(template_amount(emp, t, c, rows))]
    for code, amt in (t.salary_changes or {}).items():
        hit = next((k for k, v in out.items() if v[0].code == code), None)
        if hit is not None:
            out[hit][2] = q2(amt)
        else:
            c = SC.objects.filter(code=code, branch_id=t.to_branch_id or emp.emp_branch_id_id).first() or SC.objects.filter(code=code).first()
            if c is not None:
                out[c.pk] = [c, None, q2(amt)]
    return out


def _totals(lines, idx):
    add = sum((v[idx] or D0 for v in lines if v[0].component_type == 'addition'), D0)
    ded = sum((v[idx] or D0 for v in lines if v[0].component_type == 'deduction'), D0)
    basic = sum((v[idx] or D0 for v in lines if v[0].component_type == 'addition' and v[0].payroll_category == 'basic'), D0)
    return add, ded, basic


def _ot_rate(emp):
    try:
        from PayrollManagement.utils import _get_ot_rate
        return Decimal(str(_get_ot_rate(emp, 'NORMAL') or 0))
    except Exception:
        return D0


def salary_figures(t, emp, emp2):
    sal = salary_after(t, emp)
    lines = []
    for cid, (c, a, b) in sorted(sal.items(), key=lambda kv: (kv[1][0].component_type != 'addition', kv[1][0].name or '')):
        if a is None and b is None:
            continue
        lines.append({'component': c.name, 'code': c.code or '', 'kind': 'Deduction' if c.component_type == 'deduction' else 'Addition',
                      'formula': c.component_value_type != 'fixed', 'before': a, 'after': b,
                      'note': 'ends' if b is None else 'new' if a is None else ('changes' if a != b else '')})
    vals = list(sal.values())
    g0, d0, b0 = _totals(vals, 1)
    g1, d1, b1 = _totals(vals, 2)
    r0, r1 = _ot_rate(emp), _ot_rate(emp2)
    totals = [
        ('Gross salary (fixed additions)', g0, g1),
        ('Deductions (fixed)', d0, d1),
        ('Net salary', g0 - d0, g1 - d1),
        ('Basic – the base of gratuity', b0, b1),
        ('Daily rate (basic ÷ 30) – unpaid leave, leave salary', q2(b0 / 30), q2(b1 / 30)),
        ('Daily rate (gross ÷ 30)', q2(g0 / 30), q2(g1 / 30)),
        ('Normal overtime rate (× hourly wage)', r0, r1),
        ('Normal overtime pay per hour (basic ÷ 30 ÷ 8 × rate)', q2(b0 / 240 * r0), q2(b1 / 240 * r1)),
    ]
    out = {'lines': lines, 'totals': [{'what': _tr(w), 'key': w, 'before': a, 'after': b, 'changes': a != b} for w, a, b in totals]}
    try:
        from PayrollPlus.payctl import gratuity_earned
        amt, _row = gratuity_earned(emp, t.effective_date - timedelta(days=1))
        out['gratuity_to_date'] = q2(amt)
    except Exception:
        out['gratuity_to_date'] = None
    return out


# ------------------------------------------------------------------ leave
def _lines(policy):
    from LeavePolicy.engine import policy_lines
    return {l.leave_type_id: l for l in (policy_lines(policy) if policy else [])}


def _year_rate(line, emp, on):
    if line is None or line.accrual in ('per_event', 'none', 'earned'):
        return None
    try:
        from LeavePolicy.engine import days_a_year
        return float(days_a_year(line, emp, on) or 0)
    except Exception:
        return float(line.days_per_year or 0)


def leave_figures(t, emp, emp2):
    """(rows, policy changes?) – one row per leave type with a balance in the old or the new policy"""
    try:
        from LeavePolicy import engine as E
    except ImportError:
        return [], False, {}
    p0, p1 = E.policy_for(emp), E.policy_for(emp2)
    changes = getattr(p0, 'pk', None) != getattr(p1, 'pk', None)
    l0, l1 = _lines(p0), _lines(p1)
    eff = t.effective_date
    LT = M('calendars', 'leave_type')
    names = {x.pk: x.name for x in LT.objects.filter(pk__in=set(l0) | set(l1))}
    pol = p1 or p0
    y0, y1 = E.leave_year(pol, eff, emp2) if pol else (eff.replace(month=1, day=1), eff.replace(month=12, day=31))
    days = (y1 - y0).days + 1
    rest = max(0.0, min(1.0, ((y1 - eff).days + 1) / days))
    rows = []
    for lt in sorted(set(l0) | set(l1), key=lambda k: names.get(k, '')):
        a, b = l0.get(lt), l1.get(lt)
        ra, rb = _year_rate(a, emp, eff), _year_rate(b, emp2, eff)
        if ra is None and rb is None:
            continue
        bal = float(E.balance_as_of(emp.pk, lt, eff - timedelta(days=1)))
        acc = (b or a).accrual
        ra0, rb0 = ra or 0.0, rb or 0.0
        if acc == 'yearly':
            end_before = bal   # the year's days are granted already
            adj = {'keep': 0.0, 'prorate': (rb0 - ra0) * rest, 'recalc': rb0 - ra0}
            end_after = {k: bal + v for k, v in adj.items()}
        else:
            end_before = bal + ra0 * rest
            adj = {'keep': 0.0, 'prorate': 0.0, 'recalc': (rb0 - ra0) * (1 - rest)}
            end_after = {k: bal + rb0 * rest + v for k, v in adj.items()}
        r2 = lambda x: round(x, 2)
        rows.append({'leave_type_id': lt, 'leave_type': names.get(lt, f'#{lt}'), 'accrual': acc,
                     'policy_before': getattr(p0, 'name', '–') if a else 'not in the policy', 'policy_after': getattr(p1, 'name', '–') if b else 'not in the policy',
                     'days_before': ra, 'days_after': rb, 'balance': r2(bal), 'year_end_before': r2(end_before),
                     'year_end_after': {k: r2(v) for k, v in end_after.items()}, 'adjust': {k: r2(v) for k, v in adj.items()},
                     'changes': ra != rb})
    return rows, changes, {'year': [y0.isoformat(), y1.isoformat()], 'rest_of_year': round(rest, 4),
                           'policy_before': getattr(p0, 'name', '–'), 'policy_after': getattr(p1, 'name', '–')}


# ------------------------------------------------------------------ the plan part
def add_to_plan(t, emp, out):
    """figures, questions and the preview token in the transfer plan"""
    from .transfer import _emp_after
    emp2 = _emp_after(emp, t)
    opts = t.options or {}
    fig = {}
    try:
        fig['salary'] = salary_figures(t, emp, emp2)
    except Exception:
        log.exception('salary figures')
        fig['salary'] = {'lines': [], 'totals': []}
    try:
        rows, pchange, info = leave_figures(t, emp, emp2)
    except Exception:
        log.exception('leave figures')
        rows, pchange, info = [], False, {}
    fig['leave'] = rows
    fig['leave_info'] = info
    qs = []
    if pchange and any(r['changes'] for r in rows):
        qs.append({'key': 'leave_mode', 'title': _tr('Leave balance with the new leave policy'),
                   'choices': [{'value': v, 'label': _tr(l), 'detail': _tr(d)} for v, l, d in LEAVE_MODES], 'value': opts.get('leave_mode')})
    pay = out.get('payroll') or {}
    sal_moves = any(l['note'] for l in fig['salary']['lines'])
    paid_to = pay.get('paid_to')
    if sal_moves and paid_to and str(paid_to) >= t.effective_date.isoformat():
        qs.append({'key': 'salary_past', 'title': f'Salary days from {t.effective_date:%d/%m/%Y} already paid (paid up to {paid_to[8:10]}/{paid_to[5:7]}/{paid_to[:4]})',
                   'choices': [{'value': v, 'label': _tr(l), 'detail': _tr(d) if d else ''} for v, l, d in SALARY_PAST], 'value': opts.get('salary_past')})
    for q in qs:
        if q['value'] not in [c['value'] for c in q['choices']]:
            q['value'] = None
            out['blockers'].append(_tr('Answer the question “{0}”.', q['title']))
    out['figures'] = _plain(fig)   # money as text ("13000.00"); the plan is stored with the transfer (JSON)
    out['questions'] = qs
    out['preview_token'] = token(t, out)


def _plain(x):
    return json.loads(json.dumps(x, default=str))


def token(t, out):
    body = {'e': t.employee_id, 'd': str(t.effective_date), 'b': t.to_branch_id, 'dp': t.to_department_id, 'g': t.to_designation_id,
            'c': t.to_category_id, 'm': t.to_manager_id, 's': t.salary_changes or {}, 'o': t.options or {}}
    raw = json.dumps(_plain({'body': body, 'changes': out.get('changes'), 'figures': out.get('figures')}), sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


# ------------------------------------------------------------------ apply
def apply_leave(t, emp, plan, user=None):
    """the leave answer as ledger adjustment lines (dated the effective date, with the reason)"""
    mode = (t.options or {}).get('leave_mode')
    if not mode or not any(q['key'] == 'leave_mode' for q in plan.get('questions') or []):
        return []
    from LeavePolicy import engine as E
    done = []
    label = dict((v, l) for v, l, _d in LEAVE_MODES)[mode]
    for r in (plan.get('figures') or {}).get('leave') or []:
        days = float((r.get('adjust') or {}).get(mode) or 0)
        if not r.get('changes') or abs(days) < 0.005:
            continue
        E.post(emp.pk, r['leave_type_id'], t.effective_date, 'adjustment', days,
               note=f'Change {t.number or t.pk}: {r["policy_before"]} → {r["policy_after"]} – {label}', user_id=getattr(user, 'pk', None), move_balance=True)
        done.append(f'Leave: {r["leave_type"]} {days:+.2f} days ({label.lower()})')
    if not done:
        done.append(f'Leave: {label.lower()} – no adjustment needed')
    return done


# ------------------------------------------------------------------ the lock on the employee record
def has_calculations(emp):
    if M('PayrollManagement', 'EmployeeSalaryStructure').objects.filter(employee=emp).exists():
        return True
    if M('PayrollManagement', 'Payslip').objects.filter(employee=emp).exists():
        return True
    try:
        if M('LeavePolicy', 'LeaveLedger').objects.filter(employee_id=emp.pk).exists():
            return True
    except LookupError:
        pass
    return False


def lock_problem(instance, data):
    """{field: message} when branch / department / designation / category of an employee with salary, leave or payslips is
    changed directly – None otherwise"""
    if instance is None or not getattr(instance, 'pk', None):
        return None
    moved = []
    for f in LOCKED_FIELDS:
        if f not in data:
            continue
        new = data[f]
        new_id = getattr(new, 'pk', new)
        if str(new_id or '') != str(getattr(instance, f + '_id') or ''):
            moved.append(f)
    # v1.106.13 (H4) a category, department … given for the first time to an employee never paid is no change to recalculate:
    # setup's go-live asks for the category of employees who already have a salary, and the employee form refused it
    if moved and not M('PayrollManagement', 'Payslip').objects.filter(employee=instance).exists():
        moved = [f for f in moved if getattr(instance, f + '_id', None)]
    if not moved or not has_calculations(instance):
        return None
    what = ', '.join(LOCKED_FIELDS[f] for f in moved)
    msg = _tr('The {0} of an employee with salary, leave or payslips is changed with the change wizard (Employee transfer), '
              'which shows the current and new salary and leave figures and asks how to recalculate them.', _tr(what))
    return {f: msg for f in moved}
