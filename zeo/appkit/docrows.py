"""v1.86.0 (#222) document rows for every transaction screen of the app kit (quotations, orders, purchase orders, invoices, bills,
credit / debit notes).

A line model gets the fields of DocRowFields: the row type (item, section, note, text block), its place (sequence), optional
(offered, not in the total until accepted), hide prices (a section printed without the prices of its rows) and the unit.

The model's default manager (`<parent>.lines`) keeps only the item rows that are not optional, so every existing calculation –
totals, delivery, receiving, invoicing, posting – goes on seeing exactly the rows it saw before. `Model.objects` and
`rows_of()` give every row in order (the screen and the printed document).
"""
from decimal import Decimal

from django.db import models, transaction
from django.db.models import Max

ROW_TYPES = (('item', 'Item'), ('section', 'Section heading'), ('note', 'Note'), ('text', 'Text block'))
Z = Decimal(0)


class ItemRows(models.Manager):
    """the item rows that count: no sections, notes, texts or optional rows"""

    def get_queryset(self):
        return super().get_queryset().filter(row_type='item', optional=False)


class DocRowFields(models.Model):
    row_type = models.CharField('row', max_length=8, choices=ROW_TYPES, default='item')
    sequence = models.IntegerField('place', default=0)
    optional = models.BooleanField('optional (not in the total until accepted)', default=False)
    hide_prices = models.BooleanField('hide the prices of this section', default=False)
    text = models.TextField('text block', blank=True)
    uom = models.ForeignKey('ZeoMasters.UOM', null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='unit')

    objects = models.Manager()
    items = ItemRows()

    ROWS_PARENT = 'order'   # the field that points at the document

    class Meta:
        abstract = True

    def save(self, *a, **kw):
        if not self.sequence:
            pid = getattr(self, f'{self.ROWS_PARENT}_id', None)
            top = type(self).objects.filter(**{f'{self.ROWS_PARENT}_id': pid}).aggregate(m=Max('sequence'))['m'] if pid else None
            self.sequence = (top or 0) + 10
        if self.row_type != 'item':
            normalise(self)
        super().save(*a, **kw)



def _word_currencies():
    """v1.106.13 (QA 11) the currencies ZEO writes in words (only AED before: a Saudi or Indian invoice had no amount in words)"""
    try:
        from PayrollPlus.services import WORD_CURRENCIES
        return WORD_CURRENCIES
    except Exception:   # noqa: BLE001
        return {'AED': None}

def has_rows(model):
    return isinstance(model, type) and issubclass(model, DocRowFields)


def normalise(o):
    """a section, note or text row carries no item, quantity or amount"""
    if getattr(o, 'product_id', None) is not None:
        o.product = None
    for f in ('qty', 'price', 'discount', 'net', 'vat', 'unit_cost'):
        if hasattr(o, f):
            setattr(o, f, Z)
    o.optional = False
    if o.row_type != 'section':
        o.hide_prices = False
    if o.row_type == 'text' and not o.description:
        o.description = (o.text or '').strip().splitlines()[0][:255] if (o.text or '').strip() else ''


def rows_of(model, parent):
    return list(model.objects.filter(**{model.ROWS_PARENT: parent}).select_related('uom').order_by('sequence', 'id'))


def num(v):
    return Decimal(str(v or 0))


def layout(rows, cost_field=None, min_margin=None):
    """the rows as shown and printed: each section with its subtotal (its item rows up to the next section, optional rows left out),
    the optional total, and – when the line keeps a cost – cost, margin and margin % per item row"""
    out, sec, opt_total, low = [], None, Z, 0
    for r in rows:
        x = {'id': r.pk, 'row_type': r.row_type, 'optional': r.optional, 'hide_prices': r.hide_prices, 'description': r.description, 'text': r.text,
             'uom': r.uom.code if r.uom_id else '', 'section': sec['id'] if sec else None}
        if r.row_type == 'section':
            x['subtotal'] = Z
            sec = x
        elif r.row_type == 'item':
            net = num(getattr(r, 'net', 0))
            if r.optional:
                opt_total += net
            elif sec is not None:
                sec['subtotal'] += net
            if cost_field:
                cost = (num(r.qty) * num(getattr(r, cost_field, 0))).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
                mg = net - cost
                pct = (mg / net * 100).quantize(Decimal('0.1')) if net else None
                x.update(cost=cost, margin=mg, margin_pct=pct, low_margin=bool(min_margin is not None and pct is not None and pct < Decimal(str(min_margin))))
                low += 1 if x['low_margin'] and not r.optional else 0
        out.append(x)
    return out, opt_total, low


# ------------------------------------------------------------------ changes (the screen's row bar)
def recalc(reg, parent, request):
    """the document's totals again: the app's own line saver on one item row (it adds up the counted rows); none left → zero"""
    model = reg.model
    one = model.objects.filter(**{model.ROWS_PARENT: parent}, row_type='item').order_by('sequence', 'id').first()
    if one is not None and reg.saver:
        reg.saver(one, request, False, one)
        return
    if one is None:
        fields = [f for f in ('net', 'vat', 'total', 'cost', 'margin', 'balance') if hasattr(parent, f)]
        for f in fields:
            setattr(parent, f, Z)
        if fields:
            parent.save(update_fields=fields)


@transaction.atomic
def reorder(model, parent, ids):
    rows = {r.pk: r for r in model.objects.filter(**{model.ROWS_PARENT: parent})}
    ids = [int(i) for i in ids if int(i) in rows]
    ids += [pk for pk in sorted(rows, key=lambda k: (rows[k].sequence, k)) if pk not in ids]
    for i, pk in enumerate(ids, 1):
        model.objects.filter(pk=pk).update(sequence=i * 10)


def add_row(model, parent, row_type, description='', text='', hide_prices=False, after=None):
    o = model(**{model.ROWS_PARENT: parent}, row_type=row_type, description=(description or '')[:255], text=text or '', hide_prices=bool(hide_prices))
    o.save()
    return o


def parse_paste(text):
    """rows pasted from Excel: [('section'|'note'|'item', fields)] – item: code or name, quantity, price, discount %"""
    out = []
    for raw in (text or '').splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.lstrip().startswith('#'):
            out.append(('section', {'description': line.lstrip()[1:].strip()}))
            continue
        if line.lstrip().startswith('>'):
            out.append(('note', {'description': line.lstrip()[1:].strip()}))
            continue
        cells = [c.strip() for c in (line.split('\t') if '\t' in line else line.split(';') if ';' in line else [line])]
        out.append(('item', {'name': cells[0], 'qty': cells[1] if len(cells) > 1 else '', 'price': cells[2] if len(cells) > 2 else '',
                             'discount': cells[3] if len(cells) > 3 else ''}))
    return out


def dec(s, what):
    s = (s or '').replace(',', '').strip()
    if not s:
        return None
    try:
        return Decimal(s)
    except Exception:   # noqa: BLE001
        raise ValueError(what)


# ------------------------------------------------------------------ the screen: what the rows card needs
def rows_child(reg):
    """(label, child kind, fk) of the register's document rows, or None"""
    for label, ck, fk in reg.children:
        cr = reg.app.regs.get(ck)
        if cr is not None and has_rows(cr.model):
            return label, ck, fk
    return None


def min_margin():
    from ZeoApps.models import CompanyOption
    row = CompanyOption.objects.filter(key='docrows').first()
    v = (row.value or {}).get('min_margin') if row else None
    try:
        return float(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def editable(cr, fk, parent, request):
    probe = cr.model(**{fk: parent})
    if cr.edit_when and not cr.edit_when(probe):
        return False
    return cr.can_create(request) or cr.manages(request)


def child_payload(reg, cr, fk, parent, request, ser):
    """the children entry of a document with rows: every row in its place, sections with subtotals, optional total, margins"""
    from .engine import fmeta
    rows = rows_of(cr.model, parent)
    if getattr(cr, 'scope_fn', None):   # v1.107.2 (security test) the child screen's own rule (e.g. a secret formula) also here
        keep = set(cr.scope_fn(cr.model.objects.filter(pk__in=[x.pk for x in rows]), request).values_list('pk', flat=True))
        rows = [x for x in rows if x.pk in keep]
    cost = 'unit_cost' if hasattr(cr.model, 'unit_cost') and reg.manages(request) else None
    mm = min_margin() if cost else None
    lay, opt_total, low = layout(rows, cost, mm)
    by = {x['id']: x for x in lay}
    out = []
    for r in rows:
        s = ser(cr, r, request)
        s.update(by[r.pk])
        out.append(s)
    can = editable(cr, fk, parent, request)
    copy_from = []
    if can:
        for o in reg.scope(request).exclude(pk=parent.pk).order_by('-id')[:40]:
            who = getattr(o, 'partner', None) or getattr(o, 'supplier', None)
            num = getattr(o, 'number', '') or getattr(o, 'quote_number', '') or o.pk
            copy_from.append({'id': o.pk, 'label': ' – '.join(str(x) for x in (num, who, getattr(o, 'date', '')) if x)})
    texts = []
    if can:
        from ZeoApps.models import StandardText
        texts = [{'id': t.pk, 'title': t.title, 'body': t.body} for t in StandardText.objects.filter(is_active=True).order_by('title', 'pk')[:200]]
    from .engine import hidden_set
    _ch = hidden_set(cr, request, parent)   # v1.107.15 columns this user may not see are left out (they showed "NaN")
    cols = [fmeta(cr, c) for c in cr.cols if not cr.link_off(c) and c not in _ch]
    return {'cols': cols, 'rows': out, 'count': len(out), 'rows_mode': True, 'can_edit': can, 'can_add': can, 'show_cost': bool(cost), 'min_margin': mm,
            'optional_total': float(opt_total) if opt_total else 0, 'low_margin_rows': low, 'copy_from': copy_from, 'texts': texts}


# ------------------------------------------------------------------ the rows bar: POST api/rows/<kind>/<pk>/ {op, …}
def _item(cr, fk, parent, request, **vals):
    """an item row through the app's own steps (defaults, check, saver) – priced, VAT, totals"""
    o = cr.model(**{fk: parent}, row_type='item', **vals)
    if cr.defaults:
        cr.defaults(o, request)
    if cr.check:
        cr.check(o, request, None)
    if cr.saver:
        res = cr.saver(o, request, True, None)
        o = res if isinstance(res, cr.model) else o
    else:
        o.save()
    return o


def _product(text):
    from ZeoMasters.models import Product
    t = (text or '').strip()
    return (Product.objects.filter(code__iexact=t).first() or Product.objects.filter(number__iexact=t).first()
            or Product.objects.filter(name__iexact=t).first())


COPY_SKIP = {'id', 'delivered', 'invoiced_qty', 'returned', 'received', 'billed_qty', 'origin', 'net', 'vat', 'rule'}


def run_op(reg, parent, request, body):
    from .engine import AppError
    found = rows_child(reg)
    if found is None:
        raise AppError('This document has no rows.')
    label, ck, fk = found
    cr = reg.app.regs[ck]
    model = cr.model
    if not editable(cr, fk, parent, request):
        raise AppError('The rows of this document are not changed any more.', status=409)
    op = body.get('op')
    if op == 'min_margin':   # the managers' warning level for the margin of a row
        if not reg.manages(request):
            raise AppError('Only a manager sets the minimum margin.', status=403)
        v = body.get('value')
        try:
            v = None if v in (None, '') else float(v)
        except (TypeError, ValueError):
            raise AppError('The minimum margin is a number.', 'value')
        if v is not None and not 0 <= v <= 100:
            raise AppError('The minimum margin is between 0 and 100 %.', 'value')
        from ZeoApps.models import CompanyOption
        row, _ = CompanyOption.objects.get_or_create(key='docrows', defaults={'value': {}})
        row.value = dict(row.value or {}, min_margin=v)
        row.save()
        return {'message': 'Minimum margin saved.' if v is not None else 'No minimum margin.'}
    rows = {r.pk: r for r in model.objects.filter(**{fk: parent})}

    def row():
        try:
            r = rows[int(body.get('row'))]
        except (TypeError, ValueError, KeyError):
            raise AppError('That row is not on this document.')
        return r

    with transaction.atomic():
        if op == 'add':
            kind = body.get('row_type')
            if kind not in ('section', 'note', 'text'):
                raise AppError('Choose section, note or text block.')
            desc, text = (body.get('description') or '').strip(), (body.get('text') or '').strip()
            if kind in ('section', 'note') and not desc:
                raise AppError('Type the title of the section.' if kind == 'section' else 'Type the note.', 'description')
            if kind == 'text' and not text:
                raise AppError('Type the text or choose one of the standard texts.', 'text')
            add_row(model, parent, kind, desc, text, body.get('hide_prices'))
            if kind == 'text' and body.get('keep') and not body.get('text_id'):
                from ZeoApps.models import StandardText
                StandardText.objects.create(title=text.splitlines()[0][:120], body=text, created_by=request.user)
            return {'message': {'section': 'Section added.', 'note': 'Note added.', 'text': 'Text block added.'}[kind]}
        if op == 'reorder':
            reorder(model, parent, body.get('ids') or [])
            return {'message': 'Rows moved.'}
        if op == 'set':
            r, f, v = row(), body.get('field'), body.get('value')
            if f == 'optional' and r.row_type == 'item':
                r.optional = bool(v)
                r.save(update_fields=['optional'])
            elif f == 'hide_prices' and r.row_type == 'section':
                r.hide_prices = bool(v)
                r.save(update_fields=['hide_prices'])
            elif f == 'description' and r.row_type != 'item':
                r.description = str(v or '')[:255]
                r.save(update_fields=['description'])
            else:
                raise AppError('That cannot be changed here.')
            recalc(cr, parent, request)
            return {'message': 'Saved.'}
        if op == 'accept':
            r = row()
            r.optional = False
            r.save(update_fields=['optional'])
            recalc(cr, parent, request)
            return {'message': 'Accepted – the row is in the total now.'}
        if op == 'delete':
            r = row()
            r.delete()
            recalc(cr, parent, request)
            return {'message': 'Row removed.'}
        if op == 'paste':
            items = parse_paste(body.get('text'))
            if not items:
                raise AppError('Paste the rows first.', 'text')
            missing, made = [], 0
            for kind, v in items:
                if kind == 'item' and _product(v['name']) is None:
                    missing.append(v['name'])
            if missing:
                raise AppError('These items are not in the item list: ' + ', '.join(missing[:15]) + ('…' if len(missing) > 15 else ''), 'text')
            for kind, v in items:
                if kind != 'item':
                    add_row(model, parent, kind, v['description'])
                    made += 1
                    continue
                try:
                    qty, price, disc = dec(v['qty'], 'quantity'), dec(v['price'], 'price'), dec(v['discount'], 'discount')
                except ValueError as e:
                    raise AppError(f'"{v["name"]}": the {e} is not a number.', 'text')
                vals = {'product': _product(v['name']), 'qty': qty if qty is not None else Decimal(1)}
                if price is not None:
                    vals['price'] = price
                if disc is not None:
                    vals['discount'] = disc
                _item(cr, fk, parent, request, **vals)
                made += 1
            return {'message': f'{made} rows added.'}
        if op == 'copy':
            src = reg.scope(request).filter(pk=body.get('from_id')).first()
            if src is None:
                raise AppError('Choose the document to copy from.', 'from_id')
            names = [f.name for f in model._meta.concrete_fields if f.name not in COPY_SKIP and f.name != fk and f.name != 'sequence']
            n = 0
            for r in rows_of(model, src):
                vals = {f: getattr(r, f) for f in names}
                if r.row_type == 'item':
                    vals.pop('row_type', None)
                    _item(cr, fk, parent, request, **vals)
                else:
                    o = model(**{fk: parent}, **vals)
                    o.save()
                n += 1
            return {'message': f'{n} rows copied from {getattr(src, "number", "") or getattr(src, "quote_number", "") or src.pk}.'}
    raise AppError('Unknown row change.')


# ------------------------------------------------------------------ the printed document (GET api/r/<kind>/<pk>/pdf/)
def _fmt(v):   # v1.106.16 (QA 4/16 – prints) in the company's money decimals (3 for KWD, OMR, BHD), as on the screen
    from zeo.money import fmt
    return fmt(v)


def _q(v):
    d = num(v)
    return f'{d.normalize():f}' if d == d.to_integral() else f'{d:,.3f}'.rstrip('0').rstrip('.')


def _trn(p):
    for f in ('trn', 'tax_id', 'vat_number', 'tax_number'):
        v = getattr(p, f, '') if p is not None else ''
        if v:
            return str(v)
    return ''


def _address_block(obj, P, tr, prof=None, cname_=''):
    """v1.89.0 (#196): Sales – Sold to (when another company is billed), Bill to (name, address, TRN), Ship to; Purchase – Bill from / Pay to,
    Bill to (our branch with the company TRN), Ship to (our warehouse or the drop-ship site)"""
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle
    cols = []
    if hasattr(obj, 'ship_to_kind'):   # a purchase order
        if getattr(obj, 'pay_to_id', None) and obj.pay_to_id != getattr(obj, 'supplier_id', None):
            cols.append((tr('Bill from / pay to'), [str(obj.pay_to), _trn(obj.pay_to) and f'TRN {_trn(obj.pay_to)}']))
        br = getattr(obj, 'branch', None) if getattr(obj, 'branch_id', None) else None
        cname = getattr(prof, 'legal_name', '') or getattr(prof, 'name', '') or getattr(prof, 'company_name', '') or cname_ or ''   # v1.101.0 never an empty Bill to
        cols.append((tr('Bill to'), [cname, br.branch_name if br else '', (getattr(br, 'branch_address', '') or '') if br else '',
                                     getattr(prof, 'tax_id', '') and f'TRN {prof.tax_id}']))
        if obj.ship_to_kind == 'site' and obj.ship_to_site:
            cols.append((tr('Ship to (site)'), obj.ship_to_site.splitlines()))
        else:
            wh = getattr(obj, 'warehouse', None) if getattr(obj, 'warehouse_id', None) else None
            cols.append((tr('Ship to'), [str(wh) if wh else (br.branch_name if br else ''), (getattr(wh, 'address', '') or '') if wh else '']))
    elif hasattr(obj, 'bill_to_name') and (obj.bill_to_name or getattr(obj, 'ship_to_address', '')):
        sold = getattr(obj, 'sold_to_name', '') or (str(obj.partner) if getattr(obj, 'bill_to_id', None) and obj.bill_to_id != getattr(obj, 'partner_id', None) else '')
        if sold:
            cols.append((tr('Sold to'), [sold]))
        if obj.bill_to_name:
            cols.append((tr('Bill to'), [obj.bill_to_name] + (obj.bill_to_address or '').splitlines() + ([f'TRN {obj.bill_to_trn}'] if obj.bill_to_trn else [])))
        if getattr(obj, 'ship_to_address', ''):
            cols.append((tr('Ship to'), obj.ship_to_address.splitlines()))
    else:
        return None
    if not cols:
        return None
    cells = [[P(h, 8.5, True) for h, _ in cols], [P('\n'.join(str(x) for x in ls if x), 8.5) for _, ls in cols]]
    w = 182 / len(cols)
    t = Table(cells, colWidths=[w * mm] * len(cols))
    t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BOX', (0, 0), (-1, -1), 0.4, colors.HexColor('#c9d3dd')),
                           ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#c9d3dd')), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#eef3f7'))]))
    return t


def build_pdf(reg, obj, request=None, print_layout=None, print_lang=None):
    """letterhead, the party and the dates, every row in its place (sections with their subtotal and prices hidden when asked, notes,
    text blocks), the optional rows apart, the totals, the notes and terms. v1.95.0 (#238): the layout (standard, compact, formal) and the
    language (English, Arabic, both) of the customer / supplier, or chosen when printing; the branch under the company name"""
    import io
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table, TableStyle
    from ZeoProperty.pdf import _style, letterhead, kv, signatures, BLUE
    from Translations.i18n import tr as _tr0
    try:   # v1.103.0 the company's design from Settings › Print templates, when it chose one for this document
        from PrintTemplates.trade import design_pdf
        designed = design_pdf(reg, obj, request, print_layout, print_lang)
        if designed:
            return designed
    except Exception:   # noqa: BLE001
        pass
    try:
        from ZeoMasters.docout import print_options
        q = getattr(request, 'GET', None) or {}
        lay_, lang_ = print_options(obj, print_layout or q.get('layout', ''), print_lang or q.get('lang', ''))
    except Exception:   # noqa: BLE001
        lay_, lang_ = 'standard', ''

    def tr(text, *a, **k):
        if lang_ == 'both':
            en, ar = _tr0(text, *a, lang='en', **k), _tr0(text, *a, lang='ar', **k)
            return en if en == ar else f'{en} / {ar}'
        if lang_ in ('en', 'ar'):
            return _tr0(text, *a, lang=lang_, **k)
        return _tr0(text, *a, **k)
    P = _style()
    buf = io.BytesIO()
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f'{reg.pdf} {getattr(obj, "number", "")}')
    title = reg.pdf
    if getattr(obj, 'status', '') in ('quote', 'sent', 'approval') and title == 'Quotation':
        pass
    elif title == 'Quotation' and getattr(obj, 'status', '') not in ('quote', 'sent', 'approval', ''):
        title = 'Sales order'
    if title == 'Tax invoice' and getattr(obj, 'kind', 'invoice') != 'invoice':
        title = obj.get_kind_display() if hasattr(obj, 'get_kind_display') else title
    story, cname, prof = letterhead(P, tr(title), getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or str(obj.pk))
    br_ = getattr(obj, 'branch', None) if getattr(obj, 'branch_id', None) else None   # v1.95.0 (#238) the branch's letterhead line
    if br_ is not None:
        bl = ' – '.join(x for x in (getattr(br_, 'branch_name', '') or str(br_), getattr(br_, 'branch_address', '') or '') if x)
        if bl:
            story.insert(1, P(bl, 8.5, color='#5b6170'))
    who = getattr(obj, 'partner', None) or getattr(obj, 'supplier', None)
    try:   # v1.101.0 the amounts always say their currency (the company's when the document has none)
        from ZeoLedger.services import base_currency
        cur_ = (getattr(obj, 'currency', '') or base_currency() or '').upper()
    except Exception:   # noqa: BLE001
        cur_ = getattr(obj, 'currency', '') or ''
    supplier_side = title == 'Bill' or getattr(obj, 'kind', '') in ('bill', 'debit', 'payment') or not getattr(obj, 'partner_id', None)   # v1.101.0 a supplier bill / payment names the supplier
    pairs = [(tr('Supplier') if supplier_side else tr('Customer'), str(who) if who else ''),
             (tr('Date'), obj.date.strftime('%d/%m/%Y') if getattr(obj, 'date', None) else ''),
             ('TRN', _trn(who)),
             (tr('Due date'), obj.due_date.strftime('%d/%m/%Y') if getattr(obj, 'due_date', None) else ''),
             (tr('Valid until'), obj.valid_until.strftime('%d/%m/%Y') if getattr(obj, 'valid_until', None) else ''),
             (tr('Expected delivery'), obj.expected_date.strftime('%d/%m/%Y') if getattr(obj, 'expected_date', None) else ''),
             (tr('Reference'), getattr(obj, 'reference', '') or getattr(obj, 'supplier_ref', '')),
             (tr('Currency'), getattr(obj, 'currency', ''))]
    story += [kv(P, pairs), Spacer(1, 5 * mm)]
    blk = _address_block(obj, P, tr, prof, cname) if lay_ != 'compact' else None   # v1.89.0 (#196) Bill to and Ship to side by side, Sold to when different
    if blk is not None:
        story += [blk, Spacer(1, 4 * mm)]
    found = rows_child(reg)
    rows = rows_of(reg.app.regs[found[1]].model, obj) if found else []
    vat_col = any(hasattr(r, 'vat') for r in rows[:1])
    head = ['#', tr('Description'), tr('Qty'), tr('Unit'), tr('Price'), tr('Disc %'), tr('Net')] + ([tr('VAT')] if vat_col else [])
    W = [8, 64, 16, 20, 22, 14, 22] + ([16] if vat_col else [])
    if not vat_col:
        W[1] += 16
    ncol = len(head)
    data = [[P(h, 8, True, '#ffffff', 2 if i >= 2 and h != tr('Unit') else 0) for i, h in enumerate(head)]]
    style = [('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(BLUE)), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
             ('LINEBELOW', (0, 1), (-1, -1), 0.3, colors.HexColor('#dde1ea')), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]
    lay, opt_total, _low = layout(rows)
    info = {x['id']: x for x in lay}
    sec, n, optional = None, 0, []

    def close_section():
        if sec is not None:
            i = len(data)
            data.append([''] + [P(tr('Subtotal – {0}', sec.description), 8.5, True, align=2)] + [''] * (ncol - 3) + [P(_fmt(info[sec.pk]['subtotal']), 8.5, True, align=2)]
                        + ([''] if vat_col else []))
            style.extend([('SPAN', (1, i), (ncol - 2 - (1 if vat_col else 0), i)), ('LINEABOVE', (1, i), (-1, i), 0.6, colors.HexColor('#9aa3b5'))])

    for r in rows:
        if r.row_type == 'item' and r.optional:
            optional.append(r)
            continue
        if r.row_type == 'section':
            close_section()
            sec = r
            i = len(data)
            data.append([P(r.description, 9.5, True, BLUE)] + [''] * (ncol - 1))
            style.extend([('SPAN', (0, i), (-1, i)), ('BACKGROUND', (0, i), (-1, i), colors.HexColor('#eef1f8'))])
            continue
        if r.row_type in ('note', 'text'):
            i = len(data)
            body = r.text if r.row_type == 'text' and r.text else r.description
            data.append([P(body, 8.5, color='#4a5060')] + [''] * (ncol - 1))
            style.append(('SPAN', (0, i), (-1, i)))
            continue
        n += 1
        hide = sec is not None and sec.hide_prices
        desc = r.description or (str(r.product) if getattr(r, 'product_id', None) else '')
        code = getattr(getattr(r, 'product', None), 'code', '') if getattr(r, 'product_id', None) else ''
        unit = r.uom.code if r.uom_id else (getattr(getattr(getattr(r, 'product', None), 'uom', None), 'code', '') if getattr(r, 'product_id', None) else '')
        cells = [str(n), (f'{code} – ' if code and code not in desc else '') + desc, _q(r.qty), unit,
                 '' if hide else _fmt(r.price), '' if hide or not num(getattr(r, 'discount', 0)) else _q(r.discount), '' if hide else _fmt(r.net)]
        if vat_col:
            cells.append('' if hide else _fmt(getattr(r, 'vat', 0)))
        data.append([P(c, 8.5, align=2 if j >= 2 and j != 3 else 0) for j, c in enumerate(cells)])
    close_section()
    if len(data) > 1:
        t = Table(data, colWidths=[w * mm for w in W], repeatRows=1)
        t.setStyle(TableStyle(style))
        story.append(t)
    elif isinstance(getattr(obj, 'lines', None), list) and obj.lines:   # a request for quotation keeps its lines as a table
        from ZeoMasters.models import Product
        names = dict(Product.objects.filter(pk__in=[x.get('product') for x in obj.lines if x.get('product')]).values_list('pk', 'name'))
        g = [[P(h, 8, True, '#ffffff', 2 if i == 2 else 0) for i, h in enumerate(['#', tr('Item'), tr('Qty')])]]
        for i, x in enumerate(obj.lines, 1):
            g.append([P(str(i), 8.5), P(names.get(x.get('product'), x.get('description') or ''), 8.5), P(_q(x.get('qty')), 8.5, align=2)])
        gt = Table(g, colWidths=[10 * mm, 140 * mm, 28 * mm], repeatRows=1)
        gt.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(BLUE)), ('LINEBELOW', (0, 1), (-1, -1), 0.3, colors.HexColor('#dde1ea'))]))
        story.append(gt)
    if getattr(obj, 'amount', None) is not None and getattr(obj, 'total', None) is None:   # a receipt / payment voucher
        story += [Spacer(1, 4 * mm), kv(P, [(tr('Amount'), f'{cur_} {_fmt(obj.amount)}'.strip()),
                                            (tr('Method'), obj.get_method_display() if hasattr(obj, 'get_method_display') else ''),
                                            (tr('Cheque no.'), getattr(obj, 'cheque_no', '')), (tr('Bank / cash'), str(getattr(obj, 'journal', '') or ''))])]
    # totals
    tot = [(tr('Net'), getattr(obj, 'net', None)), (tr('VAT'), getattr(obj, 'vat', None)), (tr('Total'), getattr(obj, 'total', None))]
    trow = [[P(k, 9.5, k == tr('Total'), align=2), P(f'{cur_} {_fmt(v)}'.strip(), 9.5, k == tr('Total'), align=2)] for k, v in tot if v is not None]
    if trow:
        tt = Table(trow, colWidths=[40 * mm, 40 * mm], hAlign='RIGHT')
        tt.setStyle(TableStyle([('LINEABOVE', (0, -1), (-1, -1), 0.8, colors.HexColor('#1f2430'))]))
        story += [Spacer(1, 3 * mm), tt]
    # v1.95.0 (#238) / v1.101.0 the amount in words on every invoice, bill, credit note and voucher in dirhams (English; Arabic too in
    # the formal layout or an Arabic print)
    amt_ = getattr(obj, 'total', None) if getattr(obj, 'total', None) is not None else getattr(obj, 'amount', None)
    if amt_ is not None and cur_ in _word_currencies() and lay_ != 'compact' and (title in ('Tax invoice', 'Bill') or getattr(obj, 'kind', '') in ('invoice', 'credit', 'bill', 'debit') or getattr(obj, 'total', None) is None or lay_ == 'formal'):
        try:
            from PayrollPlus.services import amount_words
            story += [Spacer(1, 2 * mm), P(tr('Amount in words') + ': ' + amount_words(amt_, 'en', cur_), 8.5, color='#4a5060')]
            if lay_ == 'formal' or lang_ in ('ar', 'both'):
                story.append(P(amount_words(amt_, 'ar', cur_), 8.5, color='#4a5060', align=2))
        except Exception:   # noqa: BLE001
            pass
    if optional:
        story += [Spacer(1, 5 * mm), P(tr('Optional – not included in the total'), 10, True, BLUE)]
        od = [[P(h, 8, True, '#ffffff', 2 if i >= 2 else 0) for i, h in enumerate([tr('Description'), tr('Qty'), tr('Price'), tr('Net')])]]
        for r in optional:
            od.append([P(r.description or str(getattr(r, 'product', '')), 8.5), P(_q(r.qty), 8.5, align=2), P(_fmt(r.price), 8.5, align=2), P(_fmt(r.net), 8.5, align=2)])
        ot = Table(od, colWidths=[110 * mm, 20 * mm, 24 * mm, 24 * mm])
        ot.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#6b7590')), ('LINEBELOW', (0, 1), (-1, -1), 0.3, colors.HexColor('#dde1ea'))]))
        story.append(ot)
    pt = getattr(obj, 'payment_term', None) if getattr(obj, 'payment_term_id', None) else None
    if pt is not None:   # v1.89.0 (#198) the payment term in English and Arabic, and the instalments of an invoice / bill
        from ZeoMasters import terms as _T
        txt = _T.text(pt, 'en') + (f'  /  {pt.text_ar}' if pt.text_ar else '')
        story += [Spacer(1, 5 * mm), P(tr('Payment term'), 9.5, True), P(txt, 8.5)]
        sched = getattr(obj, 'schedule', None) or []
        if len(sched) > 1 and lay_ != 'compact':
            sd = [[P(h, 8, True, '#ffffff', 2 if i >= 2 else 0) for i, h in enumerate(['#', tr('Due date'), '%', tr('Amount')])]]
            for r in _T.from_json(sched):
                sd.append([P(str(r['seq']) + (f" {r.get('label')}" if r.get('label') else ''), 8.5), P(r['due'].strftime('%d/%m/%Y'), 8.5),
                           P(f"{r['pct']:g}", 8.5, align=2), P(_fmt(r['amount']), 8.5, align=2)])
            stb = Table(sd, colWidths=[50 * mm, 30 * mm, 20 * mm, 32 * mm])
            stb.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#6b7590')), ('LINEBELOW', (0, 1), (-1, -1), 0.3, colors.HexColor('#dde1ea'))]))
            story += [Spacer(1, 2 * mm), stb]
        if getattr(obj, 'discount_amount', None) and getattr(obj, 'discount_until', None):
            story.append(P(tr('Early-payment discount {0} if paid by {1:%d/%m/%Y}.', _fmt(obj.discount_amount), obj.discount_until), 8.5))
    for f, lab in (('notes', 'Notes'), ('terms', 'Terms and conditions')):
        v = getattr(obj, f, '')
        if v:
            story += [Spacer(1, 5 * mm), P(tr(lab), 9.5, True), P(v, 8.5)]
    qr_payload = getattr(obj, 'zatca_qr', '') or ''   # v1.97.0 (#232) the ZATCA e-invoice QR code (TLV, base64) on a Saudi tax invoice
    if qr_payload:
        from reportlab.graphics.barcode.qr import QrCodeWidget
        from reportlab.graphics.shapes import Drawing
        w_ = QrCodeWidget(qr_payload)
        b_ = w_.getBounds()
        sz = 34 * mm
        dq = Drawing(sz, sz, transform=[sz / (b_[2] - b_[0]), 0, 0, sz / (b_[3] - b_[1]), 0, 0])
        dq.add(w_)
        story += [Spacer(1, 4 * mm), dq, P(tr('Scan to verify the e-invoice (ZATCA)'), 7.5, color='#5b6170')]
    if getattr(obj, 'irn', ''):   # v1.97.0 (#235) India: the invoice reference number from the IRP
        story += [Spacer(1, 3 * mm), P(f'IRN: {obj.irn}', 7.5, color='#5b6170')]
    if lay_ != 'compact':
        sig_ = (tr('Accepted by') if title == 'Quotation' else
                tr('Accepted by the supplier') if hasattr(obj, 'ship_to_kind') or isinstance(getattr(obj, 'lines', None), list) else
                tr('Checked and approved by') if getattr(obj, 'kind', '') in ('bill', 'debit') else tr('Received by'))   # v1.101.0 a PO / RFQ is accepted by the supplier
        story += [Spacer(1, 10 * mm), signatures(P, cname, prof, sig_, '' if getattr(obj, 'kind', '') in ('bill', 'debit') else (str(who) if who else ''))]
    footer = getattr(prof, 'letterhead_footer', '')
    if footer:
        story += [Spacer(1, 6 * mm), P(footer, 7.5, color='#8a90a0', align=1)]
    pdf.build(story)
    return buf.getvalue()


def pdf_view_class():
    from django.http import Http404, HttpResponse
    from .engine import guard
    from .views import Base, get_reg

    class DocPdfView(Base):
        """GET api/r/<kind>/<pk>/pdf/ – the printed document of a record the user can open"""

        @guard
        def get(self, request, kind, pk):
            r = get_reg(self.app, kind, request)
            if not r.pdf:
                raise Http404
            obj = r.scope(request).filter(pk=pk).first()
            if obj is None:
                raise Http404
            if getattr(r, 'pdf_restricted', False) and r.restricted and not r.show_restricted(request, obj):
                # v1.107.14 (QA 6/16 on 1.107.13) the printed document shows the fields hidden from this user (a purchase order's prices
                # for store staff): not printed for them
                from .engine import Denied
                raise Denied('You cannot print this document.')
            from . import printing   # v1.101.3 the print templates
            return printing.response(r, obj, request.GET.get('layout', ''), request.GET.get('lang', ''), request)
    return DocPdfView


def rows_view_class():
    from django.http import Http404
    from rest_framework.response import Response
    from .engine import guard
    from .views import Base, get_reg

    class RowsView(Base):
        """POST api/rows/<kind>/<pk>/ {op: add | reorder | set | accept | delete | paste | copy, …}"""

        @guard
        def post(self, request, kind, pk):
            r = get_reg(self.app, kind, request)
            obj = r.scope(request).filter(pk=pk).first()
            if obj is None:
                raise Http404
            return Response(run_op(r, obj, request, request.data or {}))
    return RowsView
