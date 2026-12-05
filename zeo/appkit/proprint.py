"""v1.101.3 Print templates – a gallery of designs for the printed documents of every app.

render(doc, theme) takes a plain description of a document and returns the PDF bytes in one of the THEMES:

    title, title_ar, number, status            the document name (English and Arabic), its number and a status badge
    meta        [(label, value)]               the strip under the header (dates, references)
    highlight   (label, value)                 the strip's last cell, emphasised (amount due, quantity …)
    parties     [(heading, [lines])]           up to three cards: bill to, ship to, supplier, item to make …
    blocks      [{'kind': 'table' | 'kv' | 'text', …}]  the body: item tables, detail pairs, text
    totals      [(label, value, style)]        the totals; style '' | 'sub' | 'grand' | 'due'
    side        [(title, text)]                next to the totals: amount in words, payment term, bank details
    notes       [(title, text)]                notes and terms, side by side
    signatures  [label]                        signature boxes; the first is for the company with its signatory

Labels are English; the bilingual theme adds the Arabic under each one. Latin text is set in Liberation Sans or Serif,
Arabic in Noto Naskh Arabic (shaped, right to left). Page numbers "Page n of N" and the company line are on every page."""
import io
import os

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

PAGE_W, PAGE_H = A4
MARGIN = 15 * mm

# ------------------------------------------------------------------ the designs
_BASE = dict(font='sans', size=1.0, primary='#16324f', accent='#0f8b8d', ink='#1f2933', muted='#6b7280', line='#e3e8ee', soft='#f3f6f9',
             zebra='#f8fafc', header='split', frame='band', strip='soft', cards='topline', table='fill', head_bg=None, head_fg='#ffffff',
             grid=False, zebra_rows=True, totals='card', bilingual=False, title_case='upper', section_bg='#e8f2f2', round=4, band_sub='#d5ebe4')
THEMES = {
    'professional': dict(label='Professional', note='Navy band, teal accents, rounded info strip – the all-round business look'),
    'modern': dict(label='Modern', note='Coloured header block, emerald accents, card layout', primary='#0b5345', accent='#17a589', header='band',
                   frame='sidebar', section_bg='#e6f4ef', soft='#eef7f4', zebra='#f6fbf9'),
    'classic': dict(label='Classic', note='Serif type, centred letterhead, ruled grid and page border – traditional and formal', font='serif',
                    primary='#5b1a1a', accent='#8b2c2c', header='center', frame='border', strip='boxed', cards='box', table='fill', grid=True,
                    zebra_rows=False, totals='grid', head_bg='#5b1a1a', section_bg='#f5ecec', soft='#faf6f6', title_case='title', round=0),
    'minimal': dict(label='Minimal', note='Black and white, hairlines and white space – light on ink', primary='#111827', accent='#111827',
                    header='minimal', frame='none', strip='lines', cards='plain', table='underline', head_fg='#111827',
                    zebra_rows=False, totals='plain', section_bg='#f3f4f6', title_case='title', round=0),
    'spreadsheet': dict(label='Spreadsheet', note='Full grid like a worksheet – every figure in its box, dense and clear', primary='#1f2937',
                        accent='#2563eb', header='sheet', frame='none', strip='boxed', cards='box', table='fill', head_bg='#e5e7eb',
                        head_fg='#111827', grid=True, zebra_rows=False, totals='grid', size=0.95, section_bg='#eef2ff', round=0),
    'elegant': dict(label='Elegant', note='Charcoal with gold rules, serif type – premium and understated', font='serif', primary='#2b2b2b',
                    accent='#b08d57', header='center', frame='goldrule', strip='lines', cards='topline', table='underline', head_fg='#2b2b2b',
                    zebra_rows=False, totals='plain', section_bg='#f7f2ea', soft='#faf7f2', title_case='spaced', round=0),
    'bilingual': dict(label='Bilingual (English / Arabic)', note='Every label in English and Arabic – for UAE government and formal use',
                      primary='#0f3d3e', accent='#c8102e', bilingual=True, section_bg='#eaf1f1', soft='#f2f6f6', size=0.94),
    'compact': dict(label='Compact', note='Smaller type and tight spacing – fits long documents on fewer pages', primary='#334155',
                    accent='#0ea5e9', size=0.86, strip='lines', cards='plain', totals='plain', section_bg='#eef6fb'),
}
for _k, _v in THEMES.items():
    THEMES[_k] = {**_BASE, **_v, 'key': _k}
SIGNATORY = ('Authorised signature', 'Prepared by')   # the boxes signed by the company's signatory (name, signature and stamp)
THEME_CHOICES = tuple((k, v['label']) for k, v in THEMES.items())

AR = {
    'Tax invoice': 'فاتورة ضريبية', 'Quotation': 'عرض سعر', 'Purchase order': 'أمر شراء', 'Delivery note': 'إشعار تسليم', 'Goods received note': 'إشعار استلام بضاعة',
    'Production order': 'أمر إنتاج', 'Progress claim': 'مطالبة دفعة', 'Credit note': 'إشعار دائن', 'Debit note': 'إشعار مدين', 'Bill': 'فاتورة مورد',
    'Sales order': 'أمر بيع', 'Request for quotation': 'طلب عرض سعر', 'Stock transfer': 'تحويل مخزون', 'Receipt voucher': 'سند قبض',
    'Date': 'التاريخ', 'Invoice date': 'تاريخ الفاتورة', 'Quote date': 'تاريخ العرض', 'Order date': 'تاريخ الأمر', 'Due date': 'تاريخ الاستحقاق',
    'Valid until': 'صالح حتى', 'Reference': 'المرجع', 'Customer ref.': 'مرجع العميل', 'Payment term': 'شروط الدفع', 'Expected delivery': 'التسليم المتوقع',
    'Balance due': 'الرصيد المستحق', 'Amount due': 'المبلغ المستحق', 'Total': 'الإجمالي', 'Quote total': 'إجمالي العرض', 'Order total': 'إجمالي الأمر',
    'Bill to': 'فاتورة إلى', 'Ship to': 'الشحن إلى', 'Deliver to': 'التسليم إلى', 'Supplier': 'المورد', 'Customer': 'العميل', 'From': 'من',
    'Bill from': 'فاتورة من', '#': '#', 'Item and description': 'الصنف والوصف', 'Item': 'الصنف', 'Description': 'الوصف',
    'Qty': 'الكمية', 'Quantity': 'الكمية', 'Unit': 'الوحدة', 'Rate': 'السعر', 'Disc %': 'خصم %', 'VAT %': 'الضريبة %', 'VAT': 'ضريبة القيمة المضافة',
    'Amount': 'المبلغ', 'Subtotal': 'المجموع الفرعي', 'Paid': 'المدفوع', 'Amount in words': 'المبلغ كتابةً',
    'Bank details': 'التفاصيل البنكية', 'Notes': 'ملاحظات', 'Terms and conditions': 'الشروط والأحكام', 'Received by': 'استلم بواسطة',
    'Authorised signature': 'التوقيع المعتمد', 'Accepted by': 'قبول العميل', 'Accepted by the supplier': 'قبول المورد', 'Delivered by': 'سلّم بواسطة',
    'Checked by': 'دقق بواسطة', 'Warehouse': 'المستودع', 'Code': 'الرمز', 'Lot / serial': 'التشغيلة / الرقم التسلسلي',
    'Items': 'الأصناف', 'Total quantity': 'إجمالي الكمية', 'Status': 'الحالة',
    'Item to make': 'الصنف المراد تصنيعه', 'Production': 'الإنتاج', 'Start': 'البدء', 'Due': 'الاستحقاق', 'Bill of materials': 'قائمة المواد',
    'Components to issue': 'المكونات المطلوب صرفها', 'Component': 'المكوّن', 'Planned': 'المخطط', 'Issued': 'المصروف', 'Operations': 'العمليات',
    'Step': 'الخطوة', 'Work centre': 'مركز العمل', 'Machine': 'الآلة', 'Planned min': 'الدقائق المخططة', 'Actual min': 'الدقائق الفعلية', 'Done': 'تم',
    'Planned by': 'خطط بواسطة', 'Quality': 'الجودة', 'Project': 'المشروع', 'Job': 'العمل', 'Output': 'الإنتاج المكتمل',
    'Work up to': 'الأعمال حتى', 'Certificate no.': 'رقم الشهادة', 'Contract': 'العقد', 'Contract value': 'قيمة العقد', '% to date': 'النسبة حتى تاريخه',
    'Value to date': 'القيمة حتى تاريخه', 'Previous': 'السابق', 'This period': 'هذه الفترة', 'This claim': 'هذه المطالبة', 'Gross value to date': 'إجمالي القيمة حتى تاريخه',
    'Less previously claimed': 'ناقص المطالب به سابقاً', 'Less retention': 'ناقص المحتجزات', 'Less advance recovery': 'ناقص استرداد الدفعة المقدمة',
    'Less deductions': 'ناقص الخصومات', 'Net before VAT': 'الصافي قبل الضريبة', 'Prepared by': 'أعد بواسطة', 'Certified by': 'اعتمد بواسطة',
    'Bill of quantities – progress': 'جدول الكميات – الإنجاز', 'Customer approval': 'موافقة العميل', 'Store keeper': 'أمين المخزن',
    'Value': 'القيمة', 'Unit cost': 'تكلفة الوحدة', 'Total value': 'إجمالي القيمة', 'Lot': 'التشغيلة', 'Source': 'المصدر',
}

_FONTS = {}
import contextvars as _cv   # noqa: E402
PRINT_LANG = _cv.ContextVar('zeo_print_lang', default='')   # v1.106.16 (QA 11) the language of the document being printed


def ar_of(text):
    """v1.106.16 (QA 11) the Arabic of a printed label: the document list above, else the company's Arabic language pack ('' when none) –
    before only the ~120 words above had Arabic, so most labels printed in English even in an Arabic or bilingual print"""
    if not text:
        return ''
    if AR.get(text):
        return AR[text]
    try:
        from Translations.i18n import tr
        x = tr(text, lang='ar')
        return x if x and x != text and _arabic(x) else ''
    except Exception:   # noqa: BLE001
        return ''


def fonts(family='sans'):
    """(latin, latin bold, arabic, arabic bold) – Helvetica / Times when the font files are missing"""
    if family in _FONTS:
        return _FONTS[family]
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    d = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'Translations', 'fonts')
    base = 'LiberationSerif' if family == 'serif' else 'LiberationSans'
    name = 'ZeoSerif' if family == 'serif' else 'ZeoSans'
    try:
        pdfmetrics.registerFont(TTFont(name, os.path.join(d, f'{base}-Regular.ttf')))
        pdfmetrics.registerFont(TTFont(f'{name}-Bold', os.path.join(d, f'{base}-Bold.ttf')))
        lat = (name, f'{name}-Bold')
    except Exception:   # noqa: BLE001
        lat = ('Times-Roman', 'Times-Bold') if family == 'serif' else ('Helvetica', 'Helvetica-Bold')
    try:
        from Translations.pdf import fonts as ar_fonts
        ar = tuple(ar_fonts())
    except Exception:   # noqa: BLE001
        ar = lat
    _FONTS[family] = lat + ar
    return _FONTS[family]


def _shape(t):
    try:
        from Translations.pdf import shape
        return shape(t)
    except Exception:   # noqa: BLE001
        return t


def _arabic(t):
    return any('؀' <= ch <= 'ۿ' for ch in t)


def _esc(t):
    return t.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def C(hexcolor):
    try:
        return colors.HexColor(hexcolor)
    except (ValueError, TypeError, AttributeError):   # v1.106.11 a print colour such as "#zzzzzz" failed every PDF of the company
        return colors.HexColor('#1f3a5f')


class Ctx:
    """the design, the body width and the paragraph maker"""

    def __init__(self, th, body_w):
        self.t = th
        self.f = fonts(th['font'])
        self.W = body_w

    def P(self, t, size=8.5, bold=False, color=None, align=0, leading=None):
        t = '' if t is None else str(t)
        size = size * self.t['size']
        ar = _arabic(t)
        if ar:
            t = _shape(t)
        font = (self.f[3] if bold else self.f[2]) if ar else (self.f[1] if bold else self.f[0])
        return Paragraph(_esc(t).replace('\n', '<br/>'), ParagraphStyle('p', fontName=font, fontSize=size, leading=leading or size * 1.34,
                                                                         textColor=C(color or self.t['ink']), alignment=align))

    def L(self, text, size=7, bold=True, color=None, align=0, upper=True):
        """a label: in capitals for most designs; with the Arabic under it in the bilingual design"""
        en = text.upper() if upper and self.t['key'] not in ('classic', 'minimal', 'elegant') else text
        if self.t['bilingual'] and ar_of(text):   # one paragraph: the English, the Arabic under it in the Arabic font
            sz = size * self.t['size']
            lat = self.f[1] if bold else self.f[0]
            arf = self.f[3] if bold else self.f[2]
            markup = f'<font name="{lat}">{_esc(en)}</font><br/><font name="{arf}" size="{sz * 1.05:.2f}">{_esc(_shape(ar_of(text)))}</font>'
            return Paragraph(markup, ParagraphStyle('pl', fontName=lat, fontSize=sz, leading=sz * 1.45, textColor=C(color or self.t['muted']), alignment=align))
        return self.P(en, size, bold, color or self.t['muted'], align)

    def title(self, text):
        c = self.t['title_case']
        if c == 'upper':
            return text.upper()
        if c == 'spaced':
            return '\u00a0\u00a0\u00a0'.join(' '.join(w) for w in text.upper().split())
        return text


# ------------------------------------------------------------------ page frame and "Page n of N"
def _numbered(footer_left, th, closing=''):
    f = fonts(th['font'])

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            n = len(self._pages)
            for st in self._pages:
                self.__dict__.update(st)
                self._frame(n)
                super().showPage()
            super().save()

        def _frame(self, total):
            self.saveState()
            fr = th['frame']
            if fr == 'band':
                self.setFillColor(C(th['primary']))
                self.rect(0, PAGE_H - 5 * mm, PAGE_W, 5 * mm, stroke=0, fill=1)
                self.setFillColor(C(th['accent']))
                self.rect(0, PAGE_H - 6.2 * mm, PAGE_W, 1.2 * mm, stroke=0, fill=1)
            elif fr == 'sidebar':
                self.setFillColor(C(th['primary']))
                self.rect(0, 0, 5 * mm, PAGE_H, stroke=0, fill=1)
                self.setFillColor(C(th['accent']))
                self.rect(5 * mm, 0, 1.2 * mm, PAGE_H, stroke=0, fill=1)
            elif fr == 'border':
                self.setStrokeColor(C(th['primary']))
                self.setLineWidth(1.2)
                self.rect(8 * mm, 8 * mm, PAGE_W - 16 * mm, PAGE_H - 16 * mm)
                self.setLineWidth(0.4)
                self.rect(9.4 * mm, 9.4 * mm, PAGE_W - 18.8 * mm, PAGE_H - 18.8 * mm)
            elif fr == 'goldrule':
                self.setStrokeColor(C(th['accent']))
                self.setLineWidth(1.6)
                self.line(MARGIN, PAGE_H - 8 * mm, PAGE_W - MARGIN, PAGE_H - 8 * mm)
                self.setLineWidth(0.4)
                self.line(MARGIN, PAGE_H - 9.2 * mm, PAGE_W - MARGIN, PAGE_H - 9.2 * mm)
            y = 14 * mm if fr == 'border' else 12 * mm
            left = MARGIN + (3 * mm if fr == 'sidebar' else 0)
            if closing and self._pageNumber == total:   # the closing line (Thank you for your business.) above the footer of the last page
                self.setFillColor(C(th['accent']))
                self.setFont(f[1], 8)
                self.drawCentredString((left + PAGE_W - MARGIN) / 2, y + 3 * mm, closing[:120])
            self.setStrokeColor(C(th['accent'] if fr == 'goldrule' else th['line']))
            self.setLineWidth(0.6)
            self.line(left, y, PAGE_W - MARGIN, y)
            self.setFillColor(C(th['muted']))
            self.setFont(f[0], 7)
            if fr == 'goldrule':
                self.drawCentredString(PAGE_W / 2, y - 4 * mm, footer_left[:150])
                self.drawRightString(PAGE_W - MARGIN, y + 1.5 * mm, f'{self._pageNumber} / {total}')
            else:
                self.drawString(left, y - 4 * mm, footer_left[:150])
                self.drawRightString(PAGE_W - MARGIN, y - 4 * mm, f'Page {self._pageNumber} of {total}')
                if th.get('bilingual'):   # v1.106.16 (QA 11) the page number in Arabic too
                    try:
                        f_ar = fonts(th['font'])[2]
                        self.setFont(f_ar, 7)
                        self.drawRightString(PAGE_W - MARGIN, y - 7.5 * mm, _shape(f'صفحة {self._pageNumber} من {total}'))
                    except Exception:   # noqa: BLE001
                        pass
            self.restoreState()
    return NumberedCanvas


# ------------------------------------------------------------------ header
def _contact(prof):
    """two lines: the address with the P.O. box, then phone · e-mail · website"""
    return [v for v in (' · '.join(s for s in (getattr(prof, 'letterhead_header', ''), getattr(prof, 'po_box', '') and f'P.O. Box {prof.po_box}') if s),
                        ' · '.join(s for s in (getattr(prof, 'phone', ''), getattr(prof, 'email', ''), getattr(prof, 'website', '')) if s)) if v]


def _company_lines(x, prof, size=7.8, align=0, color=None, trn_color=None):
    out = [x.P(v, size, color=color or x.t['muted'], align=align) for v in _contact(prof)]
    if getattr(prof, 'tax_id', ''):
        out.append(x.P(f'TRN {prof.tax_id}', size, True, trn_color or x.t['ink'], align))
    return out


def _badge(x, text, align='RIGHT', on_dark=False):
    b = Table([[x.P(text.upper(), 6.8, True, x.t['primary'] if on_dark else '#ffffff', 1)]], colWidths=[26 * mm], hAlign=align)
    b.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), C('#ffffff' if on_dark else x.t['accent'])), ('ROUNDEDCORNERS', [3, 3, 3, 3]),
                           ('TOPPADDING', (0, 0), (-1, -1), 1.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5)]))
    return b


def _plain(st):
    return st + [('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0)]


def _header(x, d, name, prof, logo):
    t = x.t
    title, number = x.title(d.get('title') or ''), f"# {d.get('number') or 'Draft'}"
    title_ar = d.get('title_ar') or ar_of(d.get('title', ''))

    def lg(w=44, h=15, al='LEFT'):
        return Image(logo, width=w * mm, height=h * mm, kind='proportional', hAlign=al)
    W = x.W
    if t['header'] == 'band':
        left = []
        if logo:   # the logo on a white tile so it shows on the coloured block
            tile = Table([[lg(40, 14)]], colWidths=[46 * mm], hAlign='LEFT')
            tile.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), C('#ffffff')), ('ROUNDEDCORNERS', [4, 4, 4, 4]), ('TOPPADDING', (0, 0), (-1, -1), 3),
                                      ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
            left += [tile, Spacer(1, 2.5 * mm)]
        left.append(x.P(name, 12.5, True, '#ffffff'))
        left += _company_lines(x, prof, 7.6, color=t['band_sub'], trn_color='#ffffff')
        right = [x.P(title, 19, True, '#ffffff', 2, leading=22)]
        if title_ar:
            right.append(x.P(title_ar, 11, True, '#bfe9da', 2))
        right += [Spacer(1, 1.5 * mm), x.P(number, 10.5, True, '#ffffff', 2)]
        if d.get('status'):
            right += [Spacer(1, 2 * mm), _badge(x, d['status'], on_dark=True)]
        tb = Table([[left, right]], colWidths=[(W - 72) * mm, 72 * mm])
        tb.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), C(t['primary'])), ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('ROUNDEDCORNERS', [6, 6, 6, 6]),
                                ('TOPPADDING', (0, 0), (-1, -1), 9), ('BOTTOMPADDING', (0, 0), (-1, -1), 10), ('LEFTPADDING', (0, 0), (-1, -1), 10),
                                ('RIGHTPADDING', (0, 0), (-1, -1), 10), ('ALIGN', (1, 0), (1, 0), 'RIGHT')]))
        return [tb]
    if t['header'] == 'center':
        out = ([lg(44, 15, 'CENTER'), Spacer(1, 1.5 * mm)] if logo else [])
        out.append(x.P(name, 15, True, t['primary'], 1))
        out += _company_lines(x, prof, 7.8, 1)
        rule = Table([['']], colWidths=[W * mm], rowHeights=[1.5 * mm])
        rule.setStyle(TableStyle([('LINEABOVE', (0, 0), (-1, -1), 0.9, C(t['accent'])), ('LINEBELOW', (0, 0), (-1, -1), 0.3, C(t['accent']))]))
        out += [Spacer(1, 2.5 * mm), rule, Spacer(1, 2.5 * mm), x.P(title, 17, True, t['primary'], 1, leading=21)]
        if title_ar:
            out.append(x.P(title_ar, 10.5, True, t['accent'], 1))
        out.append(x.P(number + (f"   ·   {d['status'].upper()}" if d.get('status') else ''), 9.5, True, t['ink'], 1))
        return out
    if t['header'] == 'minimal':
        left = [x.P(title, 26, False, t['primary'], leading=30), x.P(number, 10, True, t['muted'])]
        if title_ar:
            left.append(x.P(title_ar, 9.5, False, t['muted']))
        if d.get('status'):
            left.append(x.P(d['status'].upper(), 7.5, True, t['ink']))
        right = ([lg(40, 14, 'RIGHT'), Spacer(1, 2 * mm)] if logo else []) + [x.P(name, 10.5, True, t['ink'], 2)] + _company_lines(x, prof, 7.5, 2)
        tb = Table([[left, right]], colWidths=[(W - 85) * mm, 85 * mm])
        tb.setStyle(TableStyle(_plain([('VALIGN', (0, 0), (-1, -1), 'TOP')])))
        return [tb]
    if t['header'] == 'sheet':
        left = ([lg(40, 14), Spacer(1, 1.5 * mm)] if logo else []) + [x.P(name, 11.5, True, t['ink'])] + _company_lines(x, prof, 7.5)
        right = [x.P(title, 16, True, t['ink'], 2, leading=19)]
        if title_ar:
            right.append(x.P(title_ar, 10, True, t['accent'], 2))
        right.append(x.P(number, 10, True, t['accent'], 2))
        if d.get('status'):
            right.append(x.P(d['status'].upper(), 7.5, True, t['muted'], 2))
        tb = Table([[left, right]], colWidths=[(W - 70) * mm, 70 * mm])
        tb.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BOX', (0, 0), (-1, -1), 0.8, C('#9ca3af')), ('INNERGRID', (0, 0), (-1, -1), 0.5, C('#9ca3af')),
                                ('BACKGROUND', (1, 0), (1, 0), C('#f3f4f6')), ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                                ('LEFTPADDING', (0, 0), (-1, -1), 7), ('RIGHTPADDING', (0, 0), (-1, -1), 7)]))
        return [tb]
    # split (professional, bilingual, compact)
    left = ([lg(), Spacer(1, 2 * mm)] if logo else []) + [x.P(name, 12.5, True, t['primary'])] + _company_lines(x, prof)
    right = [x.P(title, 19, True, t['primary'], 2, leading=22)]
    if title_ar:
        right.append(x.P(title_ar, 13 if t['bilingual'] else 11, True, t['accent'], 2))
    right += [Spacer(1, 1.5 * mm), x.P(number, 10.5, True, t['ink'], 2)]
    if d.get('status'):
        right += [Spacer(1, 2 * mm), _badge(x, d['status'])]
    tb = Table([[left, right]], colWidths=[(W - 75) * mm, 75 * mm])
    tb.setStyle(TableStyle(_plain([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('ALIGN', (1, 0), (1, 0), 'RIGHT')])))
    return [tb]


# ------------------------------------------------------------------ parts
def _grey(t):
    return C('#9ca3af') if t['key'] == 'spreadsheet' else C(t['primary'])


def _strip(x, meta, highlight):
    t = x.t
    cells = [(k, v) for k, v in meta if v not in (None, '', 'None')]
    if not cells and not highlight:
        return None
    hw = 46 if highlight else 0
    w = (x.W - hw) / max(len(cells), 1)
    dark = t['strip'] == 'soft'
    row = [[x.L(k, 6.6), x.P(v, 9, True)] for k, v in cells]
    widths = [w * mm] * len(cells)
    if highlight:
        row.append([x.L(highlight[0], 6.6, color='#d6e4ee' if dark else t['accent']), x.P(highlight[1], 12, True, '#ffffff' if dark else t['accent'])])
        widths.append(hw * mm)
    tb = Table([row], colWidths=widths)
    st = [('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 7), ('LEFTPADDING', (0, 0), (-1, -1), 8)]
    if t['strip'] == 'soft':
        st += [('BACKGROUND', (0, 0), (-1, -1), C(t['soft'])), ('ROUNDEDCORNERS', [t['round']] * 4)]
        st += [('LINEBEFORE', (i, 0), (i, 0), 0.6, C('#dfe5ec')) for i in range(1, len(cells))]
        if highlight:
            st.append(('BACKGROUND', (-1, 0), (-1, 0), C(t['primary'])))
    elif t['strip'] == 'boxed':
        st += [('BOX', (0, 0), (-1, -1), 0.8, _grey(t)), ('INNERGRID', (0, 0), (-1, -1), 0.5, _grey(t))]
        if highlight:
            st.append(('BACKGROUND', (-1, 0), (-1, 0), C('#eff6ff' if t['key'] == 'spreadsheet' else t['soft'])))
    else:   # lines
        st += [('LINEABOVE', (0, 0), (-1, 0), 0.8, C(t['accent'] if t['key'] == 'elegant' else t['ink'])),
               ('LINEBELOW', (0, 0), (-1, 0), 0.4, C(t['accent'] if t['key'] == 'elegant' else '#9ca3af')), ('LEFTPADDING', (0, 0), (0, 0), 0)]
    tb.setStyle(TableStyle(st))
    return tb


def _parties(x, parties):
    t = x.t
    parties = [(h, [v for v in ls if v]) for h, ls in parties if any(ls)]
    if not parties:
        return None
    gap = 5
    w = (x.W - gap * (len(parties) - 1)) / len(parties)
    row, widths = [], []
    for i, (h, ls) in enumerate(parties):
        if i:
            row.append('')
            widths.append(gap * mm)
        body = [x.L(h, 6.8, color=t['accent'] if t['cards'] != 'plain' else t['muted'])]
        if ls:
            body.append(x.P(ls[0], 9.5, True))
            body += [x.P(v, 8, color='#4b5563') for v in ls[1:]]
        row.append(body)
        widths.append(w * mm)
    tb = Table([row], colWidths=widths)
    st = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]
    for i in range(0, len(row), 2):
        if t['cards'] == 'topline':
            st += [('LINEABOVE', (i, 0), (i, 0), 1.4, C(t['accent'])), ('LEFTPADDING', (i, 0), (i, 0), 0)]
        elif t['cards'] == 'box':
            st += [('BOX', (i, 0), (i, 0), 0.6, _grey(t)), ('LEFTPADDING', (i, 0), (i, 0), 6), ('BACKGROUND', (i, 0), (i, 0), C('#fafafa'))]
        else:
            st += [('LEFTPADDING', (i, 0), (i, 0), 0)]
    for i in range(1, len(row), 2):
        st += [('LEFTPADDING', (i, 0), (i, 0), 0), ('RIGHTPADDING', (i, 0), (i, 0), 0)]
    tb.setStyle(TableStyle(st))
    return tb


def _block_title(x, text):
    if not text:
        return [Spacer(1, 4 * mm)]
    return [Spacer(1, 4 * mm), x.L(text, 7.5, color=x.t['accent']), Spacer(1, 1.5 * mm)]


def _table(x, b):
    t = x.t
    head, widths, right = b['head'], b['widths'], set(b.get('right', ()))
    center = set(b.get('center', ()))
    scale = x.W / sum(widths)
    widths = [w * scale for w in widths]

    def al(i):
        return 2 if i in right else 1 if i in center else 0
    data = [[x.L(h, 7.2, color=t['head_fg'], align=al(i)) for i, h in enumerate(head)]]
    pad = 3.3 * t['size']
    st = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('TOPPADDING', (0, 0), (-1, -1), pad), ('BOTTOMPADDING', (0, 0), (-1, -1), pad),
          ('LEFTPADDING', (0, 0), (-1, -1), 5), ('RIGHTPADDING', (0, 0), (-1, -1), 5)]
    if t['table'] == 'fill':
        st.append(('BACKGROUND', (0, 0), (-1, 0), C(t['head_bg'] or t['primary'])))
    else:   # underline
        rule = C(t['ink'] if t['key'] == 'minimal' else t['accent'])
        st += [('LINEABOVE', (0, 0), (-1, 0), 1.2, rule), ('LINEBELOW', (0, 0), (-1, 0), 0.8, rule), ('LEFTPADDING', (0, 0), (0, -1), 0)]
    if t['grid']:
        g = C('#9ca3af') if t['key'] == 'spreadsheet' else C('#b9a3a3')
        st += [('BOX', (0, 0), (-1, -1), 0.8, g), ('INNERGRID', (0, 0), (-1, -1), 0.45, g)]
    else:
        st.append(('LINEBELOW', (0, 1), (-1, -1), 0.4, C(t['line'] if t['key'] != 'elegant' else '#e8dcc8')))
    zebra = 0
    for r in b['rows']:
        i = len(data)
        kind = r.get('kind', 'item') if isinstance(r, dict) else 'item'
        cells = r['cells'] if isinstance(r, dict) else r
        if kind == 'section':
            data.append([x.P(cells[0], 8.6, True, t['primary'])] + [''] * (len(head) - 1))
            st += [('SPAN', (0, i), (-1, i)), ('BACKGROUND', (0, i), (-1, i), C(t['section_bg']))]
            zebra = 0
            continue
        if kind == 'note':
            data.append([x.P(cells[0], 7.8, color=t['muted'])] + [''] * (len(head) - 1))
            st.append(('SPAN', (0, i), (-1, i)))
            continue
        if kind == 'subtotal':
            data.append([''] + [x.P(cells[0], 8, True, align=2)] + [''] * (len(head) - 3) + [x.P(cells[1], 8.4, True, align=2)])
            st += [('SPAN', (1, i), (-2, i)), ('LINEABOVE', (-1, i), (-1, i), 0.7, C('#9aa5b1'))]
            continue
        row = []
        for j, c in enumerate(cells):
            if isinstance(c, (list, tuple)):   # (name, the code / description under it)
                row.append([x.P(c[0], 8.4, True, align=al(j))] + ([x.P(c[1], 7.3, color=t['muted'], align=al(j))] if c[1] else []))
            else:
                row.append(x.P(c, 8.4, align=al(j)))
        data.append(row)
        if t['zebra_rows'] and zebra % 2:
            st.append(('BACKGROUND', (0, i), (-1, i), C(t['zebra'])))
        zebra += 1
    tb = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    tb.setStyle(TableStyle(st))
    return _block_title(x, b.get('title')) + [tb]


def _kv_block(x, b):
    pairs = [(k, v) for k, v in b['pairs'] if v not in (None, '', 'None')]
    cols = b.get('cols', 3)
    w = x.W / cols
    rows = []
    for i in range(0, len(pairs), cols):
        chunk = pairs[i:i + cols]
        rows.append([[x.L(k, 6.6), x.P(v, 8.8, True)] for k, v in chunk] + [''] * (cols - len(chunk)))
    if not rows:
        return []
    tb = Table(rows, colWidths=[w * mm] * cols)
    tb.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
    return _block_title(x, b.get('title')) + [tb]


def _totals(x, totals):
    t = x.t
    rows = []
    pad = 3 * t['size']
    st = [('TOPPADDING', (0, 0), (-1, -1), pad), ('BOTTOMPADDING', (0, 0), (-1, -1), pad), ('LEFTPADDING', (0, 0), (-1, -1), 8),
          ('RIGHTPADDING', (0, 0), (-1, -1), 8), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]
    if t['totals'] == 'card':
        st += [('BACKGROUND', (0, 0), (-1, -1), C(t['soft'])), ('ROUNDEDCORNERS', [t['round']] * 4)]
    elif t['totals'] == 'grid':
        st += [('BOX', (0, 0), (-1, -1), 0.8, _grey(t)), ('INNERGRID', (0, 0), (-1, -1), 0.45, _grey(t))]
    else:
        st += [('LEFTPADDING', (0, 0), (0, -1), 0), ('RIGHTPADDING', (-1, 0), (-1, -1), 0)]
    rule = C(t['accent'] if t['key'] == 'elegant' else t['ink'])
    for i, (k, v, style) in enumerate(totals):
        if style == 'grand':
            if t['totals'] == 'plain':
                rows.append([x.L(k, 9.5, color=t['ink'], upper=False), x.P(v, 10.5, True, t['ink'], 2)])
                st += [('LINEABOVE', (0, i), (-1, i), 0.8, rule), ('LINEBELOW', (0, i), (-1, i), 1.6, rule)]
            elif t['totals'] == 'grid':
                rows.append([x.L(k, 9.5, color=t['ink'], upper=False), x.P(v, 10.5, True, t['ink'], 2)])
                st.append(('BACKGROUND', (0, i), (-1, i), C('#e5e7eb' if t['key'] == 'spreadsheet' else t['soft'])))
            else:
                rows.append([x.L(k, 9.5, color='#ffffff', upper=False), x.P(v, 10.5, True, '#ffffff', 2)])
                st.append(('BACKGROUND', (0, i), (-1, i), C(t['primary'])))
        elif style == 'due':
            rows.append([x.L(k, 9.2, color=t['accent'], upper=False), x.P(v, 10.5, True, t['accent'], 2)])
            st.append(('LINEABOVE', (0, i), (-1, i), 0.8, C(t['accent'])))
        elif style == 'sub':
            rows.append([x.L(k, 8.2, color=t['ink'], upper=False), x.P(v, 8.6, True, align=2)])
            st.append(('LINEABOVE', (0, i), (-1, i), 0.5, C('#cfd6de')))
        else:
            rows.append([x.L(k, 8.2, bold=False, color='#374151', upper=False), x.P(v, 8.6, align=2)])
    tb = Table(rows, colWidths=[46 * mm, 34 * mm])
    tb.setStyle(TableStyle(st))
    return tb


def _side(x, side):
    out = []
    for title, text in side:
        if text:
            out += [x.L(title, 6.8, color=x.t['accent']), x.P(text, 7.8, color='#374151'), Spacer(1, 2.2 * mm)]
    return out


def _notes(x, notes):
    notes = [(t, v) for t, v in notes if v]
    if not notes:
        return []
    if sum(len(str(v)) for t, v in notes) > 1500:   # v1.106.11 long notes or terms one under the other, free to run onto the next page
        out = [Spacer(1, 4 * mm)]                     # (side by side in one table row they could not break: "too large on page" – a server error)
        for title, v in notes:
            out += [x.L(title, 6.8, color=x.t['accent']), Spacer(1, 1 * mm)]
            out += [x.P(part, 7.8, color='#374151') for part in str(v).split('\n') if part.strip()] + [Spacer(1, 2 * mm)]
        return out
    w = (x.W - 6 * (len(notes) - 1)) / len(notes)
    row, widths = [], []
    for i, (title, v) in enumerate(notes):
        if i:
            row.append('')
            widths.append(6 * mm)
        row.append([x.L(title, 6.8, color=x.t['accent']), Spacer(1, 1 * mm), x.P(v, 7.8, color='#374151')])
        widths.append(w * mm)
    tb = Table([row], colWidths=widths)
    tb.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
    return [Spacer(1, 4 * mm), tb]


def _signatures(x, labels, comp_name, prof, sign_imgs):
    if not labels:
        return []
    n = len(labels)
    gap = 8
    w = (x.W - gap * (n - 1)) / n
    row, widths = [], []
    for i, lab in enumerate(labels):
        if i:
            row.append('')
            widths.append(gap * mm)
        cell = []
        if i == 0 and sign_imgs and lab in SIGNATORY:
            cell.append(Table([[Image(v, width=24 * mm, height=13 * mm, kind='proportional') for v in sign_imgs]], hAlign='LEFT',
                              style=TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0)])))
        else:
            cell.append(Spacer(1, 9 * mm))
        sub = ', '.join(v for v in (getattr(prof, 'signatory_name', ''), getattr(prof, 'signatory_designation', '')) if v) if i == 0 and lab in SIGNATORY else ''
        lab_t = Table([[x.L(lab, 7.6, color=x.t['ink'], upper=False)],
                       [x.P(sub or (f'For {comp_name}' if i == 0 and lab in SIGNATORY else 'Name, signature and date'), 7.2, color=x.t['muted'])]]
                      + ([[x.P(f'عن {comp_name}' if i == 0 and lab in SIGNATORY else 'الاسم والتوقيع والتاريخ', 7.2, color=x.t['muted'])]]
                         if x.t['bilingual'] and not sub else []), colWidths=[w * mm])   # v1.106.16 (QA 11) the Arabic on its own line
        lab_t.setStyle(TableStyle([('LINEABOVE', (0, 0), (-1, 0), 0.6, C(x.t['accent'] if x.t['key'] == 'elegant' else '#9aa5b1')),
                                   ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 1.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 0.5)]))
        cell.append(lab_t)
        row.append(cell)
        widths.append(w * mm)
    tb = Table([row], colWidths=widths)
    tb.setStyle(TableStyle(_plain([('VALIGN', (0, 0), (-1, -1), 'BOTTOM')])))
    return [Spacer(1, 5 * mm), tb]


def _company():
    try:
        from ZeoCRM.pdf import _company as c, _img, _profile
        comp, prof = c(), _profile()
        return comp, prof, _img(getattr(comp, 'logo', None)), [v for v in (_img(getattr(prof, 'signature', None)), _img(getattr(prof, 'stamp', None))) if v]
    except Exception:   # noqa: BLE001
        return None, None, None, []


# ------------------------------------------------------------------ the document
def render(d, theme='professional', accent=None, lang=''):
    """v1.106.11 a text too long for its place (a line description or a note of thousands of characters, a word of hundreds) stopped the
    PDF with "too large on page" – a server error on Print, Print as and E-mail. Then the document is made again with such texts shortened."""
    from reportlab.platypus.doctemplate import LayoutError
    try:
        return _render(d, theme, accent, lang)
    except LayoutError:
        return _render(_shorten(d), theme, accent, lang)


def _shorten(v, limit=1200):
    import re as _re
    if isinstance(v, str):
        v = _re.sub(r'(\S{80})(?=\S)', r'\1 ', v)   # a word longer than a column breaks
        return v if len(v) <= limit else v[:limit].rstrip() + ' … (shortened for printing – the full text is on the record)'
    if isinstance(v, dict):
        return {k: _shorten(x, limit) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        out = [_shorten(x, limit) for x in v]
        return tuple(out) if isinstance(v, tuple) else out
    return v


def _render(d, theme='professional', accent=None, lang=''):
    th = dict(THEMES.get(theme) or THEMES['professional'])
    if lang in ('ar', 'both'):   # v1.106.16 (QA 11) "Print in Arabic" (or the customer's / supplier's print language) – every label in English and Arabic
        th['bilingual'] = True
    if accent:   # the company's colour (Masters settings › Print colour)
        th['accent'] = accent
    side_bar = 3 * mm if th['frame'] == 'sidebar' else 0
    x = Ctx(th, (PAGE_W - 2 * MARGIN - side_bar) / mm)
    comp, prof, logo, sign_imgs = _company()
    name = getattr(prof, 'legal_name', '') or getattr(comp, 'name', '') or 'Company'
    buf = io.BytesIO()
    top = 17 * mm if th['frame'] in ('border', 'goldrule') else 13 * mm
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=MARGIN + side_bar, rightMargin=MARGIN, topMargin=top, bottomMargin=20 * mm,
                            title=f"{d.get('title', '')} {d.get('number', '')}".strip(), author=name)
    story = _header(x, d, name, prof, logo) + [Spacer(1, 5 * mm)]
    s = _strip(x, d.get('meta', []), d.get('highlight'))
    if s is not None:
        story += [s, Spacer(1, 4 * mm)]
    pt = _parties(x, d.get('parties', []))
    if pt is not None:
        story.append(pt)
    for b in d.get('blocks', []):
        if b['kind'] == 'table' and b.get('rows'):
            story += _table(x, b)
        elif b['kind'] == 'kv':
            story += _kv_block(x, b)
        elif b['kind'] == 'text' and b.get('text'):
            story += _block_title(x, b.get('title', '')) + [x.P(b['text'], 8.2, color='#374151')]
    if d.get('totals') or d.get('side'):
        left = _side(x, d.get('side', [])) or [Spacer(1, 1)]
        right = _totals(x, d['totals']) if d.get('totals') else ''
        bt = Table([[left, right]], colWidths=[(x.W - 84) * mm, 84 * mm])
        bt.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (0, 0), 0), ('RIGHTPADDING', (1, 0), (1, 0), 0),
                                ('LEFTPADDING', (1, 0), (1, 0), 4 * mm)]))
        story += [Spacer(1, 4 * mm), KeepTogether([bt])]
    tail = _notes(x, d.get('notes', [])) + _signatures(x, d.get('signatures', []), name, prof, sign_imgs)
    if tail:   # the notes and the signatures stay together – a long document breaks before them, not between them
        story.append(KeepTogether(tail))
    foot = ' · '.join(v for v in (name, getattr(prof, 'tax_id', '') and f'TRN {prof.tax_id}', getattr(prof, 'phone', ''), getattr(prof, 'email', ''),
                                  getattr(prof, 'website', '')) if v)
    pdf.build(story, canvasmaker=_numbered(foot, th, getattr(prof, 'letterhead_footer', '') or ''))
    return buf.getvalue()


# ------------------------------------------------------------------ helpers for the documents
def money(v, cur=''):
    try:
        from zeo.money import fmt   # v1.106.16 the company's decimals
        s = fmt(float(v or 0))
    except (TypeError, ValueError):
        s = str(v or '')
    return f'{cur} {s}'.strip() if cur else s


def qty(v):
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return str(v or '')
    return f'{f:,.0f}' if f == int(f) else f'{f:,.3f}'.rstrip('0').rstrip('.')


def day(v):
    return v.strftime('%d %b %Y') if v else ''


def bank_text(prof, cur=''):
    accs = list(getattr(prof, 'bank_accounts', None) or [])
    if cur:
        accs = [a for a in accs if not a.get('currency') or a.get('currency') == cur] or accs
    accs = [a for a in accs if not a.get('wps')] or accs
    if not accs:
        return ''
    a = accs[0]
    return '\n'.join(v for v in (a.get('bank', ''), a.get('account_name', '') and f"Account name: {a['account_name']}",
                                 a.get('account_no', '') and f"Account no.: {a['account_no']}", a.get('iban', '') and f"IBAN: {a['iban']}",
                                 a.get('swift', '') and f"SWIFT: {a['swift']}") if v)
