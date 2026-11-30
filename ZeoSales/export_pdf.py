"""v1.83.3.2 export documents: the commercial invoice of an order and the packing list of a delivery (HS codes, country of origin, weights,
Incoterm, ports, packages with their SSCC)."""
import io
from decimal import Decimal

D0 = Decimal(0)


def _company():
    """the company name, address and TRN of the print settings"""
    try:
        from PrintTemplates.contexts import branding, company_ctx
        co = company_ctx(None, 'en', branding())
        sub = ' · '.join(x for x in [co.get('address') or '', (f'TRN {co["trn"]}' if co.get('trn') else '')] if x)
        return co.get('name') or '', sub
    except Exception:   # noqa: BLE001
        from django.db import connection
        return connection.schema_name, ''


def _doc(title, head, cols, widths, rows, totals, notes):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    buf = io.BytesIO()
    st = getSampleStyleSheet()
    small = st['BodyText'].clone('s', fontSize=8, leading=10)
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=14 * mm, title=title)
    from xml.sax.saxutils import escape
    name, sub = _company()
    el = [Paragraph(f'<b>{escape(name)}</b>', st['Title'])] + ([Paragraph(escape(sub), small)] if sub else []) + [Paragraph(escape(title), st['Heading2'])]
    ht = Table([[Paragraph(f'<b>{k}</b>', small), Paragraph(escape(str(v or '')), small)] for k, v in head], colWidths=[45 * mm, 137 * mm])
    ht.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]))
    el += [ht, Spacer(1, 5 * mm)]
    data = [[Paragraph(f'<b>{c}</b>', small) for c in cols]] + [[Paragraph(escape(str(x)), small) for x in r] for r in rows] + \
        [[Paragraph(f'<b>{x}</b>', small) for x in r] for r in totals]
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.3, colors.grey), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8eaf2')), ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    el += [t, Spacer(1, 5 * mm)] + [Paragraph(n, small) for n in notes]
    doc.build(el)
    return buf.getvalue()


def _m(x):
    return f'{Decimal(x or 0):,.2f}'


def commercial_invoice(o):
    from . import services as S
    cur = o.currency or S.settings().currency
    p = o.partner
    head = [('Order', o.number), ('Date', f'{o.date:%d/%m/%Y}'), ('Customer PO', o.reference), ('Buyer', f'{p}'), ('Buyer address', ', '.join(x for x in (p.address, p.city, p.country) if x)),
            ('Buyer TRN', getattr(p, 'tax_id', '')), ('Incoterm', o.get_incoterm_display() if o.incoterm else ''), ('Port of loading', o.port_of_loading),
            ('Destination', o.destination), ('Currency', cur)]
    rows, net, kg = [], D0, D0
    for ln in o.lines.filter(optional=False).select_related('product'):
        pr = ln.product
        w = Decimal(ln.qty) * Decimal(getattr(pr, 'weight_kg', None) or 0)
        kg += w
        net += ln.net
        rows.append([ln.customer_code or (pr.number if pr else ''), ln.description, getattr(pr, 'hs_code', '') or '', getattr(pr, 'country_of_origin', '') or '',
                     S.num(ln.qty), _m(Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100)), _m(ln.net), S.num(w)])
    totals = [['', 'Total', '', '', '', '', _m(net), S.num(kg)], ['', 'VAT', '', '', '', '', _m(o.vat), ''], ['', 'Total with VAT', '', '', '', '', _m(o.total), '']]
    return _doc(f'Commercial invoice – order {o.number}', head, ['Code', 'Description', 'HS code', 'Origin', 'Qty', 'Unit price', f'Amount ({cur})', 'Weight (kg)'],
                [20, 52, 20, 18, 14, 20, 22, 16], rows, totals,
                ['The goods are of the origin shown. The tax invoice is issued by Accounting.'])


def packing_list(dv):
    from . import services as S
    o = dv.order
    head = [('Delivery', dv.number or dv.stock_number), ('Date', f'{dv.date:%d/%m/%Y}'), ('Order', o.number), ('Customer PO', o.reference), ('Consignee', f'{o.partner}'),
            ('Carrier', str(dv.carrier or '')), ('Tracking number', dv.tracking_no), ('Incoterm', o.get_incoterm_display() if o.incoterm else ''), ('Destination', o.destination)]
    rows, tw = [], D0
    lines = {ln.pk: ln for ln in o.lines.select_related('product')}
    pkgs = list(dv.packages.all())
    if pkgs:
        for k in pkgs:
            tw += k.weight
            for x in k.lines or []:
                ln = lines.get(int(x['line']))
                pr = ln.product if ln else None
                rows.append([k.sscc, k.get_kind_display(), ln.description if ln else '', getattr(pr, 'hs_code', '') or '', S.num(x['qty']), S.num(k.weight)])
    else:
        for x in dv.lines or []:
            ln = lines.get(int(x['line']))
            pr = ln.product if ln else None
            w = Decimal(str(x['qty'])) * Decimal(getattr(pr, 'weight_kg', None) or 0)
            tw += w
            rows.append(['', '', ln.description if ln else '', getattr(pr, 'hs_code', '') or '', S.num(x['qty']), S.num(w)])
    totals = [['', f'{len(pkgs)} package(s)' if pkgs else '', '', '', '', S.num(tw)]]
    return _doc(f'Packing list – {dv.number or dv.stock_number}', head, ['SSCC', 'Package', 'Description', 'HS code', 'Qty', 'Gross weight (kg)'],
                [40, 18, 62, 22, 16, 24], rows, totals, [])
