"""v1.107.23 – Priority 3 round 1 (on 1.107.22): scheduled jobs run twice, speed of the legacy report screens, restore message, static
checks. Every change to the company is rolled back.
Run: S=<company schema> U=<an administrator's username> python manage.py shell < tests/qa_p3r1_1_107_23_test.py

Fixed in 1.107.23: P3-1 undefined name in DataTools (the duplicate finder's labels), P3-2 components with known security faults (Django
5.2.20, pypdf 7.2.0, sqlparse 0.6.1; frontend jspdf 4, html2xlsx removed), P3-3 preventive maintenance made more work orders when the daily
job ran twice, P3-4 complaints escalated again on every run, P3-5 a lapsed auto-renew contract renewed one term per run, P3-6 the restore
message about uploaded files, P3-7 legacy report screens rebuilt their report on every request and read employees one by one, P3-8 the
attendance calendar read each day's employee and leave type one by one, P3-9 the system health page imported the task list twice, P3-10 demo
interest accruals reversed tomorrow, P3-11 legacy report screens' filter actions answered 500 (JSON filters, list and record values, the
employee filter, a second document report of the same name)."""
import os
import time
from datetime import timedelta
from django.apps import apps
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_tenants.utils import schema_context
from rest_framework.test import APIClient
from UserManagement.models import CustomUser

S = os.environ.get('S', 'souqlaneretailllcdemo')
R = []


def rec(n, ok, d=''):
    R.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + ('' if ok else f'  – {str(d)[:600]}'), flush=True)


class RB(Exception):
    pass


c = APIClient(HTTP_HOST='localhost'); c.force_authenticate(CustomUser.objects.get(username=os.environ.get('U', 'u_admin')))


def get(url):
    return c.get(f'{url}{"&" if "?" in url else "?"}schema={S}')


# ---------------------------------------------------------------- P3-1 static: no undefined names in the fixed module
try:
    import DataTools.views as dv
    src = open(dv.__file__, encoding='utf-8').read()
    rec('P3-1 DataTools labels import pretty', 'from .duplicates import pretty' in src)
except Exception as e:   # noqa: BLE001
    rec('P3-1 DataTools views import', False, e)

# ---------------------------------------------------------------- P3-2 component versions
import django, pypdf, sqlparse   # noqa: E401
rec(f'P3-2 Django {django.get_version()} ≥ 5.2.20', tuple(int(x) for x in django.get_version().split('.')[:3]) >= (5, 2, 20))
rec(f'P3-2 pypdf {pypdf.__version__} ≥ 7.2.0', tuple(int(x) for x in pypdf.__version__.split('.')[:3]) >= (7, 2, 0))
rec(f'P3-2 sqlparse {sqlparse.__version__} ≥ 0.6.1', tuple(int(x) for x in sqlparse.__version__.split('.')[:3]) >= (0, 6, 1))

# ---------------------------------------------------------------- P3-3 / P3-4 / P3-5 daily jobs twice
from zeo.appkit.engine import REGISTRY   # noqa: E402
import importlib   # noqa: E402
for lab in ('ZeoMaintenance', 'ZeoCRM'):
    importlib.import_module(f'{lab}.app')

with schema_context(S):
    try:
        with transaction.atomic():
            m, crm = REGISTRY['ZeoMaintenance'], REGISTRY['ZeoCRM']
            PP = apps.get_model('ZeoMaintenance', 'PreventivePlan'); WO = apps.get_model('ZeoMaintenance', 'WorkOrder')
            if m.activated():
                p = PP.objects.filter(is_active=True).first()
                if p:
                    p.pk = None; p.id = None
                    p.name = 'QA P3 plan far behind'
                    if hasattr(p, 'number'):
                        p.number = f'QA-P3P-{int(time.time())}'
                    p.next_due = (now() - timedelta(days=800)).date()
                    p.save()
                else:
                    p = PP.objects.create(name='QA P3 plan far behind', next_due=(now() - timedelta(days=800)).date())
                m.daily(); n1 = WO.objects.count()
                m.daily(); n2 = WO.objects.count()
                rec(f'P3-3 maintenance daily twice: work orders {n1} → {n2}', n1 == n2, (n1, n2))
                p.refresh_from_db()
                rec(f'P3-3 the plan continues ahead ({p.next_due})', p.next_due >= (now() - timedelta(days=400)).date(), p.next_due)
            else:
                print('SKIP P3-3 Maintenance is not active in', S)
            if crm.activated():
                Cp = apps.get_model('ZeoCRM', 'Complaint'); Ct = apps.get_model('ZeoCRM', 'Contract')
                cp = Cp.objects.first()
                if cp:
                    cp.pk = None; cp.id = None; cp.number = f'QA-P3-{int(time.time())}'
                    cp.status = 'new'; cp.escalated = 0; cp.sla_breached = False; cp.due_at = now() - timedelta(days=3)
                    cp.save()
                    crm.daily(); cp.refresh_from_db(); e1 = cp.escalated
                    crm.daily(); cp.refresh_from_db(); e2 = cp.escalated
                    rec(f'P3-4 complaint escalated once a day ({e1} then {e2})', e1 == 1 and e2 == 1, (e1, e2))
                else:
                    print('SKIP P3-4 no complaint to copy in', S)
                ct = Ct.objects.filter(end__isnull=False).first()
                if ct:
                    ct.pk = None; ct.id = None; ct.number = f'QA-P3C-{int(time.time())}'
                    ct.status = 'active'; ct.auto_renew = True
                    span = (ct.end - ct.start) if ct.end and ct.start and ct.end > ct.start else timedelta(days=30)
                    ct.start = (now() - timedelta(days=4) - span * 3).date(); ct.end = ct.start + span; ct.previous = None
                    ct.reminded = []
                    ct.save()
                    n0 = Ct.objects.count()
                    crm.daily(); n1 = Ct.objects.count()
                    crm.daily(); n2 = Ct.objects.count()
                    last = Ct.objects.order_by('-pk').first()
                    rec(f'P3-5 lapsed contract renewed up to today in one run ({n0} → {n1} → {n2})', n1 > n0 + 1 or (n1 == n0 + 1 and last.end >= now().date()), (n0, n1, n2, last.end))
                    rec('P3-5 a second run renews nothing more', n1 == n2, (n1, n2))
                else:
                    print('SKIP P3-5 no contract with an end date to copy in', S)
            else:
                print('SKIP P3-4/5 CRM is not active in', S)
            raise RB()
    except RB:
        pass

# ---------------------------------------------------------------- P3-6 restore message
src = open(apps.get_app_config('ZeoCloud').path + '/restore_backup.py', encoding='utf-8').read()
rec('P3-6 restore message names --company-files', '--company-files' in src and 'no uploaded files' in src)

# ---------------------------------------------------------------- P3-7 legacy report screens
for url in ('/calendars/api/AttendanceReport/', '/calendars/api/leave-report/', '/calendars/api/lvBalanceReport/', '/calendars/api/Lv_Approval_Report/',
            '/employee/api/emp-report/', '/employee/api/doc-report/', '/employee/api/report-general-request/',
            '/organisation/api/asset-Report/', '/organisation/api/asset-transaction-report/'):
    get(url)   # the first visit may rebuild the standard report (at most once a minute)
    with CaptureQueriesContext(connection) as q:
        t = time.time(); r = get(url); dt = time.time() - t
    rec(f'P3-7 {url} → {r.status_code}, {len(q.captured_queries)} queries, {dt:.2f}s', r.status_code == 200 and len(q.captured_queries) < 400 and dt < 5,
        (r.status_code, len(q.captured_queries), r.content[:200]))

# ---------------------------------------------------------------- P3-8 attendance calendar
with CaptureQueriesContext(connection) as q:
    r = get('/calendars/api/attendance-calendar/')
rec(f'P3-8 attendance calendar → {r.status_code}, {len(q.captured_queries)} queries', r.status_code == 200 and len(q.captured_queries) < 300, len(q.captured_queries))

# ---------------------------------------------------------------- P3-9 health page
get('/zeo-admin/api/health/')
t = time.time(); r = get('/zeo-admin/api/health/'); dt = time.time() - t
rec(f'P3-9 system health → {r.status_code} in {dt:.2f}s (second visit)', r.status_code == 200 and dt < 5, dt)

# ---------------------------------------------------------------- P3-11 legacy report actions with JSON and form data: no 500
from django.urls import resolve   # noqa: E402
c2 = APIClient(HTTP_HOST='localhost', raise_request_exception=False); c2.force_authenticate(CustomUser.objects.get(username=os.environ.get('U', 'u_admin')))
bad = []
n = 0
for base in ('/calendars/api/AttendanceReport/', '/calendars/api/leave-report/', '/calendars/api/lvBalanceReport/', '/calendars/api/Lv_Approval_Report/',
             '/employee/api/emp-report/', '/employee/api/doc-report/', '/employee/api/report-general-request/',
             '/organisation/api/asset-Report/', '/organisation/api/asset-transaction-report/'):
    m = resolve(base).func.cls
    with schema_context(S):
        rid = m.queryset.model.objects.values_list('pk', flat=True).first() if getattr(m, 'queryset', None) is not None else None
    for a in [a for a in m.get_extra_actions() if 'post' in a.mapping]:
        for fmt in ('json', 'multipart'):
            with transaction.atomic():
                r = c2.post(f'{base}{a.url_path}/?schema={S}', {'report_id': rid or 1, 'file_name': f'qa_p3r1_{n}', 'fields': ['emp_first_name'], 'emp_first_name': ['x']}, format=fmt)
                n += 1
                transaction.set_rollback(True)
            if r.status_code >= 500:
                bad.append(f'{a.url_path} {fmt} {r.status_code}')
rec(f'P3-11 {n} report actions (JSON and form data) – no server error', not bad, bad)

print(f'RESULT {R.count(True)} PASS {R.count(False)} FAIL', flush=True)
