"""v1.80.1 (#205) Load defaults – the payroll setup a UAE company starts with, as a checklist the user edits before anything is
created (Payroll › Setup › Payroll rules / Salary templates › Load defaults, and the setup guide step 9).

checklist() lists, each ticked unless it is there already:
* payroll rules – Office staff (leave and overtime up to the 25th, salary and WPS for the whole month, paid on the 28th) and
  Labour (up to the 28th, paid on the 1st of the next month), with the employee categories they are for;
* salary components – Basic, Housing (HRA), Transport, Food, Other allowance, Overtime, Unpaid leave and Absence deductions;
* salary templates – Office staff (Basic 1 400, HRA 350, Transport 300, Other = the balance of the total) and Labour (Basic 60 %
  of the total, HRA 25 % of Basic, Food 200, Other = the balance); names, amounts and percentages can be changed, and a
  template can be added as a copy of another.

load(items) creates only what is ticked and not there yet and says what it added and what it kept. Nothing is changed in
what exists already.
"""
import re
from decimal import Decimal

from django.apps import apps
from django.db import transaction

try:
    from Translations.i18n import tr as _tr
except ImportError:   # pragma: no cover
    def _tr(x, *a):
        return x.format(*a) if a else x

M = apps.get_model

COMPONENTS = [
    # key, code, name, type, payroll category, formula
    ('basic', 'BASIC', 'Basic salary', 'addition', 'basic', ''),
    ('housing', 'HRA', 'Housing allowance (HRA)', 'addition', 'housing_allowance', ''),
    ('transport', 'TRANSPORT', 'Transport allowance', 'addition', 'transport_allowance', ''),
    ('food', 'FOOD', 'Food allowance', 'addition', 'food_allowance', ''),
    ('other', 'OTHER', 'Other allowance', 'addition', 'other_allowance', ''),
    ('overtime', 'OT', 'Overtime', 'addition', 'overtime', 'ot_hourly_rate * ot_weighted_hours'),   # v1.107.2: all overtime (normal, rest day, holiday) at the payroll rule's overtime basis
    ('unpaid', 'UNPAID', 'Unpaid leave deduction', 'deduction', 'other_allowance', 'basic_salary / 30 * unpaid_leave_days'),
    ('absence', 'ABSENT', 'Absence deduction', 'deduction', 'other_allowance', 'basic_salary / 30 * (absent_days + ABSDAYS)'),
    # v1.107.3 (F-10): a company without punches (manual attendance) had no way to enter an absent day – the absent days typed in
    # Payroll › Monthly inputs (this column appears there because the Absence deduction formula uses it) are added to absent_days
    ('absent_input', 'ABSDAYS', 'Absent days (manual)', 'others', 'other_allowance', ''),
]
# template lines: component key, kind (amount | percent | percent_total | balance), value, of (category for percent)
TEMPLATES = [
    ('office', 'Office staff', [('basic', 'amount', '1400', ''), ('housing', 'amount', '350', ''), ('transport', 'amount', '300', ''),
                                ('other', 'balance', '', ''), ('overtime', '', '', ''), ('unpaid', '', '', ''), ('absence', '', '', '')]),
    ('labour', 'Labour', [('basic', 'percent_total', '60', ''), ('housing', 'percent', '25', 'basic'), ('food', 'amount', '200', ''),
                          ('other', 'balance', '', ''), ('overtime', '', '', ''), ('unpaid', '', '', ''), ('absence', '', '', '')]),
]
RULES = [
    ('office', 'Office staff', 25, 28, False, r'office|management|admin|staff|technical|non-technical|executive'),
    ('labour', 'Labour', 28, 1, True, r'labou?r|worker|site|field|warehouse|skilled|crew|driver'),
]


def _find_component(key):
    SC = M('PayrollManagement', 'SalaryComponent')
    k = next(c for c in COMPONENTS if c[0] == key)
    by_code = SC.objects.filter(code__iexact=k[1]).order_by('id').first()
    if by_code:
        return by_code
    if key == 'absent_input':   # v1.107.3 (F-10): only the input itself (category match would find any 'others' item)
        return None
    if k[5]:   # formula items: same formula or same name
        return SC.objects.filter(formula=k[5]).order_by('id').first() or SC.objects.filter(name__iexact=k[2]).order_by('id').first()
    cats = ['hra', 'housing_allowance'] if key == 'housing' else [k[4]]
    return SC.objects.filter(payroll_category__in=cats, component_type=k[3]).order_by('id').first()


def _rule_for(cat_ids):
    PS = M('PayrollManagement', 'PayStructure')
    if not cat_ids:
        return None
    return PS.objects.filter(category__in=cat_ids).order_by('id').first()


def checklist():
    Ct = M('OrganisationManager', 'ctgry_master')
    SS = M('PayrollManagement', 'SalaryStructure')
    cats = list(Ct.objects.order_by('ctgry_title').values('id', 'ctgry_title'))
    rules = []
    for key, title, cut, pay, nxt, rx in RULES:
        ids = [c['id'] for c in cats if re.search(rx, c['ctgry_title'] or '', re.I)]
        if key == 'office':
            lab = re.compile(RULES[1][5], re.I)
            ids = [i for i in ids if not lab.search(next(c['ctgry_title'] for c in cats if c['id'] == i) or '')]
        have = _rule_for(ids)
        rules.append({'key': key, 'title': _tr(title), 'cut_off': cut, 'payday': pay, 'next_month': nxt, 'salary_period': 'month',
                      'categories': ids, 'exists': bool(have), 'checked': not have and bool(ids),
                      'note': _tr('A payroll rule for these categories is there already.') if have else ('' if ids else _tr('Choose the categories.'))})
    comps = []
    for key, code, name, typ, cat, fx in COMPONENTS:
        c = _find_component(key)
        comps.append({'key': key, 'code': code, 'name': _tr(name), 'type': typ, 'formula': fx, 'exists': c is not None, 'checked': c is None,
                      'note': _tr('There already: {0} ({1})', c.name, c.code or '–') if c else ''})
    tpls = []
    for key, name, lines in TEMPLATES:
        have = SS.objects.filter(name__iexact=_tr(name)).first() or SS.objects.filter(name__iexact=name).first()
        tpls.append({'key': key, 'name': _tr(name), 'exists': bool(have), 'checked': not have,
                     'note': _tr('A template with this name is there already.') if have else '',
                     'lines': [{'component': k, 'kind': kind, 'value': v, 'of': of} for k, kind, v, of in lines]})
    return {'categories': [{'id': c['id'], 'name': c['ctgry_title']} for c in cats], 'rules': rules, 'components': comps, 'templates': tpls,
            'kinds': [{'value': 'amount', 'label': _tr('Amount')}, {'value': 'percent', 'label': _tr('% of Basic')},
                      {'value': 'percent_total', 'label': _tr('% of the total salary')}, {'value': 'balance', 'label': _tr('Balance of the total')},
                      {'value': '', 'label': _tr('No default (entered or by formula)')}]}


def _nth(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


class Refused(Exception):
    def __init__(self, msg, problems=None):
        super().__init__(msg)
        self.problems = problems or {}


def _dec(v, label, lo=None, hi=None):
    try:
        d = Decimal(str(v))
    except Exception:   # noqa: BLE001
        raise Refused(_tr('{0}: a number.', label))
    if (lo is not None and d < lo) or (hi is not None and d > hi):
        raise Refused(_tr('{0}: between {1} and {2}.', label, lo, hi))
    return d


@transaction.atomic
def load(data, user=None):
    """{rules:[…], components:[…], templates:[…]} as checklist() gives them, edited → {added:[…], kept:[…]}"""
    SC, SS = M('PayrollManagement', 'SalaryComponent'), M('PayrollManagement', 'SalaryStructure')
    PS = M('PayrollManagement', 'PayStructure')
    TD = M('PayrollExtras', 'TemplateDefault')
    added, kept = [], []
    comp = {}
    wanted = {c['key']: c for c in data.get('components') or []}
    # templates need their components – a ticked template brings the ones it uses
    need = set()
    for t in data.get('templates') or []:
        if t.get('checked'):
            need |= {ln.get('component') for ln in t.get('lines') or []}
    if (wanted.get('absence') or {}).get('checked') or 'absence' in need:   # v1.107.3 (F-10): the absence deduction needs its input
        need.add('absent_input')
    for key, code, name, typ, cat, fx in COMPONENTS:
        c = _find_component(key)
        w = wanted.get(key) or {}
        if c is None and (w.get('checked') or key in need):
            nm = (w.get('name') or _tr(name)).strip()[:100]
            if SC.objects.filter(name__iexact=nm, branch__isnull=True).exists():
                nm = f'{nm} ({code})'
            c = SC.objects.create(name=nm, code=code, component_type=typ, payroll_category=cat, component_value_type='variable' if ((fx and key != 'unpaid') or key == 'absent_input') else 'fixed',
                                  # v1.107.2 (F-22): a default with a formula is a formula component – not the unpaid leave
                                  # deduction, which "Deduct leave" on each component already does (it would be taken twice)
                                  formula=fx or None, deduct_leave=False, show_in_payslip=True,
                                  description=_tr('Added by Load defaults'))
            added.append(_tr('Salary component {0} ({1})', c.name, c.code))
        elif c is not None and w.get('checked'):
            kept.append(_tr('Salary component {0} – there already', c.name))
        comp[key] = c
    for t in data.get('templates') or []:
        if not t.get('checked'):
            continue
        name = (t.get('name') or '').strip()[:100]
        if not name:
            raise Refused(_tr('Give each ticked template a name.'))
        if SS.objects.filter(name__iexact=name).exists():
            kept.append(_tr('Salary template {0} – there already', name))
            continue
        lines = t.get('lines') or []
        tot = sum((_dec(ln.get('value'), name, 0, 100) for ln in lines if ln.get('kind') == 'percent_total' and ln.get('value') not in ('', None)), Decimal('0'))
        if tot > 100:
            raise Refused(_tr('{0}: the % of the total salary add up to {1} % – at most 100 %.', name, tot))
        if sum(1 for ln in lines if ln.get('kind') == 'balance') > 1:
            raise Refused(_tr('{0}: only one item can take the balance of the total.', name))
        st = SS.objects.create(name=name, description=_tr('Added by Load defaults'))
        for ln in lines:
            c = comp.get(ln.get('component'))
            if c is None:
                continue
            st.components.add(c)
            kind, v = ln.get('kind') or '', ln.get('value')
            if kind == 'balance':
                TD.objects.create(structure_id=st.pk, component_id=c.pk, of_category='balance')
            elif kind == 'amount' and v not in ('', None):
                TD.objects.create(structure_id=st.pk, component_id=c.pk, amount=_dec(v, c.name, 0), of_category='basic')
            elif kind == 'percent' and v not in ('', None):
                TD.objects.create(structure_id=st.pk, component_id=c.pk, percent=_dec(v, c.name, 0, 1000), of_category=ln.get('of') or 'basic')
            elif kind == 'percent_total' and v not in ('', None):
                TD.objects.create(structure_id=st.pk, component_id=c.pk, percent=_dec(v, c.name, 0, 100), of_category='total')
        added.append(_tr('Salary template {0} ({1} components)', st.name, st.components.count()))
    for r in data.get('rules') or []:
        if not r.get('checked'):
            continue
        ids = [int(x) for x in r.get('categories') or [] if str(x).isdigit()]
        if not ids:
            raise Refused(_tr('{0}: choose the employee categories of the payroll rule.', r.get('title') or ''))
        have = _rule_for(ids)
        if have:
            kept.append(_tr('Payroll rule for {0} – there already (#{1})', r.get('title') or '', have.pk))
            continue
        cut = int(_dec(r.get('cut_off') or 25, _tr('Cut-off day'), 1, 31))
        pay = int(_dec(r.get('payday') or 28, _tr('Pay day'), 1, 31))
        from zeo.tz import today
        ps = PS.objects.create(salary_calculation_type='FIXED_DAYS', fixed_working_days=30, attendance_cycle_type='CUSTOM' if cut < 31 else 'MONTH',
                               cycle_end_day=cut if cut < 31 else None, cycle_start_day=(cut % 31) + 1 if cut < 31 else None, payday=pay,
                               working_days=['MON', 'TUE', 'WED', 'THU', 'FRI'], payroll_start_month=today().replace(day=1))
        ps.category.set(ids)
        try:
            from PayrollPlus.payrules import save_options
            save_options(ps.pk, salary_period='month' if r.get('salary_period', 'month') == 'month' else 'window', pay_next_month=bool(r.get('next_month')))
        except Exception:   # noqa: BLE001
            pass
        added.append(_tr('Payroll rule {0}: leave and overtime up to the {1}, paid on the {2}{3}', r.get('title') or '', _nth(cut), _nth(pay),
                         _tr(' of the next month') if r.get('next_month') else ''))
    return {'added': added, 'kept': kept}

