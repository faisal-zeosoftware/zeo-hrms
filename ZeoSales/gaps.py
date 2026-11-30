"""v1.105.4 Sales: revisions of quotations and orders (the version as it was kept, compared), reminders before a quotation expires,
free-of-charge lines – bonus goods with the sale, and samples / gifts whose cost goes to samples and gifts with the VAT of a deemed supply
above the yearly limit per customer (UAE VAT: gifts and samples up to AED 500 a person in 12 months are not a deemed supply)."""
import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import services as S
from .models import Order, SalesRevision, SampleIssue

log = logging.getLogger(__name__)
D0 = Decimal('0')
PAGE = '/main-sidebar/zeo-sales/'
must, r2 = S.must, S.r2


def today():
    try:
        from zeo.tz import today as _t
        return _t()
    except Exception:   # noqa: BLE001
        return timezone.localdate()


# ------------------------------------------------------------------ revisions
def snapshot(o):
    return {'date': o.date.isoformat() if o.date else '', 'valid_until': o.valid_until.isoformat() if o.valid_until else '',
            'delivery_date': o.delivery_date.isoformat() if o.delivery_date else '', 'reference': o.reference, 'payment_term': str(o.payment_term or ''),
            'notes': o.notes, 'net': str(o.net), 'vat': str(o.vat), 'total': str(o.total), 'status': o.status,
            'lines': [{'id': ln.pk, 'item': ln.description, 'product': ln.product_id, 'qty': str(ln.qty), 'price': str(ln.price), 'discount': str(ln.discount),
                       'tax_code': ln.tax_code, 'net': str(ln.net), 'foc': getattr(ln, 'foc', '')} for ln in o.lines.all()]}


REVISABLE = ('sent', 'approval', 'hold', 'credit', 'confirmed')


@transaction.atomic
def revise(o, reason, user=None):
    """the quotation / order as it is now is kept; it goes back to a quotation (the next revision) to change, send and confirm again"""
    must(o.status in REVISABLE, 'A draft quotation is just changed.' if o.status == 'quote' else f'A {o.get_status_display().lower()} order is not revised.')
    must((reason or '').strip(), 'Enter why it is revised.', 'reason')
    if o.status == 'confirmed':
        busy = [ln.description for ln in o.lines.all() if ln.delivered or ln.invoiced_qty]
        must(not busy, 'Something is delivered or invoiced already – revise what is left with a new order, or return / credit it.')
        must(not o.invoices.exists() and not Decimal(o.down_payment or 0), 'The order has an invoice or a down payment – it is not revised.')
        must(not o.deliveries.exclude(status='cancelled').exists(), 'Cancel its deliveries first.')
    SalesRevision.objects.create(order=o, revision=o.revision, by=user if getattr(user, 'is_authenticated', False) else None, reason=reason[:200],
                                 status_was=o.status, total=o.total, snapshot=snapshot(o))
    if o.status == 'confirmed':
        try:
            S.unreserve(o)
        except Exception:   # noqa: BLE001
            log.exception('unreserve')
    o.revision = (o.revision or 0) + 1
    o.revise_reason, o.status = reason[:200], 'quote'
    upd = ['revision', 'revise_reason', 'status']
    if hasattr(o, 'accepted_by'):
        o.accepted_by = ''
        upd.append('accepted_by')
    o.quote_reminded_on = None
    upd.append('quote_reminded_on')
    o.save(update_fields=upd)
    S.app().event('order', o.pk, f'Revision {o.revision}: {reason}', user)
    return o


def compare(o, rev=None):
    """the lines of a kept revision (default: the last) against the order now"""
    v = rev or o.revisions.order_by('-revision').first()
    if v is None:
        return []
    was = {x['id']: x for x in v.snapshot.get('lines', [])}
    out = []
    for ln in o.lines.all():
        w = was.pop(ln.pk, None)
        if w is None or Decimal(w['qty']) != ln.qty or Decimal(w['price']) != ln.price or Decimal(w.get('discount') or 0) != ln.discount:
            out.append({'item': ln.description, 'was_qty': w['qty'] if w else '', 'now_qty': str(ln.qty), 'was_price': w['price'] if w else '',
                        'now_price': str(ln.price), 'change': 'new line' if w is None else 'changed'})
    for w in was.values():
        out.append({'item': w['item'], 'was_qty': w['qty'], 'now_qty': '0', 'was_price': w['price'], 'now_price': '', 'change': 'removed'})
    return out


# ------------------------------------------------------------------ quotation reminders
def _owner(o):
    sp = getattr(o, 'seller', None)
    emp = getattr(sp, 'employee', None) if sp is not None else None
    for u in (getattr(emp, 'users', None) if emp is not None else None, getattr(getattr(o, 'salesperson', None), 'users', None) if o.salesperson_id else None,
              getattr(o, 'created_by', None)):
        if u is not None and getattr(u, 'pk', None):
            return u
    return None


def remind_quotes(on=None):
    """quotations sent and not answered that expire within the reminder days: a to-do for the salesperson (once)"""
    on = on or today()
    days = S.settings().quote_remind_days or 0
    if not days:
        return 0
    n = 0
    for o in Order.objects.filter(status='sent', valid_until__isnull=False, valid_until__gte=on, valid_until__lte=on + timedelta(days=days),
                                  quote_reminded_on__isnull=True).select_related('partner'):
        u = _owner(o)
        who = [u] if u else S.app().users_with_role('sal_manager')
        left = (o.valid_until - on).days
        for x in who:
            S.app().todo(x, f'Follow up {o.quote_number or o.number} – {o.partner}: expires {"today" if not left else f"in {left} day(s)"}', 'order', o.pk,
                         o.quote_number or o.number, PAGE + f'r/order/{o.pk}', f'{o.currency or S.settings().currency} {o.total:,.2f}, valid until {o.valid_until:%d/%m/%Y}')
        o.quote_reminded_on = on
        o.save(update_fields=['quote_reminded_on'])
        S.app().event('order', o.pk, f'Reminder: the quotation expires on {o.valid_until:%d/%m/%Y}', None)
        n += 1
    return n


# ------------------------------------------------------------------ samples and gifts
def _ledger_on():
    try:
        from ZeoApps.services import is_active
        from zeo.appkit.engine import REGISTRY
        return 'ZeoLedger' in REGISTRY and is_active('accounting')
    except Exception:   # noqa: BLE001
        return False


def samples_account():
    code = (S.settings().samples_account or '').strip() or '6460'
    from ZeoLedger.closing import ensure_account
    ensure_account(code, 'Samples and gifts', 'expense')
    return code


def _cost_of(dv, ln, q):
    """the cost booked for the line by the Inventory delivery (else the line's unit cost)"""
    try:
        from ZeoInventory.models import StockMove
        if dv.stock_doc_id and ln.product_id:
            v = StockMove.objects.filter(doc_id=dv.stock_doc_id, product_id=ln.product_id).aggregate(s=Sum('value'))['s']
            if v is not None:
                return r2(-Decimal(v))
    except Exception:   # noqa: BLE001
        pass
    return r2(Decimal(ln.unit_cost or 0) * q)


def year_total(partner_id, on, exclude=None):
    qs = SampleIssue.objects.filter(partner_id=partner_id, date__gt=on - timedelta(days=365), date__lte=on)
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return r2(qs.aggregate(s=Sum('value'))['s'] or 0)


def after_ship(dv, pairs, user=None):
    """each sample / gift line delivered: Dr samples and gifts / Cr cost of sales (the delivery booked it as a sale), and when the customer's
    samples of the last 12 months go over the limit, the VAT of the deemed supply on the part above (Dr samples and gifts / Cr VAT output, box 1)"""
    st = S.settings()
    o = dv.order
    for ln, q in pairs:
        if getattr(ln, 'foc', '') != 'sample' or not q:
            continue
        value = _cost_of(dv, ln, Decimal(q))
        before = year_total(o.partner_id, dv.date)
        si = SampleIssue.objects.create(order=o, line_id=ln.pk, partner=o.partner, product=ln.product, date=dv.date, qty=q, value=value,
                                        year_total=r2(before + value), delivery=dv.number or dv.stock_number or '')
        limit = Decimal(st.gift_limit or 0)
        taxed = r2(max(D0, before + value - limit) - max(D0, before - limit)) if st.deemed_vat else D0
        vat = r2(taxed * Decimal('0.05')) if taxed else D0
        si.deemed, si.vat = taxed, vat
        if _ledger_on() and (value or vat):
            si.journal = _journal(o, dv, ln, si, value, taxed, vat, user)
        si.save()


def _journal(o, dv, ln, si, value, taxed, vat, user=None):
    from ZeoLedger import services as LS
    from ZeoLedger.models import GLAccount, Journal, Tax
    acc = GLAccount.objects.get(code=samples_account())
    cogs = None
    try:
        from ZeoInventory import services as IS
        code = IS.account('cogs', ln.product) if ln.product_id else None
        cogs = GLAccount.objects.filter(code=code).first() if code else None
    except Exception:   # noqa: BLE001
        cogs = None
    lines = []
    if value and cogs is not None:
        lines += [{'account': acc, 'debit': value, 'credit': D0, 'description': f'Sample / gift to {o.partner}: {ln.description}'},
                  {'account': cogs, 'debit': D0, 'credit': value, 'description': f'Sample / gift {ln.description} – not a sale'}]
    if vat:
        t = Tax.objects.filter(treatment='SR', use='sale', is_active=True, gst=False).order_by('id').first()
        em = o.emirate or getattr(o, 'ship_to_emirate', '') or ''
        box = LS.EMIRATE_BOX.get(em, '1b')
        va = (t.account if t is not None and t.account_id else None) or LS.account('vat_out')
        lines += [{'account': acc, 'debit': taxed, 'credit': D0, 'description': f'Deemed supply – samples / gifts to {o.partner} above {S.settings().gift_limit:,.2f}',
                   'tax': t, 'tax_base': taxed, 'vat_box': box, 'emirate': em},
                  {'account': acc, 'debit': D0, 'credit': taxed, 'description': 'Deemed supply (value, for the VAT return)'},
                  {'account': acc, 'debit': vat, 'credit': D0, 'description': 'VAT on the deemed supply (a cost)'},
                  {'account': va, 'debit': D0, 'credit': vat, 'description': f'VAT 5 % – deemed supply {o.partner}', 'tax': t, 'vat_box': box, 'emirate': em}]
    if not lines:
        return ''
    gj = Journal.objects.filter(kind='general', is_active=True).order_by('id').first()
    e = LS.make_entry(gj, dv.date, lines, narration=f'Samples / gifts {dv.number or o.number} – {o.partner}', reference=dv.number or o.number,
                      source='outbox', source_ref=f'sales:{o.number}', partner=o.partner, user=user)
    return e.number


def samples_rows(on=None):
    on = on or today()
    st = S.settings()
    out = []
    for si in SampleIssue.objects.select_related('partner', 'product', 'order').order_by('partner__name', 'date'):
        out.append({'customer': str(si.partner), 'date': si.date, 'order': si.order.number, 'item': str(si.product or ''), 'qty': float(si.qty), 'value': float(si.value),
                    'year_total': float(si.year_total), 'deemed': float(si.deemed), 'vat': float(si.vat), 'journal': si.journal,
                    'over': si.year_total > Decimal(st.gift_limit or 0)})
    return out


def daily():
    out = {}
    try:
        out['quotes_reminded'] = remind_quotes()
    except Exception:   # noqa: BLE001
        log.exception('quote reminders')
    return out


def reports(a, page):
    """v1.105.4 reports: quotations about to expire, revisions, samples and gifts"""
    codes = [a.code(r) for r, _ in a.roles]
    f = float

    def expiring(run):
        on = today()
        until = on + timedelta(days=max(S.settings().quote_remind_days or 0, 14))
        rows = [{'number': o.quote_number or o.number, 'date': o.date, 'customer': str(o.partner), 'salesperson': str(o.seller or o.salesperson or ''), 'total': f(o.total),
                 'valid_until': o.valid_until, 'days': (o.valid_until - on).days, 'revision': o.revision, 'reminded': o.quote_reminded_on, '_url': f'{page}r/order/{o.pk}'}
                for o in Order.objects.filter(status='sent', valid_until__isnull=False, valid_until__gte=on, valid_until__lte=until).select_related('partner', 'seller', 'salesperson')]
        return ([('number', 'Quotation', 'text'), ('date', 'Date', 'date'), ('customer', 'Customer', 'text'), ('salesperson', 'Salesperson', 'text'), ('total', 'Total', 'number'),
                 ('valid_until', 'Valid until', 'date'), ('days', 'Days left', 'number'), ('revision', 'Revision', 'number'), ('reminded', 'Reminded on', 'date')], rows,
                {'filters': ['customer', 'salesperson'], 'no_totals': ('days', 'revision')})

    def revisions(run):
        qs = SalesRevision.objects.select_related('order__partner', 'by')
        if run.date_from:
            qs = qs.filter(at__date__gte=run.date_from)
        if run.date_to:
            qs = qs.filter(at__date__lte=run.date_to)
        rows = [{'order': v.order.quote_number or v.order.number, 'customer': str(v.order.partner), 'revision': v.revision, 'at': v.at.date(), 'by': str(v.by or ''),
                 'reason': v.reason, 'was': f(v.total), 'now': f(v.order.total), 'change': f(v.order.total - v.total), '_url': f'{page}r/order/{v.order_id}'} for v in qs]
        return ([('order', 'Quotation / order', 'text'), ('customer', 'Customer', 'text'), ('revision', 'Revision kept', 'number'), ('at', 'On', 'date'), ('by', 'By', 'text'),
                 ('reason', 'Why', 'text'), ('was', 'Total then', 'number'), ('now', 'Total now', 'number'), ('change', 'Change', 'number')], rows,
                {'filters': ['customer'], 'no_totals': ('revision', 'was', 'now')})

    def samples(run):
        rows = samples_rows(run.date_to or today())
        return ([('customer', 'Customer', 'text'), ('date', 'Date', 'date'), ('order', 'Order', 'text'), ('item', 'Item', 'text'), ('qty', 'Quantity', 'number'),
                 ('value', 'Cost', 'number'), ('year_total', 'Given in 12 months', 'number'), ('deemed', 'Value taxed', 'number'), ('vat', 'VAT (deemed supply)', 'number'),
                 ('journal', 'Journal', 'text')], [{k: v for k, v in r.items() if k != 'over'} for r in rows],
                {'filters': ['customer', 'item'], 'no_totals': ('year_total',),
                 'notes': [f'Up to {S.settings().gift_limit:,.2f} a customer in 12 months is not a deemed supply; above it the VAT is due on the part above '
                           '(Settings › VAT on samples and gifts). Check the treatment with your tax adviser.']})

    return {'sal-quotes-expiring': ('Quotations about to expire', 'Sales', 'Sent quotations not answered that expire in the coming days, with the reminder sent.', expiring, None, codes),
            'sal-revisions': ('Quotation and order revisions', 'Sales', 'Every revision: why, by whom, the total before and after.', revisions, 'month', codes),
            'sal-samples': ('Samples and gifts', 'Sales', 'Free samples and gifts by customer: cost, the 12-month total, the deemed supply and its VAT.', samples, 'year', codes)}
