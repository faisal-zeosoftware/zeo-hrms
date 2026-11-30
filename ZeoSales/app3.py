"""v1.105.4 Sales: revisions of quotations and orders, reminders before a quotation expires, free-of-charge lines (bonus goods, samples and
gifts with the deemed supply), documents by WhatsApp and by link (deliveries and the payment on the customer's page)."""
from zeo.appkit.engine import Act, Reg
from zeo.appkit.features import Feature as _F, counts as _counts

from . import gaps as G
from .app import ALL, BILL, MGR, PAGE, USERS, VIEW, app, run
from .models import Order, OrderLine, SalesRevision, SampleIssue

R = app.reg


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


app.settings_fields = tuple(app.settings_fields) + ('quote_remind_days', 'payment_link', 'samples_account', 'deemed_vat', 'gift_limit')
_rl = app.regs['line']
_rl.form = tuple(_rl.form) + ('foc',)
_rl.cols = tuple(_rl.cols) + ('foc',)

_ro = app.regs['order']
_ro.info = tuple(_ro.info) + ('revision', 'revise_reason')


def a_revise(o, request, f):
    run(lambda: G.revise(o, f.s('reason'), request.user))
    return {'message': f'{o.quote_number or o.number} is revision {o.revision} – change it, then send / confirm it again. Revision {o.revision - 1} is kept.'}


_old_extra = _ro.extra


def order_extra4(o, request):
    out = dict((_old_extra(o, request) if _old_extra else {}) or {})
    if o.revision:
        ch = G.compare(o)
        revs = [{'revision': v.revision, 'at': v.at.strftime('%d/%m/%Y %H:%M'), 'by': str(v.by or ''), 'reason': v.reason, 'was': v.get_status_was_display() if hasattr(v, 'get_status_was_display') else v.status_was,
                 'total': float(v.total), '_url': f'{PAGE}r/revision/{v.pk}'} for v in o.revisions.all()]
        out['tables'] = list(out.get('tables') or []) + [
            tbl(f'Changes since revision {o.revision - 1}', [('item', 'Item', 'text'), ('change', 'Change', 'text'), ('was_qty', 'Was qty', 'text'), ('now_qty', 'Now qty', 'text'),
                                                           ('was_price', 'Was price', 'text'), ('now_price', 'Now price', 'text')], ch),
            tbl('Revisions', [('revision', 'Revision', 'number'), ('at', 'Kept on', 'text'), ('by', 'By', 'text'), ('reason', 'Why', 'text'), ('was', 'Status then', 'text'),
                              ('total', 'Total then', 'number')], revs)]
    foc = [ln for ln in o.lines.all() if getattr(ln, 'foc', '')]
    if foc:
        out['warnings'] = list(out.get('warnings') or []) + [f'{len(foc)} free-of-charge line(s): ' + ', '.join(f'{ln.description} ({ln.get_foc_display().lower()})' for ln in foc)]
    return out


_ro.extra = order_extra4
_ro.actions = list(_ro.actions) + [Act('revise', 'Revise', a_revise, lambda o, r: o.status in G.REVISABLE and app.any(r, *USERS),
                                       fields=(('reason', 'Why (the customer asked …)', 'text', True),),
                                       confirm='The version as it is now is kept; the document goes back to a quotation to change and send again.')]


def rev_extra(o, request):
    s = o.snapshot or {}
    return {'tables': [tbl(f'Revision {o.revision} as it was', [('item', 'Item', 'text'), ('qty', 'Quantity', 'text'), ('price', 'Price', 'text'),
                                                                ('discount', 'Discount %', 'text'), ('net', 'Net', 'text')], s.get('lines', []))]}


R(Reg('revision', SalesRevision, 'Revision', 'Quotation and order revisions', 'Sales', cols=('order', 'revision', 'at', 'by', 'reason', 'status_was', 'total'),
      form=(), manage=MGR, view=ALL, create='none', search=('order__number', 'order__quote_number', 'reason'), filters=(), title='order', subtitle='revision',
      extra=rev_extra, files=False, edit_when=lambda o: False,
      help='Each revision of a quotation or order as it was before it changed: lines, prices, totals and why.'))
R(Reg('sample', SampleIssue, 'Sample / gift given', 'Samples and gifts given', 'Sales', cols=('date', 'partner', 'product', 'qty', 'value', 'year_total', 'deemed', 'vat', 'journal'),
      form=(), manage=MGR, view=ALL, create='none', search=('partner__name', 'product__name', 'delivery'), filters=('partner',), title='partner', subtitle='date',
      files=False, edit_when=lambda o: False,
      help='Free-of-charge sample / gift lines delivered: their cost to samples and gifts; above the yearly limit per customer the VAT of the deemed supply.'))

_d0 = app.daily


def daily4():
    out = _d0() if _d0 else {}
    out = dict(out or {})
    out.update(G.daily())
    return out


app.daily = daily4

from ZeoMasters import doclinks as _DL   # noqa: E402
_DL.add_whatsapp(app, 'order', 'sales.order', USERS, when=lambda o, r: o.status not in ('cancelled', 'merged'))
_DL.add_whatsapp(app, 'tax_invoice', 'sales.tax_invoice', BILL, when=lambda o, r: o.status != 'cancelled')

app.features += [
    _F('revisions', 'Quotation and order revisions', 'Quotations', 'Revise a sent quotation or a confirmed order (nothing delivered): the version as it was '
       'is kept and compared.', standard=True, regs=('revision',)),
    _F('quote_reminders', 'Quotation follow-up', 'Quotations', 'The salesperson is reminded before a sent quotation expires.', standard=True,
       settings=('quote_remind_days',)),
    _F('foc', 'Free of charge, samples and gifts', 'Billing', 'Bonus goods and samples / gifts on an order at no price; the cost of samples to samples and '
       'gifts, with the VAT of a deemed supply above the yearly limit per customer.', regs=('sample',), fields={'line': ('foc',)},
       settings=('samples_account', 'deemed_vat', 'gift_limit'), in_use=_counts(SampleIssue, lambda: OrderLine.objects.exclude(foc='').count())),
    _F('pay_link', 'Online payment link', 'Billing', 'The customer pays from the document link (WhatsApp / e-mail): the payment page of your provider.',
       settings=('payment_link',), in_use=lambda: int(bool(__import__('ZeoSales.services', fromlist=['settings']).settings().payment_link))),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
