"""v1.101.3 Printing for every transaction screen.

response(reg, obj, template='')   the PDF of a record in a print template (proprint.THEMES) – or the previous layout ('standard', 'formal')
pdf_bytes(reg, obj, template='')  the bytes
enable(app)                       every transaction register of the app gets the PDF button and "Print as…" (the template to print in)

The template: chosen when printing, else the customer's / supplier's, else the company's (Masters settings › Print template), else Professional.
The layout of a document: Sales / Purchase / Accounting documents with lines, journal voucher, payment / receipt voucher, stock documents,
production order, progress claim – and any other register in a generic layout (its fields, its parties, its lines)."""
from decimal import Decimal

from django.db import models as M

from . import proprint as PP
from .proprint import day, money, qty

LEGACY = ('standard', 'formal')
NUMBER_FIELDS = ('number', 'quote_number', 'doc_number')


# ------------------------------------------------------------------ the template
def settings():
    try:
        from ZeoMasters.models import MasterSettings
        return MasterSettings.get()
    except Exception:   # noqa: BLE001
        return None


def template_for(obj, chosen=''):
    if chosen in PP.THEMES or chosen in LEGACY:
        return chosen
    from .proprint_docs import _partner
    p = _partner(obj)
    lay = getattr(p, 'print_layout', '') if p is not None else ''
    if lay in PP.THEMES or lay in LEGACY:
        return lay
    s = settings()
    t = getattr(s, 'print_template', '') if s is not None else ''
    return t if t in PP.THEMES or t in LEGACY else 'professional'


# ------------------------------------------------------------------ formatting of any field
def _f(model, name):
    try:
        return model._meta.get_field(name)
    except Exception:   # noqa: BLE001
        return None


def label(f):
    v = str(getattr(f, 'verbose_name', '') or getattr(f, 'name', ''))
    return v[:1].upper() + v[1:]


QTY_NAMES = ('qty', 'quantity', 'hours', 'days', 'minutes', 'pct', 'percent', 'rate_pct', 'factor')


def fmt(obj, f):
    v = getattr(obj, f.name, None)
    if v is None or v == '':
        return ''
    if f.choices:
        disp = getattr(obj, f'get_{f.name}_display', None)
        return str(disp()) if disp else str(v)
    if isinstance(f, M.ForeignKey):
        return str(v)
    if isinstance(f, M.BooleanField):
        return 'Yes' if v else 'No'
    if isinstance(f, M.DateTimeField):
        try:
            from django.utils import timezone
            return day(timezone.localtime(v).date())
        except Exception:   # noqa: BLE001
            return day(v.date())
    if isinstance(f, M.DateField):
        return day(v)
    if isinstance(f, M.DecimalField):
        if any(x in f.name for x in QTY_NAMES) or f.decimal_places >= 4:
            return qty(v)
        return money(v)
    if isinstance(f, (M.IntegerField, M.FloatField)):
        return f'{v:,}' if isinstance(v, int) else f'{v:,.2f}'
    if isinstance(f, M.JSONField):
        return ''
    return str(v)


def _is_partner(f):
    return isinstance(f, M.ForeignKey) and f.related_model is not None and f.related_model.__name__ == 'Partner'


def _number(obj):
    for n in NUMBER_FIELDS:
        v = getattr(obj, n, '')
        if v:
            return str(v)
    return ''


MONEY_NAMES = ('amount', 'total', 'net', 'value', 'debit', 'credit', 'cost', 'vat', 'price')


# ------------------------------------------------------------------ the generic layout: any register
def generic(reg, obj):
    from .proprint_docs import _addr, _status, _trn
    model = type(obj)
    names = list(dict.fromkeys(list(reg.form) + list(reg.info) + list(reg.cols)))
    fields = [f for f in (_f(model, n) for n in names) if f is not None and not isinstance(f, (M.ManyToManyField, M.FileField))]
    used = set(NUMBER_FIELDS) | {'status', 'id'}
    meta = []
    for f in fields:   # the dates first, then the references
        if isinstance(f, M.DateField) and not isinstance(f, M.DateTimeField) and len(meta) < 3 and getattr(obj, f.name, None):
            meta.append((label(f), fmt(obj, f)))
            used.add(f.name)
    for f in fields:
        if f.name in ('reference', 'supplier_ref', 'source_ref', 'cert_number') and len(meta) < 4 and getattr(obj, f.name, ''):
            meta.append((label(f), fmt(obj, f)))
            used.add(f.name)
    hl = None
    for n in ('total', 'amount', 'value', 'total_value', 'contract_value', 'net'):
        f = _f(model, n)
        if f is not None and isinstance(f, M.DecimalField) and getattr(obj, n, None) is not None:
            hl = (label(f), money(getattr(obj, n)))
            used.add(n)
            break
    parties = []
    for f in [x for x in model._meta.fields if _is_partner(x)]:
        p = getattr(obj, f.name, None)
        if p is not None and len(parties) < 3:
            parties.append((label(f), [str(p)] + _addr(p) + [_trn(p)]))
            used.add(f.name)
    notes, pairs = [], []
    for f in fields:
        if f.name in used:
            continue
        if isinstance(f, M.TextField):
            if getattr(obj, f.name, ''):
                notes.append((label(f), str(getattr(obj, f.name))))
            continue
        v = fmt(obj, f)
        if v and v != 'No':
            pairs.append((label(f), v))
    blocks = [{'kind': 'kv', 'title': 'Details', 'pairs': pairs, 'cols': 3}] if pairs else []
    for title, ck, fk in getattr(reg, 'children', ()):
        cr = reg.app.regs.get(ck)
        if cr is None:
            continue
        try:
            rows = list(cr.model.objects.filter(**{fk: obj})[:300])
        except Exception:   # noqa: BLE001
            continue
        if not rows:
            continue
        cols = [c for c in cr.cols if c != fk and _f(cr.model, c) is not None and not isinstance(_f(cr.model, c), (M.JSONField, M.ManyToManyField, M.FileField))][:7]
        fs = [_f(cr.model, c) for c in cols]
        right = {i + 1 for i, f in enumerate(fs) if isinstance(f, (M.DecimalField, M.IntegerField, M.FloatField))}
        body = [[str(i)] + [fmt(r, f) for f in fs] for i, r in enumerate(rows, 1)]
        sums = [i for i, f in enumerate(fs) if isinstance(f, M.DecimalField) and any(x in f.name for x in MONEY_NAMES) and f.decimal_places < 4]
        if len(sums) == 1:
            tot = sum(Decimal(str(getattr(r, fs[sums[0]].name) or 0)) for r in rows)
            if sums[0] == len(fs) - 1:
                body.append({'kind': 'subtotal', 'cells': ['Total', money(tot)]})
        widths = [7] + [(40 if isinstance(f, (M.CharField, M.TextField, M.ForeignKey)) and not f.choices else 22) for f in fs]
        blocks.append({'kind': 'table', 'title': title, 'head': ['#'] + [label(f) for f in fs], 'widths': widths, 'right': right, 'rows': body})
    for jf, spec in (getattr(reg, 'tables', None) or {}).items():   # JSON tables edited on the record
        data = getattr(obj, jf, None) or []
        if isinstance(data, list) and data and isinstance(data[0], dict):
            head = [c[1] for c in spec][:7]
            keys = [c[0] for c in spec][:7]
            blocks.append({'kind': 'table', 'title': label(_f(model, jf)) if _f(model, jf) else jf, 'head': ['#'] + head, 'widths': [7] + [30] * len(head),
                           'rows': [[str(i)] + [str(r.get(k, '') if r.get(k, '') is not None else '') for k in keys] for i, r in enumerate(data, 1)]})
    totals = []
    for n, lab_, style in (('net', 'Subtotal', ''), ('vat', 'VAT', ''), ('total', 'Total', 'grand')):
        f = _f(model, n)
        if f is not None and isinstance(f, M.DecimalField) and getattr(obj, n, None) is not None:
            totals.append((lab_, money(getattr(obj, n)), style))
    if len(totals) < 2:
        totals = []
    return dict(title=reg.pdf or reg.label, number=_number(obj), status=_status(obj), meta=meta, highlight=hl, parties=parties, blocks=blocks,
                totals=totals, notes=notes[:2], signatures=['Prepared by', 'Checked by', 'Approved by'])


# ------------------------------------------------------------------ journal voucher
def journal(reg, obj):
    from .proprint_docs import _currency, _status, _words
    lines = list(obj.lines.select_related('account', 'partner', 'cost_centre', 'branch').order_by('id'))
    rows, dr, cr = [], Decimal('0'), Decimal('0')
    for i, ln in enumerate(lines, 1):
        sub = ' · '.join(x for x in (str(ln.partner) if ln.partner_id else '', f'Cost centre {ln.cost_centre}' if ln.cost_centre_id else '',
                                     str(ln.branch) if ln.branch_id else '') if x)
        dr += Decimal(str(ln.debit or 0))
        cr += Decimal(str(ln.credit or 0))
        rows.append([str(i), (f'{ln.account.code} – {ln.account.name}', sub), ln.description or '', money(ln.debit) if ln.debit else '',
                     money(ln.credit) if ln.credit else ''])
    cur = _currency(obj)
    who = getattr(obj, 'created_by', None) or getattr(obj, 'posted_by', None)
    return dict(title='Journal voucher', number=obj.number, status=_status(obj),
                meta=[('Date', day(obj.date)), ('Journal', str(obj.journal)), ('Reference', obj.reference), ('Source', obj.get_source_display())],
                highlight=('Total', money(obj.total, cur)),
                parties=[('Partner', [str(obj.partner)])] if obj.partner_id else [],
                blocks=[{'kind': 'table', 'head': ['#', 'Account', 'Description', 'Debit', 'Credit'], 'widths': [7, 70, 55, 24, 24], 'right': {3, 4},
                         'rows': rows}],
                totals=[('Total debit', money(dr), 'sub'), ('Total credit', money(cr), 'sub'), ('Difference', money(dr - cr), '' if dr == cr else 'due')],
                side=[('Amount in words', _words(obj.total, cur)), ('Narration', obj.narration)],
                signatures=[f'Prepared by{" – " + str(who) if who else ""}', 'Checked by', 'Approved by'])


# ------------------------------------------------------------------ payment / receipt voucher
def voucher(reg, obj):
    from .proprint_docs import _addr, _currency, _status, _trn, _words
    cur = _currency(obj)
    kind = obj.kind
    title = {'receipt': 'Receipt voucher', 'payment': 'Payment voucher', 'transfer': 'Transfer voucher'}.get(kind, 'Voucher')
    p = obj.partner if obj.partner_id else None
    parties = []
    if p is not None:
        parties.append(('Received from' if kind == 'receipt' else 'Paid to', [str(p)] + _addr(p) + [_trn(p)]))
    parties.append(('Bank / cash', [str(obj.journal)] + ([f'To {obj.to_journal}'] if obj.to_journal_id else [])))
    allocs = list(obj.allocations.select_related('doc'))
    rows = [[str(i), (a.doc.number or str(a.doc), a.doc.get_kind_display() if hasattr(a.doc, 'get_kind_display') else ''), day(a.doc.date),
             money(a.doc.total), money(a.discount) if a.discount else '', money(a.amount)] for i, a in enumerate(allocs, 1)]
    blocks = [{'kind': 'table', 'title': 'Settles', 'head': ['#', 'Document', 'Date', 'Document total', 'Discount', 'Amount'],
               'widths': [7, 60, 26, 30, 24, 30], 'right': {3, 4, 5}, 'rows': rows}] if rows else []
    totals = [('Allocated', money(sum(Decimal(str(a.amount)) for a in allocs)), '')] if allocs else []
    if obj.unallocated:
        totals.append(('On account', money(obj.unallocated), ''))
    if obj.charges:
        totals.append(('Bank charges', money(obj.charges), ''))
    totals.append(('Amount', money(obj.amount, cur), 'grand'))
    who = getattr(obj, 'created_by', None)
    return dict(title=title, number=obj.number, status=_status(obj),
                meta=[('Date', day(obj.date)), ('Method', obj.get_method_display()), ('Cheque no.', obj.cheque_no), ('Cheque date', day(obj.cheque_date)),
                      ('Reference', obj.reference)][:4] if obj.cheque_no else [('Date', day(obj.date)), ('Method', obj.get_method_display()), ('Reference', obj.reference)],
                highlight=('Amount', money(obj.amount, cur)), parties=parties, blocks=blocks, totals=totals,
                side=[('Amount in words', _words(obj.amount, cur)), ('Cheque bank', obj.cheque_bank)], notes=[('Notes', obj.notes)],
                signatures=[f'Prepared by{" – " + str(who) if who else ""}', 'Approved by', 'Received by' if kind == 'payment' else 'Cashier'])


# ------------------------------------------------------------------ choose the layout
def describe(reg, obj):
    from . import proprint_docs as PD
    from .docrows import rows_child
    name = type(obj).__name__
    if name == 'Entry' and hasattr(obj, 'lines'):
        return journal(reg, obj)
    if name == 'Payment' and hasattr(obj, 'allocations'):
        return voucher(reg, obj)
    if name == 'StockDoc':
        return PD.stock(obj)
    if name == 'ProductionOrder':
        return PD.production(obj)
    if name == 'ProgressClaim':
        return PD.claim(obj)
    lines = getattr(obj, 'lines', None)
    if isinstance(lines, list) and getattr(obj, 'order_id', None) and lines and isinstance(lines[0], dict) and 'line' in lines[0]:
        return PD.order_moves(reg, obj)   # a delivery / return of an order
    if rows_child(reg) is not None or (isinstance(lines, list) and reg.pdf in ('Request for quotation',)):
        return PD.trade(reg, obj)
    return generic(reg, obj)


def _design(reg, obj, template, lang, request):
    """v1.104.0 the company's own design from Settings › Print templates (1.103.0): used when "design" is chosen, or when nothing is chosen
    and the company has a design for this document. A template chosen here (Professional … Compact) or "the built-in layout" prints that."""
    if template and template != 'design':
        return None
    try:
        from PrintTemplates.trade import design_pdf
        return design_pdf(reg, obj, request, template or None, lang or None)
    except Exception:   # noqa: BLE001 – a broken design never stops a document from printing
        return None


def pdf_bytes(reg, obj, template='', lang='', request=None):
    designed = _design(reg, obj, template, lang, request)
    if designed:
        return designed
    if template in ('design', 'builtin'):
        template = ''
    t = template_for(obj, template)
    try:   # v1.106.16 (QA 11) the language chosen when printing, else the customer's / supplier's print language
        from ZeoMasters.docout import print_options
        lang = print_options(obj, '', lang)[1]
    except Exception:   # noqa: BLE001
        pass
    PP.PRINT_LANG.set(lang or '')
    if t in LEGACY:   # the previous layouts stay for the documents that had them
        from .docrows import build_pdf
        return build_pdf(reg, obj, request, print_layout=t, print_lang=lang)
    d = describe(reg, obj)
    s = settings()
    if s is not None:
        if not getattr(s, 'print_bank', True):
            d['side'] = [x for x in d.get('side', []) if x[0] != 'Bank details']
        if not getattr(s, 'print_words', True):
            d['side'] = [x for x in d.get('side', []) if x[0] != 'Amount in words']
    colour = (getattr(s, 'print_colour', '') or '').strip() if s is not None else ''
    return PP.render(d, t, accent=colour if len(colour) == 7 and colour.startswith('#') else None, lang=lang or '')


def response(reg, obj, template='', lang='', request=None):
    from django.http import HttpResponse
    r = HttpResponse(pdf_bytes(reg, obj, template, lang, request), content_type='application/pdf')
    r['Content-Disposition'] = f'inline; filename="{_number(obj) or reg.kind}.pdf"'
    return r


# ------------------------------------------------------------------ the PDF button and "Print as…" on every transaction screen
def printable(reg):
    if getattr(reg, 'child_of', None):
        return False
    names = {f.name: f for f in reg.model._meta.fields}
    has_no = any(n in names for n in NUMBER_FIELDS)
    has_date = any(isinstance(f, M.DateField) and not isinstance(f, M.DateTimeField) for f in names.values())
    return has_no and has_date


def template_choices():
    from ZeoMasters.models import PRINT_LAYOUTS
    return '|'.join(f'{k}={v}' for k, v in PRINT_LAYOUTS if k)


def enable(app):
    from .engine import Act

    class PrintAs(Act):
        @property
        def fields(self):
            return (('layout', 'Template', f"choice:=The customer's / company's template|{template_choices()}", False),)

        @fields.setter
        def fields(self, v):
            pass
    for kind, r in app.regs.items():
        if not printable(r):
            continue
        if not r.pdf:
            r.pdf = r.label
        if not any(a.name == 'print_as' for a in r.actions):
            r.actions = list(r.actions) + [PrintAs('print_as', 'Print as…', lambda o, rq, f, r=r: response(r, o, f.s('layout'), request=rq),
                                                   lambda o, rq: True)]
    app.doc_pdf = True
    return app

