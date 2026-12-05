"""v1.83.0 Garage printed documents (reportlab, the company letterhead from the Company profile, Arabic shaped):
- Job card – the workshop copy: customer, vehicle, check-in (odometer, fuel, keys, belongings, damage, checklist), concern, the work and
  parts to do (no prices), technicians, and the signatures at check-in and at delivery;
- Estimate – to the customer for approval: every line with price, VAT and who pays, approved / declined, the insurer's and the customer's share;
- Quotation – the formal offer to the payer (the customer, or the insurance company for an insurance job) with validity and terms;
- Tax invoice – the job's invoices from Accounting with the vehicle, job card, odometer and the paid / balance.
GET /zeo-garage/api/r/job/<pk>/pdf/?doc=jobcard|estimate|quotation|invoice"""
import datetime
import io

from django.http import Http404, HttpResponse
from django.utils import timezone

from zeo.appkit.engine import guard
from zeo.appkit.views import Base, get_reg
from ZeoCRM.pdf import _company, _font, _img, _profile, _sh

INK, MUTED, LINE, SOFT = '#1f2430', '#5b6170', '#c9cfdd', '#f4f6fb'
ACCENT = '#b3243c'          # the Garage colour (the sunset theme)
DOCS = (('jobcard', 'Job card'), ('estimate', 'Estimate'), ('quotation', 'Quotation'), ('invoice', 'Tax invoice'))
VALID_DAYS = 15
TERMS = ('Prices are in UAE dirhams and include the work and parts listed. VAT is charged at the standard rate. '
         'Parts prices can change if the supplier\'s price changes before approval. Additional work found during the repair is done only after your approval. '
         'Vehicles not collected within 3 days of the "ready" message may be charged for parking. Old parts are returned on request at delivery.')


def user_name(u):
    full = (u.get_full_name() if hasattr(u, 'get_full_name') else '') or ''
    return full.strip() or getattr(u, 'username', '') or getattr(u, 'email', '') or str(u)


def money(v):
    return f'{float(v or 0):,.2f}'


def qty(v):
    return f'{float(v or 0):g}'


import contextvars as _cv   # noqa: E402
_LANG = _cv.ContextVar('zeo_garage_print_lang', default='')   # v1.106.16 (QA 11) 'ar' / 'both': every label in English and Arabic


def _bi(label):
    """v1.106.16 (QA 11) the label with its Arabic under it in an Arabic or bilingual print"""
    if _LANG.get('') not in ('ar', 'both') or not label:
        return label
    try:
        from zeo.appkit.proprint import ar_of
        a = ar_of(str(label))
    except Exception:   # noqa: BLE001
        a = ''
    return f'{label}\n{a}' if a else label


def _P():
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    reg_f, bold_f = _font()

    def P(t, size=9, bold=False, color=INK, align=0):
        return Paragraph(_sh(str(t if t is not None else '')).replace('\n', '<br/>'),
                         ParagraphStyle('x', fontName=bold_f if bold else reg_f, fontSize=size, leading=size * 1.32, textColor=colors.HexColor(color), alignment=align))
    return P


def _table(data, widths, style=()):
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1 if style == 'grid' else 0)
    st = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2)]
    if style == 'grid':
        from reportlab.lib import colors
        st += [('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(ACCENT)), ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor(SOFT)]),
               ('LINEBELOW', (0, -1), (-1, -1), 0.6, colors.HexColor(LINE)), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]
    elif style:
        st += list(style)
    t.setStyle(TableStyle(st))
    return t


def grid(P, head, rows, widths, right=()):
    data = [[P(_bi(h), 7.8, True, '#ffffff', 2 if i in right else 0) for i, h in enumerate(head)]]
    for r in rows:
        data.append([c if not isinstance(c, (str, int, float)) else P(c, 8.3, align=2 if i in right else 0) for i, c in enumerate(r)])
    return _table(data, widths, 'grid')


def head(P, title, number, sub=''):
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Spacer
    comp, prof = _company(), _profile()
    name = getattr(prof, 'legal_name', '') or getattr(comp, 'name', '') or 'Company'
    left = [P(name, 14, True)]
    for line in ((getattr(prof, 'po_box', '') and f'P.O. Box {prof.po_box}'), getattr(prof, 'phone', ''), getattr(prof, 'email', ''), getattr(prof, 'website', ''),
                 (getattr(prof, 'tax_id', '') and f'TRN {prof.tax_id}'), getattr(prof, 'letterhead_header', '')):
        if line:
            left.append(P(line, 8.3, color=MUTED))
    right = [P(title.upper(), 17, True, ACCENT, 2)] + ([P(_bi(title).split('\n', 1)[1], 12, True, ACCENT, 2)] if '\n' in _bi(title) else []) + [P(number, 12, True, align=2)]
    if sub:
        right.append(P(sub, 8.5, color=MUTED, align=2))
    logo = _img(getattr(comp, 'logo', None))
    if logo:
        right.insert(0, Image(logo, width=38 * mm, height=17 * mm, kind='proportional', hAlign='RIGHT'))
    t = _table([[left, right]], (108, 70), (('LINEBELOW', (0, 0), (-1, 0), 1, colors.HexColor(ACCENT)), ('BOTTOMPADDING', (0, 0), (-1, 0), 8)))
    return [t, Spacer(1, 5 * mm)], name, prof


def kv(P, pairs, cols=2, total=178):
    pairs = [(k, v) for k, v in pairs if v not in (None, '', 'None')]
    rows, w = [], total / cols
    for i in range(0, len(pairs), cols):
        row = []
        for k, v in pairs[i:i + cols]:
            row += [P(_bi(k), 7.8, color=MUTED), P(v, 9)]
        while len(row) < cols * 2:
            row += ['', '']
        rows.append(row)
    return _table(rows or [['']], [w * 0.36, w * 0.64] * cols if rows else [total])


def box(P, title, body, width=178):
    """a titled panel"""
    from reportlab.lib import colors
    return _table([[P(_bi(title), 8.5, True, ACCENT)], [body]], (width,), (('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor(LINE)),
                                                                       ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(SOFT)),
                                                                       ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6)))


def party_block(P, p, label='Customer'):
    out = [P(_bi(label), 7.8, color=MUTED), P(p.name if p else '', 11, True)]
    if p:
        if p.legal_name and p.legal_name != p.name:
            out.append(P(p.legal_name, 8.8))
        addr = ', '.join(x for x in (p.address, p.city, p.country) if x)
        for line in (addr, ' · '.join(x for x in (p.mobile, p.phone, p.email) if x), (p.tax_id and f'TRN {p.tax_id}')):
            if line:
                out.append(P(line, 8.6))
    return out


def vehicle_pairs(j):
    v = j.vehicle
    plate = ' '.join(x for x in (v.plate_emirate, v.plate_code, v.plate) if x)
    brand, model = str(v.brand or ''), str(v.model or '')
    name = model if brand and model.lower().startswith(brand.lower()) else ' '.join(x for x in (brand, model) if x)
    return [('Vehicle', ' '.join(x for x in (name, str(v.year or '')) if x)), ('Plate', plate), ('VIN / chassis', v.vin),
            ('Colour', v.colour), ('Fuel / gearbox', ' / '.join(x for x in (v.get_fuel_display() if v.fuel else '', v.get_gearbox_display() if v.gearbox else '') if x)),
            ('Odometer in', f'{j.odometer_in:,} km' if j.odometer_in else '')]


def job_pairs(j):
    return [('Job card', j.number), ('Date', j.date.strftime('%d/%m/%Y') if j.date else ''), ('Job type', j.get_job_type_display()),
            ('Service advisor', user_name(j.advisor) if j.advisor_id else ''), ('Bay', str(j.bay or '')),
            ('Promised', timezone.localtime(j.promised).strftime('%d/%m/%Y %H:%M') if j.promised else ''),
            ('Claim no.', j.claim_no if j.is_insurance else ''), ('Insurer', str(j.insurer or '') if j.is_insurance else '')]


def foot(P, prof, story):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    if getattr(prof, 'letterhead_footer', ''):
        story += [Spacer(1, 5 * mm), P(prof.letterhead_footer, 7.5, color='#8a90a0', align=1)]


def _sig(data):
    """v1.105.2 a signature captured on the tablet (a PNG data URL) as an image, or the empty space to sign"""
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Spacer
    if data and data.startswith('data:image/') and ',' in data:
        import base64
        from io import BytesIO
        try:
            raw = base64.b64decode(data.split(',', 1)[1])
            from PIL import Image as PI
            PI.open(BytesIO(raw)).load()   # a damaged picture prints the empty space instead of failing the PDF
            return Image(BytesIO(raw), width=45 * mm, height=13 * mm, kind='proportional')
        except Exception:   # noqa: BLE001
            pass
    return Spacer(1, 13 * mm)


def signs(P, left_title, right_title, left_note='Name / signature / date', right_note='Name / signature / date', left_sig='', right_sig=''):
    return _table([[[P(_bi(left_title), 9, True), _sig(left_sig), P(_bi(left_note), 7.8, color=MUTED)],
                     [P(_bi(right_title), 9, True), _sig(right_sig), P(_bi(right_note), 7.8, color=MUTED)]]], (89, 89),
                  (('LINEABOVE', (0, 0), (0, 0), 0, '#ffffff'),))


def _lines(j, priced=True, include_declined=True):
    qs = j.lines.select_related('service', 'product', 'technician__employee').order_by('pk')
    return [ln for ln in qs if include_declined or ln.status != 'declined']


def _kind_label(ln):
    return {'labour': 'Labour', 'part': 'Part', 'other': 'Consumable', 'sublet': 'Sublet'}.get(ln.kind, ln.kind)


# ------------------------------------------------------------------ job card
def job_card(j, P, story):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    h, name, prof = head(P, 'Job card', j.number, j.get_status_display())
    story += h
    story += [_table([[party_block(P, j.customer), kv(P, job_pairs(j), 1, 70)]], (108, 70)), Spacer(1, 4 * mm)]
    story += [box(P, 'Vehicle', kv(P, vehicle_pairs(j), 2, 166)), Spacer(1, 3 * mm)]
    v = j.vehicle
    if v.driver or v.driver_phone:
        story += [P(f'Driver: {v.driver} {v.driver_phone}'.strip(), 8.6), Spacer(1, 2 * mm)]
    checkin = kv(P, [('Fuel level', j.get_fuel_in_display() if j.fuel_in else ''), ('Keys received', 'Yes' if j.keys else 'No'),
                     ('Spare key', 'Yes' if j.spare_key else 'No'), ('Checked in', timezone.localtime(j.checked_in_at).strftime('%d/%m/%Y %H:%M') if j.checked_in_at else ''),
                     ('Belongings', j.belongings), ('Existing damage', j.damage)], 2, 166)
    story += [box(P, 'Check-in', checkin), Spacer(1, 3 * mm)]
    story += [box(P, 'Customer concern', P(j.concern or '–', 9.2)), Spacer(1, 3 * mm)]
    if j.diagnosis or j.fault_codes.exists():
        codes = ', '.join(f'{f.code} {f.name}'.strip() for f in j.fault_codes.all())
        story += [box(P, 'Diagnosis', P('\n'.join(x for x in (j.diagnosis, codes and f'Fault codes: {codes}') if x), 9)), Spacer(1, 3 * mm)]
    work = [ln for ln in _lines(j) if ln.status != 'declined']
    rows = []
    for i, ln in enumerate(work, 1):
        tech = str(ln.technician) if ln.technician_id else ''
        rows.append([str(i), _kind_label(ln), ln.description, qty(ln.qty), tech, {'done': 'Done', 'approved': 'Approved', 'proposed': 'To approve'}.get(ln.status, ln.status), ''])
    story += [P('Work and parts', 10, True, ACCENT), Spacer(1, 1.5 * mm),
              grid(P, ('#', 'Type', 'Work / part', 'Qty / hrs', 'Technician', 'Status', 'Done ✓'), rows or [['', '', 'No work added yet', '', '', '', '']],
                   (7, 22, 70, 16, 27, 22, 14), right=(3,)), Spacer(1, 4 * mm)]
    techs = sorted({str(t.technician) for t in j.times.select_related('technician__employee')} | {str(t) for t in j.technicians.all()}) if hasattr(j, 'times') else \
        sorted(str(t) for t in j.technicians.all())
    if techs:
        story += [P('Technicians: ' + ', '.join(techs), 8.8), Spacer(1, 3 * mm)]
    ck = [r for r in (j.checkin_list or []) if r.get('ok') is False or r.get('note')]
    if ck:
        story += [P('Check-in checklist – remarks', 9, True, ACCENT), Spacer(1, 1 * mm),
                  grid(P, ('Area', 'Item', 'Remark'), [[r.get('group', ''), r.get('item', ''), ('Not OK. ' if r.get('ok') is False else '') + (r.get('note') or '')] for r in ck],
                       (35, 60, 83)), Spacer(1, 3 * mm)]
    else:
        story += [P(f'Check-in checklist: {len(j.checkin_list or [])} items checked, no remarks.', 8.6, color=MUTED), Spacer(1, 3 * mm)]
    story += [Spacer(1, 3 * mm), P('I authorise the inspection of the vehicle and agree that work is done only after I approve the estimate. '
                                   'Valuables left in the vehicle are at the owner\'s risk.', 8, color=MUTED), Spacer(1, 3 * mm),
              signs(P, 'Customer – at check-in', 'Service advisor', left_note=j.signed_in_by or 'Name / signature / date', left_sig=j.signature_in), Spacer(1, 6 * mm),
              signs(P, 'Quality check', 'Customer – vehicle received at delivery', right_sig=j.signature_out,
                    right_note=(f'{j.signed_out_by} · ' if j.signed_out_by else '') + (f'Odometer out: {j.odometer_out:,} km' if j.odometer_out else 'Odometer out: ____________ km'))]
    foot(P, prof, story)


# ------------------------------------------------------------------ estimate / quotation
def priced_rows(P, lines, show_status=True, show_payer=False):
    rows = []
    for i, ln in enumerate(lines, 1):
        desc = ln.description
        if ln.from_inspection:
            desc += ' (from the inspection)'
        elif ln.suggested:
            desc += ' (suggested)'
        r = [str(i), _kind_label(ln), desc, qty(ln.qty), money(ln.price), f'{float(ln.discount):g}' if ln.discount else '', money(ln.net)]
        if show_payer:
            r.insert(6, {'customer': 'Customer', 'insurer': 'Insurer', 'warranty': 'Warranty'}.get(ln.payer, ln.payer))
        if show_status:
            r.append({'approved': 'Approved', 'done': 'Done', 'declined': 'Declined', 'proposed': 'To approve'}.get(ln.status, ln.status))
        rows.append(r)
    return rows


def sums(lines):
    from decimal import Decimal
    net = sum((Decimal(ln.net) for ln in lines), Decimal(0))
    vat = sum((Decimal(ln.vat) for ln in lines), Decimal(0))
    return net, vat, net + vat


def totals_table(P, pairs, cur='AED'):
    from reportlab.lib import colors
    big = lambda k: k.startswith('Total') and 'excluding' not in k  # noqa: E731
    data = [[P(k, 9, big(k), align=2), P(v, 9, big(k), align=2)] for k, v in pairs]
    t = _table(data, (55, 32), (('LINEABOVE', (0, len(pairs) - 1), (-1, len(pairs) - 1), 0.8, colors.HexColor(ACCENT)),))
    t.hAlign = 'RIGHT'
    return t


def estimate(j, P, story):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    h, name, prof = head(P, 'Estimate', j.number, j.get_status_display())
    story += h
    story += [_table([[party_block(P, j.customer), kv(P, job_pairs(j)[:4] + [('Valid until', (j.date + datetime.timedelta(days=VALID_DAYS)).strftime('%d/%m/%Y'))], 1, 70)]],
                     (108, 70)), Spacer(1, 3 * mm), box(P, 'Vehicle', kv(P, vehicle_pairs(j), 2, 166)), Spacer(1, 3 * mm)]
    if j.concern:
        story += [P('Your concern: ' + j.concern, 8.8), Spacer(1, 3 * mm)]
    lines = _lines(j)
    payer = j.is_insurance
    head_ = ['#', 'Type', 'Work / part', 'Qty', 'Price', 'Disc %'] + (['Payer'] if payer else []) + ['Net', 'Status']
    widths = (7, 21, 55, 10, 18, 11, 17, 19, 20) if payer else (7, 22, 64, 11, 19, 12, 20, 23)
    story += [grid(P, head_, priced_rows(P, lines, True, payer) or [['', '', 'No lines yet', '', '', '', '', '']], widths,
                   right=(3, 4, 5, 7) if payer else (3, 4, 5, 6)), Spacer(1, 3 * mm)]
    live = [ln for ln in lines if ln.status != 'declined']
    net, vat, total = sums(live)
    pairs = [('Subtotal', money(net)), ('VAT', money(vat)), ('Total AED (without declined lines)', money(total))]
    if j.is_insurance:
        pairs += [('Insurance company pays', money(j.insurer_share)), ('Customer pays (incl. excess)', money(j.customer_share))]
    story += [totals_table(P, pairs), Spacer(1, 4 * mm)]
    if j.approved_at:
        story += [box(P, 'Approval', P(f'Approved by {j.approved_by_name or "the customer"}'
                                       + (f' via {j.get_approved_via_display()}' if j.approved_via else '')
                                       + f' on {timezone.localtime(j.approved_at).strftime("%d/%m/%Y %H:%M")}.'
                                       + (' Lines marked "Declined" will not be done.' if any(ln.status == 'declined' for ln in lines) else ''), 9)), Spacer(1, 4 * mm)]
    else:
        story += [P('Please tick the lines you approve and sign below, or reply "APPROVE" on WhatsApp. Lines you do not approve will not be done.', 8.6, color=MUTED),
                  Spacer(1, 4 * mm)]
    story += [P('Terms', 8, True, MUTED), P(TERMS, 7.8, color='#3a4050'), Spacer(1, 5 * mm),
              signs(P, 'For ' + name, 'Approved by the customer', right_note=(f'{j.approved_by_name} · {j.get_approved_via_display()}' if j.approved_at else 'Name / signature / date'),
                    right_sig=j.signature_approval)]   # v1.105.2 the signature given on the approval link
    foot(P, prof, story)


def quotation(j, P, story):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    to_insurer = bool(j.is_insurance and j.insurer_id)
    h, name, prof = head(P, 'Quotation', 'Q-' + j.number, 'Repair quotation for an insurance claim' if to_insurer else '')
    story += h
    valid = (timezone.localdate() + datetime.timedelta(days=VALID_DAYS)).strftime('%d/%m/%Y')
    meta = [('Date', timezone.localdate().strftime('%d/%m/%Y')), ('Valid until', valid), ('Job card', j.number)]
    if to_insurer:
        meta += [('Claim no.', j.claim_no), ('Policy no.', j.policy_no), ('Insured', j.customer.name),
                 ('Accident date', j.accident_date.strftime('%d/%m/%Y') if j.accident_date else ''), ('Surveyor', j.surveyor)]
    story += [_table([[party_block(P, j.insurer if to_insurer else j.customer, 'To'), kv(P, meta, 1, 70)]], (108, 70)), Spacer(1, 3 * mm),
              box(P, 'Vehicle', kv(P, vehicle_pairs(j), 2, 166)), Spacer(1, 3 * mm)]
    lines = [ln for ln in _lines(j) if ln.status != 'declined' and (not to_insurer or ln.payer == 'insurer')]
    story += [P('We are pleased to quote for the following work on the vehicle above:', 9), Spacer(1, 2 * mm),
              grid(P, ('#', 'Type', 'Work / part', 'Qty', 'Price', 'Disc %', 'Net'), priced_rows(P, lines, False) or [['', '', 'No lines', '', '', '', '']],
                   (7, 22, 79, 13, 21, 14, 22), right=(3, 4, 5, 6)), Spacer(1, 3 * mm)]
    net, vat, total = sums(lines)
    pairs = [('Subtotal', money(net)), ('VAT 5%', money(vat)), ('Total AED', money(total))]
    if to_insurer and j.excess:
        from decimal import Decimal
        exc = Decimal(j.excess) * Decimal('1.05')
        pairs = pairs[:2] + [('Total AED', money(total)), ('Less customer excess (incl. VAT)', '-' + money(exc)), ('Total payable by the insurer', money(total - exc))]
    story += [totals_table(P, pairs), Spacer(1, 4 * mm)]
    if to_insurer:
        others = [ln for ln in _lines(j) if ln.status != 'declined' and ln.payer != 'insurer']
        if others:
            story += [P(f'Not included: {len(others)} line(s) paid by the customer or under warranty.', 8.4, color=MUTED), Spacer(1, 3 * mm)]
    story += [P('Terms', 8, True, MUTED), P(f'This quotation is valid for {VALID_DAYS} days. ' + TERMS, 7.8, color='#3a4050'), Spacer(1, 5 * mm),
              signs(P, 'For ' + name, 'Accepted by ' + ('the insurance company' if to_insurer else 'the customer'))]
    foot(P, prof, story)


# ------------------------------------------------------------------ tax invoice
def _invoice_docs(j):
    """v1.93.0 the job's invoices – from ZEO Accounting or a ZEO tax invoice of Sales (#192) – as plain rows in the job's order"""
    from types import SimpleNamespace as NS
    nums = [x.strip() for x in (j.invoice_numbers or '').split(',') if x.strip()]
    out = []
    if not nums:
        return out
    try:
        from ZeoLedger.models import Document
        for d in Document.objects.filter(number__in=nums, kind='invoice').select_related('partner', 'payment_term').prefetch_related('lines__tax'):
            out.append(NS(number=d.number, date=d.date, supply_date=d.supply_date, due_date=d.due_date, payment=d.payment_term.name if d.payment_term_id else '',
                          currency=d.currency or 'AED', partner=d.partner, partner_id=d.partner_id, net=d.net, vat=d.vat, total=d.total, balance=d.balance, notes=d.notes,
                          lines=[(ln.description, ln.qty, ln.price, ln.discount, getattr(ln.tax, 'rate', None) if ln.tax_id else None, ln.net, ln.vat)
                                 for ln in d.lines.all().order_by('pk')]))
    except Exception:   # noqa: BLE001 – Accounting not installed
        pass
    try:
        from ZeoSales.models import TaxInvoice
        for d in TaxInvoice.objects.filter(number__in=nums, kind='invoice').select_related('partner', 'payment_term').prefetch_related('lines'):
            out.append(NS(number=d.number, date=d.date, supply_date=d.date, due_date=d.due_date, payment=d.payment_term.name if d.payment_term_id else '',
                          currency=d.currency or 'AED', partner=d.partner, partner_id=d.partner_id, net=d.net, vat=d.vat, total=d.total, balance=d.total - d.paid,
                          notes='', lines=[(ln.description, ln.qty, ln.price, ln.discount, ln.vat_rate, ln.net, ln.vat) for ln in d.lines.all().order_by('pk')]))
    except Exception:   # noqa: BLE001 – Sales not installed
        pass
    # the same number can exist in ZEO Accounting and as a ZEO tax invoice (two numbering series): keep the job's own – its customer's or insurer's
    parties = {x for x in (getattr(j, 'customer_id', None), getattr(j, 'insurer_id', None)) if x}
    keep = []
    for x in out:
        same = [y for y in out if y.number == x.number]
        if len(same) > 1 and any(y.partner_id in parties for y in same) and x.partner_id not in parties:
            continue
        keep.append(x)
    order = {n: i for i, n in enumerate(nums)}
    return sorted(keep, key=lambda x: order.get(x.number, 99))


def invoice(j, P, story):
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Spacer
    docs = _invoice_docs(j)
    if not docs:
        raise Http404('The job is not invoiced yet.')
    for n, doc in enumerate(docs):
        if n:
            story.append(PageBreak())
        h, name, prof = head(P, 'Tax invoice', doc.number, 'Original')
        story += h
        meta = [('Invoice date', doc.date.strftime('%d/%m/%Y')), ('Supply date', (doc.supply_date or doc.date).strftime('%d/%m/%Y')),
                ('Due date', doc.due_date.strftime('%d/%m/%Y') if doc.due_date else ''), ('Payment', doc.payment),
                ('Job card', j.number), ('Claim no.', j.claim_no if j.is_insurance else ''), ('Currency', doc.currency or 'AED')]
        story += [_table([[party_block(P, doc.partner, 'Bill to'), kv(P, meta, 1, 70)]], (108, 70)), Spacer(1, 3 * mm)]
        vp = vehicle_pairs(j)
        if j.odometer_out:
            vp.append(('Odometer out', f'{j.odometer_out:,} km'))
        if doc.partner_id != j.customer_id:
            vp.append(('Vehicle owner', j.customer.name))
        story += [box(P, 'Vehicle', kv(P, vp, 2, 166)), Spacer(1, 3 * mm)]
        rows = []
        for i, (desc, q, price, disc, rate, net, vat) in enumerate(doc.lines, 1):
            rows.append([str(i), desc, qty(q), money(price), f'{float(disc):g}' if disc else '',
                         f'{float(rate):g}%' if rate is not None else '', money(vat), money(net + vat)])
        story += [grid(P, ('#', 'Description', 'Qty', 'Price', 'Disc %', 'VAT %', 'VAT', 'Amount'), rows, (7, 76, 12, 20, 13, 13, 17, 20), right=(2, 3, 4, 5, 6, 7)),
                  Spacer(1, 3 * mm)]
        paid = doc.total - doc.balance
        pairs = [('Total excluding VAT', money(doc.net)), ('VAT', money(doc.vat)), (f'Total {doc.currency or "AED"}', money(doc.total))]
        if paid:
            pairs += [('Paid', money(paid)), ('Balance due', money(doc.balance))]
        story += [totals_table(P, pairs), Spacer(1, 4 * mm)]
        if doc.notes:
            story += [P(doc.notes, 8.6), Spacer(1, 3 * mm)]
        nxt = ' and '.join(x for x in ((j.next_service_date and j.next_service_date.strftime('%d/%m/%Y')), (j.next_service_km and f'{j.next_service_km:,} km')) if x)
        if nxt:
            story += [P(f'Your next service is due at {nxt}, whichever comes first. We will remind you.', 8.6, color=MUTED), Spacer(1, 3 * mm)]
        story += [Spacer(1, 4 * mm), signs(P, 'For ' + name, 'Received by')]
        foot(P, prof, story)


BUILDERS = {'jobcard': job_card, 'estimate': estimate, 'quotation': quotation, 'invoice': invoice}


def build(j, doc):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate
    P = _P()
    buf = io.BytesIO()
    title = dict(DOCS)[doc]
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=13 * mm, bottomMargin=14 * mm, title=f'{title} {j.number}')
    story = []
    BUILDERS[doc](j, P, story)

    def page_no(canvas, d):
        canvas.saveState()
        canvas.setFont(_font()[0], 7.5)
        canvas.setFillColorRGB(0.54, 0.56, 0.63)
        canvas.drawRightString(A4[0] - 16 * mm, 8 * mm, f'{title} {j.number} · page {d.page}')
        canvas.restoreState()
    pdf.build(story, onFirstPage=page_no, onLaterPages=page_no)
    return buf.getvalue()


def docs_for(j):
    """the documents offered on a job card"""
    out = [{'doc': 'jobcard', 'label': 'Job card'}]
    if j.lines.exists():
        out += [{'doc': 'estimate', 'label': 'Estimate'}, {'doc': 'quotation', 'label': 'Quotation' + (' to the insurer' if j.is_insurance and j.insurer_id else '')}]
    if j.invoice_numbers:
        out.append({'doc': 'invoice', 'label': 'Tax invoice'})
    return out


class JobPdfView(Base):
    """GET /zeo-garage/api/r/job/<pk>/pdf/?doc=jobcard|estimate|quotation|invoice – the user must be able to open the job card."""

    @guard
    def get(self, request, kind, pk):
        if kind != 'job':
            raise Http404
        r = get_reg(self.app, kind, request)
        j = r.scope(request).filter(pk=pk).select_related('customer', 'vehicle__brand', 'vehicle__model', 'insurer', 'bay').first()
        if j is None:
            raise Http404
        doc = request.GET.get('doc') or 'jobcard'
        if doc not in BUILDERS:
            raise Http404
        try:   # v1.106.16 (QA 11) the language chosen when printing, else the customer's print language
            from ZeoMasters.docout import print_options
            lg = print_options(j, '', request.GET.get('lang', '') or '')[1]
        except Exception:   # noqa: BLE001
            lg = request.GET.get('lang', '') or ''
        tok = _LANG.set(lg if lg in ('ar', 'both') else '')
        try:
            data = build(j, doc)
        finally:
            _LANG.reset(tok)
        name = f'{"Q-" if doc == "quotation" else ""}{j.number}{"" if doc in ("jobcard", "quotation") else "-" + doc}.pdf'
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'inline; filename="{name}"'
        return resp
