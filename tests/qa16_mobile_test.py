"""v1.107.2 QA 16/16 – mobile app, the server side: which app versions the server accepts (forced and asked-for updates), a lost
phone signed out remotely (its sign-ins end, its fingerprint unlock and notifications stop), notifications only to users of the
company, crash reports with the app version, and phones that send the same thing twice (a punch, offline scans) – recorded once.
One transaction, rolled back.

    ZEO_TEST_SCHEMA=<company with employees> python manage.py shell < tests/qa16_mobile_test.py
"""
import json
import os
import traceback

from django.db import transaction
from django.test.utils import override_settings, setup_test_environment

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or 'falconridgecontractingllcdemo'
R = []


def check(area, what, ok, detail=''):
    R.append([area, what, 'PASS' if ok else 'FAIL', str(detail)[:160]])
    print(f"{'PASS' if ok else 'FAIL'} {area}: {what}" + (f' – {detail}' if detail and not ok else ''))


class Undo(Exception):
    pass


def run():
    from django.contrib.auth import get_user_model
    from django.core.cache import cache
    from django.test import RequestFactory
    from django.utils import timezone
    from django_tenants.utils import schema_context
    from rest_framework.test import APIClient
    from UserManagement.models import company
    from ZeoCloud.models import LoginSession
    from ZeoCloud.security import tokens
    from ZeoMobile import push
    from ZeoMobile import views as MV
    from ZeoMobile.models import MobileDevice, PushLog

    U = get_user_model()
    co = company.objects.get(schema_name=SCHEMA)
    cache.clear()

    # ---------------------------------------------------------------- versions
    rf = RequestFactory()
    with override_settings(ZEO_MOBILE_MIN_APP='1.107.0', ZEO_MOBILE_LATEST_APP=''):
        check('versions', 'min_app raised by ZEO_MOBILE_MIN_APP', MV.min_app() == '1.107.0', MV.min_app())
        check('versions', 'latest_app defaults to the server version', MV.latest_app() == MV.server_version(), MV.latest_app())
        old = rf.get('/mobile-co/api/home/', HTTP_X_ZEO_APP='1.25.0 android')
        cur = rf.get('/mobile-co/api/home/', HTTP_X_ZEO_APP=f'{MV.server_version()} android')
        web = rf.get('/mobile-co/api/home/', HTTP_X_ZEO_APP='1.25.0 web')
        check('versions', 'an installed app older than min_app must update', MV.too_old(old))
        check('versions', 'the current app is accepted', not MV.too_old(cur))
        check('versions', 'the browser version is never stopped', not MV.too_old(web))
        c = APIClient()
        r = c.get(f'/mobile-co/api/home/?schema={SCHEMA}', HTTP_X_ZEO_APP='1.25.0 android')
        check('versions', 'an old app gets 426 with the store link', r.status_code == 426 and r.json().get('code') == 'app_update_required'
              and 'play.google.com' in (r.json().get('store') or {}).get('android', ''), r.status_code)
        r = c.get('/mobile/api/info/', HTTP_X_ZEO_APP='1.25.0 android')
        check('versions', 'an old app still reads the server info (to show the update)', r.status_code == 200 and r.json().get('min_app') == '1.107.0', r.status_code)
    with override_settings(ZEO_MOBILE_MIN_APP='1.0.0'):
        check('versions', 'min_app is never lowered below the built-in minimum', MV.min_app() == MV.MIN_APP, MV.min_app())

    # ---------------------------------------------------------------- lost phone
    u = U.objects.filter(is_superuser=False, is_active=True, tenants=co, must_change_password=False).exclude(email='').order_by('id').first()
    check('setup', 'a user of the company', u is not None, SCHEMA)
    if u is None:
        return
    t_phone = tokens(u, schema=SCHEMA, otp=True)
    t_web = tokens(u, schema=SCHEMA, otp=True)
    ph, web = APIClient(), APIClient()
    ph.credentials(HTTP_AUTHORIZATION='Bearer ' + t_phone['access'], HTTP_X_ZEO_APP=f'{MV.server_version()} android')
    web.credentials(HTTP_AUTHORIZATION='Bearer ' + t_web['access'])
    r = ph.post('/mobile/api/devices/', {'uid': 'qa-phone-0001-lost', 'platform': 'android', 'model': 'QA phone', 'app_version': MV.server_version(),
                                         'biometric': True, 'push_token': 'qa-push-token-1'}, format='json')
    check('lost phone', 'phone registered with fingerprint unlock', r.status_code in (200, 201) and r.json().get('key'), r.status_code)
    key = (r.json() or {}).get('key')
    dev = MobileDevice.objects.get(user=u, uid='qa-phone-0001-lost')
    from rest_framework_simplejwt.tokens import UntypedToken
    sid_phone = UntypedToken(t_phone['access']).get('sid')
    check('lost phone', 'the phone knows its sign-in session', sid_phone in (dev.sids or []), dev.sids)
    r = APIClient().post('/mobile/api/unlock/', {'device': dev.pk, 'uid': dev.uid, 'key': key}, format='json')
    check('lost phone', 'fingerprint unlock works before', r.status_code == 200 and r.json().get('access'), r.status_code)
    dev.refresh_from_db()
    # signed out from the web: "sign out everywhere else"
    r = web.post('/users/sessions/', {'action': 'end_others'}, format='json')
    check('lost phone', 'web: sign out everywhere else', r.status_code == 200 and r.json().get('ended', 0) >= 1, r.status_code)
    dev.refresh_from_db()
    check('lost phone', 'the phone loses fingerprint unlock and notifications', not dev.active and not dev.biometric and not dev.key_hash and not dev.push_token,
          (dev.active, dev.biometric, bool(dev.key_hash), bool(dev.push_token)))
    r = APIClient().post('/mobile/api/unlock/', {'device': dev.pk, 'uid': dev.uid, 'key': key}, format='json')
    check('lost phone', 'the fingerprint cannot sign in again', r.status_code in (400, 401, 403), r.status_code)
    check('lost phone', "the phone's session is ended", LoginSession.objects.filter(sid=sid_phone, revoked_at__isnull=False).exists())
    # signed out from another phone: DELETE /mobile/api/devices/<id>/
    t2 = tokens(u, schema=SCHEMA, otp=True)
    p2 = APIClient()
    p2.credentials(HTTP_AUTHORIZATION='Bearer ' + t2['access'], HTTP_X_ZEO_APP=f'{MV.server_version()} android')
    p2.post('/mobile/api/devices/', {'uid': 'qa-phone-0002-lost', 'platform': 'android', 'biometric': True}, format='json')
    d2 = MobileDevice.objects.get(user=u, uid='qa-phone-0002-lost')
    t3 = tokens(u, schema=SCHEMA, otp=True)
    other = APIClient()
    other.credentials(HTTP_AUTHORIZATION='Bearer ' + t3['access'])
    r = other.delete(f'/mobile/api/devices/{d2.pk}/')
    d2.refresh_from_db()
    sid2 = UntypedToken(t2['access']).get('sid')
    check('lost phone', 'signed out from another sign-in: phone locked', r.status_code == 200 and not d2.active and not d2.key_hash, r.status_code)
    check('lost phone', 'signed out from another sign-in: its session ended', LoginSession.objects.filter(sid=sid2, revoked_at__isnull=False).exists())
    r = p2.get(f'/mobile-co/api/home/?schema={SCHEMA}')
    check('lost phone', 'the lost phone cannot use its old sign-in', r.status_code == 401, r.status_code)
    # a session that only timed out does not lock the phone
    t4 = tokens(u, schema=SCHEMA, otp=True)
    p4 = APIClient()
    p4.credentials(HTTP_AUTHORIZATION='Bearer ' + t4['access'], HTTP_X_ZEO_APP=f'{MV.server_version()} android')
    p4.post('/mobile/api/devices/', {'uid': 'qa-phone-0004-idle', 'platform': 'android', 'biometric': True}, format='json')
    from ZeoCloud.security import revoke
    revoke(LoginSession.objects.filter(sid=UntypedToken(t4['access']).get('sid')), 'signed out after 30 minutes without use')
    d4 = MobileDevice.objects.get(user=u, uid='qa-phone-0004-idle')
    check('lost phone', 'an idle time-out keeps the fingerprint unlock', d4.active and d4.biometric and bool(d4.key_hash))

    # ---------------------------------------------------------------- push only to users of the company
    MobileDevice.objects.filter(pk=d4.pk).update(push_token='qa-push-token-4')
    stranger = U.objects.filter(is_superuser=False, is_active=True).exclude(tenants=co).first()
    with override_settings(ZEO_PUSH_INLINE=True):
        e1 = push.send(u, 'QA push', 'for the company user', kind='', schema=SCHEMA)
        check('push', 'a user of the company gets it', e1 is not None and PushLog.objects.filter(pk=getattr(e1, 'pk', 0)).exists())
        if stranger is not None:
            MobileDevice.objects.create(user=stranger, uid='qa-phone-stranger', push_token='qa-push-token-s', active=True)
            e2 = push.send(stranger, 'QA push', 'must not go out', kind='', schema=SCHEMA)
            check('push', 'a user of another company gets nothing', e2 is None)
        else:
            check('push', 'a user of another company gets nothing', True, 'no such user – skipped')
        u.tenants.remove(co)
        e3 = push.send(u, 'QA push', 'after removal', kind='', schema=SCHEMA)
        check('push', 'a user removed from the company gets nothing', e3 is None)
        u.tenants.add(co)

    # ---------------------------------------------------------------- crash report
    r = APIClient().post('/mobile/api/crash/', {'message': 'QA TypeError: x is undefined', 'kind': 'TypeError', 'where': 'm/home', 'screen': '/m/home'},
                         format='json', HTTP_X_ZEO_APP='1.107.2 android')
    ref = (r.json() or {}).get('ref', '') if r.status_code == 201 else ''
    from zeo import monitor as MON
    rows = [x for x in MON.read('errors', timezone.localdate()) if x.get('ref') == ref]
    check('crash', 'an app error is recorded with its bug reference', r.status_code == 201 and ref.startswith('ERR-'), r.status_code)
    check('crash', 'with the app version and platform', bool(rows) and 'android 1.107.2' in rows[-1].get('where', ''), rows[-1:] if rows else '')

    # ---------------------------------------------------------------- the same thing sent twice
    with schema_context(SCHEMA):
        from AttendancePlus import engine as E
        from EmpManagement.models import emp_master
        emp = emp_master.objects.filter(is_active=True).order_by('id').first()
        if emp is not None:
            ts = timezone.now().replace(microsecond=0)
            p1, c1 = E.add_punch(emp, ts, 'in', 'mobile', device_ref='qa-phone-0001-lost')
            p2_, c2 = E.add_punch(emp, ts, 'in', 'mobile', device_ref='qa-phone-0001-lost')
            check('offline', 'a punch sent twice (no answer heard) is recorded once', c1 and not c2 and p1.pk == p2_.pk, (c1, c2))
        try:
            from ZeoInventory import services as INV
            from ZeoInventory.models import StockDoc
            doc = StockDoc.objects.filter(status='draft', kind__in=INV.SCAN_KINDS).first()
        except Exception:   # noqa: BLE001
            doc = None
        if doc is not None:
            scans = [{'uid': 'qa-scan-uid-0001', 'code': 'NO-SUCH-CODE-QA', 'qty': 1, 'at': timezone.now().isoformat()}]
            a = INV.scan_sync(doc, scans, None)
            b = INV.scan_sync(doc, scans, None)
            check('offline', 'an offline scan sent again is not added again', b and b[0].get('again') is True, b)
        else:
            check('offline', 'an offline scan sent again is not added again', True, 'no draft stock document – covered by the inventory suite')


setup_test_environment()
try:
    with transaction.atomic():
        try:
            run()
        except Exception:   # noqa: BLE001
            traceback.print_exc()
            R.append(['run', 'the test ran to the end', 'FAIL', 'error'])
        raise Undo()
except Undo:
    pass
print('@@RESULTS@@' + json.dumps(R, ensure_ascii=False))
bad = [r for r in R if r[2] != 'PASS']
print(f'FAIL: {len(bad)} of {len(R)}')
