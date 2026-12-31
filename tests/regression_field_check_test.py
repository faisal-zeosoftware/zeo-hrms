"""v1.106.12 – regression tests of the bugs fixed by the whole-system field checks (1.106.8, 1.106.10) and QA 15 (1.106.12).

    ZEO_TEST_SCHEMA=<company schema> python manage.py shell < tests/regression_field_check_test.py

Rule (QA 15): every bug gets a test before it is closed. Each check names its bug reference. The test runs in one transaction and
rolls everything back – never run it on a live company's data all the same (use a copy or a test company).
Needs: HR with at least one employee, Accounting (ZeoLedger), Projects, Garage and Masters active (all apps on is simplest).
"""
import json
import logging
import os
import time
import traceback
from datetime import date, timedelta
from types import SimpleNamespace

from django.db import connection, transaction
from django_tenants.utils import schema_context
from rest_framework.test import APIRequestFactory, force_authenticate

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or 'zttest'
RESULTS = []


def check(ref, name, cond, detail=''):
    RESULTS.append((ref, name, 'Passed' if cond else 'Failed', detail))
    print(('PASS ' if cond else 'FAIL ') + f'{ref} {name}' + ('' if cond else f'  – {str(detail)[:400]}'), flush=True)


def blocked(ref, name, why):
    RESULTS.append((ref, name, 'Blocked', why))
    print(f'BLOCKED {ref} {name} – {why}', flush=True)


def run():
    from django.contrib.auth import get_user_model
    from django.test import Client
    from django.urls import resolve
    from zeo.appkit import views as V
    from zeo.appkit.engine import REGISTRY

    U = get_user_model()
    user = U.objects.filter(is_superuser=True).order_by('id').first()
    rf = APIRequestFactory()

    def api(method, path, data=None):
        m = resolve(path)
        req = getattr(rf, method)(path, data, format='json') if method != 'get' else rf.get(path)
        force_authenticate(req, user=user)
        sid = transaction.savepoint()
        try:
            r = m.func(req, **m.kwargs)
            if hasattr(r, 'render'):
                r.render()
            transaction.savepoint_commit(sid)
            return r.status_code, (json.loads(r.content or b'{}') if r.content[:1] in (b'{', b'[') else {})
        except Exception as e:   # noqa: BLE001
            transaction.savepoint_rollback(sid)
            return 'ERR', traceback.format_exc()[-600:]

    def kit(slug):
        return next((a for a in REGISTRY.values() if a.slug == slug), None)

    def kcall(app, view, method='get', data=None, **kw):
        req = rf.get('/') if method == 'get' else getattr(rf, method)('/', data or {}, format='json')
        force_authenticate(req, user=user)
        sid = transaction.savepoint()
        try:
            r = view.as_view(app=app)(req, **kw)
            r.render()
            transaction.savepoint_commit(sid)
            return r.status_code, json.loads(r.content or b'{}')
        except Exception:   # noqa: BLE001
            transaction.savepoint_rollback(sid)
            return 'ERR', traceback.format_exc()[-600:]

    from EmpManagement.models import emp_master
    emp = emp_master.objects.order_by('pk').first()

    # ------------------------------------------------------------------ 1.106.8
    if emp:
        for ref, path, ok in (('FC8-10', f'/employee/api/Employee/{emp.pk}/emp_family/999999/', (404,)),
                              ('FC8-10', f'/employee/api/Employee/{emp.pk}/emp_bank_details/999999/', (404,)),
                              ('FC8-11', f'/employee/api/Employee/{emp.pk}/emp_projects/', (200,)),
                              ('FC8-08', f'/employee/api/Employee/{emp.pk}/emp_resignation/', (200, 404)),
                              ('FC8-09', f'/employee/api/Employee/{emp.pk}/lateinearlyout_requests/', (200, 404))):
            try:
                st, b = api('get', path)
            except Exception as e:   # noqa: BLE001
                st, b = 'ERR', str(e)
            check(ref, f'GET {path} answers {ok}, not a server error', st in ok, (st, str(b)[:200]))
    else:
        blocked('FC8-08..11', 'employee screens', 'no employee in the company')

    from OrganisationManager.models import brnch_mstr
    br = brnch_mstr.objects.order_by('pk').first()
    if br:
        st, b = api('get', f'/organisation/api/Branch/{br.pk}/departments/')
        check('FC8-07', 'Branch › Departments answers 200', st == 200, (st, str(b)[:200]))

    # FC8-01 a folder inside itself
    try:
        from OrganisationManager.models import Folder
        from OrganisationManager.serializer import FolderSerializer
        f = Folder.objects.create(name='QA regression folder')
        s = FolderSerializer(instance=f, data={'parent': f.pk}, partial=True, context={'request': None})
        check('FC8-01', 'a folder cannot be its own parent', not s.is_valid(), s.errors if hasattr(s, 'errors') else '')
        Folder.objects.filter(pk=f.pk).update(parent=f)
        f.refresh_from_db()
        t0 = time.time()
        p = f.path
        check('FC8-01', 'a folder loop does not hang (path)', time.time() - t0 < 2 and p, p)
        Folder.objects.filter(pk=f.pk).delete()
    except Exception:   # noqa: BLE001
        check('FC8-01', 'folder checks ran', False, traceback.format_exc()[-400:])

    # FC8-06 delete a user
    try:
        from UserManagement.models import company
        nu = U.objects.create_user(email='qa.regression.user@example.com', password='Qa!x12345678', username='qa_regression_user') \
            if 'username' in [f.name for f in U._meta.fields] else U.objects.create_user(email='qa.regression.user@example.com', password='Qa!x12345678')
        c = company.objects.filter(schema_name=SCHEMA).first()
        if c is not None:
            nu.tenants.add(c)
        paths = [p for p in ('/users/api/user/%d/' % nu.pk,)]
        st, b = api('delete', paths[0])
        check('FC8-06', 'Settings › Users › Delete answers 204/200, not a server error', st in (200, 204), (st, str(b)[:200]))
    except Exception:   # noqa: BLE001
        check('FC8-06', 'user delete ran', False, traceback.format_exc()[-400:])

    # FC8-12 periods are not made from the screen
    led = kit('zeo-ledger')
    if led:
        check('FC8-12', 'Accounting › Periods offers no "New"', led.regs['period'].create == 'none')
        # FC8-14 currency code
        from ZeoLedger import currency as CUR
        from ZeoLedger.models import Document as Doc
        d = Doc.objects.filter(status='draft').order_by('pk').first()
        if d is not None:
            try:
                CUR.change_currency(d, 'NOT-A-CODE')
                check('FC8-14', 'Change the currency refuses a long text', False, 'accepted')
            except Exception as e:   # noqa: BLE001
                check('FC8-14', 'Change the currency refuses a long text with a message', 'letter' in str(e) or 'code' in str(e), str(e))
        else:
            blocked('FC8-14', 'change the currency', 'no draft invoice or bill in the company')

    # FC8-15 industry suggestion
    from ZeoApps.services import KEYS, industries_of
    bad = [k for k in KEYS if industries_of(k)[0] and industries_of(k)[1] not in dict(industries_of(k)[0])]
    check('FC8-15', 'every app suggests one of its own industries', not bad, bad)

    # FC8-16 partner checks answer 400
    ms = kit('zeo-masters')
    if ms:
        st, b = kcall(ms, V.RegisterListView, 'post', {'kind': 'individual', 'name': ''}, kind='partner')
        check('FC8-16', 'Partner without a name answers 400 (not 403)', st == 400, (st, b))

    # FC8-02 garage job card with a comeback job that is not delivered
    gar = kit('zeo-garage')
    if gar:
        from ZeoGarage.models import Job
        j = Job.objects.filter(delivered_at__isnull=True).order_by('pk').first()
        j2 = Job.objects.exclude(pk=getattr(j, 'pk', None)).order_by('pk').first()
        if j and j2:
            Job.objects.filter(pk=j2.pk).update(comeback_of=j)
            st, b = kcall(gar, V.RegisterDetailView, kind='job', pk=j2.pk)
            check('FC8-02', 'a job card with an undelivered comeback job opens', st == 200, (st, str(b)[:200]))
        else:
            blocked('FC8-02', 'garage comeback', 'fewer than 2 job cards')

    # ------------------------------------------------------------------ 1.106.10
    pr = None
    try:
        from ZeoProjects import views as PV   # noqa: F401
        pr = True
    except Exception:   # noqa: BLE001
        pass
    if pr:
        st, b = api('post', '/zeo-projects/api/masters/sla-policies/', {'name': 'QA SLA', 'targets': '12'})
        check('FC10-04', 'SLA targets that are not a list answer 400, not a server error', st == 400, (st, str(b)[:200]))

    # ------------------------------------------------------------------ 1.106.12 (QA 15)
    if led:
        from ZeoLedger import services as LS
        from ZeoLedger.models import GLAccount, Journal, Recurring, Entry
        acc = list(GLAccount.objects.filter(is_heading=False, is_active=True, control='').values_list('code', flat=True)[:2])
        if len(acc) == 2:
            P = LS.recurring_lines_problem
            check('QA15-01', 'recurring lines: a line with a debit and a credit is refused',
                  'either' in P([{'account': acc[0], 'debit': 10, 'credit': 5}, {'account': acc[1], 'credit': 5}]))
            check('QA15-01', 'recurring lines: unequal totals are refused', 'not equal' in P([{'account': acc[0], 'debit': 10}, {'account': acc[1], 'credit': 5}]))
            check('QA15-01', 'recurring lines: an unknown account is refused', 'no account' in P([{'account': 'NOPE-999', 'debit': 10}, {'account': acc[1], 'credit': 10}]))
            check('QA15-01', 'recurring lines: a balanced template passes', P([{'account': acc[0], 'debit': 10}, {'account': acc[1], 'credit': 10}]) == '')
            st, b = kcall(led, V.RegisterListView, 'post', {'name': 'QA bad recurring', 'journal': Journal.objects.filter(kind='general').values_list('pk', flat=True).first(),
                                                           'every': 'month', 'next_date': str(date.today()), 'lines': [{'account': acc[0], 'debit': 5, 'credit': 5}]}, kind='recurring')
            check('QA15-01', 'Accounting › Recurring entry refuses wrong lines on save (400)', st == 400, (st, b))
            # one wrong template does not stop the others
            jn = Journal.objects.filter(kind='general').first()
            if jn:
                good = Recurring.objects.create(name='QA good', journal=jn, every='month', next_date=date.today(),
                                                lines=[{'account': acc[0], 'debit': 10}, {'account': acc[1], 'credit': 10}])
                Recurring.objects.create(name='QA wrong', journal=jn, every='month', next_date=date.today(),
                                         lines=[{'account': acc[0], 'debit': 10, 'credit': 10}])
                before = Entry.objects.filter(source='recurring', source_ref=str(good.pk)).count()
                logging.disable(logging.CRITICAL)
                try:
                    LS.run_recurring(on=date.today())
                finally:
                    logging.disable(logging.NOTSET)
                check('QA15-01', 'a wrong recurring template is skipped, the good one is made',
                      Entry.objects.filter(source='recurring', source_ref=str(good.pk)).count() == before + 1)
        # QA15-02 the day of the month is kept
        fake = SimpleNamespace(every='month', next_date=date(2027, 1, 31))
        n1 = LS._recurring_next(fake, 31)
        fake.next_date = n1
        n2 = LS._recurring_next(fake, 31)
        check('QA15-02', 'recurring dates: 31 Jan → 28 Feb → 31 Mar (not the 28th for ever)', (n1, n2) == (date(2027, 2, 28), date(2027, 3, 31)), (n1, n2))
        fake = SimpleNamespace(every='month', next_date=date(2028, 1, 30))
        n1 = LS._recurring_next(fake, 30)
        fake.next_date = n1
        check('QA15-02', 'recurring dates in a leap year: 30 Jan → 29 Feb → 30 Mar', (n1, LS._recurring_next(fake, 30)) == (date(2028, 2, 29), date(2028, 3, 30)))
        fake = SimpleNamespace(every='quarter', next_date=date(2027, 11, 30))
        check('QA15-02', 'recurring dates over the year end: 30 Nov + a quarter = 29 Feb in a leap year', LS._recurring_next(fake, 30) == date(2028, 2, 29))

    # QA15-04 job costing daily steps that give a number
    try:
        from ZeoJobCost import services as JS

        class _H(logging.Handler):
            n = 0

            def emit(self, r):
                if r.levelno >= logging.ERROR:
                    _H.n += 1
        h = _H()
        lg = logging.getLogger('ZeoJobCost.services')
        lg.addHandler(h)
        saved = list(JS.DAILY_EXTRA)
        JS.DAILY_EXTRA[:] = [lambda: 3, lambda: {'x': 1}, lambda: None]
        try:
            out = JS.daily()
        finally:
            JS.DAILY_EXTRA[:] = saved
            lg.removeHandler(h)
        check('QA15-04', 'job costing daily: a step giving a number is not an error', _H.n == 0 and out.get('x') == 1, (_H.n, out))
    except Exception:   # noqa: BLE001
        check('QA15-04', 'job costing daily ran', False, traceback.format_exc()[-400:])

    # QA15-05 weekly summary once a week
    try:
        from django.core import mail
        from django.test.utils import override_settings
        from ZeoProjects import reports as R
        from ZeoProjects import services as PS
        s = PS.settings()
        old = (s.weekly_report_enabled, s.weekly_report_emails)
        s.weekly_report_enabled, s.weekly_report_emails = True, 'qa.weekly@example.com'
        s.save(update_fields=['weekly_report_enabled', 'weekly_report_emails'])
        from django.core.cache import cache
        wk = PS.local_today().isocalendar()
        cache.delete(f'zeo:projects:weekly:{connection.schema_name}:{wk[0]}-{wk[1]}')
        with override_settings(ZEO_REAL_EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            mail.outbox = []
            a, b = R.send_weekly(), R.send_weekly()
        check('QA15-05', 'Projects weekly summary: a second run in the same week sends nothing', a and not b, (a, b))
        s.weekly_report_enabled, s.weekly_report_emails = old
        s.save(update_fields=['weekly_report_enabled', 'weekly_report_emails'])
    except Exception:   # noqa: BLE001
        check('QA15-05', 'weekly summary ran', False, traceback.format_exc()[-400:])

    # QA15-06 job watch: errors logged during a scheduled job
    try:
        from zeo import jobwatch as JW
        name = next(iter(JW.scheduled()))
        task = SimpleNamespace(name=name)
        JW.on_prerun(task=task, task_id='qa-1')
        logging.getLogger('qa.regression').error('QA regression: a company failed')
        JW.on_postrun(task=task, task_id='qa-1', state='SUCCESS')
        st = next(r for r in JW.status() if r['task'] == name)
        check('QA15-06', 'a scheduled job that logged a company error shows "errors" in System health', st['state'] == 'errors' and 'QA regression' in st['error'], st)
        JW._save(name, errors=0, last_error='')
    except Exception:   # noqa: BLE001
        check('QA15-06', 'job watch ran', False, traceback.format_exc()[-400:])

    # QA15-07 /health/ without login
    try:
        c = Client(HTTP_HOST='localhost')
        r = c.get('/health/')
        body = r.json() if r.status_code in (200, 503) else {}
        check('QA15-07', '/health/ answers 200 {"status": "ok"} without a login and without details', r.status_code == 200 and body.get('status') == 'ok'
              and set(body) <= {'status', 'failing', 'time'}, (r.status_code, r.content[:200]))
        connection.set_schema(SCHEMA)
    except Exception:   # noqa: BLE001
        check('QA15-07', '/health/ ran', False, traceback.format_exc()[-400:])
        connection.set_schema(SCHEMA)

    # QA15-09 the company template is left out of the scheduled jobs
    from ZeoCloud.lifecycle import off_schemas
    check('QA15-09', 'scheduled jobs leave out the company template (zeo_template)', 'zeo_template' in off_schemas(), off_schemas()[:5])

    # QA15-10 payroll provisions on each company's own 1st
    try:
        import time_machine
        from datetime import datetime, timezone as dtz
        from PayrollPlus import tasks as PT
        from django.conf import settings as S2
        sch = S2.CELERY_BEAT_SCHEDULE['payrollplus-provisions']['schedule']
        check('QA15-10', 'payroll provisions are checked every day (not only on the 1st in India time)', len(sch.day_of_month) == 31, sch)
        with time_machine.travel(datetime(2027, 3, 15, 21, 35, tzinfo=dtz.utc)):
            out = PT.month_end_provisions(schema=SCHEMA)
        check('QA15-10', 'on the 15th nothing is provisioned', out.get(SCHEMA) in ('not due', None), out)
    except ImportError:
        blocked('QA15-10', 'provisions by date', 'time_machine is not installed (pip install time-machine)')
    except Exception:   # noqa: BLE001
        check('QA15-10', 'provisions ran', False, traceback.format_exc()[-400:])

    # QA15-11 a beat run delivered twice runs once
    try:
        from zeo import jobwatch as JW
        from django.core.cache import cache
        key, ttl = JW.slot_key('ZeoProjects.tasks.daily')
        key5, _ = JW.slot_key('ZeoAdmin.tasks.heartbeat')
        check('QA15-11', 'a daily job has a slot of one day, a 5-minute job none', key and ttl >= 86400 and key5 is None, (key, ttl, key5))
        from zeo.celery import app as CA
        check('QA15-11', 'every task runs through the slot guard (SlotTask)', CA.Task.__name__ == 'SlotTask' or issubclass(CA.Task, JW.SlotTask), CA.Task)
        check('QA15-11', 'every beat entry carries its name for the guard', all(e.get('options', {}).get('headers', {}).get('zeo_beat') for e in __import__('django.conf', fromlist=['settings']).settings.CELERY_BEAT_SCHEDULE.values()))
    except Exception:   # noqa: BLE001
        check('QA15-11', 'slot guard ran', False, traceback.format_exc()[-400:])

    # QA15-12 no calls into the server's own network from company-typed addresses (ZEO Cloud)
    try:
        from django.test.utils import override_settings
        from zeo.outbound import url_problem
        with override_settings(ZEO_CLOUD=True, ZEO_ALLOW_PRIVATE_URLS=''):
            check('QA15-12', 'cloud: 127.0.0.1 is refused', bool(url_problem('http://127.0.0.1:8000/x')))
            check('QA15-12', 'cloud: 10.0.0.5 is refused', bool(url_problem('https://10.0.0.5/hook')))
        with override_settings(ZEO_CLOUD=False, ZEO_ALLOW_PRIVATE_URLS=''):
            check('QA15-12', 'own server: the office network is allowed', not url_problem('http://192.168.1.20:8069/'))
            check('QA15-12', 'never: the cloud metadata address 169.254.169.254', bool(url_problem('http://169.254.169.254/latest/meta-data/')))
            check('QA15-12', 'never: a user name in the address', bool(url_problem('https://user:pw@example.com/')))
        with override_settings(ZEO_CLOUD=True, ZEO_ALLOW_PRIVATE_URLS=''):
            st, b = api('post', '/zeo-admin/api/webhooks/', {'name': 'QA', 'url': 'http://127.0.0.1:6379/', 'models_list': ['x'], 'events': ['created']})
            check('QA15-12', 'cloud: a webhook to 127.0.0.1 is refused on save', st == 400, (st, b))
    except Exception:   # noqa: BLE001
        check('QA15-12', 'address checks ran', False, traceback.format_exc()[-400:])

    # QA15-13 a maintenance plan far behind makes one work order, not one per missed date
    try:
        ast = kit('zeo-assets')
        from ZeoAssets.models import MaintenancePlan, WorkOrder
        from ZeoAssets import maint as MT
        p = MaintenancePlan.objects.filter(is_active=True).exclude(unit='meter').first()
        if p and MT.plan_cards(p):
            p.unit, p.every, p.lead_days, p.next_due = 'days', 1, 0, date.today() - timedelta(days=200)
            p.save(update_fields=['unit', 'every', 'lead_days', 'next_due'])
            before = WorkOrder.objects.filter(plan=p).count()
            # v1.107.19: a work order the plan already made for today (lead days, the daily job) is not made again – the check failed on
            # the days the demo plan had one ("made 0 of 1"), although nothing was wrong
            _today_title = f'{p.name} – due {date.today():%d/%m/%Y}'
            _had = WorkOrder.objects.filter(plan=p, title=_today_title).count()
            logging.disable(logging.CRITICAL)
            try:
                MT.run_plans(on=date.today())
                made1 = WorkOrder.objects.filter(plan=p).count() - before
                MT.run_plans(on=date.today())
                made2 = WorkOrder.objects.filter(plan=p).count() - before - made1
            finally:
                logging.disable(logging.NOTSET)
            n = len(MT.plan_cards(p)) - _had
            check('QA15-13', 'a daily plan 200 days behind makes one work order per asset, and none on a second run', made1 == n and made2 == 0, (made1, made2, n))
        else:
            blocked('QA15-13', 'maintenance plan catch-up', 'no date-based maintenance plan with an asset')
    except Exception:   # noqa: BLE001
        check('QA15-13', 'maintenance plans ran', False, traceback.format_exc()[-400:])

    # QA15-08 logging level and the error alert
    from django.conf import settings as S
    lvl = S.LOGGING['loggers']['']['level']
    check('QA15-08', 'the live server does not log DEBUG by default', S.DEBUG or os.environ.get('ZEO_LOG_LEVEL') or lvl != 'DEBUG', lvl)
    try:
        from django.core import mail
        from django.test.utils import override_settings
        from zeo import alerts as AL
        from django.core.cache import cache
        with override_settings(ZEO_ALERT_EMAILS='qa.ops@example.com', ZEO_REAL_EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            mail.outbox = []
            h = AL.ThrottledMailHandler()
            msg = f'QA regression alert {time.time()}'
            for _ in range(3):
                h.emit(logging.LogRecord('qa', logging.ERROR, __file__, 1, msg, None, None))
            check('QA15-08', 'an error is e-mailed once, not three times', len(mail.outbox) == 1, len(mail.outbox))
        check('QA15-08', 'the schema of the request is kept while an alert is sent', connection.schema_name == SCHEMA, connection.schema_name)
    except Exception:   # noqa: BLE001
        check('QA15-08', 'alert handler ran', False, traceback.format_exc()[-400:])
        connection.set_schema(SCHEMA)


with schema_context(SCHEMA):
    with transaction.atomic():
        try:
            run()
        except Exception:   # noqa: BLE001
            check('-', 'the test itself', False, traceback.format_exc()[-800:])
        transaction.set_rollback(True)
p = sum(1 for r in RESULTS if r[2] == 'Passed')
f = sum(1 for r in RESULTS if r[2] == 'Failed')
b = sum(1 for r in RESULTS if r[2] == 'Blocked')
print(f'\n{p} passed, {f} failed, {b} blocked of {len(RESULTS)}')
if os.environ.get('ZEO_RESULTS'):
    json.dump(RESULTS, open(os.environ['ZEO_RESULTS'], 'w'), indent=1, default=str)
