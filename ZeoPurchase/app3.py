"""v1.105.4 Purchase: advances to suppliers, e-invoices received, RFQ answered by a link, late orders chased, letters of credit, WhatsApp."""
from decimal import Decimal

from django.urls import path
from rest_framework.response import Response

from zeo.appkit.engine import Act, AppError, Reg, guard
from zeo.appkit.features import Feature as _F, counts as _counts
from zeo.appkit.views import Base

from . import gaps as G
from . import services as S
from .app import ALL, AP, BUY, MGR, PAGE, VIEW, app, run, tbl
from .models import EInvoiceIn, Order, SupplierAdvance

R = app.reg


def _m(v):
    return f'{Decimal(v or 0):,.2f}'


# ------------------------------------------------------------------ the order: LC, advances, chasing
_ro = app.regs['order']
_ro.form = tuple(_ro.form) + ('lc',)
_ro.info = tuple(_ro.info) + ('advance_paid', 'chased_on', 'chase_count')
_ro.links = dict(getattr(_ro, 'links', {}) or {})
app.settings_fields = tuple(app.settings_fields) + ('chase_after_days', 'chase_every_days', 'chase_supplier', 'lc_check')


def _lc_qs():
    from ZeoLedger.models import LcLg
    return LcLg.objects.filter(kind='lc').exclude(status__in=('released', 'expired', 'cancelled'))


try:
    from ZeoLedger.models import LcLg as _LcLg
    app.option('lcs', _lc_qs, lambda x: f'{x.number} – {x.partner or ""} {x.currency} {x.amount:,.2f} (to {x.expiry:%d/%m/%Y})', ('number',), _LcLg)
except Exception:   # noqa: BLE001
    pass

_old_check = _ro.check


def order_check3(o, request, old):
    if _old_check:
        _old_check(o, request, old)
    if o.lc_id:
        run(lambda: G.check_lc(o))


_ro.check = order_check3
_old_extra = _ro.extra


def order_extra3(o, request):
    out = _old_extra(o, request) if _old_extra else {}
    out = dict(out or {})
    warn = list(out.get('warnings') or [])
    if o.lc_id:
        warn += ['Letter of credit: ' + p for p in G.lc_problems(o)]
    advs = list(o.advances.all())
    if advs:
        out['tables'] = list(out.get('tables') or []) + [tbl('Advances', [('number', 'Advance', 'text'), ('date', 'Date', 'text'), ('amount', 'Amount', 'number'),
                                                                         ('applied', 'Set against bills', 'number'), ('status', 'Status', 'text')],
                                                          [{'number': a.number, 'date': a.date.strftime('%d/%m/%Y'), 'amount': float(a.amount), 'applied': float(a.applied),
                                                            'status': a.get_status_display(), '_url': f'{PAGE}r/advance/{a.pk}'} for a in advs])]
    due = o.supplier_promise or o.expected_date
    if o.status in ('approved', 'sent', 'part_received') and due and due < G.today():
        warn.append(f'Late: due {due:%d/%m/%Y} ({(G.today() - due).days} day(s))' + (f' – chased {o.chase_count} time(s), last {o.chased_on:%d/%m/%Y}' if o.chased_on else ''))
    if warn:
        out['warnings'] = warn
    return out


_ro.extra = order_extra3


def a_advance(o, request, f):
    a = run(lambda: G.request_advance(o, f.n('amount', None), f.n('percent', None), f.s('note'), request.user))
    return {'message': f'Advance {a.number} of {_m(a.amount)} asked – the purchase manager approves it, then accounts payable pays it.', 'open': f'r/advance/{a.pk}'}


def a_chase(o, request, f):
    ok = run(lambda: G.chase(o, request.user, force=True))
    return {'message': f'{o.number} chased: the supplier was e-mailed and the reminder noted.' if ok else 'Nothing left to deliver on this order.'}


_ro.actions = list(_ro.actions) + [
    Act('advance', 'Advance to the supplier', a_advance, lambda o, r: o.status in ('approved', 'sent', 'part_received') and app.any(r, *BUY, *AP),
        fields=(('amount', 'Amount', 'number', False), ('percent', 'or % of the order', 'number', False), ('note', 'Why / terms', 'text', False))),
    Act('chase', 'Chase the supplier', a_chase, lambda o, r: o.status in ('approved', 'sent', 'part_received') and app.any(r, *BUY))]


# ------------------------------------------------------------------ advances
def adv_extra(o, request):
    return {'warnings': [f'{_m(o.amount - o.applied)} not yet set against a bill.']} if o.status == 'paid' and o.amount > o.applied else {}


def a_adv_approve(o, request, f):
    run(lambda: G.approve_advance(o, request.user))
    app.event('advance', o.pk, 'Approved', request.user)
    return {'message': f'{o.number} approved – accounts payable pays it.'}


def a_adv_pay(o, request, f):
    jid = f.s('journal')
    a = run(lambda: G.pay_advance(o, int(jid) if str(jid or '').isdigit() else None, f.s('method') or 'transfer', f.s('reference'), request.user))
    return {'message': f'{a.number} paid' + (f' ({a.payment})' if a.payment else '') + (f'; {_m(a.applied)} set against the bill.' if a.applied else ' – set against the bill when it comes.')}


def a_adv_cancel(o, request, f):
    run(lambda: G.cancel_advance(o, request.user))
    return {'message': f'{o.number} cancelled.'}


def _banks():
    from ZeoLedger.models import Journal
    return Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True)


try:
    from ZeoLedger.models import Journal as _J
    app.option('bank-journals', _banks, lambda x: f'{x.code} {x.name}', ('code', 'name'), _J)
except Exception:   # noqa: BLE001
    pass

R(Reg('advance', SupplierAdvance, 'Advance to a supplier', 'Advances to suppliers', 'Bills and payments',
      cols=('number', 'date', 'order', 'amount', 'applied', 'payment', 'status'), form=('note',), manage=AP + MGR, view=VIEW, create='none',
      search=('number', 'order__number', 'order__supplier__name', 'payment'), filters=('status',), title='number', subtitle='order', extra=adv_extra,
      info=('percent', 'method', 'reference', 'journal_id', 'approved_by', 'created_by'), edit_when=lambda o: o.status in ('requested', 'approved'), files=True,
      actions=[Act('approve', 'Approve', a_adv_approve, lambda o, r: o.status == 'requested' and app.any(r, *MGR), style='primary'),
               Act('pay', 'Pay', a_adv_pay, lambda o, r: o.status == 'approved' and app.any(r, *AP), style='primary',
                   fields=(('journal', 'Bank / cash account', 'opt:bank-journals', False),
                           ('method', 'How', 'choice:transfer=Bank transfer|cheque=Cheque|cash=Cash|card=Card', False), ('reference', 'Reference', 'text', False))),
               Act('cancel', 'Cancel', a_adv_cancel, lambda o, r: o.status in ('requested', 'approved') and app.any(r, *MGR, *AP), style='danger')],
      help='An advance (down payment) to the supplier on a purchase order: asked, approved by the purchase manager, paid from the bank in Accounting '
           '(on account) and set against the order\'s bills as they are entered.'))


# ------------------------------------------------------------------ e-invoices received
def ei_saver(o, request, creating, old):
    if creating or (old is not None and old.xml != o.xml and o.status in ('new', 'matched')):
        run(lambda: G.receive_einvoice(o.xml, o.source or 'upload', ei=o))
        return o
    o.save()
    return o


def ei_extra(o, request):
    rows = [{'name': x.get('name', ''), 'code': x.get('code', ''), 'qty': float(Decimal(x.get('qty') or 0)), 'price': float(Decimal(x.get('price') or 0)),
             'net': float(Decimal(x.get('net') or 0)), 'vat': x.get('vat_pct', ''), 'line': x.get('order_line') or ''} for x in o.lines or []]
    out = {'tables': [tbl('Lines of the e-invoice', [('name', 'Item', 'text'), ('code', 'Code', 'text'), ('qty', 'Quantity', 'number'), ('price', 'Price', 'number'),
                                                    ('net', 'Net', 'number'), ('vat', 'VAT %', 'text'), ('line', 'Order line', 'text')], rows)]}
    if o.problems:
        out['warnings'] = list(o.problems)
    return out


def a_ei_match(o, request, f):
    po = f.obj('order', Order, False, 'Purchase order') if f.s('order') else None
    if po is not None and o.supplier_id and po.supplier_id != o.supplier_id and po.pay_to_id != o.supplier_id:
        raise AppError(f'{po.number} is an order of {po.supplier}.', 'order')
    run(lambda: G.match_order(o, po))
    return {'message': f'{o.number}: ' + ('matched to ' + o.order.number if o.status == 'matched' else 'to check – ' + ' '.join(o.problems))}


def a_ei_enter(o, request, f):
    b = run(lambda: G.enter_bill(o, request.user, force=f.b('force') and app.any(request, *MGR)))
    return {'message': f'Bill {b.doc_number or b.supplier_ref} entered on {o.order.number} ({_m(b.total)}).', 'open': f'r/order/{o.order_id}'}


def a_ei_reject(o, request, f):
    run(lambda: G.reject_einvoice(o, f.s('answer')))
    return {'message': f'{o.number} rejected.'}


R(Reg('einvoice', EInvoiceIn, 'E-invoice received', 'E-invoices received', 'Bills and payments',
      cols=('number', 'date', 'supplier', 'invoice_no', 'order', 'total', 'status', 'source'), form=('source', 'xml'), manage=AP + MGR, view=VIEW,
      search=('number', 'invoice_no', 'supplier_name', 'supplier_trn', 'order_ref'), filters=('status', 'supplier', 'source'), title='number', subtitle='supplier',
      saver=ei_saver, extra=ei_extra, edit_when=lambda o: o.status in ('new', 'matched'), files=True, deletable=True,
      info=('kind', 'uuid', 'supplier_trn', 'supplier_name', 'order_ref', 'currency', 'net', 'vat', 'bill', 'answer'),
      actions=[Act('match', 'Match to the order', a_ei_match, lambda o, r: o.status in ('new', 'matched') and app.any(r, *AP, *MGR),
                   fields=(('order', 'Purchase order (empty: find it again)', 'opt:open-orders', False),)),
               Act('enter', 'Enter the bill', a_ei_enter, lambda o, r: o.status in ('new', 'matched') and app.any(r, *AP), style='primary',
                   fields=(('force', 'Enter although it does not match (purchase manager)', 'bool', False),)),
               Act('reject', 'Reject', a_ei_reject, lambda o, r: o.status in ('new', 'matched', 'duplicate') and app.any(r, *AP, *MGR), style='danger',
                   fields=(('answer', 'Why', 'text', False),))],
      help='E-invoices of suppliers (UBL / PINT AE) from the accredited service provider or pasted / uploaded: the supplier is found by its TRN and '
           'the purchase order by the reference in the e-invoice; matched line by line against what was received; entered as the supplier bill.'))


class _XmlText:
    """v1.107.2 (QA 7/16) the body as it is, for an XML or text body (the e-invoice). Without it a body sent as application/xml – what
    the help says and what an ASP sends – was refused with 415 "Unsupported media type"; only JSON {"xml": …} or a form worked."""
    media_type = '*/*'

    def __init__(self, media_type):
        self.media_type = media_type

    def __call__(self):
        return self

    def parse(self, stream, media_type=None, parser_context=None):
        return {'xml': (stream.read() if stream is not None else b'').decode('utf-8', 'replace')}


class EInvoiceInView(Base):
    """POST the e-invoice XML (body, or field "xml") – the ASP connector or a mailbox reader; accounts payable or the purchase manager"""
    app = app

    def get_parsers(self):
        return list(super().get_parsers()) + [_XmlText('application/xml'), _XmlText('text/xml'), _XmlText('text/plain'),
                                              _XmlText('application/octet-stream')]

    @guard
    def post(self, request):
        if not app.any(request, *AP, *MGR):
            raise AppError('Accounts payable only.', status=403)
        xml = request.data.get('xml') if hasattr(request.data, 'get') else None
        if not xml:
            xml = request.body.decode('utf-8', 'replace')
        try:
            ei = G.receive_einvoice(xml, (request.data.get('source') if hasattr(request.data, 'get') else '') or 'asp')
        except S.PurchaseError as e:
            raise AppError(e.message, e.field)
        return Response({'id': ei.pk, 'number': ei.number, 'status': ei.status, 'supplier': str(ei.supplier or ''), 'order': ei.order.number if ei.order_id else '',
                         'problems': ei.problems})


EXTRA_URLS = [path('api/einvoice/in/', EInvoiceInView.as_view())]


# ------------------------------------------------------------------ RFQ answered by a link; documents by WhatsApp
_rr = app.regs['rfq']


def a_rfq_links(o, request, f):
    out = run(lambda: G.send_rfq(o, f.s('channel') or 'email', request, request.user))
    sent = [x for x in out if x['sent']]
    msg = f'{len(sent)} of {len(out)} supplier(s) sent their link.'
    rest = [x for x in out if not x['sent']]
    if rest:
        msg += ' Not sent: ' + '; '.join(f'{x["supplier"]} ({x["why"]})' for x in rest)
    res = {'message': msg, 'links': out}
    wa = [x['whatsapp'] for x in rest if x.get('whatsapp')]
    if wa:
        res['open_url'] = wa[0]
    return res


def rfq_extra3(o, request):
    out = dict((_rfq_extra0(o, request) if _rfq_extra0 else {}) or {})
    rows = []
    for s, url in G.rfq_links(o, request):
        q = o.quotes.filter(supplier=s).first()
        rows.append({'supplier': str(s), 'answered': ('online ' if q and q.from_portal else '') + (q.submitted_at.strftime('%d/%m/%Y %H:%M') if q and q.submitted_at else ('yes' if q else '')),
                     'total': float(q.total) if q else None, 'link': url})
    if rows:
        out['tables'] = list(out.get('tables') or []) + [tbl('Supplier links', [('supplier', 'Supplier', 'text'), ('answered', 'Answered', 'text'),
                                                                                 ('total', 'Quote', 'number'), ('link', 'Link to answer', 'text')], rows)]
    return out


_rfq_extra0 = _rr.extra
_rr.extra = rfq_extra3
_rr.actions = list(_rr.actions) + [Act('links', 'Send the links to answer', a_rfq_links, lambda o, r: o.status in ('draft', 'sent', 'compared') and app.any(r, *BUY),
                                       style='primary', fields=(('channel', 'By', 'choice:email=E-mail|whatsapp=WhatsApp', False),))]

from ZeoMasters import doclinks as _DL   # noqa: E402
_DL.add_whatsapp(app, 'order', 'purchase.order', BUY, when=lambda o, r: o.status not in ('draft', 'approval', 'cancelled'))


# ------------------------------------------------------------------ features
app.features += [
    _F('advances', 'Advances to suppliers', 'Bills and payments', 'Down payments to a supplier on an order: approved, paid in Accounting and set against the bills.',
       regs=('advance',), in_use=_counts(SupplierAdvance)),
    _F('einvoices_in', 'E-invoices received', 'Bills and payments', "Suppliers' e-invoices (UBL / PINT AE) from the ASP or a file, matched to the order and entered as the bill.",
       regs=('einvoice',), in_use=_counts(EInvoiceIn)),
    _F('chasing', 'Chasing late orders', 'Receiving', 'Late orders e-mailed to the supplier and given to the buyer as a to-do, again every few days.', standard=True,
       settings=('chase_after_days', 'chase_every_days', 'chase_supplier')),
    _F('lc', 'Letters of credit', 'Imports', 'An import order paid by a letter of credit (Accounting › Bank facilities): checked against its amount, supplier, '
       'currency and expiry.', fields={'order': ('lc',)}, settings=('lc_check',), in_use=_counts(lambda: Order.objects.filter(lc__isnull=False).count())),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
