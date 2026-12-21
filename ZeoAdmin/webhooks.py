"""v1.52.0 – outgoing webhooks: a record of a chosen type is created / updated / deleted → POST JSON to the company's URL.

Body: {"event": "calendars.employee_leave_request.created", "model": …, "id": …, "at": …, "company": schema, "data": {fields}}
Headers: X-ZEO-Event, X-ZEO-Delivery, X-ZEO-Signature: sha256=<HMAC-SHA256 of the body with the webhook secret>.
Sent after the transaction commits, in a thread; a failed delivery is tried again (beat 'zeoadmin-webhooks', every 5 minutes)
up to 5 times (after 1, 5, 30 minutes, 2 and 6 hours). A webhook that fails 20 times in a row is switched off.
"""
import base64
import datetime
import decimal
import hashlib
import hmac
import json
import logging
import threading
import time
import uuid

import requests
from django.apps import apps
from django.conf import settings as dj
from django.db import connection, transaction
from django.utils import timezone

log = logging.getLogger(__name__)
TIMEOUT = 10
BACKOFF = [60, 300, 1800, 7200, 21600]
MAX_FAILURES = 20
KEEP_TRYING = datetime.timedelta(days=3)   # v1.107.2 a receiver that is down is waited for this long
# the record types offered on the screen (any app_label.model also works)
CHOICES = [
    ('EmpManagement.emp_master', 'Employee'), ('calendars.employee_leave_request', 'Leave request'),
    ('PayrollManagement.Payslip', 'Payslip'), ('PayrollManagement.PayrollRun', 'Payroll run'),
    ('PayrollManagement.LoanApplication', 'Loan'), ('AttendancePlus.Punch', 'Attendance punch'),
    ('AttendancePlus.CorrectionRequest', 'Attendance correction'), ('EmpManagement.EmployeeResignation', 'Resignation'),
    ('ExpenseManagement.ExpenseReport', 'Expense report'), ('ExpenseManagement.Trip', 'Trip'),
    ('ZeoHR.HRTicket', 'HR ticket'), ('ZeoHR.DisciplinaryCase', 'Disciplinary case'), ('RecruitmentManagement.Candidate', 'Candidate'),
    ('ZeoCRM.Opportunity', 'CRM opportunity'), ('ZeoProperty.Lease', 'Lease'), ('ZeoProjects.Ticket', 'Support ticket'),
]
# v1.102.0 the business documents of every app (their delivery also carries "document" – the ZEO document of ZeoConnect.specs)
CHOICES += [('ZeoPurchase.Request', 'Purchase request'), ('ZeoPurchase.Order', 'Purchase order'), ('ZeoPurchase.Receipt', 'Goods receipt'),
            ('ZeoPurchase.Bill', 'Supplier bill'), ('ZeoSales.Order', 'Sales quotation / order'), ('ZeoSales.Delivery', 'Delivery'),
            ('ZeoSales.TaxInvoice', 'Tax invoice / credit note'), ('ZeoInventory.StockDoc', 'Stock document'), ('ZeoLedger.Entry', 'Journal entry'),
            ('ZeoLedger.Document', 'Invoice / bill (Accounting)'), ('ZeoLedger.Payment', 'Receipt / payment'), ('ZeoMfg.ProductionOrder', 'Production order'),
            ('ZeoGarage.Job', 'Garage job card'), ('ZeoPOS.Shift', 'POS shift'), ('ZeoCRM.Quotation', 'CRM quotation'), ('ZeoProperty.Bill', 'Property bill'),
            ('ZeoMaintenance.WorkOrder', 'Work order'), ('ZeoAssets.AssetCard', 'Asset'), ('ZeoJobCost.MaterialRequest', 'Material request (job)'),
            ('ZeoJobCost.JobProfile', 'Job (Job Costing)'), ('ZeoMasters.Partner', 'Customer / supplier'), ('ZeoMasters.Product', 'Item'),
            ('ZeoHSE.Incident', 'HSE incident')]
EVENTS = ('created', 'updated', 'deleted')
_cache = {}   # schema → (until, {model key: [webhook ids]})


def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('zeo-webhooks:' + dj.SECRET_KEY).encode()).digest()))


def put_secret(v):
    return _fernet().encrypt(v.encode()).decode() if v else ''


def get_secret(v):
    try:
        return _fernet().decrypt(v.encode()).decode() if v else ''
    except Exception:
        return ''


def model_label(key):
    d = dict(CHOICES)
    if key in d:
        return d[key]
    try:
        return str(apps.get_model(*key.split('.'))._meta.verbose_name).capitalize()
    except Exception:
        return key


def valid_model(key):
    try:
        apps.get_model(*str(key).split('.'))
        return True
    except Exception:
        return False


def forget():
    _cache.pop(getattr(connection, 'schema_name', ''), None)


def hooks_for(key):
    schema = getattr(connection, 'schema_name', '') or ''
    if schema in ('', 'public'):
        return []
    c = _cache.get(schema)
    if c is None or c[0] < time.time():
        from .models import Webhook
        m = {}
        try:
            # v1.67.28: in a savepoint – while migrate_schemas runs, a record saved in a company whose tables are not migrated yet
            # (the new column of this version) must not break the migration's own transaction; nothing is kept in the cache then
            with transaction.atomic():
                for h in Webhook.objects.filter(active=True).only('id', 'models_list', 'events', 'branches'):
                    for k in h.models_list or []:
                        m.setdefault(k.lower(), []).append((h.pk, tuple(h.events or EVENTS), frozenset(int(b) for b in (h.branches or []) if str(b).isdigit())))
        except Exception:
            return []
        c = _cache[schema] = (time.time() + 60, m)
    return c[1].get(key.lower(), [])


def _json(v):
    if isinstance(v, (datetime.date, datetime.datetime, datetime.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    if hasattr(v, 'url') and hasattr(v, 'name'):   # a file
        return v.name or ''
    return v


def record_data(obj):
    out = {}
    for f in obj._meta.concrete_fields:
        if f.get_internal_type() in ('BinaryField',) or 'password' in f.name or f.name in ('otp', 'pin_hash', 'key_hash', 'secret'):
            continue
        try:
            v = getattr(obj, f.attname)
            json.dumps(_json(v))
            out[f.attname] = _json(v)
        except Exception:
            continue
    return out


def branch_of(obj):
    """v1.67.28: the branch a record belongs to – its own branch field, else its employee's branch (None when it has none)"""
    for a in ('branch_id', 'emp_branch_id_id', 'brnch_id', 'branch_id_id'):
        v = getattr(obj, a, None)
        if isinstance(v, int):
            return v
    for rel in ('employee', 'emp', 'emp_id'):
        try:
            e = getattr(obj, rel, None)
        except Exception:   # noqa: BLE001
            e = None
        v = getattr(e, 'emp_branch_id_id', None) if e is not None else None
        if isinstance(v, int):
            return v
    return None


def wants(branches, obj_branch):
    """a webhook with a branch filter gets only the records of those branches"""
    return not branches or (obj_branch is not None and obj_branch in branches)


def fire(obj, event):
    key = f'{obj._meta.app_label}.{obj._meta.model_name}'
    found = [(hid, brs) for hid, evs, brs in hooks_for(key) if event in evs]
    if not found:
        return
    br = branch_of(obj) if any(brs for _h, brs in found) else None
    hooks = [hid for hid, brs in found if wants(brs, br)]
    if not hooks:
        return
    from .models import Webhook, WebhookDelivery
    # v1.102.0 fix: a webhook deleted or switched off in another worker is still in this worker's cache for up to a minute – its delivery
    # row failed on the foreign key and the user's own save was refused ("A record with the same code / number already exists …")
    live = set(Webhook.objects.filter(pk__in=hooks, active=True).values_list('pk', flat=True))
    hooks = [h for h in hooks if h in live]
    if not hooks:
        forget()
        return
    payload = {'event': f'{key.lower()}.{event}', 'model': key, 'id': obj.pk, 'at': timezone.now().isoformat(),
               'company': getattr(connection, 'schema_name', ''), 'branch_id': br if br is not None else branch_of(obj), 'data': record_data(obj)}
    if event != 'deleted':   # v1.102.0 the ZEO document, as API v1 /erp/ returns it
        try:
            from ZeoConnect.specs import by_model
            sp = [s for s in by_model(type(obj)) if s.matches(obj)]
            if sp:
                payload['document'] = json.loads(json.dumps(sp[0].build(obj), default=str))
        except Exception:   # noqa: BLE001
            log.debug('webhook document', exc_info=True)
    schema = getattr(connection, 'schema_name', '')
    ids = [WebhookDelivery.objects.create(webhook_id=hid, event=payload['event'], payload=payload).pk for hid in hooks]
    transaction.on_commit(lambda: threading.Thread(target=_thread, args=(schema, ids), daemon=True).start())


def _thread(schema, ids):
    from django.db import close_old_connections
    close_old_connections()
    try:
        from django_tenants.utils import schema_context
        with schema_context(schema):
            for i in ids:
                deliver(i)
    except Exception:
        log.exception('webhook thread')
    finally:
        close_old_connections()


def deliver(delivery_id):
    from .models import WebhookDelivery
    d = WebhookDelivery.objects.select_related('webhook').filter(pk=delivery_id).first()
    if d is None or d.status == 'sent':
        return d
    h = d.webhook
    body = json.dumps(d.payload, separators=(',', ':'), default=str).encode()
    sig = hmac.new((get_secret(h.secret) or '').encode(), body, hashlib.sha256).hexdigest()
    d.tries += 1
    from zeo.outbound import answer_text, check_url, why   # v1.106.13 (QA 7/16)
    bad = check_url(h.url)
    try:
        if bad:   # an address of the server itself (cloud metadata) – never called, and its answer never shown on the screen
            raise ValueError(bad)
        r = requests.post(h.url, data=body, timeout=TIMEOUT, allow_redirects=False,
                          headers={'Content-Type': 'application/json', 'User-Agent': 'ZEO-Webhook/1.52',
                                   'X-ZEO-Event': d.event, 'X-ZEO-Delivery': str(d.pk), 'X-ZEO-Signature': f'sha256={sig}'})
        ok = 200 <= r.status_code < 300
        d.code, d.response = r.status_code, (r.text or '')[:255] if ok else answer_text(r, 255)
    except ValueError as e:
        ok, d.code, d.response = False, None, str(e)[:255]
    except Exception as e:   # was the whole urllib3 text ("HTTPConnectionPool(host=…): Max retries exceeded …")
        ok, d.code, d.response = False, None, why(e, TIMEOUT)[:255]
    now = timezone.now()
    if ok:
        d.status, d.next_try = 'sent', None
        h.failures = 0
    else:
        d.status = 'failed'
        # v1.107.2 (QA 7/16) after the 5 quick tries a delivery is tried every 6 hours for 3 days (it was given up after 8½ hours: a
        # receiver down over a weekend lost every event of the weekend)
        if d.tries <= len(BACKOFF):
            d.next_try = now + datetime.timedelta(seconds=BACKOFF[d.tries - 1])
        else:
            d.next_try = now + datetime.timedelta(seconds=BACKOFF[-1]) if d.at and d.at > now - KEEP_TRYING else None
        h.failures = (h.failures or 0) + 1
        # v1.107.2 (QA 7/16) 20 failed calls in a row switched the webhook off – 30 punches during a 1-minute outage were enough; the
        # events after that were not even recorded and the failed ones were never sent again, also when the receiver was back. Now it is
        # switched off only when it has failed for 3 days (and 20 calls); until then every event is kept and sent when the receiver answers.
        if h.failures >= MAX_FAILURES:
            from .models import WebhookDelivery
            last_ok = WebhookDelivery.objects.filter(webhook=h, status='sent').order_by('-id').values_list('id', flat=True).first() or 0
            first_bad = WebhookDelivery.objects.filter(webhook=h, status='failed', id__gt=last_ok).order_by('id').values_list('at', flat=True).first()
            if first_bad is not None and first_bad < now - KEEP_TRYING:
                h.active = False
                forget()
    d.save(update_fields=['tries', 'code', 'response', 'status', 'next_try'])
    h.last_status, h.last_at = (f'{d.code or "error"} {"sent" if ok else "failed"}')[:120], now
    h.save(update_fields=['last_status', 'last_at', 'failures', 'active'])
    return d


QUEUED_STALE = 2   # v1.106.13 minutes after which a delivery still "queued" counts as interrupted


def retry_due():
    """the failed deliveries whose time came – v1.106.13 (QA 7/16) and those still "queued" after 2 minutes: the thread that sends
    right after the save did not run (the server was restarted or the worker stopped in between) and they were never sent"""
    from django.db.models import Q
    from .models import WebhookDelivery
    now = timezone.now()
    due = (Q(status='failed', next_try__isnull=False, next_try__lte=now)
           | Q(status='queued', at__lte=now - datetime.timedelta(minutes=QUEUED_STALE)))
    n = 0
    for d in WebhookDelivery.objects.filter(due, webhook__active=True).order_by('id')[:200]:
        deliver(d.pk)
        n += 1
    return n


def resume(h):
    """v1.107.2 (QA 7/16) a webhook switched on again: its deliveries of the last 3 days that were not sent go out at the next run"""
    from .models import WebhookDelivery
    now = timezone.now()
    return WebhookDelivery.objects.filter(webhook=h, status='failed', at__gte=now - KEEP_TRYING).update(next_try=now)


def test(h):
    """A test delivery now (inline)."""
    from .models import WebhookDelivery
    d = WebhookDelivery.objects.create(webhook=h, event='zeo.test', payload={'event': 'zeo.test', 'at': timezone.now().isoformat(),
                                                                           'company': getattr(connection, 'schema_name', ''), 'data': {'hello': 'ZEO'}})
    return deliver(d.pk)


def verify_signature(secret, body, header):
    """For the receiving side / tests: header 'sha256=<hex>'."""
    exp = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(exp, header or '')
