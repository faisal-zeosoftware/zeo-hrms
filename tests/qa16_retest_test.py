"""v1.106.15 QA retest – regression tests for the bugs found when 1.106.15 was tested (QA16R-01 … QA16R-03).

Run on a TEST company (never a live one; everything is rolled back):
    ZEO_TEST_SCHEMA=<schema> python manage.py shell < tests/qa16_retest_test.py
Needs `pip install time-machine` (moves the clock to the year end).

QA16R-01  Enterprise: POS, Garage and Job Costing could not be put in a licence (the issuer listed 13 apps), and since 1.106.15 an app
          the licence does not name is closed – every Enterprise server lost them. Licences issued before 1.106.15 keep them open.
QA16R-02  Documents is free (ZEO Cloud FREE_APPS) but was closed for a Cloud account without a Documents row and on every Enterprise server.
QA16R-03  Numbering by financial year took the year of the server's UTC day, not of the document's date or the company's day.
"""
import datetime as dt
import os
from types import SimpleNamespace as NS
from unittest import mock

from django.core.cache import cache
from django.db import connection, transaction
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or os.environ.get('SCHEMA') or 'qa1'
R = []


def check(ref, name, ok, detail=''):
    R.append((ref, name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


rf = RequestFactory()
ok = lambda r: HttpResponse('ok')   # noqa: E731


def code(resp):
    return getattr(resp, 'status_code', None)


# ---------------------------------------------------------------- QA16R-01 / 02 Enterprise
from ZeoLicence import licence as L, middleware as LM, views as LV  # noqa: E402

for a in ('pos', 'garage', 'jobcosting'):
    check('QA16R-01', f'the licence issuer can licence {a}', a in LV.APPS)
st = {'edition': 'enterprise', 'status': 'valid', 'read_only': False, 'message': '', 'days_left': 300}
every = {'apps': list(LV.APPS), 'apps_known': list(LV.APPS), 'features': [], 'limits': {}}
old = {'apps': ['hrms', 'payroll', 'sales', 'inventory', 'accounting'], 'features': [], 'limits': {}}        # issued before 1.106.15
new = {'apps': ['hrms', 'sales'], 'apps_known': list(LV.APPS), 'features': [], 'limits': {}}                 # a new licence without POS
for ref, lic, path, want, name in [
        ('QA16R-01', every, '/zeo-pos/api/sessions/', 200, 'licence with every app: POS opens'),
        ('QA16R-01', every, '/zeo-garage/api/jobs/', 200, 'licence with every app: Garage opens'),
        ('QA16R-01', every, '/zeo-job-costing/api/jobs/', 200, 'licence with every app: Job Costing opens'),
        ('QA16R-01', old, '/zeo-pos/api/sessions/', 200, 'licence issued before 1.106.15: POS stays open'),
        ('QA16R-01', old, '/zeo-manufacturing/api/orders/', 423, 'licence issued before 1.106.15: an app it does not name stays closed'),
        ('QA16R-01', new, '/zeo-pos/api/sessions/', 423, 'new licence without POS: POS closed'),
        ('QA16R-02', new, '/zeo-apps/dms/inbox/', 200, 'Enterprise: Documents comes with every licence'),
        ('QA16R-02', old, '/zeo-apps/dms/inbox/', 200, 'Enterprise, old licence: Documents opens')]:
    with override_settings(ZEO_EDITION='enterprise'), mock.patch.object(L, 'current', return_value=dict(st, licence=lic)):
        got = code(LM.LicenceMiddleware(ok)(rf.get(path)))
    check(ref, f'{name} (GET {path} → {want})', got == want, got)

# ---------------------------------------------------------------- QA16R-02 ZEO Cloud
import ZeoCloud.approvals as AP  # noqa: E402
from ZeoCloud import middleware as CM, services as CS  # noqa: E402

acc = NS(pk=987654321, apps=NS(filter=lambda **k: NS(first=lambda: None)), state='active')   # an account without licence rows
link = NS(account=acc, moving=False, db_alias='', company=NS(name='QA'))
old_schema = getattr(connection, 'schema_name', 'public')
connection.schema_name = 'qa_retest_licence'
for a in ('documents', 'pos'):
    cache.delete(f'zeo:cloud:lic:{acc.pk}:{a}')
P = [mock.patch.object(CS, 'cloud_on', return_value=True), mock.patch.object(CS, 'link_of_schema', return_value=link),
     mock.patch.object(CS, 'status_of', return_value={'blocked': False, 'read_only': False}),
     mock.patch.object(CS, 'is_platform_admin', return_value=True), mock.patch.object(CM, '_user', return_value=None),
     mock.patch.object(AP, 'test_copy', return_value=None)]
for p in P:
    p.start()
try:
    got = code(CM.CloudMiddleware(ok)(rf.get('/zeo-apps/dms/inbox/')))
    check('QA16R-02', 'Cloud account without a Documents row: Documents opens (200)', got == 200, got)
    got = code(CM.CloudMiddleware(ok)(rf.get('/zeo-pos/api/sessions/')))
    check('QA16R-02', 'Cloud account without a POS row: POS still closed (423)', got == 423, got)
finally:
    for p in P:
        p.stop()
    connection.schema_name = old_schema


# ---------------------------------------------------------------- QA16R-03 numbering by financial year
class Rollback(Exception):
    pass


try:
    import time_machine
except ImportError:
    time_machine = None
if time_machine is None:
    R.append(('QA16R-03', 'numbering by financial year', 'BLOCKED', 'pip install time-machine'))
else:
    with schema_context(SCHEMA):
        from ZeoApps import yearly
        from ZeoMasters.models import Partner
        from ZeoPurchase import services as PS
        from ZeoPurchase.models import Order as PO, OrderLine as PL
        from ZeoSales import services as SS
        from ZeoSales.models import Order as SO, OrderLine as SL
        from ZeoLedger.models import LedgerSettings
        from zeo import tz
        try:
            with transaction.atomic():
                yearly.set_on(True)
                LedgerSettings.objects.update(fy_start_month=1, fy_start_day=1)
                c = Partner.objects.create(name='QA retest partner', kind='company')
                zone = tz.current_zone_name()
                # 1 January 01:30 in the company's zone, when that is still 31 December in UTC (zones east of UTC)
                local = dt.datetime(2027, 1, 1, 1, 30, tzinfo=tz.zone(zone))
                with time_machine.travel(local.astimezone(dt.timezone.utc), tick=False):
                    o = SO.objects.create(partner=c, date=tz.today())
                    SL.objects.create(order=o, description='Service', qty=1, price=100)
                    SS.confirm(o)
                    o.refresh_from_db()
                check('QA16R-03', f'order made 01:30 on 1 Jan 2027 ({zone}) is numbered in 2027', '-2027-' in (o.number or ''), o.number)
                o2 = SO.objects.create(partner=c, date=dt.date(2026, 12, 28))
                SL.objects.create(order=o2, description='Service', qty=1, price=100)
                with time_machine.travel(dt.datetime(2027, 1, 3, 8, 0, tzinfo=dt.timezone.utc), tick=False):
                    SS.confirm(o2)
                    o2.refresh_from_db()
                check('QA16R-03', 'order dated 28 Dec 2026, confirmed 3 Jan 2027: numbered in 2026 (its date)', '-2026-' in (o2.number or ''), o2.number)
                p = PO.objects.create(supplier=c, date=dt.date(2026, 12, 30))
                PL.objects.create(order=p, description='Service', qty=1, price=100)
                with time_machine.travel(dt.datetime(2027, 1, 2, 8, 0, tzinfo=dt.timezone.utc), tick=False):
                    PS.submit(p)
                    p.refresh_from_db()
                check('QA16R-03', 'purchase order dated 30 Dec 2026, submitted 2 Jan 2027: numbered in 2026', '-2026-' in (p.number or ''), p.number)
                check('QA16R-03', 'a date that cannot be read falls back to the company day', yearly.year_of('not a date') == tz.today().year)
                raise Rollback()
        except Rollback:
            pass
        except Exception as e:
            import traceback
            R.append(('QA16R-03', 'numbering scenario', 'FAIL', traceback.format_exc()[-300:]))

# ---------------------------------------------------------------- QA16R-06 queue under load (QA 15 retest)
from django.conf import settings as _dj  # noqa: E402
from ZeoAdmin import health as _H  # noqa: E402
from zeo.celery import app as _capp  # noqa: E402

_route = _capp.amqp.router.route({}, 'PayrollManagement.tasks.send_payslip_email_task', args=(1, 'x'), kwargs={})
check('QA16R-06', 'payslip e-mails go to the queue "bulk"', (_route.get('queue').name if hasattr(_route.get('queue'), 'name') else _route.get('queue')) == 'bulk', _route.get('queue'))
_route = _capp.amqp.router.route({}, 'ZeoAdmin.tasks.heartbeat', args=(), kwargs={})
check('QA16R-06', 'scheduled jobs stay on the queue "celery"', (_route.get('queue').name if hasattr(_route.get('queue'), 'name') else _route.get('queue')) == 'celery', _route.get('queue'))
check('QA16R-06', 'a worker started without -Q reads both queues', {q.name for q in _capp.amqp.queues.values()} >= {'celery', 'bulk'},
      sorted(q.name for q in _capp.amqp.queues.values()))
check('QA16R-06', 'one task at a time per worker process (prefetch 1)', _capp.conf.worker_prefetch_multiplier == 1, _capp.conf.worker_prefetch_multiplier)
_ping = mock.patch.object(_capp.control, 'inspect', return_value=NS(ping=lambda: {'celery@qa': {'ok': 'pong'}}))
with _ping, override_settings(CELERY_TASK_ALWAYS_EAGER=False):
    for n, want in [(5, 'ok'), (getattr(_dj, 'ZEO_QUEUE_WARN', 100) + 1, 'warn'), (getattr(_dj, 'ZEO_QUEUE_BAD', 500) + 1, 'bad')]:
        with mock.patch.object(_H, 'queue_lengths', return_value={'celery': n, 'bulk': 3000}, create=True):
            got = _H.check_celery()['state']
        check('QA16R-06', f'System health: {n} scheduled jobs waiting → {want}', got == want, got)

# ---------------------------------------------------------------- QA16R-07 one-click unsubscribe headers
from django.core.mail import EmailMultiAlternatives  # noqa: E402

_sent = {}


def _fake_send(self, fail_silently=False):
    _sent['m'] = self.message()
    return 1


with schema_context(SCHEMA), mock.patch.object(EmailMultiAlternatives, 'send', _fake_send):
    from ZeoCRM import marketing as _MK
    import inspect as _insp
    try:
        _MK.send_email(['someone@example.com'], 'QA', 'Hello', '<p>Hello</p>', unsubscribe_url='https://zeo.example/zeo-crm/api/m/u/t/')
        _m = _sent.get('m')
        check('QA16R-07', 'campaign e-mail has List-Unsubscribe', bool(_m) and _m['List-Unsubscribe'] == '<https://zeo.example/zeo-crm/api/m/u/t/>',
              _m and _m['List-Unsubscribe'])
        check('QA16R-07', 'campaign e-mail has List-Unsubscribe-Post (one click)', bool(_m) and _m['List-Unsubscribe-Post'] == 'List-Unsubscribe=One-Click',
              _m and _m['List-Unsubscribe-Post'])
    except TypeError as e:
        check('QA16R-07', 'send_email takes the unsubscribe address', False, e)
    check('QA16R-07', 'campaign sending passes the unsubscribe address', 'unsubscribe_url=unsub' in _insp.getsource(_MK.process))

# ---------------------------------------------------------------- QA16R-08 unsubscribe whatever the licence
connection.schema_name = 'qa_retest_unsub'
_link = NS(account=NS(pk=55555, state='active'), moving=False, db_alias='', company=NS(name='QA'))
for _st in ('expired', 'none'):
    cache.delete(f'zeo:cloud:lic:55555:crm')
    P = [mock.patch.object(CS, 'cloud_on', return_value=True), mock.patch.object(CS, 'link_of_schema', return_value=_link),
         mock.patch.object(CS, 'status_of', return_value={'blocked': False, 'read_only': False}),
         mock.patch.object(CS, 'app_licence_state', return_value=_st), mock.patch.object(CS, 'is_platform_admin', return_value=True),
         mock.patch.object(CM, '_user', return_value=None), mock.patch.object(AP, 'test_copy', return_value=None)]
    for p in P:
        p.start()
    try:
        got = code(CM.CloudMiddleware(ok)(rf.post('/zeo-crm/api/m/u/abc/')))
        check('QA16R-08', f'Cloud, CRM licence {_st}: one-click unsubscribe (POST) works', got == 200, got)
        got = code(CM.CloudMiddleware(ok)(rf.post('/zeo-crm/api/leads/')))
        check('QA16R-08', f'Cloud, CRM licence {_st}: other CRM changes still refused', got == 423, got)
    finally:
        for p in P:
            p.stop()
connection.schema_name = old_schema
_ent = dict(st, licence={'apps': ['hrms'], 'apps_known': list(LV.APPS), 'features': [], 'limits': {}})
with override_settings(ZEO_EDITION='enterprise'), mock.patch.object(L, 'current', return_value=_ent):
    got = code(LM.LicenceMiddleware(ok)(rf.post('/zeo-crm/api/m/u/abc/')))
    check('QA16R-08', 'Enterprise, licence without CRM: unsubscribe works', got == 200, got)
    got = code(LM.LicenceMiddleware(ok)(rf.get('/zeo-crm/api/leads/')))
    check('QA16R-08', 'Enterprise, licence without CRM: CRM screens still closed', got == 423, got)

for r in R:
    print(' | '.join(r))
n_fail = sum(1 for r in R if r[2] == 'FAIL')
n_block = sum(1 for r in R if r[2] == 'BLOCKED')
print(f'{len(R) - n_fail - n_block} passed, {n_fail} failed, {n_block} blocked of {len(R)}')
