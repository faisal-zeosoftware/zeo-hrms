"""1.107.2 – checks of the QA 7/16 fixes on 1.107.1 (APIs and integrations, resilience). Nothing is kept: every record is made
inside a transaction that is rolled back.
    ZEO_TEST_SCHEMA=<company> python manage.py shell < tests/qa7_1_107_2_test.py
(without ZEO_TEST_SCHEMA the first company is used)."""
import email.message
import imaplib
import json
import os
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import OperationalError, connection, transaction
from django.test import RequestFactory
from django.utils import timezone

RES = []


def check(name, ok, info=''):
    RES.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {str(info)[:300]}'))


class _Rollback(Exception):
    pass


from UserManagement.models import company   # noqa: E402
sch = os.environ.get('ZEO_TEST_SCHEMA') or next((c.schema_name for c in company.objects.exclude(schema_name__in=('public', 'zeo_template')).order_by('id')
                                                  if c.schema_name), None)
connection.set_schema(sch)
from django.contrib.auth import get_user_model   # noqa: E402
U = get_user_model()
admin = U.objects.filter(is_superuser=True).first() or U.objects.order_by('pk').first()


def rolled_back(fn):
    try:
        with transaction.atomic():
            fn()
            raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check(f'{fn.__name__} ran', False, f'{type(e).__name__}: {e}')


# ---- 1. report requests: a JSON list, plain errors
def t_reports():
    from EmpManagement.views import _qlist, _report_error
    from django.http import QueryDict
    q = QueryDict('fields=a&fields=b')
    check('report field list from form data', _qlist(q, 'fields') == ['a', 'b'])
    check('report field list from JSON', _qlist({'fields': ['a', 'b']}, 'fields') == ['a', 'b'] and _qlist({'fields': 'a'}, 'fields') == ['a'] and _qlist({}, 'fields') == [])
    check('a failed report says plain words (not the Python error)', 'getlist' not in _report_error(AttributeError("'dict' object has no attribute 'getlist'")))


t_reports()


# ---- 2. nameless records refused
def t_nameless():
    from Core.serializer import ReligionMasterSerializer, LanguageSkillSerializer
    from EmpManagement.serializer import EmpDocuments_Udf_Serializer
    for S_ in (ReligionMasterSerializer, LanguageSkillSerializer, EmpDocuments_Udf_Serializer):
        check(f'{S_.__name__}: an empty body is refused', not S_(data={}).is_valid())
    check('religion with a name is accepted', ReligionMasterSerializer(data={'religion': 'QA'}).is_valid())


t_nameless()


# ---- 3. punch-out cart
def t_punchout():
    from ZeoPurchase import intl as PI
    from ZeoPurchase.models import PunchoutCatalog, Order
    from ZeoMasters.models import Partner
    sup = Partner.objects.first() or Partner.objects.create(name='QA7 supplier (test)', number='QA7-P1')
    cat = PunchoutCatalog.objects.create(supplier=sup, name='QA cat', url='https://x.test', from_identity='qa', open_cookies={'c1': admin.pk, 'c2': admin.pk})

    def cart(ck, q, p):
        return (f'<cXML><Message><PunchOutOrderMessage><BuyerCookie>{ck}</BuyerCookie><ItemIn quantity="{q}"><ItemID><SupplierPartID>X1</SupplierPartID>'
                f'</ItemID><ItemDetail><UnitPrice><Money>{p}</Money></UnitPrice><Description>Thing</Description></ItemDetail></ItemIn></PunchOutOrderMessage></Message></cXML>')
    for q, p, why in (('abc', '1', 'quantity "abc"'), ('-5', '1', 'negative quantity'), ('1', 'NaN', 'price NaN'), ('1', '1e30', 'price 1e30')):
        try:
            PI.returned_cart(cat, cart('c1', q, p))
            check(f'punch-out: {why} refused', False, 'accepted')
        except PI.PurIntlError:
            check(f'punch-out: {why} refused', True)
    cat.refresh_from_db()
    check('punch-out: the session stays open after a cart that was refused', 'c1' in cat.open_cookies)
    o, _ = PI.returned_cart(cat, cart('c1', '2', '8.5'))
    cat.refresh_from_db()
    check('punch-out: a good cart makes the order and closes the session', o.pk and 'c1' not in cat.open_cookies and o.lines.count() == 1)


rolled_back(t_punchout)


# ---- 4. online store orders
def t_webstore():
    from ZeoSales import webstore as W
    from ZeoSales.models import WebStore, WebOrderLink
    s = WebStore.objects.create(name='QA store', platform='woocommerce', url='https://shop.test', push_stock=False)
    W.set_keys(s, 'k', 's')
    t0 = '2026-12-04T08:00:00'
    orders = [{'id': 5000 + i, 'number': str(5000 + i), 'status': 'processing', 'date_created': t0, 'date_modified': t0, 'currency': '',
               'billing': {'email': f'qa{i}@shop.test'}, 'line_items': [{'sku': 'NOSKU', 'name': 'Thing', 'quantity': 1, 'price': 5}], 'shipping_lines': []}
              for i in range(130)]
    orders[10]['line_items'][0]['quantity'] = 'two'
    real = W._http

    def fake(method, url, headers, body=None, timeout=30):
        from urllib.parse import urlparse, parse_qs
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        pp, pg = int(q.get('per_page', 10)), int(q.get('page', 1))
        return 200, orders[(pg - 1) * pp: pg * pp]
    W._http = fake
    try:
        made, notes = W.pull_orders(s, admin)
    finally:
        W._http = real
    check('store: every page is read (129 of 130 good orders in)', len(made) == 129, len(made))
    check('store: the bad order is noted, not a server error', any('5010' in n for n in notes), notes[:3])
    check('store: the next run starts before the bad order', s.last_order_sync is not None and s.last_order_sync < timezone.now() - timedelta(minutes=9))
    check('store: no order twice', WebOrderLink.objects.filter(store=s).count() == 129)


rolled_back(t_webstore)


# ---- 5. payment callback: one receipt per reference, amount above 0 (code path)
def t_payment():
    try:
        from ZeoProperty.gaps import PayCallbackView
    except Exception as e:   # noqa: BLE001
        check('payment callback importable', False, e)
        return
    import inspect
    src = inspect.getsource(PayCallbackView.post)
    check('payment callback locks the bill', 'select_for_update' in src)
    check('payment callback refuses amounts of 0 or less', 'amount <= 0' in src)


t_payment()


# ---- 6. e-invoice in: XML body parsers
def t_einvoice():
    from ZeoPurchase.app3 import EInvoiceInView
    from ZeoPurchase.gaps import _dec
    types = {getattr(p, 'media_type', '') for p in EInvoiceInView().get_parsers()}
    check('e-invoice in takes application/xml and text/xml', {'application/xml', 'text/xml'} <= types, types)
    check('e-invoice NaN quantity read as 0', _dec('NaN') == 0 and _dec('Infinity') == 0 and _dec('2.5') == Decimal('2.5'))


t_einvoice()


# ---- 7. mailbox: a failed mail stays unread; database down stops the run
def t_mail():
    from zeo import mailread as MR
    box = {}

    class FakeIMAP:
        def __init__(self, *a, **k): pass
        def login(self, *a): return 'OK', [b'']
        def select(self, *a): return 'OK', [b'']
        def search(self, *a): return 'OK', [b' '.join(k for k, v in box.items() if '\\Seen' not in v['f'])]
        def fetch(self, n, w): box[n]['f'].add('\\Seen'); return 'OK', [(b'1', box[n]['raw'])]
        def store(self, n, op, fl): (box[n]['f'].add if op.startswith('+') else box[n]['f'].discard)(fl); return 'OK', [b'']
        def logout(self): pass
    o1, o2 = imaplib.IMAP4, imaplib.IMAP4_SSL
    imaplib.IMAP4 = imaplib.IMAP4_SSL = FakeIMAP
    try:
        from ZeoProjects import mailin, services as PS
        from ZeoProjects.models import ProjectsSettings, Ticket
        s = ProjectsSettings.get()
        s.mailbox_enabled, s.mailbox_host, s.mailbox_user, s.mailbox_password, s.mailbox_ssl = True, 'imap.test', 'u', 'p', False
        s.save()
        for i, subj in enumerate(('One', 'BOOM', 'Three'), 1):
            m = email.message.EmailMessage(); m['From'] = f'c{i}@cust.test'; m['Subject'] = subj; m['Message-ID'] = f'<qa7-{i}-{timezone.now().timestamp()}@t>'
            m.set_content('x'); box[str(i).encode()] = {'raw': m.as_bytes(), 'f': set()}
        real = PS.create_ticket

        def flaky(**kw):
            if kw.get('subject') == 'BOOM':
                raise ValueError('bad mail')
            return real(**kw)
        mailin.S.create_ticket = flaky
        mailin.check_mailbox()
        check('mailbox: the mail that failed stays unread', '\\Seen' not in box[b'2']['f'] and '\\Seen' in box[b'1']['f'])

        def down(**kw):
            raise OperationalError('could not connect to server: Connection refused')
        mailin.S.create_ticket = down
        m = email.message.EmailMessage(); m['From'] = 'c9@cust.test'; m['Subject'] = 'Outage'; m['Message-ID'] = '<qa7-9@t>'; m.set_content('x')
        box[b'9'] = {'raw': m.as_bytes(), 'f': set()}
        try:
            mailin.check_mailbox()
            stopped = False
        except MR.DatabaseDown:
            stopped = True
        check('mailbox: database down stops the run and the mail stays unread', stopped and '\\Seen' not in box[b'9']['f'])
        mailin.S.create_ticket = real
    finally:
        imaplib.IMAP4, imaplib.IMAP4_SSL = o1, o2


rolled_back(t_mail)


# ---- 8. CBUAE rates: broken / empty / error page
def t_fx():
    from ZeoLedger import fximport as FX, services as LS
    from ZeoLedger.models import FxImport
    try:
        FX.parse_cbuae('{"rates": [bad')
        check('rates: a broken answer is "could not be read"', False, 'no error')
    except LS.LedgerError as e:
        check('rates: a broken answer is "could not be read"', 'could not be read' in e.message)
    check('rates: an empty page has no rates (not a crash)', FX.parse_cbuae('') == ([], []))
    st = LS.settings(); st.cbuae_auto = True; st.save()
    FxImport.objects.filter(source='cbuae').delete()
    now = timezone.make_aware(datetime(2026, 12, 4, 20, 0))
    FX.run_daily(now, fetch=lambda d: '<html>Service Unavailable</html>')
    check('rates: an error page all week leaves the days open (not "holiday")', not FxImport.objects.filter(source='cbuae', status='done').exists())


rolled_back(t_fx)


# ---- 9. SCIM: bodies and "active"
def t_scim():
    from ZeoCloud import scim as SC
    try:
        SC._bool('maybe')
        check('SCIM "active": "maybe" refused', False)
    except SC.BadValue:
        check('SCIM "active": "maybe" refused', True)
    check('SCIM "active" true / "False"', SC._bool(True) is True and SC._bool('False') is False)
    from ZeoCloud.models import SSOProvider
    connection.set_schema_to_public()
    try:
        p = SSOProvider.objects.create(name='QA scim', kind='microsoft', domains=['qa7.test'], schemas=[sch], scim_token_hash=SC.token_hash('qa7tok'))
        rf = RequestFactory()
        r = SC.UsersView.as_view()(rf.post('/scim/v2/Users', data='[1, 2]', content_type='application/scim+json', HTTP_AUTHORIZATION='Bearer qa7tok', HTTP_HOST='localhost'))
        check('SCIM: a list as the body → 400 (was 500)', r.status_code == 400, r.status_code)
        p.delete()
    finally:
        connection.set_schema(sch)


try:
    t_scim()
except Exception as _e:   # noqa: BLE001
    check("t_scim ran", False, f"{type(_e).__name__}: {_e}")


# ---- 10. directory: a dropped connection and a short answer
def t_directory():
    from ZeoCloud import directory as D
    from ZeoCloud.models import SSOProvider
    from ldap3.core.exceptions import LDAPSocketReceiveError
    connection.set_schema_to_public()
    try:
        p = SSOProvider.objects.create(name='QA ad', kind='ldap', domains=['qa7ad.test'], schemas=[sch], ldap_url='ldap://dc.test',
                                       ldap_deactivate_missing=True, create_users=True)
        users = [f'u{i}@qa7ad.test' for i in range(10)]

        class C:
            def __init__(self, rows, fail=None): self.rows, self.fail = rows, fail
            def unbind(self): pass
            extend = property(lambda s: s)
            standard = property(lambda s: s)

            def paged_search(self, *a, **k):
                for i, r in enumerate(self.rows):
                    if i == self.fail:
                        raise LDAPSocketReceiveError('connection reset')
                    yield {'type': 'searchResEntry', 'dn': r, 'attributes': {'mail': [r], 'userAccountControl': ['512']}}
        real = D._service
        try:
            D._service = lambda p: (None, C(users))
            D.sync(p)
            D._service = lambda p: (None, C(users, fail=3))
            try:
                D.sync(p)
                check('directory: a dropped connection is a DirectoryError', False)
            except D.DirectoryError:
                check('directory: a dropped connection is a DirectoryError', True)
            D._service = lambda p: (None, C(users[:2]))
            rep = D.sync(p)
            check('directory: a short answer does not switch off 8 of 10 logins', rep['missing_off'] == 0 and U.objects.filter(email__in=users, is_active=True).count() == 10, rep)
        finally:
            D._service = real
            p.delete()
    finally:
        connection.set_schema(sch)
        U.objects.filter(email__in=[f'u{i}@qa7ad.test' for i in range(10)]).delete()


try:
    t_directory()
except Exception as _e:   # noqa: BLE001
    check("t_directory ran", False, f"{type(_e).__name__}: {_e}")


# ---- 11. calendars
def t_calendars():
    from SelfService.calfeed import _esc
    check('calendar feed: no bare CR', '\r' not in _esc('a\r\nb\rc') and _esc('a,b;c') == 'a\\,b\\;c')
    try:
        from ZeoProperty import gaps as G
        from ZeoProperty.models import Building, Unit, CalendarBlock
        b = Building.objects.first() or Building.objects.create(name='QA b'); u = Unit.objects.create(building=b, unit_no='QA7-Q1', number='QA7-U1', holiday_home=True)
        G.import_calendar(u, 'BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:q1\r\nDTSTART;VALUE=DATE:20991220\r\nDTEND;VALUE=DATE:20991222\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n')
        try:
            G.import_calendar(u, '<html>Sign in</html>')
        except Exception:   # noqa: BLE001
            pass
        check('channel calendar: an error page keeps the nights', CalendarBlock.objects.filter(unit=u).count() == 1)
    except Exception as e:   # noqa: BLE001
        check('channel calendar test ran', False, e)


rolled_back(t_calendars)


# ---- 12. devices: unknown device noted, many unknown PINs fast
def t_devices():
    import time
    from AttendancePlus import services as AS, models as AM
    AS.note_unknown_device('QA7UNKNOWN', '10.0.0.9', 5)
    check('unknown device listed', any(e['serial_number'] == 'QA7UNKNOWN' for e in AS.unknown_devices(sch)))
    d = AM.Device.objects.create(name='QA7', serial_number='QA7DEV', device_type='zkteco')
    t = time.time()
    rows = [(f'QAX{i % 300:04d}', f'2026-11-{(i % 28) + 1:02d} 08:{i % 60:02d}:00', 0) for i in range(2000)]
    r = AS.device_punches(d, rows)
    check('2,000 punches of unknown PINs kept in under 5 s', r['kept'] == 2000 and time.time() - t < 5, (r['kept'], round(time.time() - t, 1)))
    AS.forget_unknown_device('QA7UNKNOWN')


rolled_back(t_devices)


# ---- 13. webhooks: kept while the receiver is down
def t_webhooks():
    from ZeoAdmin import webhooks as WH
    from ZeoAdmin.models import Webhook, WebhookDelivery
    h = Webhook.objects.create(name='QA7', url='http://127.0.0.1:9', models_list=['ZeoMasters.Partner'], events=['created'], active=True)
    for i in range(25):
        WH.deliver(WebhookDelivery.objects.create(webhook=h, event='x', payload={'i': i}).pk)
    h.refresh_from_db()
    check('webhook stays on after 25 failures in a row (receiver down)', h.active, h.failures)
    old = WebhookDelivery.objects.create(webhook=h, event='x', payload={}, tries=5)
    WH.deliver(old.pk); old.refresh_from_db()
    check('a delivery is tried again after its 5 quick tries', old.next_try is not None)


rolled_back(t_webhooks)

# ---- 16. employee logins: no list of everyone's e-mail, no WPS employer IDs; 17. mailbox steps within a screen's time
def t_staff():
    from types import SimpleNamespace
    from AccessControl import access as AC
    ess = U.objects.filter(is_ess=True, is_active=True).first()
    if ess is not None:
        req = SimpleNamespace(user=ess, _zeo_ctx=SimpleNamespace(admin=False, qcodes=set(), tenant_schema=sch))
        orig = AC.ctx
        AC.ctx = lambda r: r._zeo_ctx
        try:
            check('an employee login is not staff for the e-mail address lists', not AC.staff_only(req))
        finally:
            AC.ctx = orig
    from zeo import callbudget as CB
    from zeo.mailread import imap_timeout
    CB.begin()
    try:
        check('a mailbox check on a screen keeps within the screen budget', imap_timeout() <= CB.budget_seconds())
    finally:
        CB.end()
    check('a mailbox check in the background keeps 30 s', imap_timeout() == 30.0)


t_staff()

ok = sum(1 for _, x in RES if x)
print(f'{ok} / {len(RES)} checks passed')
