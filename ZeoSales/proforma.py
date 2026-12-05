"""v1.103.0 the pro-forma invoice between the quotation and the tax invoice, and the part invoice of a quotation / order.

What is billed: the whole quotation (what is left), a percentage of it, or an amount with or without VAT.
How it reads: all the lines of the quotation (each at its share of the quantity) or one line with a description the user types
(empty: "50% invoice against quotation SQ-0001").
No double billing: a part invoice counts as that share of every line of the quotation (the line's invoiced quantity); the next invoice
bills what is left, and the invoices never go over the quotation."""
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from . import services as S
from .models import Order, ProForma

D0 = Decimal('0')
Q4 = Decimal('0.0001')
CONF = ('confirmed', 'part_delivered', 'delivered')
OPEN = ('quote', 'sent') + CONF
must, r2 = S.must, S.r2


def _n(x):
    return S.num(x)


def _whole(o):
    """the net and the total of the quotation (its item lines – no sections, notes or optional rows)"""
    net = vat = D0
    for ln in o.lines.all():
        n_, v_ = S._line_amounts(ln, ln.qty)
        net += n_
        vat += v_
    return net, net + vat


def _left(o):
    net = vat = D0
    for ln in o.lines.all():
        n_, v_ = S._line_amounts(ln, max(D0, Decimal(ln.qty) - ln.invoiced_qty))
        net += n_
        vat += v_
    return net, net + vat


def label(o):
    return o.quote_number or o.number


def default_description(o, bill, percent=None, amount=None, with_vat=True):
    ref = f'quotation {o.quote_number}' if o.quote_number else f'order {o.number}'
    if bill == 'percent':
        return f'{_n(percent)}% invoice against {ref}'
    if bill == 'amount':
        return f'Part invoice of {Decimal(amount):,.2f} {"with" if with_vat else "before"} VAT against {ref}'
    return f'Invoice against {ref}'


def plan(o, bill='full', percent=None, amount=None, with_vat=True):
    """[(line, qty)] to bill: the whole quotation (what is left), a % of it or an amount (with / without VAT) → (picked, share of the quotation)"""
    must(o.billing not in ('milestone', 'recurring'), 'This order is invoiced by its milestones or every period – not by a part of the quotation.')
    ls = list(o.lines.select_related('product'))
    must(ls, 'The quotation has no lines.')
    q_net, q_total = _whole(o)
    l_net, l_total = _left(o)
    must(l_total > 0 or l_net > 0, 'Everything on this quotation is invoiced.')
    if bill == 'full':
        picked = [(ln, Decimal(ln.qty) - ln.invoiced_qty) for ln in ls if Decimal(ln.qty) - ln.invoiced_qty > 0]
        return picked, (l_total / q_total if q_total else Decimal(1))
    if bill == 'percent':
        p = Decimal(str(percent or 0))
        must(0 < p <= 100, 'Enter the percentage of the quotation (more than 0, up to 100).', 'percent')
        f = p / 100
    elif bill == 'amount':
        a = Decimal(str(amount or 0))
        must(a > 0, 'Enter the amount to invoice.', 'amount')
        base = q_total if with_vat else q_net
        must(base > 0, 'The quotation is 0.')
        f = a / base
    else:
        raise S.SalesError('Choose what to bill: the whole quotation, a percentage or an amount.')
    left_pct = (l_total / q_total * 100) if q_total else D0
    must(f * q_total <= l_total + Decimal('0.01'),
         f'Only {l_total:,.2f} ({_n(left_pct.quantize(Decimal("0.01"), rounding='ROUND_HALF_UP'))}% of the quotation) is left to invoice – {(f * q_total):,.2f} is more than that.',
         'percent' if bill == 'percent' else 'amount')
    picked = []
    for ln in ls:
        left = Decimal(ln.qty) - ln.invoiced_qty
        if left <= 0:
            continue
        q = min(left, (Decimal(ln.qty) * f).quantize(Q4, ROUND_HALF_UP))
        if q > 0:
            picked.append((ln, q))
    must(picked, 'Nothing to invoice.')
    # the lines' shares are rounded to the quantity's 4 decimals: the line with the smallest unit price takes up the difference, so the
    # invoice is the share asked for (500.00, not 500.02)
    target = r2(q_net * f)
    got = sum((S._line_amounts(ln, q)[0] for ln, q in picked), D0)
    if got != target:
        def unit(ln):
            return Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100)
        cands = [i for i, (ln, q) in enumerate(picked) if unit(ln) > 0]
        if cands:
            i = min(cands, key=lambda k: unit(picked[k][0]))
            ln, q = picked[i]
            q2 = (q + (target - got) / unit(ln)).quantize(Q4, ROUND_HALF_UP)
            q2 = max(D0, min(Decimal(ln.qty) - ln.invoiced_qty, q2))
            picked[i] = (ln, q2)
            picked = [(a, b) for a, b in picked if b > 0]
    return picked, f


def one_line_nets(o, picked, bill, f):
    """one line: the exact share of the quotation by VAT code (50% of 1,500.00 is 750.00 – not the sum of the rounded line shares);
    the whole quotation (what is left) is the sum of what is left on the lines"""
    out = {}
    if bill == 'full':
        for ln, q in picked:
            out[ln.tax_code or ''] = out.get(ln.tax_code or '', D0) + S._line_amounts(ln, q)[0]
        return out
    for ln in o.lines.all():
        out[ln.tax_code or ''] = out.get(ln.tax_code or '', D0) + S._line_amounts(ln, ln.qty)[0] * f
    left = {}
    for ln, q in picked:
        left[ln.tax_code or ''] = left.get(ln.tax_code or '', D0) + S._line_amounts(ln, Decimal(ln.qty) - ln.invoiced_qty)[0]
    return {k: min(r2(v), left.get(k, D0)) for k, v in out.items() if k in left}


def preview(o, picked, lines_mode='copy', description='', nets=None):
    """the lines as they will read on the pro-forma / the invoice, and the totals"""
    rows, net, vat, by_code = [], D0, D0, {}
    for ln, q in picked:
        n_, v_ = S._line_amounts(ln, q)
        net += n_
        vat += v_
        if lines_mode == 'one':
            c = by_code.setdefault(ln.tax_code or '', [D0, D0])
            c[0] += n_
            c[1] += v_
        else:
            rows.append({'line': ln.pk, 'description': ln.description, 'qty': str(q), 'price': str(ln.price), 'discount': str(ln.discount or 0),
                         'tax_code': ln.tax_code, 'net': str(n_), 'vat': str(v_)})
    if lines_mode == 'one' and nets:
        net = vat = D0
        by_code = {}
        for code, n_ in nets.items():
            v_ = r2(n_ * S.vat_rate(code) / 100)
            by_code[code] = [n_, v_]
            net += n_
            vat += v_
    for code, (n_, v_) in by_code.items():
        rows.append({'description': description + (f' ({code})' if len(by_code) > 1 and code else ''), 'qty': '1', 'price': str(n_), 'discount': '0',
                     'tax_code': code, 'net': str(n_), 'vat': str(v_)})
    return rows, r2(net), r2(vat), r2(net + vat)


def _gate(o, user):
    S.must_invoicing()
    from . import credit as CR
    CR.gate(o, 'invoice', user)
    must(o.kind != 'blanket', 'A blanket order is not invoiced – make a call-off.')
    must(not (o.hold_id and o.hold.blocks in ('both', 'invoice')), f'On hold ({o.hold}) – release the hold first.' if o.hold_id else '')


def _confirmed(o, user):
    """a quotation is confirmed first (it becomes the sales order); approval or a credit hold stops here with the reason"""
    if o.status in ('quote', 'sent'):
        S.confirm(o, user)
        o.refresh_from_db()
    must(o.status in CONF, f'{label(o)} is {o.get_status_display().lower()} – it is invoiced once the order is confirmed'
         + (' (approved by the sales manager).' if o.status in ('approval', 'hold', 'credit') else '.'))
    return o


@transaction.atomic
def invoice_part(o, user=None, on=None, bill='full', percent=None, amount=None, with_vat=True, lines_mode='copy', description=''):
    """the tax invoice of the whole quotation, a % of it or an amount, with its lines or one line (a quotation is confirmed first)"""
    o = Order.objects.select_for_update().get(pk=o.pk)
    must(o.status in OPEN, f'{label(o)} is {o.get_status_display().lower()} – it is not invoiced.')
    o = _confirmed(o, user)
    _gate(o, user)
    picked, f = plan(o, bill, percent, amount, with_vat)
    desc = (description or '').strip() or default_description(o, bill, percent, amount, with_vat)
    now = {ln.pk: q for ln, q in picked}
    done = all(Decimal(ln.qty) - ln.invoiced_qty - now.get(ln.pk, D0) <= 0 for ln in o.lines.all())
    inv = S._post_invoice([(o, picked)], on or timezone.localdate(), user, summary=desc if lines_mode == 'one' else None,
                          kind='invoice' if done else 'progress', summary_net=one_line_nets(o, picked, bill, f) if lines_mode == 'one' else None)[0]
    S.app().event('order', o.pk, f'{"Invoice" if done else "Part invoice"} {inv.doc_number} of {inv.total:,.2f}', user)
    return inv


def _fill(pf):
    o = pf.order
    picked, f = plan(o, pf.bill, pf.percent, pf.amount, pf.amount_with_vat)
    if pf.lines_mode == 'one' and not (pf.description or '').strip():
        pf.description = default_description(o, pf.bill, pf.percent, pf.amount, pf.amount_with_vat)
    nets = one_line_nets(o, picked, pf.bill, f) if pf.lines_mode == 'one' else None
    pf.lines, pf.net, pf.vat, pf.total = preview(o, picked, pf.lines_mode, pf.description, nets)
    return pf


def check(pf, user=None):
    """a pro-forma being saved: its quotation is open; the bill is worked out again"""
    must(pf.order_id, 'Choose the quotation / order.', 'order')
    must(pf.order.status in OPEN, f'{label(pf.order)} is {pf.order.get_status_display().lower()} – a pro-forma is made of an open quotation or order.', 'order')
    if not pf.date:
        pf.date = timezone.localdate()
    if not pf.valid_until:
        pf.valid_until = pf.order.valid_until
    _fill(pf)
    if not pf.number:
        pf.number = S.app().next_number('proforma', 'PI', on=getattr(pf, 'date', None))
    return pf


@transaction.atomic
def make(o, user=None, bill='full', percent=None, amount=None, with_vat=True, lines_mode='copy', description='', on=None, notes=''):
    must(o.status in OPEN, f'{label(o)} is {o.get_status_display().lower()} – a pro-forma is made of an open quotation or order.')
    pf = ProForma(order=o, date=on or timezone.localdate(), bill=bill, percent=Decimal(str(percent or 0)), amount=Decimal(str(amount or 0)),
                  amount_with_vat=bool(with_vat), lines_mode=lines_mode if lines_mode in ('copy', 'one') else 'copy', description=(description or '').strip()[:255],
                  notes=notes or '', created_by=user if getattr(user, 'pk', None) else None)
    check(pf, user)
    pf.save()
    S.app().event('order', o.pk, f'Pro-forma {pf.number} of {pf.total:,.2f}', user)
    return pf


@transaction.atomic
def to_invoice(pf, user=None, on=None):
    """the pro-forma becomes the tax invoice: the same bill and lines (what is left on the quotation is checked again)"""
    pf = ProForma.objects.select_for_update().get(pk=pf.pk)
    must(pf.status in ('draft', 'sent'), f'{pf.number} is {pf.get_status_display().lower()}.')
    inv = invoice_part(pf.order, user, on, pf.bill, pf.percent, pf.amount, pf.amount_with_vat, pf.lines_mode, pf.description)
    pf.status, pf.invoice, pf.invoice_number = 'invoiced', inv, inv.doc_number
    pf.save(update_fields=['status', 'invoice', 'invoice_number'])
    S.app().event('order', pf.order_id, f'Pro-forma {pf.number} → tax invoice {inv.doc_number}', user)
    return inv


def pdf(pf):
    from .export_pdf import _doc
    o = pf.order
    cur = o.currency or S.settings().currency
    head = [('Pro-forma number', pf.number), ('Date', f'{pf.date:%d/%m/%Y}' if pf.date else ''), ('Quotation / order', label(o)),
            ('Customer', str(o.partner)), ('Customer TRN', getattr(o.partner, 'tax_id', '') or ''),
            ('Valid until', f'{pf.valid_until:%d/%m/%Y}' if pf.valid_until else ''), ('Currency', cur)]
    if pf.bill != 'full':
        q_net, q_total = _whole(o)
        head.append(('Quotation total with VAT', f'{q_total:,.2f}'))
        head.append(('Billed now', f'{_n(pf.percent)}% of the quotation' if pf.bill == 'percent'
                     else f'{pf.amount:,.2f} {"with" if pf.amount_with_vat else "before"} VAT'))
    rows = [[x.get('description', ''), _n(Decimal(x.get('qty') or 0)), f'{Decimal(x.get("price") or 0):,.2f}', _n(Decimal(x.get('discount') or 0)),
             x.get('tax_code', ''), f'{Decimal(x.get("net") or 0):,.2f}', f'{Decimal(x.get("vat") or 0):,.2f}'] for x in pf.lines]
    return _doc(f'Pro-forma invoice {pf.number}', head, ['Description', 'Qty', 'Price', 'Disc. %', 'VAT', 'Net', 'VAT amount'],
                [62, 14, 24, 14, 14, 26, 24], rows, [['Total', '', '', '', '', f'{pf.net:,.2f}', f'{pf.vat:,.2f}'], ['Total with VAT', '', '', '', '', f'{pf.total:,.2f}', '']],
                ['This pro-forma is not a tax invoice; the tax invoice follows when it is paid or the goods or services are supplied.']
                + ([pf.notes] if pf.notes else []))
