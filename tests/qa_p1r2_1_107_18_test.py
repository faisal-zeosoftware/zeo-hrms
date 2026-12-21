"""v1.107.18 – round 2 of the Priority 1 retest (on 1.107.17): a line keeps no amount below 0. Every call runs in a transaction
that is rolled back, so the company is left as it was.
Run: ZEO_TEST_SCHEMA=<a company with journal entries and goods receipts> python manage.py shell < tests/qa_p1r2_1_107_18_test.py
Optional: ZEO_TEST_USER=<username of an administrator of that company> (default: the first administrator found)"""
import datetime
import json
import os

from django.apps import apps
from django.conf import settings
from django.db import transaction
from django.test import Client
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA', '')
ok = bad = 0


def check(name, cond, extra=''):
    global ok, bad
    if cond:
        ok += 1
        print('  ok  ', name)
    else:
        bad += 1
        print('  FAIL', name, ' –', str(extra)[:400])


class Rollback(Exception):
    pass


import inspect
from ZeoLedger import app as LA
from ZeoInventory import app as IA
check('journal line: a debit or credit below 0 refused at entry', "'Amounts are positive – use the other column.', 'debit'" in inspect.getsource(LA.eline_check))
check('stock line: unit cost and cost amount below 0 refused at entry', "'Unit cost: enter 0 or more.'" in inspect.getsource(IA.line_check))
ar = json.load(open(os.path.join(os.getcwd(), 'i18n', 'packs', 'ar.json'), encoding='utf-8'))['terms']
for t in ('Unit cost: enter 0 or more.', 'Cost amount: enter 0 or more.', 'Amounts are positive – use the other column.'):
    check(f'Arabic: {t}', bool(ar.get(t)))

if not S:
    print('  (set ZEO_TEST_SCHEMA to run the checks on a company)')
else:
    if 'testserver' not in settings.ALLOWED_HOSTS:
        settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ['testserver']
    from rest_framework_simplejwt.tokens import RefreshToken
    from UserManagement.models import CustomUser
    u = os.environ.get('ZEO_TEST_USER')
    if u:
        adm = CustomUser.objects.get(username=u)
    else:
        from ZeoCloud.companyadmin import is_admin
        adm = next((x for x in CustomUser.objects.filter(tenants__schema_name=S, is_active=True).order_by('pk') if is_admin(x.pk, S)), None)
    check('an administrator of the company', adm is not None)
    TOK = 'Bearer ' + str(RefreshToken.for_user(adm).access_token) if adm else ''
    TODAY = datetime.date.today().isoformat()

    def call(method, url, data=None):
        r = getattr(Client(), method)(f'{url}?schema={S}', data=json.dumps(data or {}, default=str), content_type='application/json',
                                      HTTP_AUTHORIZATION=TOK)
        try:
            return r.status_code, json.loads(r.content or b'{}')
        except ValueError:
            return r.status_code, {}

    def rolled(fn):
        out = {}
        try:
            with transaction.atomic():
                out['v'] = fn()
                raise Rollback()
        except Rollback:
            pass
        return out.get('v')

    with schema_context(S):
        EL = apps.get_model('ZeoLedger', 'EntryLine'); E = apps.get_model('ZeoLedger', 'Entry')
        src = next((e for e in E.objects.order_by('-pk')[:60] if EL.objects.filter(entry=e).count() >= 2), None)
        if src is not None:
            acc = EL.objects.filter(entry=src).values_list('account_id', flat=True).first()
            def jl(d, c):
                st, h = call('post', '/zeo-ledger/api/r/entry/', {'journal': src.journal_id, 'date': TODAY, 'narration': 'QA 1.107.18'})
                return st, call('post', '/zeo-ledger/api/r/eline/', {'entry': h.get('id'), 'account': acc, 'debit': d, 'credit': c})[0]
            for d, c, want, name in (('100', '0', 201, 'debit 100 saved'), ('-100', '0', 400, 'debit −100 refused'),
                                     ('0', '-100', 400, 'credit −100 refused'), ('0', '100', 201, 'credit 100 saved')):
                v = rolled(lambda: jl(d, c))
                check(f'journal line: {name}', v and v[0] == 201 and v[1] == want, v)
        SD = apps.get_model('ZeoInventory', 'StockDoc'); SL = apps.get_model('ZeoInventory', 'StockDocLine')
        rec = next((x for x in SD.objects.filter(kind='receipt').order_by('-pk')[:60] if SL.objects.filter(doc=x).exists()), None)
        if rec is not None:
            ln = SL.objects.filter(doc=rec).first()
            def sl(cost):
                st, h = call('post', '/zeo-inventory/api/r/doc/', {'operation': rec.operation_id, 'kind': 'receipt', 'date': TODAY,
                                                                     'warehouse': rec.warehouse_id, 'partner': rec.partner_id})
                return st, call('post', '/zeo-inventory/api/r/line/', {'doc': h.get('id'), 'product': ln.product_id, 'qty': '1', 'unit_cost': cost})[0]
            for cost, want, name in (('5', 201, 'unit cost 5 saved'), ('-5', 400, 'unit cost −5 refused')):
                v = rolled(lambda: sl(cost))
                check(f'goods receipt line: {name}', v and v[0] == 201 and v[1] == want, v)
print(f'qa_p1r2_1_107_18: {ok} ok, {bad} FAIL')
