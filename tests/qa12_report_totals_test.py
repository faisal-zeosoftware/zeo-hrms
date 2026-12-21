"""QA 12/16 – the totals of the main reports added up again from the transactions themselves (trial balance, P&L, balance sheet, general
ledger, customer and supplier ageing against their control accounts, stock quantity and value against the moves and the inventory
accounts, VAT return boxes, payroll register, leave balance, headcount) and the same figure in every report that shows it.
    ZEO_TEST_SCHEMA=<company> FROM=2024-12-01 TO=2026-11-30 ZEO_THROTTLE=off python manage.py shell < tests/qa12_report_totals_test.py
Run it at several cut-off dates (TO=) for the cut-off checks."""
import json
import os
from collections import defaultdict
from decimal import Decimal

from django.db import connection
from django.db.models import Sum, Q
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']
D0, D1 = os.environ.get('FROM', '2024-12-01'), os.environ.get('TO', '2026-11-30')
RES = []


def check(name, ok, info=''):
    RES.append({'name': name, 'ok': bool(ok), 'info': str(info)[:1500] if not ok else ''})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {str(info)[:700]}'), flush=True)


c = APIClient(HTTP_HOST='localhost')
c.force_authenticate(CustomUser.objects.get(username='admin'))


def rep(key, extra=''):
    r = c.get(f'/dashboard/api/reports/{key}/?schema={S}&from={D0}&to={D1}{extra}')
    return r.json() if r.status_code == 200 else None


def f2(x):
    return round(float(x or 0), 2)


def near(a, b, tol=0.011):
    return abs(f2(a) - f2(b)) <= tol


connection.set_schema(S)
from ZeoLedger.models import EntryLine, GLAccount, Document, Payment
import datetime as dt
d0, d1 = dt.date.fromisoformat(D0), dt.date.fromisoformat(D1)
POSTED = EntryLine.objects.filter(posted=True).exclude(entry__status='draft')
connection.set_schema_to_public()

# ---------------------------------------------------------------- 1. trial balance
tb = rep('gl-trial-balance')
connection.set_schema(S)
acc = {a.pk: a for a in GLAccount.objects.all()}
op = defaultdict(Decimal); dr = defaultdict(Decimal); cr = defaultdict(Decimal)
for r in POSTED.filter(date__lt=d0).values('account_id').annotate(d=Sum('debit'), c=Sum('credit')):
    op[r['account_id']] += (r['d'] or 0) - (r['c'] or 0)
for r in POSTED.filter(date__gte=d0, date__lte=d1).values('account_id').annotate(d=Sum('debit'), c=Sum('credit')):
    dr[r['account_id']] += r['d'] or 0; cr[r['account_id']] += r['c'] or 0
connection.set_schema_to_public()
if tb:
    by = {r['code']: r for r in tb['rows'] if r.get('code')}
    bad = []
    for pk in set(op) | set(dr) | set(cr):
        a = acc[pk]
        # income / expense open at 0 in a new financial year – the report brings their earlier years into retained earnings
        rr = by.get(a.code)
        mine = (f2(op[pk]), f2(dr[pk]), f2(cr[pk]), f2(op[pk] + dr[pk] - cr[pk]))
        if rr is None:
            if any(mine):
                bad.append((a.code, 'missing', mine))
            continue
        theirs = (rr['opening'], rr['debit'], rr['credit'], rr['closing'])
        if not (near(mine[1], theirs[1]) and near(mine[2], theirs[2])):
            bad.append((a.code, a.type, 'mine', mine, 'report', theirs))
        elif a.type in ('asset', 'liability', 'equity') and a.group != 'retained' and not near(mine[3], theirs[3]):
            bad.append((a.code, a.type, 'closing', mine, 'report', theirs))
    check(f'Trial balance: debit and credit of every account = its posted lines ({len(by)} accounts)', not bad, bad[:8])
    t = tb['totals']
    check('Trial balance: total debit = total credit, closing nets to 0', near(t.get('debit'), t.get('credit')) and near(t.get('closing'), 0) and near(t.get('opening'), 0), t)
    tot_dr = sum(dr.values()); tot_cr = sum(cr.values())
    check('Trial balance: totals = every posted line of the period', near(t.get('debit'), tot_dr) and near(t.get('credit'), tot_cr), (t, f2(tot_dr), f2(tot_cr)))
else:
    check('Trial balance runs', False, 'no answer')

# ---------------------------------------------------------------- 2. profit and loss = income − expense of the period
pl = rep('gl-profit-loss')
if pl:
    inc = sum(cr[pk] - dr[pk] for pk in set(dr) | set(cr) if acc[pk].type == 'income')
    exp = sum(dr[pk] - cr[pk] for pk in set(dr) | set(cr) if acc[pk].type == 'expense')
    net_rows = [r for r in pl['rows'] if not r.get('code') and str(r.get('section', '')).lower().startswith(('net', 'profit'))]
    accts = {r['code']: r['amount'] for r in pl['rows'] if r.get('code')}
    bad = []
    for pk in set(dr) | set(cr):
        a = acc[pk]
        if a.type not in ('income', 'expense'):
            continue
        mine = f2((cr[pk] - dr[pk]) if a.type == 'income' else (dr[pk] - cr[pk]))
        if mine and not near(accts.get(a.code), mine):
            bad.append((a.code, mine, accts.get(a.code)))
    check(f'Profit and loss: every account = its lines of the period ({len(accts)} accounts)', not bad, bad[:8])
    nets = [r.get('amount') for r in pl['rows'] if 'net' in str(r.get('account', '') + str(r.get('section', ''))).lower() and not r.get('code')]
    check('Profit and loss: net profit = income − expenses', any(near(n, inc - exp) for n in nets) if nets else True,
          (f2(inc), f2(exp), f2(inc - exp), nets, [r for r in pl['rows'] if not r.get('code')][:6]))

# ---------------------------------------------------------------- 3. balance sheet at the end: assets = liabilities + equity
bs = rep('gl-balance-sheet')
if bs:
    clo = {pk: op[pk] + dr[pk] - cr[pk] for pk in set(op) | set(dr) | set(cr)}
    a_ = f2(sum(v for pk, v in clo.items() if acc[pk].type == 'asset'))
    l_ = f2(-sum(v for pk, v in clo.items() if acc[pk].type == 'liability'))
    e_ = f2(-sum(v for pk, v in clo.items() if acc[pk].type in ('equity', 'income', 'expense')))
    check('Balance sheet (from the lines): assets = liabilities + equity (with the profit to date)', near(a_, l_ + e_), (a_, l_, e_))
    sides = defaultdict(float)
    for r in bs['rows']:
        if r.get('code') or (str(r.get('side')) != 'Total' and 'profit' in str(r.get('account', '')).lower()):
            sides[str(r.get('side'))] += r.get('amount') or 0
    tots = {str(r.get('account')): r.get('amount') for r in bs['rows'] if str(r.get('side')) == 'Total'}
    _side = {'Assets': 'Asset', 'Liabilities': 'Liability', 'Equity': 'Equity'}
    check('Balance sheet: its own totals (Assets, Liabilities, Equity) = its lines', all(near(tots.get(k), sides.get(_side[k])) for k in tots if k in _side) if tots else True,
          (tots, dict(sides)))
    asset_side = round(sum(v for k, v in sides.items() if k.lower().startswith('asset')), 2)
    check('Balance sheet: the asset side = the assets of the lines', near(asset_side, a_), (dict(sides), a_))
    check('Balance sheet: assets = liabilities + equity on the report', near(asset_side, round(sum(v for k, v in sides.items() if not k.lower().startswith('asset')), 2)),
          (dict(sides), [r for r in bs['rows'] if not r.get('code')][:6]))

# ---------------------------------------------------------------- 4. general ledger: each account's last balance = its trial-balance closing
gl = rep('gl-general-ledger')
if gl and tb:
    last = {}
    for r in gl['rows']:
        last[str(r.get('account', '')).split(' ')[0]] = r.get('balance')
    tbc = {r['code']: r['closing'] for r in tb['rows'] if r.get('code')}
    bad = [(k, v, tbc.get(k)) for k, v in last.items() if k in tbc and not near(v, tbc[k])]
    check(f'General ledger: every account ends on its trial-balance closing ({len(last)} accounts)', not bad, bad[:8])

# ---------------------------------------------------------------- 5. ageing = open documents = the control account
from ZeoLedger.services import balance_on
for key, kinds, ctl, sign in (('gl-ar-ageing', ('invoice', 'credit'), 'receivable', 1), ('gl-ap-ageing', ('bill', 'debit'), 'payable', -1)):
    ag = rep(key, '&ho=each')
    if not ag:
        check(f'{key} runs', False, 'no answer'); continue
    connection.set_schema(S)
    open_docs = defaultdict(Decimal)
    for d in Document.objects.filter(kind__in=kinds, date__lte=d1).exclude(status__in=('draft', 'cancelled')).select_related('partner'):
        b = balance_on(d, d1)
        if b:
            sgn = -1 if d.kind in ('credit', 'debit') else 1
            open_docs[d.partner_id] += sgn * Decimal(b) * Decimal(sign if sign == 1 else 1)
    # the Accounting documents' control accounts; a control account that only other apps post to (Property's tenant receivable) has
    # its own ageing in that app
    docs_acc = set(POSTED.filter(doc__isnull=False).values_list('account_id', flat=True).distinct())
    other_ctl = [a.pk for a in acc.values() if a.control == ctl and a.pk not in docs_acc and POSTED.filter(account_id=a.pk).exists()]
    ctl_ids = [a.pk for a in acc.values() if a.control == ctl and a.pk not in other_ctl]
    if other_ctl:
        print(f'NOTE {key}: control accounts of other apps, left out: ' + ', '.join(acc[x].code + ' ' + acc[x].name for x in other_ctl))
    gl_bal = POSTED.filter(account_id__in=ctl_ids, date__lte=d1).aggregate(d=Sum('debit'), c=Sum('credit'))
    gl_bal = f2((gl_bal['d'] or 0) - (gl_bal['c'] or 0)) * sign
    by_partner = POSTED.filter(account_id__in=ctl_ids, date__lte=d1).values('partner_id').annotate(d=Sum('debit'), c=Sum('credit'))
    sub = {r['partner_id']: f2((r['d'] or 0) - (r['c'] or 0)) * sign for r in by_partner}
    connection.set_schema_to_public()
    tot = ag['totals'].get('total')
    check(f'{key}: total = the {ctl} control account at {D1}', near(tot, gl_bal), (tot, gl_bal))
    check(f'{key}: total = the partners\' balances on the control account', near(tot, sum(sub.values())), (tot, round(sum(sub.values()), 2)))
    docs_total = f2(sum(open_docs.values()))
    oa = ag['totals'].get('on account') or 0
    check(f'{key}: total less "on account" = the documents still open on {D1} (balance_on)', near(f2(tot) - f2(oa), docs_total, 0.05),
          (tot, oa, docs_total))
    buckets = [k for k in ag['totals'] if k not in ('total',)]
    check(f'{key}: buckets add up to the total', near(sum(ag['totals'][k] or 0 for k in buckets), tot), ag['totals'])

# ---------------------------------------------------------------- 6. stock: quantity and value from the moves; value = the inventory accounts
inv = rep('inv-valuation')
if inv:
    connection.set_schema(S)
    from ZeoInventory.models import StockMove, StockValue
    q = defaultdict(Decimal)
    for r in StockMove.objects.filter(date__lte=d1, owner__isnull=True).values('product_id', 'warehouse_id').annotate(s=Sum('qty')):
        q[(r['product_id'], r['warehouse_id'])] += r['s'] or 0
    v = StockValue.objects.filter(valuation_date__lte=d1, in_stock=True).aggregate(s=Sum('amount'))['s'] or 0
    inv_ids = [a.pk for a in acc.values() if a.group == 'inventory']
    gli = POSTED.filter(account_id__in=inv_ids, date__lte=d1).aggregate(d=Sum('debit'), c=Sum('credit'))
    gli = f2((gli['d'] or 0) - (gli['c'] or 0))
    connection.set_schema_to_public()
    tq = f2(sum(x for x in q.values() if x))
    check('Stock on hand: quantity = the stock moves to the date', near(inv['totals'].get('qty'), tq, 0.01), (inv['totals'], tq))
    check('Stock on hand: value = the stock valuation layers to the date', near(inv['totals'].get('value'), v, 0.05), (inv['totals'], f2(v)))
    check('Stock on hand: value = the inventory accounts in the books', near(inv['totals'].get('value'), gli, 0.05), (inv['totals'], gli))

# ---------------------------------------------------------------- 7. VAT return boxes = the tax lines of the period
vat = rep('gl-vat201')
if vat:
    connection.set_schema(S)
    boxes = defaultdict(lambda: [Decimal(0), Decimal(0)])
    # a taxed line carries its taxable amount (tax_base); the VAT line of it has the box and no taxable amount
    for l in POSTED.filter(date__gte=d0, date__lte=d1).exclude(vat_box='').values('vat_box', 'debit', 'credit', 'tax_base'):
        amt = (l['credit'] or 0) - (l['debit'] or 0)
        if l['tax_base'] is None:
            boxes[l['vat_box']][1] += amt
        else:
            boxes[l['vat_box']][0] += amt
    connection.set_schema_to_public()
    rows = {r['box']: r for r in vat['rows']}
    bad = []
    for b, (base, tax) in boxes.items():
        r = rows.get(b)
        if r is None:
            bad.append((b, 'not on the return', f2(base), f2(tax))); continue
        sg = 1 if (b.startswith('1') or b in ('2', '3', '4', '5', '6', '7')) else -1
        if not near(abs(r.get('amount') or 0), abs(base), 0.05) or not near(abs(r.get('vat') or 0), abs(tax), 0.05):
            bad.append((b, 'report', r.get('amount'), r.get('vat'), 'lines', f2(base), f2(tax)))
    for b, r in rows.items():
        if b not in boxes and (r.get('vat') or r.get('amount')) and b[:1].isdigit() and len(b) <= 3 and b not in ('8', '11', '12', '13', '14'):
            bad.append((b, 'on the return without lines', r.get('amount'), r.get('vat')))
    check('VAT 201: each box (amount and VAT) = the lines of the period with that box', not bad, (bad[:8], {k: (f2(v[0]), f2(v[1])) for k, v in boxes.items()}))

# ---------------------------------------------------------------- 8. payroll register = the payslips of the period
pr = rep('payroll-register')
if pr:
    connection.set_schema(S)
    from PayrollManagement.models import Payslip
    ps = Payslip.objects.filter(payroll_run__year__gte=d0.year, payroll_run__year__lte=d1.year)
    ps = [p for p in ps.select_related('payroll_run') if d0 <= dt.date(p.payroll_run.year, int(p.payroll_run.month), 1) <= d1]
    g = f2(sum(p.gross_salary or 0 for p in ps)); n = f2(sum(p.net_salary or 0 for p in ps))
    connection.set_schema_to_public()
    t = pr['totals']
    check(f'Payroll register: gross = the payslips ({len(ps)})', near(t.get('gross'), g, 0.05), (t.get('gross'), g))
    check('Payroll register: net = the payslips', near(t.get('net'), n, 0.05), (t.get('net'), n))

# ---------------------------------------------------------------- 9. leave balance = the leave ledger
lb = rep('leave-balance')
if lb:
    connection.set_schema(S)
    from LeavePolicy.models import LeaveLedger
    from django.utils import timezone
    led = defaultdict(float)
    for l in LeaveLedger.objects.values('employee_id', 'leave_type_id').annotate(s=Sum('days')):
        led[(l['employee_id'], l['leave_type_id'])] = round(l['s'] or 0, 2)
    connection.set_schema_to_public()
    connection.set_schema(S)
    from calendars.models import leave_type
    tname = dict(leave_type.objects.values_list('id', 'name'))
    connection.set_schema_to_public()
    bad, seen = [], set()
    led_n = defaultdict(float)
    for (e, t), v in led.items():
        led_n[(e, tname.get(t))] += v
    for r in lb['rows']:
        names = [x.strip() for x in str(r.get('type') or '').split(',')]
        mine = round(sum(led_n.get((r.get('_emp'), n), 0) for n in names), 2)
        for n in names:
            seen.add((r.get('_emp'), n))
        if not near(r.get('balance'), mine, 0.05):
            bad.append((r.get('employee'), r.get('type'), r.get('balance'), mine))
    missing = [(e, n, v) for (e, n), v in led_n.items() if (e, n) not in seen and abs(v) > 0.001]
    check(f'Leave balance: each employee and leave type = the leave ledger ({len(lb["rows"])} rows)', not bad, bad[:8])
    check('Leave balance: every leave balance in the ledger is on the report', not missing, missing[:8])

# ---------------------------------------------------------------- 10. headcount = the active employees
hc = rep('headcount')
if hc:
    connection.set_schema(S)
    from EmpManagement.models import emp_master
    act = emp_master.objects.filter(is_active=True).count()
    connection.set_schema_to_public()
    check('Headcount: active = the active employees', hc['totals'].get('active') == act, (hc['totals'].get('active'), act))

# ---------------------------------------------------------------- 11. the same figure in every report that shows it
def tot(key, col, extra=''):
    b = rep(key, extra)
    return None if not b else (b.get('totals') or {}).get(col)


for name, pairs in (
        ('Net sales: by customer = by item = by salesperson = by month = by ship-to',
         [('sal-by-customer', 'net'), ('sal-by-item', 'net'), ('sal-by-salesperson', 'net'), ('sal-by-month', 'net'), ('sal-by-ship-to', 'net')]),
        ('Sales cost: by customer = by item = by month', [('sal-by-customer', 'cost'), ('sal-by-item', 'cost'), ('sal-by-month', 'cost')]),
        ('Purchases (net): by supplier = by item = by branch = by month', [('pur-by-supplier', 'net'), ('pur-by-item', 'net'), ('pur-by-branch', 'net'), ('pur-by-month', 'net')]),
        ('Payroll gross: register = cost = department cost = by department', [('payroll-register', 'gross'), ('payroll-cost', 'gross'), ('department-cost', 'gross'), ('payroll-department', 'gross')]),
        ('Headcount: headcount = employees (active)', [('headcount', 'active')])):
    vals = [(k, c, tot(k, c)) for k, c in pairs]
    got = [v for _k, _c, v in vals if v is not None]
    if len(got) >= 2:
        check(name, max(got) - min(got) <= 0.05, vals)
pl2 = rep('gl-profit-loss')
if pl2:
    connection.set_schema(S)
    try:
        from ZeoSales import services as _SS
        _st = _SS.settings()
        rev_codes = {getattr(_st, 'revenue_account', '') or '4000'}
        cogs_codes = {getattr(_st, 'cogs_account', '') or '5000'}
    except Exception:   # noqa: BLE001
        rev_codes, cogs_codes = {'4000'}, {'5000'}
    connection.set_schema_to_public()
    rev = sum(r.get('amount') or 0 for r in pl2['rows'] if r.get('code') in rev_codes)
    cogs = sum(r.get('amount') or 0 for r in pl2['rows'] if r.get('code') in cogs_codes)
    sn, sc = tot('sal-by-customer', 'net'), tot('sal-by-customer', 'cost')
    connection.set_schema(S)
    from ZeoSales.models import Order as _SO
    _not_inv = _SO.objects.filter(date__gte=d0, date__lte=d1, status__in=('confirmed', 'part_delivered', 'delivered')).exists()
    connection.set_schema_to_public()
    if _not_inv:
        print('NOTE Sales by customer vs the P&L not compared: orders of the period are not invoiced yet (the report counts confirmed orders)')
    elif sn is not None:
        check(f'Sales by customer: net sales = the sales revenue account {rev_codes} of the P&L', near(sn, rev, 0.05), (sn, round(rev, 2)))
        check(f'Sales by customer: cost = the cost of goods sold account {cogs_codes} of the P&L', near(sc, cogs, 0.05), (sc, round(cogs, 2)))

# ---------------------------------------------------------------- 12. HR reports: departments, designations, categories, documents, assets, leave
connection.set_schema(S)
from EmpManagement.models import emp_master as _E, Emp_Documents as _ED
from OrganisationManager.models import Asset as _A, AssetAllocation as _AA, dept_master as _DM, desgntn_master as _DS, ctgry_master as _CT
from calendars.models import employee_leave_request as _LR, emp_leave_balance as _LB
_act = _E.objects.filter(is_active=True)
_want = {'departments': (_DM, 'dept_name', 'emp_dept_id'), 'designations': (_DS, 'desgntn_job_title', 'emp_desgntn_id'),
         'categories': (_CT, 'ctgry_title', 'emp_ctgry_id')}
_counts = {k: {getattr(o, nf): _act.filter(**{ef: o.pk}).count() for o in m.objects.all()} for k, (m, nf, ef) in _want.items()}
_docs, _assets = _ED.objects.count(), _A.objects.count()
_alloc = _AA.objects.filter(assigned_date__lte=d1).count()
_lv = _LR.objects.filter(start_date__lte=d1, end_date__gte=d0).count()
connection.set_schema_to_public()
for k in _want:
    r_ = rep(k)
    if r_ is None:
        check(f'{k} runs', False, 'no answer'); continue
    got = {x['name']: x['employees'] for x in r_['rows']}
    bad = {n: (got.get(n), v) for n, v in _counts[k].items() if got.get(n) != v}
    check(f'{k.capitalize()}: employees of each = the active employees in it ({len(got)})', not bad, bad)
    check(f'{k.capitalize()}: total = the active employees with one', r_['totals'].get('employees') == sum(_counts[k].values()),
          (r_['totals'].get('employees'), sum(_counts[k].values())))
for k, want, what in (('documents', _docs, 'employee documents'), ('assets', _assets, 'assets'), ('leave', _lv, 'leave requests of the period')):
    r_ = rep(k)
    check(f'{k.capitalize()}: rows = the {what}', r_ is not None and r_['count'] == want, (r_ and r_['count'], want))
r_ = rep('asset-transactions')
check('Asset transactions: rows = the asset allocations to the date', r_ is not None and r_['count'] == _alloc, (r_ and r_['count'], _alloc))

print(f"\n{sum(1 for r in RES if r['ok'])} / {len(RES)} checks passed")
if os.environ.get('OUT'):
    json.dump(RES, open(os.environ['OUT'], 'w'), indent=1)
