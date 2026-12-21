"""v1.103.0 – the business documents of Sales, Purchase and Accounting in Settings › Print templates, designed without programming.

The documents (TRADE_DOCS): Sales quotation, sales order, tax invoice and credit note; Purchase request for quotation and purchase order;
Accounting tax invoice / credit note, supplier bill / debit note, receipt voucher and payment voucher. Until a company chooses a design
for one of them (Set as default, for the company, a branch, a language or one customer), it keeps printing with the built-in layout.

A design is the block-editor settings of PrintTemplate (family "trade"):
  blocks   [{key, on, when, min}]     the blocks in order; `when` prints a block only for some documents: "trn" (the customer has a TRN),
                                      "unpaid" (something is still to pay), "credit" (on a payment term), "min" (the total is at least `min`)
  columns  [{key, on, en, ar}]        the columns of the lines table – ticked, renamed (English / Arabic) and ordered
  fields   [{key, on, en, ar}]        the document details (number, dates, reference, payment term …)
  totals   [{key, on, en, ar}]        the totals (before VAT, VAT, total, paid, balance)
  texts    {bank|text1|text2|text3: {title_en, title_ar, en, ar}}   free text blocks; {customer} {number} {date} {due_date} {total}
                                      {currency} {company} are filled in
  doc_title {en, ar}                  another title than the document's own ("Tax invoice" → "Invoice")
Everything typed by a user is escaped: it can never become template code.

compose() turns the settings into the template; ctx() / sample_ctx() give the data (plain values only); design_pdf() is called by the
app kit's PDF of a document and returns the PDF of the company's design (or None: the built-in layout is used).
"""
import base64
import html as _html
import logging
import re
from decimal import Decimal

from django.apps import apps

log = logging.getLogger(__name__)
QUOTE_STATES = ('quote', 'sent', 'approval', 'hold')

# key, English, Arabic, family, rights, icon, app, model, (kit app, register), pick(obj) → this document?
TRADE_DOCS = [
    ('zs_quotation', 'Quotation (Sales)', 'عرض سعر', 'trade', set(), 'request_quote', 'sales', 'ZeoSales.Order', ('ZeoSales', 'order'),
     lambda o: getattr(o, 'status', '') in QUOTE_STATES),
    ('zs_order', 'Sales order', 'أمر بيع', 'trade', set(), 'shopping_cart', 'sales', 'ZeoSales.Order', ('ZeoSales', 'order'),
     lambda o: getattr(o, 'status', '') not in QUOTE_STATES),
    ('zs_invoice', 'Tax invoice (Sales)', 'فاتورة ضريبية', 'trade', set(), 'receipt_long', 'sales', 'ZeoSales.TaxInvoice', ('ZeoSales', 'tax_invoice'),
     lambda o: getattr(o, 'kind', 'invoice') == 'invoice'),
    ('zs_credit', 'Tax credit note (Sales)', 'إشعار دائن ضريبي', 'trade', set(), 'undo', 'sales', 'ZeoSales.TaxInvoice', ('ZeoSales', 'tax_invoice'),
     lambda o: getattr(o, 'kind', 'invoice') != 'invoice'),
    ('zp_rfq', 'Request for quotation', 'طلب عرض أسعار', 'trade', set(), 'contact_mail', 'purchase', 'ZeoPurchase.Rfq', ('ZeoPurchase', 'rfq'), None),
    ('zp_order', 'Purchase order', 'أمر شراء', 'trade', set(), 'shopping_bag', 'purchase', 'ZeoPurchase.Order', ('ZeoPurchase', 'order'), None),
    ('zl_invoice', 'Tax invoice (Accounting)', 'فاتورة ضريبية', 'trade', set(), 'receipt_long', 'accounting', 'ZeoLedger.Document', ('ZeoLedger', 'doc'),
     lambda o: getattr(o, 'kind', '') in ('invoice', 'credit')),
    ('zl_bill', 'Supplier bill (Accounting)', 'فاتورة مورد', 'trade', set(), 'request_page', 'accounting', 'ZeoLedger.Document', ('ZeoLedger', 'doc'),
     lambda o: getattr(o, 'kind', '') in ('bill', 'debit')),
    ('zl_receipt', 'Receipt voucher', 'سند قبض', 'trade', set(), 'payments', 'accounting', 'ZeoLedger.Payment', ('ZeoLedger', 'payment'),
     lambda o: getattr(o, 'kind', '') == 'receipt'),
    ('zl_payment', 'Payment voucher', 'سند صرف', 'trade', set(), 'outbound', 'accounting', 'ZeoLedger.Payment', ('ZeoLedger', 'payment'),
     lambda o: getattr(o, 'kind', '') != 'receipt'),
]
BY_KEY = {d[0]: d for d in TRADE_DOCS}
DOC_APP = {d[0]: d[6] for d in TRADE_DOCS}
CUSTOMER_FACING = ('zs_quotation', 'zs_order', 'zs_invoice', 'zs_credit', 'zl_invoice', 'zl_receipt')
VOUCHERS = ('zl_receipt', 'zl_payment')
SUPPLIER_DOCS = ('zp_rfq', 'zp_order', 'zl_bill', 'zl_payment')
INVOICES = ('zs_invoice', 'zs_credit', 'zl_invoice', 'zl_bill')

# the titles of a document of another kind than its type's own ("Debit note" printed with the supplier bill design …)
KIND_TITLES = {'credit': ('Tax credit note', 'إشعار دائن ضريبي'), 'debit': ('Debit note', 'إشعار مدين'), 'bill': ('Supplier bill', 'فاتورة مورد'),
               'invoice': ('Tax invoice', 'فاتورة ضريبية'), 'transfer': ('Transfer voucher', 'سند تحويل'), 'payment': ('Payment voucher', 'سند صرف'),
               'receipt': ('Receipt voucher', 'سند قبض')}


def M(label):
    return apps.get_model(label)


def doc_for(model, obj):
    """the trade document of a record (None when its model has none)"""
    lab = f'{model._meta.app_label}.{model.__name__}'
    for d in TRADE_DOCS:
        if d[7] == lab and (d[9] is None or d[9](obj)):
            return d[0]
    return None


# ------------------------------------------------------------------ what can be configured
COLUMNS = [   # key, English, Arabic, numeric
    ('no', '#', '#', False), ('code', 'Code', 'الرمز', False), ('description', 'Description', 'الوصف', False), ('qty', 'Qty', 'الكمية', True),
    ('unit', 'Unit', 'الوحدة', False), ('price', 'Unit price', 'سعر الوحدة', True), ('discount', 'Disc. %', 'خصم %', True),
    ('net', 'Amount excl. VAT', 'المبلغ قبل الضريبة', True), ('vat_rate', 'VAT %', 'نسبة الضريبة', True), ('vat', 'VAT', 'الضريبة', True),
    ('total', 'Total incl. VAT', 'الإجمالي شامل الضريبة', True), ('hs_code', 'HS code', 'رمز النظام المنسق', False),
]
COL = {c[0]: c for c in COLUMNS}
FIELDS = [   # key, English, Arabic
    ('number', 'Number', 'الرقم'), ('date', 'Date', 'التاريخ'), ('due_date', 'Due date', 'تاريخ الاستحقاق'), ('valid_until', 'Valid until', 'صالح حتى'),
    ('expected_date', 'Delivery date', 'تاريخ التسليم'), ('reference', 'Your reference', 'مرجعكم'), ('order', 'Order', 'الأمر'),
    ('payment_term', 'Payment term', 'شروط الدفع'), ('salesperson', 'Salesperson', 'مندوب المبيعات'), ('currency', 'Currency', 'العملة'),
    ('place', 'Place of supply', 'مكان التوريد'), ('original', 'Original invoice', 'الفاتورة الأصلية'), ('method', 'Method', 'طريقة الدفع'),
    ('cheque', 'Cheque', 'الشيك'), ('account', 'Bank / cash', 'البنك / النقد'), ('branch', 'Branch', 'الفرع'),
]
FLD = {f[0]: f for f in FIELDS}
TOTALS = [('net', 'Total excl. VAT', 'الإجمالي قبل الضريبة'), ('vat', 'VAT', 'ضريبة القيمة المضافة'), ('total', 'Total', 'الإجمالي'),
          ('paid', 'Paid', 'المدفوع'), ('balance', 'Balance due', 'المبلغ المستحق')]
TOT = {t[0]: t for t in TOTALS}
TEXT_KEYS = ('bank', 'text1', 'text2', 'text3')
TEXT_TITLES = {'bank': ('Bank details', 'تفاصيل البنك'), 'text1': ('', ''), 'text2': ('', ''), 'text3': ('', '')}
BLOCKS = [   # key, label
    ('header', 'Letterhead / header'), ('title', 'Document title'), ('parties', 'Customer / supplier and delivery address'),
    ('info', 'Document details'), ('lines', 'Lines'), ('voucher', 'Amount received / paid'), ('allocations', 'Invoices settled'),
    ('optional', 'Optional items'), ('totals', 'Totals'), ('words', 'Amount in words'), ('payment', 'Payment term and instalments'),
    ('notes', 'Notes'), ('terms', 'Terms and conditions'), ('bank', 'Bank details'), ('qr', 'QR code'), ('text1', 'Text block 1'),
    ('text2', 'Text block 2'), ('text3', 'Text block 3'), ('signatures', 'Signatures and stamp'), ('footer', 'Footer (every page)'),
]
BLK = dict(BLOCKS)
WHEN = (('', 'Always'), ('trn', 'Only when the customer / supplier has a TRN'), ('unpaid', 'Only when something is still to pay'),
        ('credit', 'Only on a payment term (not cash)'), ('min', 'Only when the total is at least …'))
TOKENS = {'customer': 'inv.party.name', 'number': 'doc.number', 'date': 'doc.date', 'due_date': 'inv.info.due_date', 'total': 'inv.totals.total',
          'currency': 'inv.currency', 'company': 'company.name'}


def _cols_for(doc_type):
    if doc_type == 'zp_rfq':
        on = ('no', 'code', 'description', 'qty', 'unit')
    elif doc_type in ('zp_order', 'zl_bill'):
        on = ('no', 'code', 'description', 'qty', 'unit', 'price', 'net', 'vat', 'total')
    else:
        on = ('no', 'description', 'qty', 'unit', 'price', 'discount', 'net', 'vat_rate', 'vat', 'total')
    return [{'key': k, 'on': k in on, 'en': en, 'ar': ar} for k, en, ar, _n in COLUMNS if doc_type != 'zp_rfq' or not COL[k][3] or k == 'qty']


def _fields_for(doc_type):
    names = {'zs_quotation': 'Quotation no.|رقم عرض السعر', 'zs_order': 'Order no.|رقم الأمر', 'zs_invoice': 'Invoice no.|رقم الفاتورة',
             'zs_credit': 'Credit note no.|رقم الإشعار', 'zp_rfq': 'RFQ no.|رقم الطلب', 'zp_order': 'PO no.|رقم أمر الشراء',
             'zl_invoice': 'Invoice no.|رقم الفاتورة', 'zl_bill': 'Bill no.|رقم الفاتورة', 'zl_receipt': 'Receipt no.|رقم السند',
             'zl_payment': 'Voucher no.|رقم السند'}
    on = {'zs_quotation': ('number', 'date', 'valid_until', 'reference', 'payment_term', 'salesperson'),
          'zs_order': ('number', 'date', 'expected_date', 'reference', 'payment_term', 'salesperson'),
          'zs_invoice': ('number', 'date', 'due_date', 'order', 'reference', 'payment_term', 'place'),
          'zs_credit': ('number', 'date', 'original', 'reference'), 'zp_rfq': ('number', 'date', 'due_date'),
          'zp_order': ('number', 'date', 'expected_date', 'reference', 'payment_term'),
          'zl_invoice': ('number', 'date', 'due_date', 'reference', 'payment_term', 'place'), 'zl_bill': ('number', 'date', 'due_date', 'reference'),
          'zl_receipt': ('number', 'date', 'reference', 'branch'), 'zl_payment': ('number', 'date', 'reference', 'branch')}[doc_type]   # method / cheque: in the amount box
    out = []
    for k, en, ar in FIELDS:
        if k == 'number':
            en, ar = names[doc_type].split('|')
        if doc_type in VOUCHERS and k in ('due_date', 'valid_until', 'expected_date', 'order', 'payment_term', 'salesperson', 'place', 'original'):
            continue
        out.append({'key': k, 'on': k in on, 'en': en, 'ar': ar})
    return out


def _totals_for(doc_type):
    if doc_type in VOUCHERS or doc_type == 'zp_rfq':
        return []
    return [{'key': k, 'on': k in ('net', 'vat', 'total') or (k in ('paid', 'balance') and doc_type in INVOICES), 'en': en, 'ar': ar} for k, en, ar in TOTALS]


def _blocks_for(doc_type, look):
    if doc_type in VOUCHERS:
        order = ['header', 'title', 'parties', 'info', 'voucher', 'words', 'allocations', 'notes', 'signatures', 'footer']
    elif doc_type == 'zp_rfq':
        order = ['header', 'title', 'parties', 'info', 'lines', 'notes', 'terms', 'signatures', 'footer']
    else:
        order = ['header', 'title', 'parties', 'info', 'lines', 'optional', 'totals', 'words', 'payment', 'notes', 'terms']
        if doc_type in ('zs_invoice', 'zl_invoice'):
            order += ['bank', 'qr']
        order += ['signatures', 'footer']
    if look == 'compact':
        order = [k for k in order if k not in ('optional', 'payment', 'terms', 'signatures', 'words')]
    if look == 'minimal':
        order = [k for k in order if k not in ('signatures',)]
    if look == 'modern':   # the colour band prints the title and the number
        order = [k for k in order if k != 'title']
    rest = [k for k, _ in BLOCKS if k not in order and not (doc_type in VOUCHERS and k in ('lines', 'optional', 'totals', 'payment', 'qr'))
            and not (doc_type not in VOUCHERS and k in ('voucher', 'allocations'))]
    return [{'key': k, 'on': True, 'when': ''} for k in order] + [{'key': k, 'on': False, 'when': ''} for k in rest]


def defaults(doc_type, look):
    """the block-editor settings of a sample design of a trade document"""
    from .designs import LOOKS
    lk = LOOKS[look]
    return {
        'look': look, 'header': lk['header'], 'font': lk['font'], 'heading_font': lk['heading_font'], 'font_size': lk['font_size'],
        'primary': '', 'accent': '', 'logo_position': '', 'paper': 'A4', 'orientation': 'portrait',
        'margins': {'top': 12, 'right': 14, 'bottom': 20, 'left': 14} if look != 'compact' else {'top': 9, 'right': 10, 'bottom': 16, 'left': 10},
        'blocks': _blocks_for(doc_type, look), 'columns': _cols_for(doc_type), 'fields': _fields_for(doc_type), 'totals': _totals_for(doc_type),
        'texts': {k: {'title_en': TEXT_TITLES[k][0], 'title_ar': TEXT_TITLES[k][1], 'en': '', 'ar': ''} for k in TEXT_KEYS},
        'doc_title': {'en': '', 'ar': ''}, 'watermark': None,
    }


def catalogue(doc_type):
    """blocks, columns, fields, totals and conditions the editor offers"""
    blocks = [{'key': k, 'label': v} for k, v in BLOCKS
              if not (doc_type in VOUCHERS and k in ('lines', 'optional', 'totals', 'payment', 'qr')) and not (doc_type not in VOUCHERS and k in ('voucher', 'allocations'))]
    return {'blocks': blocks, 'columns': [{'key': k, 'en': en, 'ar': ar} for k, en, ar, _n in COLUMNS],
            'fields': [{'key': k, 'en': en, 'ar': ar} for k, en, ar in FIELDS], 'totals': [{'key': k, 'en': en, 'ar': ar} for k, en, ar in TOTALS],
            'when': [{'key': k, 'label': v} for k, v in WHEN], 'tokens': sorted(TOKENS)}


# ------------------------------------------------------------------ the template from the settings
def esc(s):
    """a text typed by a user, made safe for the template source: HTML escaped, no template tags, no [[label]] marks"""
    s = _html.escape(str(s or ''), quote=True)
    return s.replace('{', '&#123;').replace('}', '&#125;').replace('[', '&#91;').replace(']', '&#93;').replace('|', '&#124;')


def lab(en, ar):
    return f'[[{esc(en)}|{esc(ar)}]]'


def text_html(s):
    """a free text: escaped, line breaks kept, {customer} … filled in"""
    out = []
    for part in re.split(r'(\{[a-z_]+\})', str(s or '')):
        m = re.fullmatch(r'\{([a-z_]+)\}', part)
        if m and m.group(1) in TOKENS:
            out.append('{{ ' + TOKENS[m.group(1)] + ' }}')
        else:
            out.append(esc(part).replace('\n', '<br>'))
    return ''.join(out)


def _num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _when(b, inner):
    w = b.get('when') or ''
    if w == 'trn':
        return '{% if inv.party.trn %}' + inner + '{% endif %}'
    if w == 'unpaid':
        return '{% if inv.unpaid %}' + inner + '{% endif %}'
    if w == 'credit':
        return '{% if inv.on_credit %}' + inner + '{% endif %}'
    if w == 'min':
        return '{% if inv.total_num >= ' + f'{max(0.0, _num(b.get("min"))):.2f}' + ' %}' + inner + '{% endif %}'
    return inner


def _title(settings, doc_type):
    from .designs import TITLE
    return TITLE.replace('class="blk doc-head"', 'class="blk doc-head tr-head"')


def _own_title(html, settings):
    """another title than the document's own, everywhere it is printed (the title block and the colour band)"""
    t = settings.get('doc_title') or {}
    en, ar = (t.get('en') or '').strip(), (t.get('ar') or '').strip()
    if not en and not ar:
        return html
    return (html.replace('{% if doc.title_ar %}', '{% if False %}').replace('{{ doc.title_ar }}', '')
            .replace('{{ doc.title }}', lab(en or ar, ar or en)))


def _parties():
    return ('<section class="blk tr-parties"><table class="tr-pt"><tr><td class="tr-pt-c"><div class="tr-box">'
            '<div class="sec-title">{{ inv.party.label }}</div><div class="tr-name">{{ inv.party.name }}</div>'
            '{% if inv.party.name_ar %}<div class="tr-name-ar">{{ inv.party.name_ar }}</div>{% endif %}'
            '{% if inv.party.address %}<div class="tr-addr">{{ inv.party.address|linebreaksbr }}</div>{% endif %}'
            '{% if inv.party.trn %}<div class="tr-trn">[[TRN|الرقم الضريبي]] <b>{{ inv.party.trn }}</b></div>{% endif %}'
            '{% if inv.party.contact %}<div class="tr-addr">{{ inv.party.contact }}</div>{% endif %}</div></td>'
            '{% if inv.ship_to %}<td class="tr-pt-g"></td><td class="tr-pt-c"><div class="tr-box"><div class="sec-title">{{ inv.ship_to.label }}</div>'
            '<div class="tr-name">{{ inv.ship_to.name }}</div><div class="tr-addr">{{ inv.ship_to.address|linebreaksbr }}</div></div></td>{% endif %}'
            '</tr></table></section>')


def _info(settings):
    rows = [f for f in settings.get('fields') or [] if f.get('on') and f.get('key') in FLD]
    if not rows:
        return ''
    cells = []
    for f in rows:
        k = f['key']
        cells.append('{% if inv.info.' + k + ' %}<tr><th>' + lab(f.get('en') or FLD[k][1], f.get('ar') or FLD[k][2]) + '</th><td>{{ inv.info.' + k + ' }}</td></tr>{% endif %}')
    return '<section class="blk tr-info"><table class="kv cols1 tr-kv"><tbody>' + ''.join(cells) + '</tbody></table></section>'


def _lines(settings):
    cols = [c for c in settings.get('columns') or [] if c.get('on') and c.get('key') in COL]
    if not cols:
        return ''
    head = ''.join(f'<th class="{"num" if COL[c["key"]][3] else ""} c-{c["key"]}">' + lab(c.get('en') or COL[c['key']][1], c.get('ar') or COL[c['key']][2]) + '</th>'
                   for c in cols)
    body = ''.join(f'<td class="{"num" if COL[c["key"]][3] else ""} c-{c["key"]}">{{{{ r.{c["key"]} }}}}</td>' for c in cols)
    n = len(cols)
    return ('<section class="blk"><table class="lines tr-lines"><thead><tr>' + head + '</tr></thead><tbody>'
            '{% for r in inv.rows %}{% if r.type == "section" %}<tr class="tr-sec"><td colspan="' + str(n) + '">{{ r.description }}</td></tr>'
            '{% elif r.type == "subtotal" %}<tr class="tr-sub"><td colspan="' + str(n - 1) + '">[[Subtotal|المجموع الفرعي]] – {{ r.description }}</td>'
            '<td class="num">{{ r.amount }}</td></tr>'
            '{% elif r.type == "note" %}<tr class="tr-note"><td colspan="' + str(n) + '">{{ r.description|linebreaksbr }}</td></tr>'
            '{% else %}<tr>' + body + '</tr>{% endif %}'
            '{% empty %}<tr><td colspan="' + str(n) + '" class="muted">–</td></tr>{% endfor %}</tbody></table></section>')


def _totals(settings):
    rows = [t for t in settings.get('totals') or [] if t.get('on') and t.get('key') in TOT]
    if not rows:
        return ''
    cells = []
    for t in rows:
        k = t['key']
        cells.append('{% if inv.totals.' + k + ' %}<tr class="tt-' + k + '"><th>' + lab(t.get('en') or TOT[k][1], t.get('ar') or TOT[k][2])
                     + '</th><td class="num">{{ inv.currency }} {{ inv.totals.' + k + ' }}</td></tr>{% endif %}')
    return '<section class="blk tr-totals"><table class="tr-tt"><tbody>' + ''.join(cells) + '</tbody></table></section>'


def _text(settings, key, cls):
    t = (settings.get('texts') or {}).get(key) or {}
    en, ar = t.get('en') or '', t.get('ar') or ''
    if not en.strip() and not ar.strip():
        return ''
    title = ''
    if (t.get('title_en') or '').strip() or (t.get('title_ar') or '').strip():
        title = '<h3 class="sec-title">' + lab(t.get('title_en') or t.get('title_ar'), t.get('title_ar') or t.get('title_en')) + '</h3>'
    if en.strip() and ar.strip():
        body = ('{% if lang == "ar" %}<div class="tr-txt" dir="rtl">' + text_html(ar) + '</div>{% elif lang == "bi" %}<div class="tr-txt">' + text_html(en)
                + '</div><div class="tr-txt tr-txt-ar" dir="rtl">' + text_html(ar) + '</div>{% else %}<div class="tr-txt">' + text_html(en) + '</div>{% endif %}')
    else:
        body = '<div class="tr-txt"' + (' dir="rtl"' if ar.strip() and not en.strip() else '') + '>' + text_html(en or ar) + '</div>'
    return f'<section class="blk {cls}">' + title + body + '</section>'


STATIC = {
    'optional': ('{% if inv.optional %}<section class="blk"><h3 class="sec-title">[[Optional – not included in the total|اختياري – غير مشمول في الإجمالي]]</h3>'
                 '<table class="lines tr-lines tr-opt"><thead><tr><th>[[Description|الوصف]]</th><th class="num">[[Qty|الكمية]]</th>'
                 '<th class="num">[[Unit price|سعر الوحدة]]</th><th class="num">[[Amount|المبلغ]]</th></tr></thead><tbody>{% for r in inv.optional %}'
                 '<tr><td>{{ r.description }}</td><td class="num">{{ r.qty }}</td><td class="num">{{ r.price }}</td><td class="num">{{ r.net }}</td></tr>'
                 '{% endfor %}</tbody></table></section>{% endif %}'),
    'words': ('{% if inv.words_en or inv.words_ar %}<div class="blk words tr-words"><b>[[Amount in words|المبلغ كتابة]]:</b> '
              '{% if lang == "ar" %}{{ inv.words_ar }}{% else %}{{ inv.words_en }}{% if lang == "bi" and inv.words_ar %}'
              '<div class="words-ar" dir="rtl">{{ inv.words_ar }}</div>{% endif %}{% endif %}</div>{% endif %}'),
    'payment': ('{% if inv.payment_term or inv.schedule %}<section class="blk payment tr-pay"><b>[[Payment term|شروط الدفع]]:</b> {{ inv.payment_term }}'
                '{% if inv.schedule %}<table class="lines tr-lines tr-sched"><thead><tr><th>#</th><th>[[Due date|تاريخ الاستحقاق]]</th><th class="num">%</th>'
                '<th class="num">[[Amount|المبلغ]]</th></tr></thead><tbody>{% for s in inv.schedule %}<tr><td>{{ s.label }}</td><td>{{ s.due }}</td>'
                '<td class="num">{{ s.pct }}</td><td class="num">{{ s.amount }}</td></tr>{% endfor %}</tbody></table>{% endif %}'
                '{% if inv.early_discount %}<div class="small">{{ inv.early_discount }}</div>{% endif %}</section>{% endif %}'),
    'notes': '{% if inv.notes %}<div class="blk notes"><b>[[Notes|ملاحظات]]</b><p>{{ inv.notes|linebreaksbr }}</p></div>{% endif %}',
    'terms': '{% if inv.terms %}<div class="blk notes"><b>[[Terms and conditions|الشروط والأحكام]]</b><p>{{ inv.terms|linebreaksbr }}</p></div>{% endif %}',
    'qr': ('{% if inv.qr %}<div class="blk tr-qr"><img src="{{ inv.qr }}" alt=""><div class="small muted">{{ inv.qr_note }}</div></div>{% endif %}'),
    'voucher': ('<section class="blk tr-voucher"><table class="tr-vt"><tr><td class="tr-amt"><div class="t-l">{{ inv.voucher.label }}</div>'
                '<div class="tr-big">{{ inv.currency }} {{ inv.voucher.amount }}</div></td><td class="tr-vd">'
                '{% if inv.voucher.method %}<div>[[Method|طريقة الدفع]]: <b>{{ inv.voucher.method }}</b></div>{% endif %}'
                '{% if inv.voucher.cheque %}<div>[[Cheque|الشيك]]: <b>{{ inv.voucher.cheque }}</b></div>{% endif %}'
                '{% if inv.voucher.account %}<div>[[Bank / cash|البنك / النقد]]: <b>{{ inv.voucher.account }}</b></div>{% endif %}'
                '{% if inv.voucher.charges %}<div>[[Bank charges|رسوم البنك]]: <b>{{ inv.voucher.charges }}</b></div>{% endif %}</td></tr></table></section>'),
    'allocations': ('{% if inv.allocations %}<section class="blk"><h3 class="sec-title">[[Invoices settled|الفواتير المسددة]]</h3>'
                    '<table class="lines tr-lines"><thead><tr><th>[[Invoice|الفاتورة]]</th><th>[[Date|التاريخ]]</th><th class="num">[[Invoice total|إجمالي الفاتورة]]</th>'
                    '<th class="num">[[Settled|المسدد]]</th></tr></thead><tbody>{% for a in inv.allocations %}<tr><td>{{ a.number }}</td><td>{{ a.date }}</td>'
                    '<td class="num">{{ a.total }}</td><td class="num">{{ a.amount }}</td></tr>{% endfor %}</tbody></table>'
                    '{% if inv.voucher.unallocated %}<div class="small muted">[[On account|على الحساب]]: {{ inv.voucher.unallocated }}</div>{% endif %}</section>{% endif %}'),
}


def compose(doc_type, settings, lang):
    """(html, css) of a trade document from its block-editor settings"""
    from .designs import BANDDOC_FORM, FOOTER, HEADERS, LOOK_CSS, LOOKS, SIGNATURES, WATERMARK, labels
    look = settings.get('look') or 'classic'
    hdr = settings.get('header') or LOOKS.get(look, LOOKS['classic'])['header']
    parts = [WATERMARK]
    for b in settings.get('blocks') or []:
        if not b.get('on'):
            continue
        k = b.get('key')
        h = ''
        if k == 'header':
            h = HEADERS.get(hdr, HEADERS['letterhead']).replace('@@LETTERHEAD@@', HEADERS['letterhead']).replace('@@BANDDOC@@', BANDDOC_FORM)
            if settings.get('logo_position') in ('left', 'right', 'center'):   # this design's logo side instead of the branding's
                h = h.replace('lh-{{ brand.logo_position }}', 'lh-' + settings['logo_position'])
        elif k == 'title':
            h = _title(settings, doc_type)
        elif k == 'parties':
            h = _parties()
        elif k == 'info':
            h = _info(settings)
        elif k == 'lines':
            h = _lines(settings)
        elif k == 'totals':
            h = _totals(settings)
        elif k == 'bank':
            h = _text(settings, 'bank', 'bank tr-bank')
        elif k in ('text1', 'text2', 'text3'):
            h = _text(settings, k, 'tr-text')
        elif k == 'signatures':
            h = SIGNATURES
        elif k == 'footer':
            parts.insert(1, FOOTER)
            continue
        elif k in STATIC:
            h = STATIC[k]
        if h:
            parts.append(_when(b, h))
    html = _own_title(f'<div class="doc look-{look} trade">\n' + '\n'.join(parts) + '\n</div>', settings)
    return labels(html, lang), LOOK_CSS.get(look, '') + TRADE_CSS


TRADE_CSS = """
/* v1.103.0 business documents */
.trade .tr-head { margin-bottom: 3mm; }
table.tr-pt { table-layout: fixed; } td.tr-pt-c { vertical-align: top; width: 48.5%; } td.tr-pt-g { width: 3%; }
.tr-box { border: .6pt solid var(--line); border-radius: 1.5mm; padding: 2mm 3mm; min-height: 18mm; }
.tr-name { font-weight: 700; font-size: 1.05em; } .tr-name-ar { font-family: var(--fa); font-weight: 700; }
.tr-addr { font-size: .88em; color: var(--muted); } .tr-trn { font-size: .88em; margin-top: .8mm; }
.trade .tr-parties { display: inline-block; width: 60%; vertical-align: top; }
.trade .tr-info { display: inline-block; width: 37.5%; vertical-align: top; margin-inline-start: 2%; }
table.tr-kv th { width: 45%; } table.tr-kv td { width: 55%; }
table.tr-lines td.c-no, table.tr-lines th.c-no { width: 6mm; text-align: center; }
table.tr-lines td.c-description { width: auto; }
tr.tr-sec td { font-weight: 700; color: var(--p); background: var(--p-soft); }
tr.tr-sub td { font-weight: 700; text-align: end; border-top: .6pt solid var(--line); }
tr.tr-note td { color: var(--muted); font-size: .9em; }
.tr-totals { text-align: end; }
table.tr-tt { width: 46%; margin-inline-start: auto; }
table.tr-tt th { text-align: start; font-weight: 600; color: var(--muted); padding: 1mm 2mm; }
table.tr-tt td { padding: 1mm 2mm; font-weight: 600; }
table.tr-tt tr.tt-total th, table.tr-tt tr.tt-total td { background: var(--p); color: #fff; font-size: 1.12em; font-weight: 700; }
table.tr-tt tr.tt-total .ar-l { color: rgba(255,255,255,.85); }
table.tr-tt tr.tt-balance th, table.tr-tt tr.tt-balance td { border-top: 1pt solid var(--p); color: var(--p-dark); font-weight: 700; }
.tr-bank { border: .6pt dashed var(--line); padding: 2mm 3mm; border-radius: 1.5mm; }
.tr-txt { font-size: .9em; white-space: normal; } .tr-txt-ar { font-family: var(--fa); margin-top: 1mm; }
.tr-qr img { width: 26mm; height: 26mm; }
table.tr-vt { table-layout: fixed; } td.tr-amt { width: 45%; vertical-align: middle; background: var(--p-soft); padding: 4mm; border-radius: 2mm; }
.tr-big { font-family: var(--hf); font-size: 2em; font-weight: 700; color: var(--p); } td.tr-vd { padding: 2mm 5mm; vertical-align: middle; line-height: 1.7; }
.look-formal .tr-box, .look-formal table.tr-tt { border: .8pt solid #6b7280; border-radius: 0; }
.look-minimal .tr-box { border: none; padding: 0; } .look-minimal table.tr-tt tr.tt-total th, .look-minimal table.tr-tt tr.tt-total td { background: none; color: var(--p); border-top: 1.2pt solid var(--p); }
"""


# ------------------------------------------------------------------ the data of a record
def _f(v):
    try:
        return f'{Decimal(str(v or 0)):,.{_dp()}f}'
    except Exception:   # noqa: BLE001
        return str(v or '')


def _dp():
    """v1.106.16 (QA 4/16 – prints): the company's money decimals (3 for KWD, OMR, BHD); the print showed 2 where the screen shows 3"""
    try:
        from zeo.money import places
        return max(2, places())
    except Exception:   # noqa: BLE001
        return 2


def _q(v):
    try:
        x = Decimal(str(v or 0))
        return f'{x:,.3f}'.rstrip('0').rstrip('.') if x % 1 else f'{x:,.0f}'
    except Exception:   # noqa: BLE001
        return str(v or '')


def _d(v, lang):
    from .contexts import d
    return d(v, 'ar' if lang == 'ar' else 'en') if v else ''


def _name(o):
    return str(o) if o is not None else ''


def _currency(obj):
    try:
        from ZeoLedger.services import base_currency
        return (getattr(obj, 'currency', '') or base_currency() or '').upper()
    except Exception:   # noqa: BLE001
        return (getattr(obj, 'currency', '') or 'AED').upper()


def _qr_svg(payload):
    from reportlab.graphics import renderSVG
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    w = QrCodeWidget(payload)
    b = w.getBounds()
    s = 120
    dr = Drawing(s, s, transform=[s / (b[2] - b[0]), 0, 0, s / (b[3] - b[1]), 0, 0])
    dr.add(w)
    return 'data:image/svg+xml;base64,' + base64.b64encode(renderSVG.drawToString(dr).encode()).decode()


def _rows(doc_type, obj):
    """the rows of the document: items, sections with their subtotal, notes – and the optional items apart"""
    from zeo.appkit.docrows import layout, rows_child, rows_of
    from zeo.appkit.engine import REGISTRY
    kit = BY_KEY[doc_type][8]
    rows, optional = [], []
    if isinstance(getattr(obj, 'lines', None), list):   # a request for quotation keeps its lines as JSON
        P = M('ZeoMasters.Product')
        prods = {p.pk: p for p in P.objects.filter(pk__in=[x.get('product') for x in obj.lines if isinstance(x, dict) and x.get('product')]).select_related('uom')}
        for i, x in enumerate([x for x in obj.lines if isinstance(x, dict)], 1):
            p = prods.get(x.get('product'))
            rows.append({'type': 'item', 'no': i, 'code': getattr(p, 'code', '') or getattr(p, 'number', '') if p else '',
                         'description': x.get('description') or (p.name if p else ''), 'qty': _q(x.get('qty')),
                         'unit': p.uom.code if p is not None and p.uom_id else '', 'price': '', 'discount': '', 'net': '', 'vat_rate': '', 'vat': '', 'total': '',
                         'hs_code': getattr(p, 'hs_code', '') if p else ''})
        return rows, optional
    reg = REGISTRY[kit[0]].regs[kit[1]]
    found = rows_child(reg)
    lines = rows_of(reg.app.regs[found[1]].model, obj) if found else []
    lay, _ot, _low = layout(lines)
    info = {x['id']: x for x in lay}
    sec, n = None, 0

    def close():
        if sec is not None:
            rows.append({'type': 'subtotal', 'description': sec.description, 'amount': _f(info.get(sec.pk, {}).get('subtotal'))})
    for r in lines:
        rt = getattr(r, 'row_type', 'item') or 'item'
        if rt == 'item' and getattr(r, 'optional', False):
            optional.append({'description': r.description or _name(getattr(r, 'product', None)), 'qty': _q(r.qty), 'price': _f(r.price), 'net': _f(r.net)})
            continue
        if rt == 'section':
            close()
            sec = r
            rows.append({'type': 'section', 'description': r.description})
            continue
        if rt in ('note', 'text'):
            rows.append({'type': 'note', 'description': (r.text if rt == 'text' and getattr(r, 'text', '') else r.description) or ''})
            continue
        n += 1
        hide = sec is not None and getattr(sec, 'hide_prices', False)
        p = getattr(r, 'product', None) if getattr(r, 'product_id', None) else None
        unit = r.uom.code if getattr(r, 'uom_id', None) else (getattr(getattr(p, 'uom', None), 'code', '') if p is not None else '')
        net = Decimal(str(getattr(r, 'net', 0) or 0))
        vat = Decimal(str(getattr(r, 'vat', 0) or 0))
        rate = getattr(r, 'vat_rate', None)
        if rate is None and getattr(r, 'tax_id', None) and hasattr(r, 'tax'):
            rate = getattr(r.tax, 'rate', None)
        if rate is None:
            rate = (vat * 100 / net) if net else 0
        rows.append({'type': 'item', 'no': n, 'code': (getattr(p, 'code', '') or getattr(p, 'number', '')) if p is not None else '',
                     'description': r.description or _name(p), 'qty': _q(r.qty), 'unit': unit,
                     'price': '' if hide else _f(getattr(r, 'price', 0)), 'discount': '' if hide or not getattr(r, 'discount', 0) else _q(r.discount),
                     'net': '' if hide else _f(net), 'vat_rate': '' if hide else f'{Decimal(str(rate)):.0f}%' if Decimal(str(rate)) == int(Decimal(str(rate))) else f'{Decimal(str(rate)):.2f}%',
                     'vat': '' if hide else _f(vat), 'total': '' if hide else _f(net + vat), 'hs_code': getattr(p, 'hs_code', '') if p is not None else ''})
    close()
    return rows, optional


def _party(doc_type, obj, lang):
    supplier = doc_type in SUPPLIER_DOCS
    who = getattr(obj, 'supplier', None) if getattr(obj, 'supplier_id', None) else (getattr(obj, 'partner', None) if getattr(obj, 'partner_id', None) else None)
    if doc_type == 'zp_rfq':
        sups = list(getattr(obj, 'suppliers', None).all()[:1]) if hasattr(obj, 'suppliers') else []
        who = who or (sups[0] if sups else None)
    if doc_type == 'zl_receipt':
        label = ('Received from', 'استلمنا من')
    elif doc_type == 'zl_payment':
        label = ('Paid to', 'صرف إلى')
    elif supplier:
        label = ('Supplier', 'المورد')
    else:
        label = ('Bill to', 'فاتورة إلى') if doc_type in INVOICES else ('Customer', 'العميل')
    name = getattr(obj, 'bill_to_name', '') or _name(who)
    addr = getattr(obj, 'bill_to_address', '') or (getattr(who, 'address', '') if who is not None else '')
    trn = getattr(obj, 'bill_to_trn', '') or (getattr(who, 'tax_id', '') if who is not None else '')
    contact = ' · '.join(x for x in ((getattr(who, 'mobile', '') or getattr(who, 'phone', '')) if who is not None else '', getattr(who, 'email', '') if who is not None else '') if x)
    out = {'label': label[1] if lang == 'ar' else (f'{label[0]} / {label[1]}' if lang == 'bi' else label[0]), 'name': name,
           'name_ar': getattr(who, 'arabic_name', '') if who is not None and lang != 'en' else '', 'address': addr or '', 'trn': trn or '', 'contact': contact}
    ship = None
    ship_addr = getattr(obj, 'ship_to_address', '') or ''
    if ship_addr and ship_addr.strip() != (addr or '').strip():
        sl = ('Deliver to', 'التسليم إلى')
        ship = {'label': sl[1] if lang == 'ar' else (f'{sl[0]} / {sl[1]}' if lang == 'bi' else sl[0]), 'name': name,
                'address': ' '.join(x for x in (ship_addr, getattr(obj, 'ship_to_city', '') or '', getattr(obj, 'ship_to_emirate', '') or '') if x)}
    return out, ship


def ctx(doc_type, obj, lang='en'):
    """the context of a record (plain data only)"""
    from .contexts import base, signers, words
    br = getattr(obj, 'branch', None) if getattr(obj, 'branch_id', None) else None
    c = base(doc_type, lang, branch=br)
    kind = getattr(obj, 'kind', '')
    number = getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or str(obj.pk)
    if doc_type == 'zs_quotation':
        number = getattr(obj, 'quote_number', '') or number
    title = BY_KEY[doc_type][1].split(' (')[0], BY_KEY[doc_type][2]
    if kind in KIND_TITLES and doc_type not in ('zs_quotation', 'zs_order'):
        title = KIND_TITLES[kind]
    if title[0].lower().startswith('tax ') and doc_type in ('zs_invoice', 'zs_credit', 'zl_invoice'):
        try:   # v1.107.2 (QA 13) no "Tax invoice" where the company charges no VAT (Qatar, Kuwait, not registered)
            from ZeoLedger import services as _LS
            if not getattr(_LS.settings(), 'vat_registered', True):
                title = ({'tax invoice': ('Invoice', 'فاتورة'), 'tax credit note': ('Credit note', 'إشعار دائن')}.get(title[0].lower()) or title)
        except Exception:   # noqa: BLE001
            pass
    c['doc'].update(number=number, date=_d(getattr(obj, 'date', None), lang), status='',
                    title=title[1] if lang == 'ar' else title[0], title_ar=title[1] if lang == 'bi' else '')
    party, ship = _party(doc_type, obj, lang)
    cur = _currency(obj)
    pt = getattr(obj, 'payment_term', None) if getattr(obj, 'payment_term_id', None) else None
    pt_txt = ''
    if pt is not None:
        try:
            from ZeoMasters import terms as _T
            pt_txt = (_T.text(pt, 'ar') if lang == 'ar' and getattr(pt, 'text_ar', '') else _T.text(pt, 'en')) + (f' / {pt.text_ar}' if lang == 'bi' and getattr(pt, 'text_ar', '') else '')
        except Exception:   # noqa: BLE001
            pt_txt = str(pt)
    sales = getattr(obj, 'seller', None) if getattr(obj, 'seller_id', None) else (getattr(obj, 'salesperson', None) if getattr(obj, 'salesperson_id', None) else None)
    order = getattr(obj, 'order', None) if getattr(obj, 'order_id', None) else None
    orig = getattr(obj, 'original', None) if getattr(obj, 'original_id', None) else None
    info = {'number': number, 'date': _d(getattr(obj, 'date', None), lang), 'due_date': _d(getattr(obj, 'due_date', None) or getattr(obj, 'reply_by', None), lang),
            'valid_until': _d(getattr(obj, 'valid_until', None), lang),
            'expected_date': _d(getattr(obj, 'expected_date', None) or getattr(obj, 'delivery_date', None), lang),
            'reference': getattr(obj, 'reference', '') or getattr(obj, 'supplier_ref', '') or '', 'order': getattr(order, 'number', '') if order else '',
            'payment_term': pt_txt, 'salesperson': _name(sales), 'currency': cur, 'place': getattr(obj, 'emirate', '') or getattr(obj, 'place_of_supply', '') or '',
            'original': getattr(orig, 'number', '') if orig else '', 'branch': _name(br),
            'method': obj.get_method_display() if hasattr(obj, 'get_method_display') and getattr(obj, 'method', '') else '',
            'cheque': ' · '.join(x for x in (getattr(obj, 'cheque_no', '') or '', _d(getattr(obj, 'cheque_date', None), lang), getattr(obj, 'cheque_bank', '') or '') if x),
            'account': _name(getattr(obj, 'journal', None)) if doc_type in VOUCHERS and getattr(obj, 'journal_id', None) else ''}
    inv = {'party': party, 'ship_to': ship, 'info': info, 'currency': cur, 'rows': [], 'optional': [], 'totals': {}, 'notes': getattr(obj, 'notes', '') or '',
           'terms': getattr(obj, 'terms', '') or '', 'payment_term': pt_txt, 'schedule': [], 'early_discount': '', 'qr': '', 'qr_note': '',
           'words_en': '', 'words_ar': '', 'unpaid': False, 'on_credit': bool(pt is not None and getattr(pt, 'days', 0)), 'total_num': 0.0,
           'voucher': None, 'allocations': []}
    if doc_type in VOUCHERS:
        amt = Decimal(str(getattr(obj, 'amount', 0) or 0))
        lab_ = ('Amount received', 'المبلغ المستلم') if doc_type == 'zl_receipt' else ('Amount paid', 'المبلغ المدفوع')
        inv['voucher'] = {'label': lab_[1] if lang == 'ar' else (f'{lab_[0]} / {lab_[1]}' if lang == 'bi' else lab_[0]), 'amount': _f(amt),
                          'method': info['method'], 'cheque': info['cheque'], 'account': info['account'],
                          'charges': _f(obj.charges) if getattr(obj, 'charges', 0) else '', 'unallocated': _f(obj.unallocated) if getattr(obj, 'unallocated', 0) else ''}
        try:
            inv['allocations'] = [{'number': a.doc.number, 'date': _d(a.doc.date, lang), 'total': _f(a.doc.total), 'amount': _f(a.amount)}
                                  for a in obj.allocations.select_related('doc')[:60]]
        except Exception:   # noqa: BLE001
            inv['allocations'] = []
        total = amt
        inv['notes'] = getattr(obj, 'notes', '') or ''
    else:
        inv['rows'], inv['optional'] = _rows(doc_type, obj)
        total = Decimal(str(getattr(obj, 'total', 0) or 0))
        paid = Decimal(str(getattr(obj, 'paid', 0) or 0))
        bal = getattr(obj, 'balance', None)
        bal = Decimal(str(bal)) if bal is not None else (total - paid if doc_type in INVOICES else Decimal(0))
        if doc_type in INVOICES and getattr(obj, 'balance', None) is not None and not paid:
            paid = total - bal
        inv['totals'] = {'net': _f(getattr(obj, 'net', None)) if getattr(obj, 'net', None) is not None else '',
                         'vat': _f(getattr(obj, 'vat', None)) if getattr(obj, 'vat', None) is not None else '',
                         'total': _f(total) if getattr(obj, 'total', None) is not None else '', 'paid': _f(paid) if paid else '', 'balance': _f(bal) if paid and bal else ''}
        inv['unpaid'] = bool(doc_type in INVOICES and bal > 0)
        sched = getattr(obj, 'schedule', None) or []
        if isinstance(sched, list) and len(sched) > 1:
            try:
                from ZeoMasters import terms as _T
                inv['schedule'] = [{'label': str(r['seq']) + (f" {r.get('label')}" if r.get('label') else ''), 'due': _d(r['due'], lang),
                                    'pct': f"{r['pct']:g}", 'amount': _f(r['amount'])} for r in _T.from_json(sched)]
            except Exception:   # noqa: BLE001
                inv['schedule'] = []
        if getattr(obj, 'discount_amount', None) and getattr(obj, 'discount_until', None):
            inv['early_discount'] = (f'Early-payment discount {_f(obj.discount_amount)} if paid by {obj.discount_until:%d/%m/%Y}.')
    inv['total_num'] = float(total)
    if total and doc_type != 'zp_rfq':
        inv['words_en'] = words(total, 'en') if lang != 'ar' else ''
        inv['words_ar'] = words(total, 'ar') if lang != 'en' else ''
    qr_payload = getattr(obj, 'zatca_qr', '') or ''
    if not qr_payload and doc_type in ('zs_invoice', 'zs_credit', 'zl_invoice') and getattr(obj, 'total', None) is not None:
        try:   # v1.107.2 (QA 13) a Saudi tax invoice not stamped by the phase 2 integration still carries the ZATCA phase 1 QR code
            from ZeoLedger import zatca as _Z
            if _Z.is_saudi():
                qr_payload = _Z.phase1_qr(c['company'].get('name', ''), c['company'].get('trn', ''),
                                          getattr(obj, 'posted_at', None) or getattr(obj, 'created_at', None) or getattr(obj, 'date', None),
                                          total, getattr(obj, 'vat', 0))
        except Exception:   # noqa: BLE001 – the invoice prints anyway, with the details QR
            log.debug('zatca phase 1 qr', exc_info=True)
    if doc_type in INVOICES or doc_type in VOUCHERS:
        if not qr_payload:
            co = c['company']
            qr_payload = '\n'.join(x for x in (co.get('name', ''), f"TRN {co.get('trn')}" if co.get('trn') else '', f"{c['doc']['title']} {number}",
                                              _d(getattr(obj, 'date', None), 'en'), f"{cur} {_f(total)}",
                                              f"VAT {_f(getattr(obj, 'vat', 0))}" if getattr(obj, 'vat', None) is not None else '') if x)
            inv['qr_note'] = 'Scan for the document details' if lang == 'en' else ('امسح لعرض بيانات المستند' if lang == 'ar' else 'Scan for the document details / امسح لعرض بيانات المستند')
        else:
            inv['qr_note'] = 'Scan to verify the e-invoice (ZATCA)'
        try:
            inv['qr'] = _qr_svg(qr_payload)
        except Exception:   # noqa: BLE001
            log.debug('qr', exc_info=True)
    c['inv'] = inv
    co = c['company'].get('signatory_name', '')
    if doc_type in ('zs_quotation',):
        sig = (('Prepared by', 'أعده', '', '', False), ('Approved by', 'اعتمده', co, '', True), ('Accepted by the customer', 'قبول العميل', '', '', False))
    elif doc_type in ('zp_order', 'zp_rfq'):
        sig = (('Prepared by', 'أعده', '', '', False), ('Approved by', 'اعتمده', co, '', True), ('Accepted by the supplier', 'قبول المورد', '', '', False))
    elif doc_type in VOUCHERS:
        sig = (('Prepared by', 'أعده', '', '', False), ('Approved by', 'اعتمده', co, '', True),
               ('Received by', 'المستلم', party['name'] if doc_type == 'zl_payment' else '', '', False))
    else:
        sig = (('Prepared by', 'أعده', '', '', False), ('Authorised signatory', 'المفوض بالتوقيع', co, '', True), ('Received by', 'المستلم', '', '', False))
    c['signers'] = signers(c, lang, *sig)
    return c


SAMPLE_ROWS = [('ERP implementation – phase 1', 'SRV-001', 1, 'job', 45000, 0), ('User training (days)', 'SRV-010', 3, 'day', 2500, 10),
               ('Barcode scanner – Zebra DS2208', 'HW-2208', 4, 'pcs', 395, 0), ('Annual support and maintenance', 'SRV-020', 1, 'year', 12000, 0)]


def sample_ctx(doc_type, lang='en'):
    """made-up data for the gallery and previews without a record (the company's own letterhead and branding)"""
    from .contexts import base, signers, words
    from zeo.tz import today
    c = base(doc_type, lang)
    if not c['company'].get('name'):
        c['company'].update(name='Golden Dune Integrated Services LLC', initials='GD')
    title = BY_KEY[doc_type][1].split(' (')[0], BY_KEY[doc_type][2]
    num = {'zs_quotation': 'SQ-00042', 'zs_order': 'SO-00042', 'zs_invoice': 'INV-00042', 'zs_credit': 'CN-00007', 'zp_rfq': 'RFQ-00012', 'zp_order': 'PO-00042',
           'zl_invoice': 'INV-00042', 'zl_bill': 'BIL-00042', 'zl_receipt': 'RV-00042', 'zl_payment': 'PV-00042'}[doc_type]
    td = today()
    c['doc'].update(number=num, date=_d(td, lang), title=title[1] if lang == 'ar' else title[0], title_ar=title[1] if lang == 'bi' else '')
    supplier = doc_type in SUPPLIER_DOCS
    pl = (('Received from', 'استلمنا من') if doc_type == 'zl_receipt' else ('Paid to', 'صرف إلى') if doc_type == 'zl_payment' else
          ('Supplier', 'المورد') if supplier else ('Bill to', 'فاتورة إلى') if doc_type in INVOICES else ('Customer', 'العميل'))
    party = {'label': pl[1] if lang == 'ar' else (f'{pl[0]} / {pl[1]}' if lang == 'bi' else pl[0]),
             'name': 'Gulf Office Supplies Trading LLC' if supplier else 'Al Noor Trading LLC', 'name_ar': '' if lang == 'en' else ('شركة النور للتجارة ذ.م.م' if not supplier else ''),
             'address': 'Office 1204, Al Reem Tower\nAl Majaz 3, Sharjah, UAE', 'trn': '100234567800003', 'contact': '+971 6 555 0142 · accounts@alnoor.example.ae'}
    ship = None if supplier or doc_type in VOUCHERS else {'label': 'التسليم إلى' if lang == 'ar' else ('Deliver to / التسليم إلى' if lang == 'bi' else 'Deliver to'),
                                                          'name': party['name'], 'address': 'Warehouse 7, Industrial Area 13\nSharjah, UAE'}
    rows, net, vat = [], Decimal(0), Decimal(0)
    for i, (desc, code, q, u, p, disc) in enumerate(SAMPLE_ROWS, 1):
        n = Decimal(q) * Decimal(p) * (1 - Decimal(disc) / 100)
        v = n * Decimal('0.05')
        net, vat = net + n, vat + v
        rows.append({'type': 'item', 'no': i, 'code': code, 'description': desc, 'qty': _q(q), 'unit': u, 'price': '' if doc_type == 'zp_rfq' else _f(p),
                     'discount': _q(disc) if disc else '', 'net': '' if doc_type == 'zp_rfq' else _f(n), 'vat_rate': '' if doc_type == 'zp_rfq' else '5%',
                     'vat': '' if doc_type == 'zp_rfq' else _f(v), 'total': '' if doc_type == 'zp_rfq' else _f(n + v), 'hs_code': '847130' if code.startswith('HW') else ''})
    total = net + vat
    info = {'number': num, 'date': _d(td, lang), 'due_date': _d(td.replace(day=28) if td.day < 28 else td, lang), 'valid_until': _d(td, lang),
            'expected_date': _d(td, lang), 'reference': 'PO-7781', 'order': 'SO-00042', 'payment_term': '30 days' if lang != 'ar' else '30 يومًا', 'salesperson': 'Layla Hassan',
            'currency': 'AED', 'place': 'Sharjah', 'original': 'INV-00031', 'branch': 'Head office', 'method': 'Cheque', 'cheque': '000452 · Emirates NBD',
            'account': 'Emirates NBD – current account'}
    inv = {'party': party, 'ship_to': ship, 'info': info, 'currency': 'AED', 'rows': rows if doc_type not in VOUCHERS else [], 'optional': [],
           'totals': {} if doc_type in VOUCHERS or doc_type == 'zp_rfq' else {'net': _f(net), 'vat': _f(vat), 'total': _f(total),
                                                                              'paid': _f(10000) if doc_type in INVOICES else '', 'balance': _f(total - 10000) if doc_type in INVOICES else ''},
           'notes': 'Thank you for your business.' if lang != 'ar' else 'شكرًا لتعاملكم معنا.', 'terms': '50% on order, 50% on go-live.' if doc_type in ('zs_quotation', 'zs_order') else '',
           'payment_term': info['payment_term'], 'schedule': [], 'early_discount': '', 'qr': '', 'qr_note': '', 'unpaid': doc_type in INVOICES, 'on_credit': True,
           'total_num': float(total), 'voucher': None, 'allocations': []}
    if doc_type in VOUCHERS:
        lab_ = ('Amount received', 'المبلغ المستلم') if doc_type == 'zl_receipt' else ('Amount paid', 'المبلغ المدفوع')
        inv['voucher'] = {'label': lab_[1] if lang == 'ar' else (f'{lab_[0]} / {lab_[1]}' if lang == 'bi' else lab_[0]), 'amount': _f(21250), 'method': 'Cheque',
                          'cheque': '000452 · Emirates NBD', 'account': 'Emirates NBD – current account', 'charges': '', 'unallocated': ''}
        inv['allocations'] = [{'number': 'INV-00031', 'date': _d(td, lang), 'total': _f(15750), 'amount': _f(15750)},
                              {'number': 'INV-00036', 'date': _d(td, lang), 'total': _f(9500), 'amount': _f(5500)}]
        total = Decimal(21250)
        inv['total_num'] = float(total)
    if doc_type != 'zp_rfq':
        inv['words_en'] = words(total, 'en') if lang != 'ar' else ''
        inv['words_ar'] = words(total, 'ar') if lang != 'en' else ''
    if doc_type in INVOICES or doc_type in VOUCHERS:
        inv['qr'] = _qr_svg(f"{c['company'].get('name')}\n{c['doc']['title']} {num}\nAED {_f(total)}")
        inv['qr_note'] = 'Scan for the document details' if lang != 'ar' else 'امسح لعرض بيانات المستند'
    c['inv'] = inv
    co = c['company'].get('signatory_name', '') or 'Sara Al Hashimi'
    c['signers'] = signers(c, lang, ('Prepared by', 'أعده', '', '', False), ('Authorised signatory', 'المفوض بالتوقيع', co, '', True),
                           ('Received by', 'المستلم', '', '', False))
    return c


# ------------------------------------------------------------------ records the editor previews with
def queryset(doc_type, c):
    if not (c and c.admin):   # the designs are a company administrator's work; their previews use real documents
        return None
    try:
        m = M(BY_KEY[doc_type][7])
    except LookupError:
        return None
    qs = m.objects.all()
    if doc_type in ('zs_quotation', 'zs_order'):
        qs = qs.filter(status__in=QUOTE_STATES) if doc_type == 'zs_quotation' else qs.exclude(status__in=QUOTE_STATES)
    elif doc_type in ('zs_invoice', 'zs_credit'):
        qs = qs.filter(kind='invoice') if doc_type == 'zs_invoice' else qs.exclude(kind='invoice')
    elif doc_type in ('zl_invoice', 'zl_bill'):
        qs = qs.filter(kind__in=('invoice', 'credit') if doc_type == 'zl_invoice' else ('bill', 'debit'))
    elif doc_type in VOUCHERS:
        qs = qs.filter(kind='receipt') if doc_type == 'zl_receipt' else qs.exclude(kind='receipt')
    return qs


def label_of(doc_type, o):
    who = getattr(o, 'partner', None) if getattr(o, 'partner_id', None) else (getattr(o, 'supplier', None) if getattr(o, 'supplier_id', None) else None)
    num = (getattr(o, 'quote_number', '') if doc_type == 'zs_quotation' else '') or getattr(o, 'number', '') or f'#{o.pk}'
    return ' – '.join(x for x in (num, _name(who), f"{getattr(o, 'currency', '') or ''} {_f(getattr(o, 'total', None) or getattr(o, 'amount', None) or 0)}".strip()) if x)


def search(doc_type, qs, q):
    from django.db.models import Q
    f = Q(number__icontains=q)
    if doc_type in ('zs_quotation', 'zs_order'):
        f |= Q(quote_number__icontains=q)
    return qs.filter(f)


# ------------------------------------------------------------------ printing a record of an app with the company's design
def design_for(doc_type, obj, lang=None):
    """the company's design for this record: one for the customer / supplier, the branch and language, the company – None when it has none
    (samples count only when the company set one as the default)"""
    from .models import PrintDefault
    from .services import COMPAT
    who = getattr(obj, 'partner_id', None) or getattr(obj, 'supplier_id', None)
    br = getattr(obj, 'branch_id', None)
    rows = list(PrintDefault.objects.filter(doc_type=doc_type).select_related('template'))
    ok = COMPAT.get(lang) if lang else None
    for want in ([('p', who)] if who else []) + [('b', br, lang or ''), ('b', br, '')] * bool(br) + [('b', None, lang or ''), ('b', None, '')]:
        for r in rows:
            if ok is not None and r.template.language not in ok:
                continue
            if want[0] == 'p' and getattr(r, 'partner_id', None) == want[1]:
                return r.template
            if want[0] == 'b' and not getattr(r, 'partner_id', None) and r.branch_id == want[1] and r.language == want[2]:
                return r.template
    return None


def design_pdf(reg, obj, request=None, print_layout=None, print_lang=None):
    """the PDF of the company's design for a document of an app, or None (the built-in layout is printed). A built-in layout
    (compact / formal) chosen when printing, or kept on the customer / supplier, stays the built-in layout; "design" chosen when
    printing uses the company's design even when none is the default yet."""
    try:
        from .engine import available
        if not available():
            return None
        doc_type = doc_for(type(obj), obj)
        if doc_type is None:
            return None
        q = getattr(request, 'GET', None) or {}
        asked = print_layout or q.get('layout', '') or ''
        try:
            from ZeoMasters.docout import print_options
            lay, lg = print_options(obj, '' if asked == 'design' else asked, print_lang or q.get('lang', '') or '')
        except Exception:   # noqa: BLE001
            lay, lg = asked or 'standard', print_lang or ''
        if asked == 'builtin' or (asked != 'design' and lay in ('compact', 'formal')):
            return None
        lang = {'both': 'bi', 'en': 'en', 'ar': 'ar'}.get(lg or '', None)
        t = design_for(doc_type, obj, lang) or (design_for(doc_type, obj, None) if lang else None)
        if t is None and asked == 'design':
            from .models import PrintTemplate
            t = (PrintTemplate.objects.filter(doc_type=doc_type, is_sample=False).order_by('-updated_at').first()
                 or PrintTemplate.objects.filter(doc_type=doc_type, is_sample=True, sample_key='classic').first())
        if t is None:
            return None
        from .services import pdf
        # v1.106.16 (QA 11) Arabic or both chosen, and the company has only an English design: the design is printed with every label in
        # English and Arabic (before: in English) – a design made in Arabic or bilingual is used as it is
        use = t.language or 'en'
        if lang in ('ar', 'bi') and use == 'en':
            use = 'bi'
        return pdf(t, ctx(doc_type, obj, use))
    except Exception:   # noqa: BLE001 – a broken design never stops a document from printing: the built-in layout is printed
        log.exception('print design of %s', getattr(obj, 'pk', ''))
        return None
