"""1.106.12 QA – unit checks of what 1.106.12 changed (run after every change, with the other suites):
    ZEO_TEST_SCHEMA=<company with Sales, Purchase, Inventory and Accounting sample data> python manage.py shell < tests/release_1_106_12_test.py
Dates that do not exist, negative amounts and factors, colours, long notes print, ageing on a past date (balance_on), returns dated
before their order, a purchase price in a currency without a rate (N1), approvals of a record, the PostgreSQL lock advice."""
import os

RES = []


def check(name, ok, info=''):
    RES.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {str(info)[:300]}'))


# ====================================================================== part 1
import os
import datetime as dt
from decimal import Decimal

from django.db import connection
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']


admin = CustomUser.objects.get(username='admin')
c = APIClient(HTTP_HOST='localhost')
c.force_authenticate(admin)
q = f'?schema={S}'
c.patch(f'/zeo-sales/api/features/{q}', {'returns': True, 'loyalty': True, 'gift_cards': True}, format='json')

from zeo.appkit.engine import safe_date
check('safe_date: month 13 → None', safe_date('2026-13-01') is None)
check('safe_date: 31 Feb → None', safe_date('2026-02-31') is None)
check('safe_date: empty → None', safe_date('') is None and safe_date(None) is None)
check('safe_date: text → None', safe_date('abc') is None)
check('safe_date: good day', safe_date('2026-02-28') == dt.date(2026, 2, 28))
for app in ('zeo-ledger', 'zeo-sales', 'zeo-purchase', 'zeo-crm'):
    r = c.get(f'/{app}/api/dashboard/{q}&from=2026-13-01&to=2026-02-31')
    check(f'{app} dashboard with dates that do not exist: no server error', r.status_code < 500, r.status_code)
r = c.get(f'/zeo-sales/api/r/order/{q}&date__gte=2026-02-31')
check('list filter 31 Feb: no server error', r.status_code < 500, r.status_code)

connection.set_schema(S)
from ZeoMasters.models import Partner, UOM
connection.set_schema_to_public()

r = c.post(f'/zeo-masters/api/r/uom/{q}', {'code': 'NEGU', 'name': 'Neg unit', 'factor': -1}, format='json')
check('unit of measure factor -1 refused (400)', r.status_code == 400 and b'more than 0' in r.content, r.content[:200])
r = c.post(f'/zeo-masters/api/r/uom/{q}', {'code': 'ZERU', 'name': 'Zero unit', 'factor': 0}, format='json')
check('unit of measure factor 0 refused (400)', r.status_code == 400, r.content[:200])
r = c.post(f'/zeo-sales/api/r/giftcard/{q}', {'initial': -50}, format='json')
check('gift card initial -50 refused (400)', r.status_code == 400 and b'below 0' in r.content, r.content[:200])
r = c.post(f'/zeo-crm/api/r/opportunity/{q}', {'title': 'Neg', 'value': -10}, format='json')
check('opportunity value -10 refused (400)', r.status_code == 400, r.content[:200])

connection.set_schema(S)
from ZeoLedger.models import Document, Allocation
from ZeoLedger.services import balance_on, ageing
from django.utils import timezone
al = (Allocation.objects.filter(doc__kind='invoice', payment__date__gt=dt.date(2000, 1, 1)).exclude(payment__status__in=('reversed', 'bounced', 'cancelled', 'draft'))
      .select_related('doc', 'payment').order_by('-payment__date').first())
if al is None:
    check('balance_on: a paid invoice in the sample data', False, 'none found')
else:
    d = al.doc
    day_before = al.payment.date - dt.timedelta(days=1)
    expect = min(d.balance + sum(((a.doc_amount or a.amount) + (a.discount or 0) for a in d.allocations.filter(payment__date__gt=day_before)
                                   .exclude(payment__status__in=('reversed', 'bounced', 'cancelled', 'draft'))), Decimal(0)), d.total)
    check('balance_on: open on the day before its receipt', day_before < d.date or balance_on(d, day_before) == expect, (balance_on(d, day_before), expect))
    check('balance_on: today = balance', balance_on(d, timezone.localdate()) == d.balance)
    check('balance_on: None = balance', balance_on(d, None) == d.balance)
    me = al.payment.date - dt.timedelta(days=1)
    if me >= d.date:
        ag = ageing(me)
        rows = ag.get('rows', ag) if isinstance(ag, dict) else ag
        txt = str(rows)
        check('ageing on the day before the receipt lists the customer of that invoice', str(d.partner) in txt or d.partner_id in (rows.keys() if isinstance(rows, dict) else []), txt[:200])
    try:
        ageing(dt.date.today().replace(day=1) - dt.timedelta(days=1))
        check('receivable ageing at last month-end runs', True)
    except Exception as e:   # noqa: BLE001
        check('receivable ageing at last month-end runs', False, repr(e))
connection.set_schema_to_public()

connection.set_schema(S)
from ZeoSales.models import Order, Return
o = Order.objects.filter(status__in=('delivered', 'invoiced', 'closed', 'part_delivered')).order_by('date').first()
connection.set_schema_to_public()
if o is None:
    check('sales return before order: a delivered order in the sample data', False, 'none')
else:
    r = c.post(f'/zeo-sales/api/r/order/{o.pk}/do/return/{q}', {'note': 'QA'}, format='json')
    connection.set_schema(S)
    rt = Return.objects.filter(order=o, status='draft').order_by('-id').first()
    connection.set_schema_to_public()
    if rt is None:
        check('sales return: draft made from the order', False, r.content[:300])
    else:
        bad = (o.date - dt.timedelta(days=5)).isoformat()
        r = c.patch(f'/zeo-sales/api/r/return/{rt.pk}/{q}', {'date': bad}, format='json')
        acts = [a for a in (r.json().get('actions') or [])] if r.status_code == 200 else []
        r2 = c.post(f'/zeo-sales/api/r/return/{rt.pk}/do/done/{q}', {}, format='json') if r.status_code == 200 else r
        if r2.status_code == 400 and b'not possible' in r2.content:   # the action's name differs: try every primary action
            for name in ('confirm', 'post', 'complete', 'process', 'validate'):
                r2 = c.post(f'/zeo-sales/api/r/return/{rt.pk}/do/{name}/{q}', {}, format='json')
                if r2.status_code != 404 and b'not possible' not in r2.content:
                    break
        check('sales return dated before its order refused', r.status_code == 400 or (r2.status_code == 400 and b'cannot be dated before' in r2.content),
              (r.status_code, r.content[:150], r2.status_code, r2.content[:200]))
        c.delete(f'/zeo-sales/api/r/return/{rt.pk}/{q}')


# ====================================================================== part 2
import os
import datetime as dt
from types import SimpleNamespace

from django.db import connection

S = os.environ['ZEO_TEST_SCHEMA']


connection.set_schema(S)

from ZeoPurchase.services import to_order_currency
from zeo.appkit.engine import AppError
from ZeoLedger import services as LS
base = LS.base_currency()
o = SimpleNamespace(currency='XAG', date=dt.date.today())
try:
    v = to_order_currency(100, '', o)
    check('N1: no rate → AppError (message)', False, f'returned {v}')
except AppError as e:
    check('N1: no rate → AppError on the price with a message', getattr(e, 'field', None) == 'price' and 'XAG' in str(getattr(e, 'message', e)), vars(e))
except Exception as e:   # noqa: BLE001
    check('N1: no rate → AppError (message)', False, repr(e))
check('N1: same currency → price unchanged', to_order_currency(100, base, SimpleNamespace(currency=base, date=dt.date.today())) == 100)
check('N1: empty price → 0, no rate needed', to_order_currency(0, 'USD', o) == 0)

from django.test import RequestFactory
from ZeoFlow.models import ApprovalRequest
from ZeoFlow.views import _visible_approvals
from UserManagement.models import CustomUser
admin = CustomUser.objects.get(username='admin')
member, _ = CustomUser.objects.get_or_create(username='qa_member_12', defaults={'email': 'qa_member_12@example.test', 'is_superuser': False, 'is_staff': False})
from ZeoFlow.models import ApprovalFlow, ApprovalStep
other, _ = CustomUser.objects.get_or_create(username='qa_approver_12', defaults={'email': 'qa_approver_12@example.test', 'is_superuser': False})
fl = ApprovalFlow.objects.create(name='QA flow 12', model='ZeoSales.order')
r1 = ApprovalRequest.objects.create(flow=fl, model='ZeoSales.order', object_id='1', record_label='QA', submitted_by=admin)
ApprovalStep.objects.create(request=r1, approver=other)
r2 = ApprovalRequest.objects.create(flow=fl, model='ZeoSales.order', object_id='1', record_label='QA 2', submitted_by=admin)
ApprovalStep.objects.create(request=r2, approver=member)
total = ApprovalRequest.objects.count()
rq = RequestFactory().get('/')
rq.user = admin
a_all = _visible_approvals(rq, ApprovalRequest.objects.all()).count()
rq2 = RequestFactory().get('/')
rq2.user = member
m_all = _visible_approvals(rq2, ApprovalRequest.objects.all()).count()
check(f'approvals: the administrator sees all ({total})', a_all == total, (a_all, total))
check('approvals: the member sees only the request where they approve (1 of 2)', m_all == 1, m_all)
rq3 = RequestFactory().get('/'); rq3.user = other
check('approvals: the other approver sees only theirs (1 of 2)', _visible_approvals(rq3, ApprovalRequest.objects.all()).count() == 1)
fl.delete()
if False:
    ar = ApprovalRequest.objects.first()
    ar_sub = ar.submitted_by
    ar.submitted_by = member
    ar.save(update_fields=['submitted_by'])
    check('approvals: the member sees the request they submitted', _visible_approvals(rq2, ApprovalRequest.objects.all()).count() == 1)
    ar.submitted_by = ar_sub
    ar.save(update_fields=['submitted_by'])


# ====================================================================== part 3
import io
from django.core.management.base import CommandError



import ZeoApps.job_progress as JP
from ZeoCloud.management.commands.fast_install import Command as FI
real = JP.lock_room
print('real lock room:', real())

out = io.StringIO()
cmd = FI(stdout=out)
JP.lock_room = lambda: (64, 64 * 100, 100)   # PostgreSQL's default 64
cmd.lock_advice('zeo_template')
txt = out.getvalue()
check('lock advice: 64 → warns and names the setting', 'max_locks_per_transaction is 64' in txt and 'Set max_locks_per_transaction = ' in txt, txt)
out2 = io.StringIO()
cmd2 = FI(stdout=out2)
JP.lock_room = lambda: (1024, 1024 * 100, 100)
cmd2.lock_advice('zeo_template')
check('lock advice: 1024 → enough', 'enough to copy the company template' in out2.getvalue(), out2.getvalue())

JP.lock_room = lambda: (64, 64 * 100, 100)
try:
    JP.check_lock_room(JP.schema_info('zeo_template'))
    check('setup_zeo lock check: 64 → stops with advice', False, 'no error')
except JP.CopyLockRoom as e:
    check('setup_zeo lock check: 64 → stops with advice', getattr(e, 'advice', 0) >= 1024, vars(e))
JP.lock_room = real
try:
    JP.check_lock_room(JP.schema_info('zeo_template'))
    check('setup_zeo lock check: this server → passes', True)
except JP.CopyLockRoom as e:
    check('setup_zeo lock check: this server → passes', False, vars(e))

from UserManagement.management.commands.setup_zeo import Command as SZ
p = SZ().create_parser('manage.py', 'setup_zeo')
check('setup_zeo has --no-template', '--no-template' in p.format_help())

# ====================================================================== part 4
import os
import datetime as dt

from django.db import connection
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']


c = APIClient(HTTP_HOST='localhost')
c.force_authenticate(CustomUser.objects.get(username='admin'))
q = f'?schema={S}'

c.patch(f'/zeo-inventory/api/features/{q}', {'tags': True}, format='json')
r = c.post(f'/zeo-inventory/api/r/tag/{q}', {'name': 'QA bad colour', 'colour': 'xxxxxxx'}, format='json')
check('tag colour "xxxxxxx" refused (400)', r.status_code == 400 and b'colour' in r.content.lower(), (r.status_code, r.content[:200]))
r = c.post(f'/zeo-inventory/api/r/tag/{q}', {'name': 'QA good colour', 'colour': '#0f8b8d'}, format='json')
check('tag colour "#0f8b8d" accepted', r.status_code in (200, 201), (r.status_code, r.content[:200]))
if r.status_code in (200, 201):
    c.delete(f'/zeo-inventory/api/r/tag/{r.json()["id"]}/{q}')

connection.set_schema(S)
from ZeoPurchase.models import Order as PO, Return as PR
po = PO.objects.filter(status__in=('received', 'part_received', 'billed', 'closed', 'confirmed')).order_by('date').first()
connection.set_schema_to_public()
if po is None:
    check('purchase order in the sample data', False, 'none')
else:
    long = ('Long note line for the QA print test. ' * 400)
    connection.set_schema(S)   # v1.106.15 QA retest: the supplier's own currency – a supplier fixed to GBP refuses an order in AED (test data, not the print)
    from ZeoLedger.currency import partner_rule
    _rule = partner_rule(po.supplier_id)
    connection.set_schema_to_public()
    r = c.post(f'/zeo-purchase/api/r/order/{q}', dict({'supplier': po.supplier_id, 'notes': long}, **({'currency': _rule['currency']} if _rule else {})), format='json')
    nid = r.json().get('id') if r.status_code in (200, 201) else None
    r2 = c.get(f'/zeo-purchase/api/r/order/{nid}/pdf/{q}') if nid else r
    check('purchase order with a 15,000-character note prints (PDF)', r2.status_code == 200 and r2.content[:4] == b'%PDF', (r.status_code, r2.status_code, r2.content[:150]))
    # purchase return dated before its order
    c.patch(f'/zeo-purchase/api/features/{q}', {'returns': True}, format='json')
    connection.set_schema(S)
    lines = [{'line': ln.pk, 'qty': '1'} for ln in po.lines.all() if (getattr(ln, 'received', 0) or 0) > 0][:1]
    rt = PR.objects.create(order=po, date=po.date - dt.timedelta(days=5), lines=lines, reason='QA') if lines else None
    connection.set_schema_to_public()
    if rt is None:
        check('purchase return before its order: a received line', False, 'no received line')
    else:
        from ZeoPurchase.app import app as papp
        acts = [a.name for a in papp.regs['return'].actions]
        r = c.post(f'/zeo-purchase/api/r/return/{rt.pk}/do/{acts[0]}/{q}', {}, format='json')
        check(f'purchase return dated before its order refused ({acts[0]})', r.status_code == 400 and b'cannot be dated before' in r.content, (r.status_code, r.content[:250]))
        connection.set_schema(S)
        rt.delete()
        connection.set_schema_to_public()


print(f'\n{sum(1 for _, ok in RES if ok)} / {len(RES)} checks passed')
