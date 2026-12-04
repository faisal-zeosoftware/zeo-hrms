"""v1.73.7 – salary template defaults: an item's amount, or a % of Basic (or of another payroll category), filled into an
employee's empty amounts when they get the template (Salary templates screen, Employee transfer, New employee)."""
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps

Q2 = Decimal('0.01')


def defaults(structure_id):
    TD = apps.get_model('PayrollExtras', 'TemplateDefault')
    return {d.component_id: d for d in TD.objects.filter(structure_id=structure_id)}


def _base(rows, sc, category):
    """the employee's amount of the category: amounts being entered (by code) first, else their salary lines"""
    SC = apps.get_model('PayrollManagement', 'SalaryComponent')
    codes = {c.code: c for c in SC.objects.filter(code__in=list((sc or {}).keys()))}
    entered = [Decimal(str(v)) for k, v in (sc or {}).items() if k in codes and codes[k].payroll_category == category]
    if entered:
        return sum(entered, Decimal('0'))
    if category == 'basic':
        from PayrollManagement.basic import basic_from_rows
        return basic_from_rows(rows)
    return sum((Decimal(str(r.amount or 0)) for r in rows if r.component.payroll_category == category), Decimal('0'))


def default_amount(structure_id, comp, rows, sc=None):
    d = defaults(structure_id).get(comp.pk) if structure_id else None
    if d is None or d.of_category in ('total', 'balance'):   # v1.79.9 (#207): these need the total salary – split()
        return None
    if d.percent is not None:
        return (_base(rows, sc, d.of_category or 'basic') * d.percent / Decimal('100')).quantize(Q2, ROUND_HALF_UP)
    if d.amount is not None:
        return Decimal(str(d.amount)).quantize(Q2, rounding='ROUND_HALF_UP')
    return None


def fill(structure, emp_ids):
    """fill the empty (0) amounts of the template's items for these employees: fixed amounts first, then percentages"""
    ESS = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
    ds = defaults(structure.pk)
    if not ds:
        return 0
    n = 0
    for eid in emp_ids:
        for pass_pct in (False, True):
            rows = list(ESS.objects.filter(employee_id=eid, is_active=True).select_related('component'))
            for r in rows:
                d = ds.get(r.component_id)
                if d is None or (d.percent is not None) != pass_pct or Decimal(str(r.amount or 0)) != 0:
                    continue
                v = default_amount(structure.pk, r.component, rows)
                if v:
                    ESS.objects.filter(pk=r.pk).update(amount=v)
                    n += 1
    return n


# ---------------------------------------------------------------------------------------------------------------- v1.79.9 (#208)
# One salary template per employee. Every way of giving a template (Salary templates screen, Employee salary / New employee,
# Employee transfer, imports, the API) goes through SalaryStructure.employees – the pre_add check below refuses a second
# template; moving an employee from one template to another is done inside `moving()` (Change template, Employee transfer).
import contextlib as _ctx
import threading as _thr

_MOVE = _thr.local()


@_ctx.contextmanager
def moving():
    """inside: an employee added to a template is taken off their other templates first (a change of template)"""
    old = getattr(_MOVE, 'on', False)
    _MOVE.on = True
    try:
        yield
    finally:
        _MOVE.on = old


def holders(emp_ids, except_structure=None):
    """{employee id: [other active template names]} for employees who already have a template"""
    SS = apps.get_model('PayrollManagement', 'SalaryStructure')
    out = {}
    qs = SS.objects.filter(employees__in=list(emp_ids)).distinct()
    if except_structure is not None:
        qs = qs.exclude(pk=except_structure)
    for st in qs:
        for eid in st.employees.filter(pk__in=list(emp_ids)).values_list('pk', flat=True):
            out.setdefault(eid, []).append(st.name)
    return out


def doubles():
    """employees on two or more templates today: [(employee, [names])] – the payroll health check and the payroll run"""
    SS = apps.get_model('PayrollManagement', 'SalaryStructure')
    E = apps.get_model('EmpManagement', 'emp_master')
    T = SS.employees.through
    from django.db.models import Count
    ids = [r['emp_master_id'] for r in T.objects.values('emp_master_id').annotate(n=Count('salarystructure_id')).filter(n__gt=1)]
    if not ids:
        return []
    names = holders(ids)
    return [(e, names.get(e.pk, [])) for e in E.objects.filter(pk__in=ids)]


def _emp_name(e):
    return (f'{e.emp_first_name or ""} {e.emp_last_name or ""}'.strip() or e.emp_code) + (f' ({e.emp_code})' if e.emp_code else '')


def guard(sender, instance, action, pk_set, reverse=False, **kwargs):
    """m2m_changed pre_add on SalaryStructure.employees: one template per employee"""
    if action != 'pre_add' or not pk_set:
        return
    SS = apps.get_model('PayrollManagement', 'SalaryStructure')
    E = apps.get_model('EmpManagement', 'emp_master')
    if reverse:   # emp.assigned_salary_structures.add(...) – instance is the employee, pk_set the templates
        emp, adding = instance, set(pk_set)
        current = set(SS.objects.filter(employees=emp).values_list('pk', flat=True)) - adding
        if len(adding) > 1:
            _refuse([emp], {emp.pk: [s.name for s in SS.objects.filter(pk__in=adding)]})
        if current:
            if getattr(_MOVE, 'on', False):
                for st in SS.objects.filter(pk__in=current):
                    st.employees.remove(emp)
            else:
                _refuse([emp], {emp.pk: list(SS.objects.filter(pk__in=current).values_list('name', flat=True))})
        return
    hold = holders(pk_set, except_structure=instance.pk)
    if not hold:
        return
    if getattr(_MOVE, 'on', False):
        for st in SS.objects.filter(employees__in=list(hold)).exclude(pk=instance.pk).distinct():
            st.employees.remove(*[e for e in st.employees.filter(pk__in=list(hold))])
        return
    _refuse(list(E.objects.filter(pk__in=list(hold))), hold)


def _refuse(emps, hold):
    from rest_framework.exceptions import ValidationError
    from Translations.i18n import tr
    msgs = [tr('{0} already has the salary template {1} – an employee has one salary template. Use Change template (or Employee transfer) to move them.',
               _emp_name(e), ', '.join(hold.get(e.pk, []))) for e in emps[:10]]
    if len(emps) > 10:
        msgs.append(tr('… and {0} more.', len(emps) - 10))
    raise ValidationError({'employees': msgs, 'detail': ' '.join(msgs)})


def keep_one(employee_id, keep_structure_id):
    """v1.79.9 (#208) "Keep one": the employee stays on this template only; the other templates' items stop (inactive – the payslip
    history keeps them), the kept template's items stay active (an item in both, e.g. Basic, keeps its amount)."""
    SS = apps.get_model('PayrollManagement', 'SalaryStructure')
    ESS = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
    keep = SS.objects.get(pk=keep_structure_id, employees__pk=employee_id)
    removed = []
    for st in SS.objects.filter(employees__pk=employee_id).exclude(pk=keep.pk):
        st.employees.remove(employee_id)
        removed.append(st.name)
    ESS.objects.filter(employee_id=employee_id, component__in=keep.components.all()).update(is_active=True)
    return removed


def split(structure, total, entered=None):
    """v1.79.9 (#207) – the template's items for a total salary (gross of the additions).
    entered: {component id: amount} typed by the user (kept as they are). Order: amounts typed, fixed amounts, % of the total,
    % of Basic / another category (on the amounts found so far), then the balance item takes what is left.
    Returns ({component id: amount}, [problems]) – a problem when the items do not add up to the total."""
    from .models import TemplateDefault
    total = Decimal(str(total)).quantize(Q2, rounding='ROUND_HALF_UP')
    entered = {int(k): Decimal(str(v)).quantize(Q2, rounding='ROUND_HALF_UP') for k, v in (entered or {}).items() if v not in (None, '')}
    comps = {c.pk: c for c in structure.components.all()}
    ds = {d.component_id: d for d in TemplateDefault.objects.filter(structure_id=structure.pk)}
    out, probs = dict(entered), []
    for cid, d in ds.items():   # fixed amounts
        if cid not in out and cid in comps and d.amount is not None and d.of_category not in ('balance',) and d.percent is None:
            out[cid] = Decimal(str(d.amount)).quantize(Q2, rounding='ROUND_HALF_UP')
    for cid, d in ds.items():   # % of the total
        if cid not in out and cid in comps and d.of_category == 'total' and d.percent is not None:
            out[cid] = (total * d.percent / Decimal('100')).quantize(Q2, ROUND_HALF_UP)
    for cid, d in ds.items():   # % of a category (Basic …) on the amounts so far
        if cid not in out and cid in comps and d.percent is not None and d.of_category not in ('total', 'balance'):
            base = sum((v for k, v in out.items() if k in comps and comps[k].payroll_category == (d.of_category or 'basic')), Decimal('0'))
            out[cid] = (base * d.percent / Decimal('100')).quantize(Q2, ROUND_HALF_UP)
    adds = lambda: sum((v for k, v in out.items() if k in comps and comps[k].component_type == 'addition'), Decimal('0'))   # noqa: E731
    bal = [cid for cid, d in ds.items() if d.of_category == 'balance' and cid in comps and cid not in entered]
    if bal:
        rest = total - adds()
        if rest < 0:
            probs.append(('The items come to {0}, more than the total salary {1} – lower an amount or a percentage.', adds(), total))
        out[bal[0]] = max(rest, Decimal('0'))
    if not probs and adds() != total:
        probs.append(('The items come to {0}, not the total salary {1} – give one item "Balance of the total", or change the amounts.', adds(), total))
    return out, probs
