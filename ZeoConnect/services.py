"""v1.102.0 – ZEO Connect: the outbox, hand-off and status back.

on_saved(obj)      a document reached the state of a rule → a Link "waiting to send"; after the transaction commits it is sent (in a
                   thread, or inline with ZEO_CONNECT_INLINE=1); a failure is tried again after 1, 5, 30 minutes, 2 and 6 hours, then the
                   link stops and waits for someone (Integrations › Outbox › Send again).
check_lock(obj)    before a record is saved: refuses what ZEO may no longer do once a document was handed off – a receipt or bill of a
                   purchase order that continues in Odoo, a state the other system now decides.
poll()             every 5 minutes (beat 'zeoconnect-outbox'): what is due again, and the status of handed-off documents (received,
                   billed, paid …) for the connections whose turn it is. The status is written on the link, in the document's history
                   and – for a hand-off – on the ZEO document (an order "Received", an invoice "Paid").
"""
import logging
import os
import threading
import time
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from . import specs as SP
from .connectors import ConnectorError, of, supported

log = logging.getLogger(__name__)
BACKOFF = [60, 300, 1800, 7200, 21600]
FINAL = ('paid', 'cancelled', 'done', 'won', 'lost',
         'einvoice_accepted', 'einvoice_delivered', 'einvoice_rejected', 'einvoice_failed', 'einvoice_excluded')   # v1.106.9 UAE e-invoicing (Adept ASP)
LIVE = ('queued', 'sending', 'sent', 'failed', 'stopped')
SENDING_STALE = 15   # v1.106.9 minutes after which a send counts as interrupted
QUEUED_STALE = 2     # v1.106.9 minutes after which a queued document is sent by the outbox job
_local = threading.local()
_rules = {}   # schema → (until, {doc: [(rule id, trigger, branches)]})


class Locked(Exception):
    pass


def _err(msg, field=None):
    try:
        from zeo.appkit.engine import AppError
        return AppError(msg, field)
    except Exception:   # noqa: BLE001
        return Locked(msg)


# ------------------------------------------------------------------ rules (cached a minute per company)
def forget():
    _rules.pop(getattr(connection, 'schema_name', ''), None)


def rules_for(doc):
    schema = getattr(connection, 'schema_name', '') or ''
    if schema in ('', 'public'):
        return []
    c = _rules.get(schema)
    if c is None or c[0] < time.time():
        from .models import Rule
        m = {}
        try:
            with transaction.atomic():
                for r in Rule.objects.filter(active=True, connection__active=True).only('id', 'doc', 'trigger', 'branches'):
                    m.setdefault(r.doc, []).append((r.pk, r.trigger, frozenset(int(b) for b in (r.branches or []) if str(b).isdigit())))
        except Exception:   # noqa: BLE001 – tables not there yet (migrations)
            return []
        c = _rules[schema] = (time.time() + 60, m)
    return c[1].get(doc, [])


def _fresh():
    if not hasattr(_local, 'fresh'):
        _local.fresh = set()
    return _local.fresh


# ------------------------------------------------------------------ queue
def on_saved(obj, created=False):
    if getattr(_local, 'applying', False):
        return
    for spec in SP.by_model(type(obj)):
        rs = rules_for(spec.key)
        if not rs or not spec.matches(obj):
            continue
        st = spec.state_of(obj)
        br = spec.branch_id(obj)
        for rid, trig, brs in rs:
            if trig != SP.ANY and trig != st:
                continue
            if brs and br not in brs:
                continue
            queue(spec, obj, rid)


def queue(spec, obj, rule_id, user=None, force=False):
    from .models import Link, Rule
    rule = Rule.objects.select_related('connection').filter(pk=rule_id).first()
    if rule is None:
        return None
    have = Link.objects.filter(direction='out', doc=spec.key, object_id=obj.pk, connection=rule.connection).exclude(state='cancelled').first()
    if have and not force:
        return have
    if have:
        have.state, have.next_try, have.error = 'queued', None, ''
        have.note('Queued again')
        have.save(update_fields=['state', 'next_try', 'error', 'log'])
        link = have
    else:
        link = Link.objects.create(connection=rule.connection, rule=rule, doc=spec.key, object_id=obj.pk, number=spec.number_of(obj)[:60], mode=rule.mode,
                                   state='queued', ext_detail={'type': spec.doc_type(obj)}, created_by=user if getattr(user, 'is_authenticated', False) else None,
                                   log=[{'at': timezone.now().isoformat(timespec='seconds'), 'text': f'Queued: {spec.label} {spec.state_of(obj) or "saved"}'}])
    _fresh().add((spec.key, obj.pk))
    schema = getattr(connection, 'schema_name', '')
    lid = link.pk

    def after():
        _fresh().discard((spec.key, obj.pk))
        if os.environ.get('ZEO_CONNECT_INLINE') == '1':
            try:   # never breaks the request that saved the document – the link shows what happened
                send(lid)
            except Exception:   # noqa: BLE001
                log.exception('zeo connect send %s', lid)
        else:
            threading.Thread(target=_thread, args=(schema, lid), daemon=True).start()
    transaction.on_commit(after)
    return link


def _thread(schema, lid):
    from django.db import close_old_connections
    close_old_connections()
    try:
        from django_tenants.utils import schema_context
        with schema_context(schema):
            send(lid)
    except Exception:   # noqa: BLE001
        log.exception('zeo connect send')
    finally:
        close_old_connections()


def obj_of(link):
    spec = SP.BY_KEY.get(link.doc)
    m = spec.model if spec else None
    return spec, (m.objects.filter(pk=link.object_id).first() if m is not None else None)


def kit_event(model, pk, text):
    """the line in the record's history (kit apps)"""
    try:
        from zeo.appkit.engine import REGISTRY
        for a in REGISTRY.values():
            for r in a.regs.values():
                if r.model is model:
                    a.event(r.kind, pk, text)
                    return True
    except Exception:   # noqa: BLE001
        log.debug('no history for %s', model)
    return False


def send(lid):
    from .models import Connection, Link
    with transaction.atomic():
        link = Link.objects.select_for_update(of=('self',)).select_related('connection', 'rule').filter(pk=lid).first()
        if link is None or link.direction != 'out':
            return link
        stale = link.state == 'sending' and link.next_try is not None and link.next_try <= timezone.now()
        if link.state not in ('queued', 'failed', 'stopped') and not stale:
            return link
        # v1.106.9 'sending' carries the time after which it counts as interrupted (the server restarted or the worker was stopped
        # while it was sent): the outbox job then sends it again. Before, such a document stayed "Sending" for ever, still blocked.
        link.state, link.next_try = 'sending', timezone.now() + timedelta(minutes=SENDING_STALE)
        link.save(update_fields=['state', 'next_try'])
    spec, obj = obj_of(link)
    conn = link.connection
    try:
        if obj is None:
            raise ConnectorError('The ZEO document no longer exists.', retry=False)
        doc = spec.build(obj)
        if not supported(conn.kind, doc['type']):
            raise ConnectorError(f'{conn.get_kind_display()} does not take a {doc["type"].replace("_", " ")} – use a REST connection for it.', retry=False)
        ext_id, ext_no = of(conn).push(doc, link, link.rule)
        link.state, link.external_id, link.external_number = 'sent', str(ext_id or '')[:120], str(ext_no or '')[:120]
        link.error, link.next_try, link.sent_at = '', None, timezone.now()
        link.ext_detail = {**(link.ext_detail or {}), 'type': doc['type']}
        link.attempts += 1
        link.note(f'Sent to {conn.name}' + (f' as {link.external_number}' if link.external_number else ''))
        Connection.objects.filter(pk=conn.pk).update(last_ok=timezone.now(), last_error='')
        what = 'continues there – ZEO reads its status back' if link.mode == 'handoff' else 'copied'
        kit_event(type(obj), obj.pk, f'Sent to {conn.name}' + (f' as {link.external_number}' if link.external_number else '') + f' ({what}).')
    except ConnectorError as e:
        link.attempts += 1
        link.error = e.message[:2000]
        if e.retry and link.attempts <= len(BACKOFF):
            link.state, link.next_try = 'failed', timezone.now() + timedelta(seconds=BACKOFF[link.attempts - 1])
        elif e.retry and link.created_at and link.created_at > timezone.now() - timedelta(days=3):
            # v1.107.2 (QA 7/16 – a partner down over a weekend): after the 5 quick tries every 6 hours for 3 days, then "stopped"
            link.state, link.next_try = 'failed', timezone.now() + timedelta(seconds=BACKOFF[-1])
        else:
            link.state, link.next_try = 'stopped', None
        link.note(f'Not sent: {e.message[:300]}')
        Connection.objects.filter(pk=conn.pk).update(last_error=e.message[:500])
    except Exception as e:   # noqa: BLE001 – a fault of ours: stop, say it plainly, keep the log clean of secrets
        log.exception('zeo connect push %s', link.pk)
        link.attempts += 1
        link.state, link.next_try, link.error = 'stopped', None, f'{type(e).__name__}: {str(e)[:400]}'
        link.note('Not sent – an error in ZEO (see the error)')
    link.save()
    return link


# ------------------------------------------------------------------ status back
def set_status(link, status, detail=None, source=''):
    """a new status from the other system (read back, or sent to ZEO): on the link, in the history, on the ZEO document (hand-off)"""
    status = (status or '').strip().lower()
    if not status or status == link.ext_status:
        link.status_at = timezone.now()
        link.save(update_fields=['status_at'])
        return False
    old = link.ext_status
    link.ext_status, link.status_at = status[:30], timezone.now()
    link.ext_detail = {**(link.ext_detail or {}), 'last': detail or {}}
    link.note(f'Status in {link.connection.name if link.connection_id else source or "the other system"}: {status}' + (f' (was {old})' if old else ''))
    link.save(update_fields=['ext_status', 'status_at', 'ext_detail', 'log'])
    spec, obj = obj_of(link)
    if obj is None:
        return True
    where = link.connection.name if link.connection_id else (source or 'the other system')
    kit_event(type(obj), obj.pk, f'{where}: {status.replace("_", " ")}' + (f' ({link.external_number})' if link.external_number else '') + '.')
    if link.mode == 'handoff' and spec.apply:
        to = spec.apply.get(status)
        if to is None and status == 'paid':
            to = spec.apply.get('billed') or spec.apply.get('invoiced')
        _local.applying = True
        try:
            if callable(to):
                to(obj, detail or {})
            elif to and spec.status and getattr(obj, spec.status, None) != to:
                type(obj).objects.filter(pk=obj.pk).update(**{spec.status: to})
        finally:
            _local.applying = False
    return True


def poll_link(link):
    try:
        st, det = of(link.connection).status(link)
    except ConnectorError as e:
        link.note(f'Status not read: {e.message[:200]}')
        link.status_at = timezone.now()
        link.save(update_fields=['log', 'status_at'])
        return False
    return set_status(link, st, det)


def poll(now=None):
    from .models import Connection, Link
    now = now or timezone.now()
    out = {'sent': 0, 'failed': 0, 'status': 0}
    # v1.106.9 also the documents whose send never ran (queued, the process ended before it) or was interrupted (sending too long)
    due = (Q(state='failed', next_try__lte=now) | Q(state='sending', next_try__lte=now)
           | Q(state='queued', next_try__isnull=True, created_at__lte=now - timedelta(minutes=QUEUED_STALE)))
    for lid in Link.objects.filter(due, direction='out').order_by('pk').values_list('pk', flat=True)[:200]:
        r = send(lid)
        out['sent' if r and r.state == 'sent' else 'failed'] += 1
    for c in Connection.objects.filter(active=True, poll_minutes__gt=0):
        if c.last_poll and c.last_poll > now - timedelta(minutes=c.poll_minutes):
            continue
        Connection.objects.filter(pk=c.pk).update(last_poll=now)
        qs = (Link.objects.filter(connection=c, direction='out', state='sent', rule__status_back=True).exclude(ext_status__in=FINAL)
              .select_related('connection', 'rule').order_by('status_at', 'pk')[:200])
        for link in qs:
            if poll_link(link):
                out['status'] += 1
    return out


# ------------------------------------------------------------------ hand-off lock
def handed(doc, pk):
    from .models import Link
    if (doc, pk) in _fresh():
        return None
    return (Link.objects.filter(direction='out', doc=doc, object_id=pk, mode='handoff', state__in=LIVE)
            .select_related('connection').order_by('id').first())


DOWN = {}   # downstream model label → [(spec, fk)]


def build_down():
    DOWN.clear()
    for s in SP.SPECS:
        for lbl, fk in s.downstream:
            DOWN.setdefault(lbl, []).append((s, fk))


def check_lock(obj):
    if getattr(_local, 'applying', False):
        return
    lbl = type(obj)._meta.label
    if obj.pk is None:
        for spec, fk in DOWN.get(lbl, ()):
            pid = getattr(obj, f'{fk}_id', None)
            if not pid or not rules_any(spec.key):
                continue
            ln = handed(spec.key, pid)
            if ln:
                where = ln.connection.name if ln.connection_id else 'the other system'
                raise _err(f'{spec.label} {ln.number} continues in {where}' + (f' ({ln.external_number})' if ln.external_number else '') +
                           f': its {type(obj)._meta.verbose_name_plural} are made there. ZEO reads the status back.' + _unsent(ln))
        return
    for spec in SP.by_model(type(obj)):
        if not spec.lock_states or not spec.status or not rules_any(spec.key):
            continue
        new = getattr(obj, spec.status, None)
        if new not in spec.lock_states:
            continue
        old = type(obj).objects.filter(pk=obj.pk).values_list(spec.status, flat=True).first()
        if old == new:
            continue
        ln = handed(spec.key, obj.pk)
        if ln:
            where = ln.connection.name if ln.connection_id else 'the other system'
            raise _err(f'{spec.label} {ln.number} continues in {where}' + (f' ({ln.external_number})' if ln.external_number else '') +
                       f': "{new.replace("_", " ")}" is decided there and read back by ZEO.' + _unsent(ln), spec.status)


def _unsent(ln):
    return '' if ln.state == 'sent' else ' It was not sent yet – to carry on in ZEO instead, cancel it in Settings › Integrations › Outbox.'


def rules_any(doc):
    """a lock applies while the company has (or had) a hand-off for the document – cheap check first"""
    from .models import Link
    if rules_for(doc):
        return True
    schema = getattr(connection, 'schema_name', '')
    key = (schema, doc)
    c = _anylinks.get(key)
    if c is None or c[0] < time.time():
        try:
            with transaction.atomic():
                v = Link.objects.filter(direction='out', doc=doc, mode='handoff').exists()
        except Exception:   # noqa: BLE001
            v = False
        c = _anylinks[key] = (time.time() + 60, v)
    return c[1]


_anylinks = {}


# ------------------------------------------------------------------ actions of the screen
def test(conn):
    from .models import Connection
    try:
        txt = of(conn).test()
        Connection.objects.filter(pk=conn.pk).update(last_ok=timezone.now(), last_error='')
        return True, txt
    except ConnectorError as e:
        Connection.objects.filter(pk=conn.pk).update(last_error=e.message[:500])
        return False, e.message


def backfill(rule, since=None, user=None, limit=500):
    """the documents already in the rule's state (from a date) – queued once each"""
    spec = SP.BY_KEY.get(rule.doc)
    m = spec.model if spec else None
    if m is None:
        return 0
    qs = m.objects.all()
    if spec.status and rule.trigger != SP.ANY:
        qs = qs.filter(**{spec.status: rule.trigger})
    qs = spec.db_filter(qs)   # v1.106.9 (a callable test of `where` ended in a server error)
    if since and spec.date:
        f = spec.date.split('.')[0]
        try:
            ft = m._meta.get_field(f).get_internal_type()
            qs = qs.filter(**{(f'{f}__date__gte' if ft == 'DateTimeField' else f'{f}__gte'): since})
        except Exception:   # noqa: BLE001
            pass
    n = 0
    for obj in qs.order_by('pk')[:limit]:
        if not spec.matches(obj):   # v1.106.9 the record tests that have no database form
            continue
        if rule.branches and spec.branch_id(obj) not in [int(b) for b in rule.branches]:
            continue
        before = _count(rule, spec, obj)
        queue(spec, obj, rule.pk, user)
        n += 0 if before else 1
    return n


def _count(rule, spec, obj):
    from .models import Link
    return Link.objects.filter(direction='out', doc=spec.key, object_id=obj.pk, connection_id=rule.connection_id).exclude(state='cancelled').exists()
