"""v1.105.4 documents shared by a link and by WhatsApp: a signed link (no sign-in – the link is the key) to the document page with its PDF;
for a customer the deliveries of an order (status, tracking, proof of delivery) and the online payment of an invoice; WhatsApp through the
company's gateway (Settings › WhatsApp / SMS) or, without one, a click-to-chat link with the text.
/zeo-masters/api/p/doc/?t=<token>&schema=<company>"""
import logging
import re
from decimal import Decimal
from html import escape as e
from urllib.parse import quote

from django.core import signing
from django.db import connection
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from zeo.appkit.engine import Act, AppError

log = logging.getLogger(__name__)
SALT = 'zeo-doclink-1'
CSS = """body{font-family:system-ui,Segoe UI,Arial,sans-serif;background:#f3f4f8;color:#1d2433;margin:0;padding:18px 12px}.c{max-width:820px;margin:auto;background:#fff;
border:1px solid #dfe2ea;border-radius:12px;padding:22px}h2{margin:0 0 6px}h3{margin:20px 0 8px}.m{color:#66708a;font-size:14px}table{width:100%;border-collapse:collapse;margin:10px 0}
td,th{border-bottom:1px solid #eceef4;padding:8px 6px;text-align:left;font-size:14px;vertical-align:top}th{background:#f0f2f8}.n{text-align:right}.msg{padding:12px;border-radius:8px;
background:#eef6ee;border:1px solid #cfe5cf;margin:12px 0}.err{background:#fbeeee;border-color:#efcaca}input,textarea{padding:10px;border:1px solid #cdd2dd;border-radius:7px;
width:100%;box-sizing:border-box;font-size:15px;margin:4px 0 10px}button,.b{display:inline-block;padding:12px 18px;border-radius:8px;border:0;margin:8px 8px 0 0;font-size:16px;
cursor:pointer;background:#e9ebf1;color:#1d2433;text-decoration:none}.a{background:#3b4bd8;color:#fff}.g{background:#1f8a4c;color:#fff}.r{background:#c0392b;color:#fff}"""

# the documents a link can open: key → (app label, register kind, the partner field)
KINDS = {'sales.order': ('ZeoSales', 'order', 'partner'), 'sales.tax_invoice': ('ZeoSales', 'tax_invoice', 'partner'),
         'ledger.doc': ('ZeoLedger', 'doc', 'partner'), 'purchase.order': ('ZeoPurchase', 'order', 'supplier'),
         'purchase.rfq': ('ZeoPurchase', 'rfq', None)}


def page(title, body):
    return HttpResponse(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        f'<title>{e(title)}</title><style>{CSS}</style></head><body><div class="c">{body}</div></body></html>')


def note(msg, err=False):
    return f'<div class="msg{" err" if err else ""}">{e(msg)}</div>' if msg else ''


# ------------------------------------------------------------------ tokens and links
def token(key, pk, partner_id=None):
    return signing.dumps({'s': connection.schema_name, 'k': key, 'i': int(pk), 'p': partner_id}, salt=SALT, compress=True)


def link_days():
    """v1.107.2 (security test on 1.107.1): a shared document link (quotation, order, invoice with its payment, RFQ reply) never expired –
    a link forwarded years ago still opened the document and its actions. It now works ZEO_DOCLINK_DAYS days (default 120; 0 = never
    expires, the old behaviour). Send the document again for a new link."""
    import os
    try:
        return max(0, int(os.environ.get('ZEO_DOCLINK_DAYS', '120')))
    except ValueError:
        return 120


def read(tok):
    days = link_days()
    try:
        d = signing.loads(tok or '', salt=SALT, max_age=days * 86400 if days else None)
    except signing.BadSignature:   # SignatureExpired too: "This link is not valid" – the company sends the document again
        return None
    if d.get('s') != connection.schema_name or d.get('k') not in KINDS:
        return None
    return d


def base_url(request=None):
    if request is not None:
        try:
            return request.build_absolute_uri('/').rstrip('/')
        except Exception:   # noqa: BLE001
            pass
    from django.conf import settings
    return (getattr(settings, 'ZEO_API_URL', '') or getattr(settings, 'ZEO_APP_URL', '') or '').rstrip('/')


def link(key, obj, request=None, partner_id=None, path='doc'):
    return f'{base_url(request)}/zeo-masters/api/p/{path}/?schema={connection.schema_name}&t={token(key, obj.pk, partner_id)}'


def phone_of(p):
    for f in ('whatsapp', 'mobile', 'phone'):
        v = getattr(p, f, '') or ''
        if v:
            return v
    return ''


def norm_phone(v):
    d = re.sub(r'[^0-9]', '', v or '')
    if d.startswith('00'):
        d = d[2:]
    if d.startswith('0') and len(d) in (9, 10):   # a UAE number written locally (05x / 04x)
        d = '971' + d[1:]
    return d


def send_whatsapp(to, text):
    """(sent, click-to-chat link, why): through the company's gateway when it is on, else a wa.me link the user opens"""
    num = norm_phone(to)
    if not num:
        raise AppError('No mobile / WhatsApp number – add it on the partner or type one.', 'to')
    wa = f'https://wa.me/{num}?text={quote(text)}'
    try:
        from Chatter import messaging as M
        s = M.settings()
        if s.enabled and not M.problems(s):
            s.channel = 'whatsapp'
            ok, res = M.deliver(s, num, text)
            try:
                from Chatter.models import MessageLog
                MessageLog.objects.create(to=num, channel='whatsapp', kind='document', text=text[:2000], status='sent' if ok else 'failed', result=str(res)[:255])
            except Exception:   # noqa: BLE001
                pass
            if ok:
                return True, wa, ''
            return False, wa, str(res)[:200]
    except Exception as ex:   # noqa: BLE001
        log.exception('whatsapp')
        return False, wa, str(ex)[:200]
    return False, wa, 'the WhatsApp gateway is not switched on'


DOC_NAMES = {'sales.order': lambda o: 'quotation' if o.status in ('quote', 'sent', 'approval', 'hold', 'credit') else 'order',
             'sales.tax_invoice': lambda o: 'credit note' if o.kind != 'invoice' else 'tax invoice',
             'ledger.doc': lambda o: o.get_kind_display().lower(), 'purchase.order': lambda o: 'purchase order', 'purchase.rfq': lambda o: 'request for quotation'}


def message_text(key, obj, url):
    from .docout import _company, partner_of
    p = partner_of(obj)
    num = getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or ''
    tot = getattr(obj, 'total', None)
    amt = f' for {getattr(obj, "currency", "") or ""} {Decimal(tot or 0):,.2f}'.replace('  ', ' ') if tot is not None and key != 'purchase.rfq' else ''
    who = getattr(p, 'contact_name', '') or str(p or '')
    return (f'Dear {who}, please find our {DOC_NAMES[key](obj)} {num}{amt}: {url}' + (' – you can pay online there.' if key in ('sales.tax_invoice', 'ledger.doc') else '')
            + f'\n{_company()}').strip()


class WhatsAppAct(Act):
    pass


def add_whatsapp(app, kind, key, roles, when=None):
    """the "WhatsApp" action of a document: the link to the document (and its PDF) sent to the partner's mobile"""
    r = app.regs[kind]
    ok = when or (lambda o, rq: True)

    def a_wa(o, request, f):
        from .docout import partner_of
        p = partner_of(o)
        url = link(key, o, request)
        text = (f.s('text') or '').strip() or message_text(key, o, url)
        if url not in text:
            text += f' {url}'
        sent, wa, why = send_whatsapp(f.s('to') or phone_of(p), text)
        try:
            app.event(kind, o.pk, ('Sent by WhatsApp' if sent else 'WhatsApp link made') + f' to {norm_phone(f.s("to") or phone_of(p))}', request.user)
        except Exception:   # noqa: BLE001
            pass
        if sent:
            return {'message': f'Sent by WhatsApp to {norm_phone(f.s("to") or phone_of(p))}.', 'link': url}
        return {'message': f'Open WhatsApp to send it ({why}).', 'open_url': wa, 'link': url, 'whatsapp': wa}
    r.actions = list(r.actions) + [WhatsAppAct('whatsapp', 'WhatsApp', a_wa, lambda o, rq: ok(o, rq) and app.any(rq, *roles),
                                               fields=(('to', 'Mobile (empty: the partner\'s)', 'text', False),
                                                       ('text', 'Message (empty: the standard text with the link)', 'textarea', False)))]


# ------------------------------------------------------------------ the pages
def _obj(d):
    from zeo.appkit.engine import REGISTRY
    label, kind, pf = KINDS[d['k']]
    a = REGISTRY.get(label)
    if a is None:
        raise Http404
    reg = a.regs[kind]
    o = reg.model.objects.filter(pk=d['i']).first()
    if o is None:
        raise Http404
    return a, reg, o


def _money(v, cur=''):
    return f'{cur + " " if cur else ""}{Decimal(v or 0):,.2f}'


def pay_link(amount, ref, name):
    try:
        from ZeoSales import services as SS
        tpl = SS.settings().payment_link or ''
    except Exception:   # noqa: BLE001
        tpl = ''
    if not tpl:
        return ''
    return tpl.replace('{amount}', f'{Decimal(amount or 0):.2f}').replace('{ref}', quote(str(ref))).replace('{name}', quote(str(name)))


def deliveries_of(o):
    rows = []
    for dv in o.deliveries.exclude(status='cancelled').order_by('date', 'id') if hasattr(o, 'deliveries') else []:
        rows.append({'number': dv.number or dv.stock_number, 'date': dv.date, 'status': dv.get_status_display(), 'tracking': getattr(dv, 'tracking_no', '') or '',
                     'carrier': str(getattr(dv, 'carrier', '') or '') if getattr(dv, 'carrier_id', None) else '',
                     'pod': ' '.join(x for x in (getattr(dv, 'pod_name', ''), dv.pod_at.strftime('%d/%m/%Y %H:%M') if getattr(dv, 'pod_at', None) else '',
                                                 getattr(dv, 'pod_note', '')) if x),
                     'lines': [(str(x.get('item') or x.get('description') or ''), x.get('qty')) for x in (dv.lines or [])]})
    return rows


def balance_of(key, o):
    if key == 'ledger.doc':
        return Decimal(o.balance or 0)
    if key == 'sales.tax_invoice':
        return Decimal(o.total or 0) - Decimal(getattr(o, 'paid', 0) or 0)
    return None


def doc_body(key, a, reg, o, tok, msg='', err=''):
    from .docout import _company, partner_of
    p = partner_of(o)
    cur = getattr(o, 'currency', '') or ''
    num = getattr(o, 'number', '') or getattr(o, 'quote_number', '') or ''
    name = DOC_NAMES[key](o)
    q = f'?schema={connection.schema_name}&t={quote(tok)}'
    h = [f'<h2>{e(_company())}</h2><div class="m">{e(name.capitalize())} {e(num)} · {o.date:%d/%m/%Y} · {e(str(p or ""))}</div>', note(msg), note(err, True)]
    if hasattr(o, 'get_status_display'):
        h.append(f'<p>Status: <b>{e(o.get_status_display())}</b></p>')
    if getattr(o, 'total', None) is not None:
        h.append(f'<p>Total: <b>{_money(o.total, cur)}</b></p>')
    h.append(f'<a class="b a" href="/zeo-masters/api/p/doc/pdf/{q}">Download the PDF</a>')
    if key == 'sales.order':
        if o.status == 'sent':
            h.append(f'<form method="post" action="/zeo-masters/api/p/doc/{q}"><h3>Accept this quotation</h3><input name="name" placeholder="Your name" required>'
                     f'<button class="g" name="do" value="accept">Accept</button><button class="r" name="do" value="decline">Decline</button></form>')
        rows = deliveries_of(o)
        if rows:
            h.append('<h3>Deliveries</h3><table><tr><th>Delivery</th><th>Date</th><th>Status</th><th>Tracking</th><th>Received</th></tr>' + ''.join(
                f'<tr><td>{e(r["number"] or "")}</td><td>{r["date"]:%d/%m/%Y}</td><td>{e(r["status"])}</td><td>{e(r["carrier"] + " " + r["tracking"])}</td>'
                f'<td>{e(r["pod"])}</td></tr>' for r in rows) + '</table>')
        elif o.status not in ('quote', 'sent'):
            h.append('<p class="m">Nothing delivered yet.</p>')
    bal = balance_of(key, o)
    if bal is not None and bal > 0 and getattr(o, 'kind', 'invoice') == 'invoice':
        h.append(f'<h3>Still to pay: {_money(bal, cur)}</h3>')
        pl = pay_link(bal, num, str(p or ''))
        if pl:
            h.append(f'<a class="b g" href="{e(pl)}">Pay online</a>')
        h.append(f'<form method="post" action="/zeo-masters/api/p/doc/{q}"><p class="m">Paid already? Tell us the reference of your bank transfer or card payment.</p>'
                 f'<input name="reference" placeholder="Payment reference" required><input name="amount" placeholder="Amount" value="{bal:.2f}">'
                 f'<button class="a" name="do" value="paid">I have paid</button></form>')
    elif bal is not None and getattr(o, 'kind', 'invoice') == 'invoice':
        h.append('<p><b>Paid – thank you.</b></p>')
    return ''.join(h)


class Public(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    zeo_access = False
    zeo_scope = False


@method_decorator(csrf_exempt, name='dispatch')
class DocPage(Public):
    def get(self, request):
        tok = request.GET.get('t', '')
        d = read(tok)
        if d is None or d['k'] == 'purchase.rfq':
            return page('Link', note('This link is not valid.', True))
        a, reg, o = _obj(d)
        return page(f'{DOC_NAMES[d["k"]](o)}', doc_body(d['k'], a, reg, o, tok))

    def post(self, request):
        tok = request.GET.get('t', '') or request.POST.get('t', '')
        d = read(tok)
        if d is None or d['k'] == 'purchase.rfq':
            return page('Link', note('This link is not valid.', True))
        a, reg, o = _obj(d)
        data = request.POST
        do = data.get('do')
        msg = err = ''
        try:
            if do in ('accept', 'decline') and d['k'] == 'sales.order':
                from ZeoSales import services as SS
                try:
                    SS.accept_online(o, (data.get('name') or '').strip()[:80] or 'the customer', do == 'accept')
                except SS.SalesError as ex:
                    raise AppError(ex.message)
                a.event('order', o.pk, f'{"Accepted" if do == "accept" else "Declined"} through the document link by {data.get("name")}', None)
                msg = 'Thank you – your answer is recorded.' if do == 'accept' else 'Noted – the quotation is declined.'
            elif do == 'paid':
                ref = (data.get('reference') or '').strip()
                if not ref:
                    raise AppError('Enter the payment reference.')
                amt = (data.get('amount') or '').strip()
                reported_payment(d['k'], a, o, ref, amt)
                msg = 'Thank you – we will confirm your payment.'
        except AppError as ex:
            err = ex.message
        o.refresh_from_db()
        return page(DOC_NAMES[d['k']](o), doc_body(d['k'], a, reg, o, tok, msg, err))


def reported_payment(key, a, o, ref, amt):
    """the customer says it paid: the billing team gets a to-do to confirm it in Accounting"""
    text = f'{o} – the customer reports a payment of {amt or "the balance"}, reference {ref[:60]} (document link).'
    a.event(KINDS[key][1], o.pk, text, None)
    try:
        from ZeoSales.app import app as sapp
        who = sapp.users_with_role('sal_billing') + sapp.users_with_role('sal_manager')
        sapp.tell(who, f'Payment reported: {getattr(o, "number", "")}', text, KINDS[key][1], o.pk, str(getattr(o, 'number', '') or o.pk),
                  (a.page or '') + f'r/{KINDS[key][1]}/{o.pk}', summary=f'Confirm the payment of {getattr(o, "number", "")}')
    except Exception:   # noqa: BLE001
        log.exception('payment reported')


class DocPdf(Public):
    def get(self, request):
        d = read(request.GET.get('t', ''))
        if d is None or d['k'] == 'purchase.rfq':
            raise Http404
        a, reg, o = _obj(d)
        from zeo.appkit import printing
        from .docout import print_options
        lay, lg = print_options(o)
        r = HttpResponse(printing.pdf_bytes(reg, o, '', lg), content_type='application/pdf')
        r['Content-Disposition'] = f'inline; filename="{getattr(o, "number", "") or getattr(o, "quote_number", "") or reg.kind}.pdf"'
        return r


# ------------------------------------------------------------------ the supplier answers a request for quotation
def rfq_body(rfq, supplier, tok, msg='', err=''):
    from .docout import _company
    from ZeoMasters.models import Product
    from ZeoPurchase.models import Quote
    q = rfq.quotes.filter(supplier=supplier).first()
    names = {p.pk: p for p in Product.objects.filter(pk__in=[x.get('product') for x in rfq.lines or [] if isinstance(x, dict)])}
    prices = (q.prices if q else None) or []
    open_ = rfq.status in ('sent', 'compared') and not (rfq.reply_by and rfq.reply_by < timezone.localdate())
    h = [f'<h2>{e(_company())}</h2><div class="m">Request for quotation {e(rfq.number)} · {rfq.date:%d/%m/%Y}'
         + (f' · quotes by {rfq.reply_by:%d/%m/%Y}' if rfq.reply_by else '') + f' · for {e(str(supplier))}</div>', note(msg), note(err, True)]
    if rfq.note:
        h.append(f'<p>{e(rfq.note)}</p>')
    rows = []
    for i, x in enumerate([x for x in rfq.lines or [] if isinstance(x, dict) and x.get('product')]):
        p = names.get(x['product'])
        val = prices[i].get('price') if i < len(prices) and prices[i].get('price') not in (None, '') else ''
        rows.append(f'<tr><td>{e(str(p or x["product"]))}</td><td class="n">{Decimal(str(x.get("qty") or 0)).normalize():f}</td>'
                    f'<td>{f"<input name=p{i} value={val} inputmode=decimal>" if open_ else e(str(val))}</td></tr>')
    h.append('<form method="post"><table><tr><th>Item</th><th class="n">Quantity</th><th>Your unit price (before VAT)</th></tr>' + ''.join(rows) + '</table>')
    if open_:
        h.append(f'<div><label>Your quote number</label><input name="reference" value="{e(q.reference if q else "")}"></div>'
                 f'<div><label>Delivery (days)</label><input name="lead_days" value="{q.lead_days if q else ""}" inputmode="numeric"></div>'
                 f'<div><label>Valid until (YYYY-MM-DD)</label><input name="valid_until" value="{q.valid_until.isoformat() if q and q.valid_until else ""}"></div>'
                 f'<div><label>Currency (empty: {e(getattr(supplier, "currency", "") or "ours")})</label><input name="currency" value="{e(q.currency if q else "")}"></div>'
                 f'<div><label>Note</label><textarea name="note">{e(q.note if q else "")}</textarea></div>'
                 f'<button class="a big">{"Update my quote" if q else "Send my quote"}</button></form>')
    else:
        h.append('</form><p class="m">This request is closed.</p>')
    if q:
        h.append(f'<p>Your quote: <b>{_money(q.total, q.currency)}</b>' + (f' – sent {q.submitted_at:%d/%m/%Y %H:%M}' if q.submitted_at else '') + '</p>')
    return ''.join(h)


@method_decorator(csrf_exempt, name='dispatch')
class RfqPage(Public):
    def _ctx(self, request):
        tok = request.GET.get('t', '')
        d = read(tok)
        if d is None or d['k'] != 'purchase.rfq' or not d.get('p'):
            return None, None, tok
        from ZeoMasters.models import Partner
        from ZeoPurchase.models import Rfq
        rfq = Rfq.objects.filter(pk=d['i']).first()
        sup = Partner.objects.filter(pk=d['p']).first()
        if rfq is None or sup is None or not rfq.suppliers.filter(pk=sup.pk).exists():
            return None, None, tok
        return rfq, sup, tok

    def get(self, request):
        rfq, sup, tok = self._ctx(request)
        if rfq is None:
            return page('Request for quotation', note('This link is not valid.', True))
        return page(f'RFQ {rfq.number}', rfq_body(rfq, sup, tok))

    def post(self, request):
        rfq, sup, tok = self._ctx(request)
        if rfq is None:
            return page('Request for quotation', note('This link is not valid.', True))
        from ZeoPurchase import gaps as PG
        msg = err = ''
        try:
            PG.portal_quote(rfq, sup, request.POST)
            msg = 'Thank you – your quote is sent.'
        except AppError as ex:
            err = ex.message
        except Exception as ex:   # noqa: BLE001
            err = getattr(ex, 'message', str(ex))
        rfq.refresh_from_db()
        return page(f'RFQ {rfq.number}', rfq_body(rfq, sup, tok, msg, err))
