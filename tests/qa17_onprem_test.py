"""v1.107.2 QA 17 – regression tests for the bugs found when 1.107.1 was tested (background jobs, live / on-premise servers).

Run on a TEST database and a TEST company (never a live one; everything is rolled back):
    ZEO_TEST_SCHEMA=<schema> python manage.py shell < tests/qa17_onprem_test.py
Needs `pip install time-machine`. A QA key pair stands in for Adept's licence key (only inside this run).

K-01  Editing a meter, BOM / routing operation, operation step or budget line answered 500 ("FOR UPDATE cannot be applied to the
      nullable side of an outer join") – the branch scope through an optional link (1.106.16) made the record lock fail.
J-01  Scheduled jobs never retried: a job (or a company's part of it) that failed because the database / Redis was briefly down
      waited for its next slot – for a daily job, the next day.
J-02  Jobs ran in the server's zone (UTC): timezone.localdate() in a job gave yesterday between 00:00 and 04:00 in the UAE.
J-03  The HSE daily job e-mailed "Review emergency plan" / emergency equipment overdue on every run (twice when run twice a day).
L-01  A self-signed licence was accepted: ZEO_LICENCE_PUBLIC_KEYS in .env added verification keys on an Enterprise server.
L-02  A copied server kept the licence (it was tied only to the installation ID in the database).
L-04  No online activation; L-05 no new-version notice; L-06 no Adept remote support with consent and a log.
O-01  Offline, every outside call said "check the spelling of the address".
D-01  Own apps (ZEO Developer Level 4) were registered by editing zeo/settings.py and zeo/urls.py – lost at every update.
"""
import base64
import datetime as dt
import json
import logging
import os
from unittest import mock

from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or os.environ.get('SCHEMA') or 'qa1'
R = []


def check(ref, name, ok, detail=''):
    R.append((ref, name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


class _Rollback(Exception):
    pass


# ---------------------------------------------------------------- K-01 record lock with an optional join
from zeo.appkit import engine as E  # noqa: E402
from django.apps import apps  # noqa: E402
with schema_context(SCHEMA):
    for label in ('ZeoMfg.BomOperation', 'ZeoProperty.Meter'):
        try:
            M = apps.get_model(label)
        except LookupError:
            continue
        tok = E.SCOPE_BRANCHES.set([1])
        try:
            with transaction.atomic():
                M.objects.select_for_update().filter(pk__gte=0).first()
            check('K-01', f'{label}: record locked for a change under the branch scope', True)
        except Exception as e:   # noqa: BLE001
            check('K-01', f'{label}: record locked for a change under the branch scope', False, e)
        finally:
            E.SCOPE_BRANCHES.reset(tok)

# ---------------------------------------------------------------- J-01 retries
from django.db import OperationalError  # noqa: E402
from zeo.celery import app  # noqa: E402
from zeo import jobwatch as J  # noqa: E402
calls = {'a': 0, 'b': 0}


@app.task(name='qa17test.flaky_whole')
def _flaky_whole():
    calls['a'] += 1
    if calls['a'] < 3:
        raise OperationalError('server closed the connection unexpectedly')
    return 'done'


r = _flaky_whole.apply()
check('J-01', 'job whose database connection drops twice runs again and succeeds', r.state == 'SUCCESS' and calls['a'] == 3, (r.state, calls['a']))


@app.task(name='qa17test.flaky_company')
def _flaky_company():
    calls['b'] += 1
    try:
        if calls['b'] == 1:
            raise OperationalError('could not connect to server: Connection refused')
    except Exception:   # noqa: BLE001 – as the daily jobs do: the company's error is logged, the others go on
        logging.getLogger('qa17').exception('company failed')
    return calls['b']


with mock.patch.object(J, 'scheduled', lambda: {'qa17test.flaky_company': ('qa', 86400)}), \
        mock.patch.object(J, 'every_seconds', lambda e: 86400):
    J.install()
    r = _flaky_company.apply()
check('J-01', "a company's part that failed for a passing reason is run again", r.state == 'SUCCESS' and calls['b'] == 2, (r.state, calls['b']))
check('J-01', 'at most 3 retries, then FAILED as before', J.SlotTask.max_retries == 3, J.SlotTask.max_retries)

# ---------------------------------------------------------------- J-02 the company's day in jobs
try:
    import time_machine
    from zeo import tz
    with time_machine.travel(dt.datetime(2027, 1, 31, 21, 30, tzinfo=dt.timezone.utc), tick=False):   # 1 Feb 01:30 in Dubai
        with schema_context(SCHEMA):
            d1, d2 = timezone.localdate(), tz.today()
    check('J-02', 'a job at 01:30 company time: Django local date = company day (not UTC yesterday)', d1 == d2, (d1, d2))
except ImportError:
    R.append(('J-02', 'time-machine not installed', 'BLOCKED', 'pip install time-machine'))

# ---------------------------------------------------------------- J-03 HSE reminders once
try:
    with schema_context(SCHEMA), transaction.atomic():
        from ZeoHSE import scope as HS, services as HSS
        from ZeoHSE.models import EmergencyPlan
        sent = []
        from UserManagement.models import CustomUser
        users = [CustomUser.objects.filter(is_superuser=True).first()]
        with mock.patch.object(HSS, 'send_mail', lambda to, s, t: sent.append(s)), mock.patch.object(HS, 'hse_users', lambda: users):
            EmergencyPlan.objects.create(number='QA17-ERP', title='QA 17 plan', procedure='Raise the alarm.', status='approved',
                                         review_date=dt.date(2020, 1, 1))
            HS.emergency_due()
            n1 = len([x for x in sent if x.startswith('Review emergency plan')])
            HS.emergency_due()
            n2 = len([x for x in sent if x.startswith('Review emergency plan')])
        check('J-03', 'emergency plan past review: e-mailed once, not again on the next run', n1 >= 1 and n2 == n1, (n1, n2))
        transaction.set_rollback(True)
except _Rollback as e:
    R.append(('J-03', 'emergency plan reminder once', 'BLOCKED', e))

# ---------------------------------------------------------------- licence (Enterprise)
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from ZeoLicence import keys as K, licence as L, online as ON, signing as SG, support_access as SA  # noqa: E402
from ZeoLicence.models import Installation, LicenceFile  # noqa: E402


def _pub(k):
    return base64.b64encode(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


qa_key, other_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()


def _signed_by(key, kid, payload):   # a file signed with any key, under any key id (what a customer could make)
    body = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
    return f'{SG.BEGIN}\n{SG._b64e(body)}.{kid}.{SG._b64e(key.sign(body))}\n{SG.END}\n'


def _lic(machine=None, days=100, key=qa_key):
    t = dt.date.today()
    p = {'product': 'zeo', 'edition': 'enterprise', 'licence_id': f'QA17-{machine or "x"}-{days}', 'client': 'QA', 'installation_id': L.installation_id(),
         'valid_from': str(t - dt.timedelta(days=5)), 'valid_until': str(t + dt.timedelta(days=days)), 'limits': {}, 'apps': None, 'features': []}
    if machine:
        p['machine'] = machine
    return SG.sign(p, key)


try:
    with transaction.atomic(), mock.patch.dict(K.ADEPT_PUBLIC_KEYS, {'adept-qa': _pub(qa_key)}), \
            override_settings(ZEO_EDITION='enterprise', ZEO_LICENCE_PUBLIC_KEYS='mine:' + _pub(other_key), ZEO_LICENCE_ACCEPT_TEST=True):
        Installation.objects.filter(pk=Installation.current().pk).update(created_at=timezone.now() - dt.timedelta(days=200))
        check('L-01', '.env keys and test keys are not trusted on an Enterprise server', set(SG.public_keys()) == {'adept-qa'}, list(SG.public_keys()))
        try:
            L.check_text(_signed_by(other_key, 'mine', {'product': 'zeo', 'edition': 'enterprise', 'licence_id': 'SELF', 'client': 'Self',
                                                        'installation_id': L.installation_id(), 'valid_until': '2099-12-31'}))
            check('L-01', 'licence signed with a key from .env refused', False, 'accepted')
        except SG.LicenceError as e:
            check('L-01', 'licence signed with a key from .env refused', True, e)
        here = L.machine_code()
        LicenceFile.objects.all().delete()
        LicenceFile.objects.create(text=_lic(machine=here), licence_id='QA17-1', client='QA')
        L.forget()
        check('L-02', 'licence tied to this server: valid', L.current(fresh=True)['status'] == 'valid', L.current()['status'])
        with mock.patch.dict(L._machine, {'v': '0123456789'}):
            L.forget()
            st = L.current(fresh=True)
        check('L-02', 'same database on another server (other machine code): read-only', st['status'] == 'missing' and st['read_only'], st['problem'][:120])
        LicenceFile.objects.all().delete()
        LicenceFile.objects.create(text=_lic(days=90), licence_id='QA17-2', client='QA')   # issued before 1.107.2: no machine inside
        L.forget()
        st = L.current(fresh=True)
        with mock.patch.dict(L._machine, {'v': 'ABCDEF0123'}):
            L.forget()
            st2 = L.current(fresh=True)
        check('L-02', 'older licence: tied to the first server that used it; stops on a copy', st['status'] == 'valid' and st2['status'] == 'missing', (st['status'], st2['status']))
        L._machine.pop('v', None)
        # L-04 / L-05 online activation through the Adept side of the same code
        from ZeoLicence.models import IssuedLicence
        IssuedLicence.objects.create(licence_id='LIC-QA17ONLINE', client='QA online', installation_id=L.installation_id(), machine=here,
                                     valid_from=dt.date.today(), valid_until=dt.date.today() + dt.timedelta(days=365), text=_lic(machine=here, days=365))
        LicenceFile.objects.all().delete()
        L.forget()

        class _A:
            def __init__(self, data):
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(ON.serve(json.loads(self.data))).encode()

        with override_settings(ZEO_LICENCE_SERVER_URL='https://licence.example', ZEO_LATEST_VERSION='99.0.0'), \
                mock.patch('urllib.request.urlopen', lambda req, timeout=None: _A(req.data.decode())):
            out = ON.check()
        check('L-04', 'online activation: the licence issued for this server is fetched and counts', out['ok'] and out['licence_saved'] and L.current(fresh=True)['status'] == 'valid', out)
        check('L-05', 'new-version notice: a newer announced version is shown', ON.newer_version() == '99.0.0', ON.newer_version())

        def _down(req, timeout=None):
            raise OSError(101, 'Network is unreachable')
        with override_settings(ZEO_LICENCE_SERVER_URL='https://licence.example'), mock.patch('urllib.request.urlopen', _down):
            out = ON.check()
        check('L-04', 'without internet: clear message, the licence keeps working', not out['ok'] and 'internet' in out['detail'] and L.current(fresh=True)['status'] == 'valid', out['detail'][:150])
        # L-06 Adept remote support
        from UserManagement.models import CustomUser
        admin = CustomUser.objects.filter(is_superuser=True).exclude(username=SA.USERNAME).first()
        acc, pw = SA.grant(admin, 2, 'QA 17 regression test')
        su = SA.support_user()
        SA.on_login(su)
        acc.refresh_from_db()
        check('L-06', 'grant: support sign-in active for the time given, sign-in logged', su.is_active and su.check_password(pw) and any(x['what'] == 'signed in' for x in acc.log), [x['what'] for x in acc.log])
        type(acc).objects.filter(pk=acc.pk).update(until=timezone.now() - dt.timedelta(minutes=1))
        try:
            SA.on_login(su)
            refused = False
        except Exception:   # noqa: BLE001
            refused = True
        su.refresh_from_db()
        check('L-06', 'after the end time: sign-in refused and switched off', refused and not su.is_active, (refused, su.is_active))
        raise _Rollback()
except _Rollback:
    pass
finally:
    L._machine.pop('v', None)
    L.forget()

# ---------------------------------------------------------------- L-09 the user count on Settings → Licence = the count the limit uses
from UserManagement.models import CustomUser as _CU  # noqa: E402
_n = _CU.objects.filter(is_active=True, tenants__isnull=False).exclude(is_ess=True).exclude(username=SA.USERNAME).distinct().count()
check('L-09', 'licence usage counts users as the limit check does (logins with a company)', L.usage()['users'] == _n, (L.usage()['users'], _n))

# ---------------------------------------------------------------- O-01 offline wording
from zeo.outbound import why  # noqa: E402
import socket  # noqa: E402
w1 = why(socket.gaierror(-2, 'Name or service not known'))
w2 = why(OSError(101, 'Network is unreachable'))
check('O-01', 'offline: the message names the internet connection', 'internet' in w1 and 'internet' in w2, (w1, w2))

# ---------------------------------------------------------------- D-01 own apps from .env
from django.conf import settings  # noqa: E402
import inspect  # noqa: E402
from zeo import urls as ZU  # noqa: E402
check('D-01', 'own apps come from ZEO_OWN_APPS (.env), served without editing zeo/urls.py',
      hasattr(settings, 'ZEO_OWN_APPS') and '_own_app_urls' in inspect.getsource(ZU), getattr(settings, 'ZEO_OWN_APPS', None))

n_fail = sum(1 for r in R if r[2] == 'FAIL')
n_block = sum(1 for r in R if r[2] == 'BLOCKED')
for r in R:
    print(' | '.join(str(x) for x in r))
print(f'{len(R) - n_fail - n_block} passed, {n_fail} failed, {n_block} blocked of {len(R)}')
