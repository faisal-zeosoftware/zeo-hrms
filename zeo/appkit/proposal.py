"""v1.101.3 Proposal designer – multi-page quotations and estimates built from sections.

render(design, ctx) returns the PDF bytes. A design is
    {'name', 'colours': {'primary', 'accent', 'paper', 'ink', 'muted'}, 'font': 'sans' | 'serif', 'logo': path,
     'company': {...}, 'sections': [section, …]}
and each section is a dict with a 'kind':

    cover       full-page cover: image, eyebrow, title, subtitle, facts [(label, value)], logo
    upload      a page designed elsewhere (an image or the first page of a PDF), placed full page; overlay texts [(text, x_mm, y_mm, size)]
    letter      a covering letter: title, body (placeholders), sign-off
    text        title, eyebrow, paragraphs, bullets, image (left / right / top), columns 1 | 2, stats [(figure, label)]
    materials   title, intro, swatches [(image, name, note)], palette [colours]
    items       the priced items, grouped: groups [{title, image?, items: [{image?, name, code, desc, specs, qty, unit, rate, disc}]}],
                summary by group, totals, payment schedule, amount in words  (a furniture quotation, a sales quotation)
    boq         a priced bill of quantities by work package: packages [{code, title, lines: [{ref, desc, qty, unit, rate}]}],
                summary with % of the total, mark-ups [(label, pct)], totals, payment and retention terms (a Job Costing estimate)
    timeline    the programme: phases [(name, start_week, weeks, colour?)], milestones
    terms       numbered clauses in two columns
    clients     logo grid [(image)] and a projects table [(project, client, scope, year, value)]
    closing     thank-you, contact card, acceptance block with signatures

Text may hold {placeholders} from ctx: {customer}, {contact}, {project}, {quote_number}, {date}, {valid_until}, {total},
{salesperson} … – an unknown name is left as it is."""
import io
import os
import string

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, Image, KeepTogether, NextPageTemplate, PageBreak, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

from .proprint import _esc, _shape, _arabic, fonts

W, H = A4
M = 16 * mm
BODY = W - 2 * M


class _Safe(dict):
    def __missing__(self, k):
        return '{' + k + '}'


def fill(text, ctx):
    try:
        return string.Formatter().vformat(str(text or ''), (), _Safe(ctx))
    except (ValueError, IndexError):
        return str(text or '')


def money(v, cur=''):
    from zeo.money import fmt   # v1.106.16 the company's decimals
    s = fmt(v or 0)
    return f'{cur} {s}'.strip()


_ONES = ['', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen',
         'sixteen', 'seventeen', 'eighteen', 'nineteen']
_TENS = ['', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety']


def _w(n):
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ('-' + _ONES[n % 10] if n % 10 else '')
    if n < 1000:
        return _ONES[n // 100] + ' hundred' + (' and ' + _w(n % 100) if n % 100 else '')
    for size, name in ((10 ** 9, 'billion'), (10 ** 6, 'million'), (1000, 'thousand')):
        if n >= size:
            rest = n % size
            return _w(n // size) + ' ' + name + ((', ' if rest >= 100 else ' and ') + _w(rest) if rest else '')
    return ''


def words(v, unit='dirhams', sub='fils'):
    """the amount in words: 1,250.50 → One thousand, two hundred and fifty dirhams and fifty fils only"""
    cents = int(round(float(v or 0) * 100))
    whole, frac = divmod(cents, 100)
    t = (_w(whole) or 'zero') + f' {unit}' + (f' and {_w(frac)} {sub}' if frac else '') + ' only'
    return t[:1].upper() + t[1:]


def C(h):
    try:
        return colors.HexColor(h)
    except (ValueError, TypeError, AttributeError):   # v1.106.11 a colour saved as text ("xxxxxxx") failed the whole proposal PDF
        return colors.HexColor('#16324f')


class Kit:
    def __init__(self, design, ctx):
        self.d, self.ctx = design, ctx
        c = {'primary': '#2b2622', 'accent': '#8c683a', 'paper': '#f6f1ea', 'ink': '#2b2622', 'muted': '#7a7067', 'line': '#e2d9cc', 'soft': '#f3ede4'}
        c.update(design.get('colours') or {})
        self.c = c
        self.f = fonts(design.get('font', 'sans'))
        self.fh = fonts(design.get('heading_font', design.get('font', 'sans')))
        self.cur = ctx.get('currency', 'AED')

    def P(self, t, size=9, bold=False, color=None, align=0, leading=None, head=False, space=0):
        t = fill(t, self.ctx)
        f = self.fh if head else self.f
        ar = _arabic(t)
        if ar:
            t = _shape(t)
        font = (f[3] if bold else f[2]) if ar else (f[1] if bold else f[0])
        return Paragraph(_esc(t).replace('\n', '<br/>'), ParagraphStyle('p', fontName=font, fontSize=size, leading=leading or size * 1.42,
                                                                        textColor=C(color or self.c['ink']), alignment=align, spaceAfter=space))

    def eyebrow(self, t, color=None):
        return self.P('\u00a0\u00a0\u00a0'.join(' '.join(w) for w in fill(t, self.ctx).upper().split()), 7.5, True, color or self.c['accent'])

    def h(self, t, size=22, color=None, align=0):
        return self.P(t, size, True, color or self.c['primary'], align, leading=size * 1.15, head=True)

    def img(self, path, w, h=None, kind='proportional'):
        if not path or not os.path.exists(path):
            return Spacer(w, h or 1)
        if h is None:
            iw, ih = ImageReader(path).getSize()
            h = w * ih / iw
        return Image(path, width=w, height=h, kind=kind)

    def rule(self, w=BODY, color=None, thick=0.8):
        t = Table([['']], colWidths=[w], rowHeights=[0.5], hAlign='LEFT')
        t.setStyle(TableStyle([('LINEABOVE', (0, 0), (-1, -1), thick, C(color or self.c['accent'])), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
        return t

    def section_head(self, s, number=None):
        out = []
        if s.get('eyebrow') or number:
            out.append(self.eyebrow(s.get('eyebrow') or f'{number:02d}'))
            out.append(Spacer(1, 2 * mm))
        out += [self.h(s.get('title', ''), s.get('title_size', 22)), Spacer(1, 2.5 * mm), self.rule(28 * mm, thick=2), Spacer(1, 6 * mm)]
        return out


# ------------------------------------------------------------------ page frames
def _frames(k, design):
    co = design.get('company', {})
    logo = design.get('logo')

    def inner(canv, doc):
        canv.saveState()
        canv.setFillColor(C('#ffffff'))
        canv.rect(0, 0, W, H, stroke=0, fill=1)
        if logo and os.path.exists(logo):
            canv.drawImage(logo, M, H - 15 * mm, width=34 * mm, height=10.5 * mm, preserveAspectRatio=True, anchor='w', mask='auto')
        canv.setFont(k.f[0], 7.5)
        canv.setFillColor(C(k.c['muted']))
        canv.drawRightString(W - M, H - 10.5 * mm, fill(design.get('running_head', '{project}  ·  {quote_number}'), k.ctx))
        canv.setStrokeColor(C(k.c['line']))
        canv.setLineWidth(0.6)
        canv.line(M, H - 18 * mm, W - M, H - 18 * mm)
        canv.line(M, 13 * mm, W - M, 13 * mm)
        canv.drawString(M, 8.5 * mm, ' · '.join(x for x in (co.get('name'), co.get('phone'), co.get('email'), co.get('web')) if x))
        canv.setFillColor(C(k.c['accent']))
        canv.setFont(k.f[1], 7.5)
        canv.drawRightString(W - M, 8.5 * mm, f'{doc.page:02d}')
        canv.restoreState()

    def cover(canv, doc, s):
        """band: the picture over the top half · full: the picture over the page, the title on a dark panel ·
        split: a colour panel with the title beside the picture · frame: the picture framed on the paper"""
        lay = s.get('layout', 'band')
        img = s.get('image') if s.get('image') and os.path.exists(s['image']) else None
        canv.saveState()
        canv.setFillColor(C(k.c['paper']))
        canv.rect(0, 0, W, H, stroke=0, fill=1)
        if lay == 'full':
            if img:
                canv.drawImage(img, 0, 0, width=W, height=H, preserveAspectRatio=False)
            canv.setFillColor(C(k.c['primary']))
            canv.setFillAlpha(0.9)
            canv.rect(0, 0, W, H * 0.44, stroke=0, fill=1)
            canv.setFillAlpha(1)
            canv.setFillColor(C(k.c['accent']))
            canv.rect(M, H * 0.44 - 1.4 * mm, 46 * mm, 2.8 * mm, stroke=0, fill=1)
        elif lay == 'split':
            pw = W * 0.46
            if img:
                iw, ih = ImageReader(img).getSize()
                sh = H / ih * iw   # cover the right part, cut at the sides
                canv.saveState()
                p = canv.beginPath()
                p.rect(pw, 0, W - pw, H)
                canv.clipPath(p, stroke=0, fill=0)
                canv.drawImage(img, pw + (W - pw - sh) / 2, 0, width=sh, height=H)
                canv.restoreState()
            canv.setFillColor(C(k.c['primary']))
            canv.rect(0, 0, pw, H, stroke=0, fill=1)
            canv.setFillColor(C(k.c['accent']))
            canv.rect(pw, 0, 2.4 * mm, H, stroke=0, fill=1)
        elif lay == 'frame':
            if img:
                ih = H * 0.46
                canv.setFillColor(C('#ffffff'))
                canv.rect(M - 3 * mm, H - 34 * mm - ih - 3 * mm, BODY + 6 * mm, ih + 6 * mm, stroke=0, fill=1)
                canv.drawImage(img, M, H - 34 * mm - ih, width=BODY, height=ih, preserveAspectRatio=False)
                canv.setStrokeColor(C(k.c['accent']))
                canv.setLineWidth(0.8)
                canv.rect(M - 3 * mm, H - 34 * mm - ih - 3 * mm, BODY + 6 * mm, ih + 6 * mm, stroke=1, fill=0)
        elif img:
            ih = H * s.get('image_share', 0.56)
            canv.drawImage(img, 0, H - ih, width=W, height=ih, preserveAspectRatio=False)
            canv.setFillColor(C(k.c['primary']))
            canv.rect(0, H - ih - 2.2 * mm, W, 2.2 * mm, stroke=0, fill=1)
            canv.setFillColor(C(k.c['accent']))
            canv.rect(0, H - ih - 3.2 * mm, W * 0.34, 1 * mm, stroke=0, fill=1)
        if logo and os.path.exists(logo):   # the logo on a white tile
            canv.setFillColor(C('#ffffff'))
            canv.roundRect(M - 3 * mm, H - 30 * mm, 62 * mm, 21 * mm, 3 * mm, stroke=0, fill=1)
            canv.drawImage(logo, M, H - 28 * mm, width=56 * mm, height=17 * mm, preserveAspectRatio=True, anchor='w', mask='auto')
        canv.setFillColor(C('#e6e9ee' if lay in ('full', 'split') else k.c['muted']))
        canv.setFont(k.f[0], 7.5)
        line = ' · '.join(x for x in (co.get('name'), co.get('phone'), co.get('web')) if x) if lay == 'split' else \
            ' · '.join(x for x in (co.get('name'), co.get('address'), co.get('phone'), co.get('web')) if x)
        canv.drawString(M, 10 * mm, line)
        canv.restoreState()

    def upload(canv, doc, s):
        canv.saveState()
        p = s.get('image')
        if p and os.path.exists(p):
            canv.drawImage(p, 0, 0, width=W, height=H, preserveAspectRatio=False)
        for text, x, y, size, *col in s.get('overlay', []):
            canv.setFont(k.f[1], size)
            canv.setFillColor(C(col[0] if col else '#ffffff'))
            canv.drawString(x * mm, H - y * mm, fill(text, k.ctx))
        canv.restoreState()
    return inner, cover, upload


# ------------------------------------------------------------------ sections
def cover_width(s):
    return W * 0.46 - 2 * M if s.get('layout') == 'split' else BODY


def s_cover(k, s, doc):
    lay = s.get('layout', 'band')
    dark = lay in ('full', 'split')
    ink, muted, accent = ('#ffffff', '#cfd6df', k.c['accent']) if dark else (k.c['primary'], k.c['muted'], k.c['accent'])
    top = {'full': H * 0.56 + 4 * mm, 'split': 70 * mm, 'frame': 34 * mm + H * 0.46 + 14 * mm}.get(lay, H * s.get('image_share', 0.56) + 14 * mm)
    width = cover_width(s)
    out = [Spacer(1, top - 14 * mm)]
    out += [k.eyebrow(s.get('eyebrow', 'Proposal'), accent), Spacer(1, 3 * mm), k.h(s.get('title', ''), 28 if lay == 'split' else 30, ink), Spacer(1, 2 * mm)]
    if s.get('subtitle'):
        out.append(k.P(s['subtitle'], 12, color=muted, leading=17))
    out.append(Spacer(1, 8 * mm))
    facts = [(a, fill(b, k.ctx)) for a, b in s.get('facts', [])]
    if facts and lay == 'split':   # one under the other in the panel
        rows = [[k.P(a.upper(), 6.8, True, muted)] for a, b in facts]
        t = Table([[[k.P(a.upper(), 6.8, True, muted), k.P(b, 10.5, True, ink)]] for a, b in facts], colWidths=[width])
        t.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
                               ('LINEABOVE', (0, 0), (-1, -1), 0.5, C('#5d6f84'))]))
        out.append(t)
        return out
    if facts:
        n = len(facts)
        row = [[k.P(a.upper(), 6.8, True, muted), k.P(b, 10.5, True, ink)] for a, b in facts]
        t = Table([row], colWidths=[BODY / n] * n)
        st = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 6),
              ('LINEABOVE', (0, 0), (-1, 0), 0.8, C(k.c['accent']))]
        st += [('LEFTPADDING', (i, 0), (i, 0), 8) for i in range(1, n)] + [('LINEBEFORE', (i, 0), (i, 0), 0.5, C(k.c['line'])) for i in range(1, n)]
        t.setStyle(TableStyle(st))
        out.append(t)
    return out


def s_upload(k, s, doc):
    return [Spacer(1, 1)]


def s_letter(k, s, doc):
    out = [Spacer(1, 4 * mm), k.P('{date}', 9, color=k.c['muted']), Spacer(1, 6 * mm)]
    for line in s.get('to', []):
        out.append(k.P(line, 9.5, line == s['to'][0]))
    out += [Spacer(1, 8 * mm), k.h(s.get('title', ''), 17), Spacer(1, 5 * mm)]
    for para in s.get('body', []):
        out.append(k.P(para, 9.8, leading=15, space=7))
    out += [Spacer(1, 6 * mm), k.P(s.get('closing', 'Yours sincerely,'), 9.8)]
    if s.get('signature') and os.path.exists(s['signature']):
        out.append(k.img(s['signature'], 40 * mm))
    else:
        out.append(Spacer(1, 12 * mm))
    for i, line in enumerate(s.get('sign', [])):
        out.append(k.P(line, 9.5 if i == 0 else 8.5, i == 0, None if i == 0 else k.c['muted']))
    return out


def s_text(k, s, doc, n=None):
    out = k.section_head(s, n)
    body = []
    if s.get('lead'):
        body += [k.P(s['lead'], 12.5, color=k.c['primary'], leading=18, head=True), Spacer(1, 4 * mm)]
    for para in s.get('paragraphs', []):
        body.append(k.P(para, 9.6, leading=14.5, space=6))
    if s.get('bullets'):
        rows = [[k.P('—', 9.6, True, k.c['accent']), k.P(b, 9.6, leading=14)] for b in s['bullets']]
        bt = Table(rows, colWidths=[6 * mm, None])
        bt.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5)]))
        body.append(bt)
    side = s.get('image_side', 'right')
    if s.get('image') and side in ('left', 'right'):
        iw = s.get('image_width', 72) * mm
        tw = BODY - iw - 8 * mm
        for b in body:
            if isinstance(b, Table):
                b._argW = [6 * mm, tw - 6 * mm]
        cells = [body, [k.img(s['image'], iw)] + ([Spacer(1, 2 * mm), k.P(s['caption'], 7.5, color=k.c['muted'])] if s.get('caption') else [])]
        if side == 'left':
            cells.reverse()
        t = Table([cells], colWidths=[tw, iw + 8 * mm] if side == 'right' else [iw + 8 * mm, tw])
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                               ('LEFTPADDING', (1 if side == 'right' else 0, 0), (1 if side == 'right' else 0, 0), 8 * mm if side == 'right' else 0),
                               ('RIGHTPADDING', (0, 0), (0, 0), 8 * mm if side == 'left' else 0)]))
        out.append(t)
    elif s.get('columns') == 2 and len(body) > 1:
        half = (len(body) + 1) // 2
        t = Table([[body[:half], body[half:]]], colWidths=[BODY / 2] * 2)
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (0, 0), 6 * mm),
                               ('LEFTPADDING', (1, 0), (1, 0), 6 * mm)]))
        if s.get('image'):
            out += [k.img(s['image'], BODY, s.get('image_height', 70) * mm, 'bound'), Spacer(1, 6 * mm)]
        out.append(t)
    else:
        if s.get('image'):
            out += [k.img(s['image'], BODY, s.get('image_height', 70) * mm, 'bound'), Spacer(1, 6 * mm)]
        out += body
    if s.get('stats'):
        n_ = len(s['stats'])
        row = [[k.P(a, 24, True, k.c['accent'], head=True, leading=27), k.P(b, 8, color=k.c['muted'])] for a, b in s['stats']]
        t = Table([row], colWidths=[BODY / n_] * n_)
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), C(k.c['soft'])), ('TOPPADDING', (0, 0), (-1, -1), 9), ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
                               ('LEFTPADDING', (0, 0), (-1, -1), 10), ('VALIGN', (0, 0), (-1, -1), 'TOP')]
                              + [('LINEBEFORE', (i, 0), (i, 0), 0.6, C(k.c['line'])) for i in range(1, n_)]))
        out += [Spacer(1, 8 * mm), t]
    if s.get('cards'):   # e.g. the team, services, reasons to choose us
        cols = s.get('card_columns', 3)
        cw = BODY / cols
        rows, row = [], []
        for title, text in s['cards']:
            row.append([k.P(title, 10, True, k.c['primary'], head=True), Spacer(1, 1.5 * mm), k.P(text, 8.4, color=k.c['muted'], leading=12)])
            if len(row) == cols:
                rows.append(row)
                row = []
        if row:
            rows.append(row + [''] * (cols - len(row)))
        t = Table(rows, colWidths=[cw] * cols)
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 6 * mm),
                               ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 8), ('LINEABOVE', (0, 0), (-1, -1), 0.6, C(k.c['line']))]))
        out += [Spacer(1, 7 * mm), t]
    return out


def s_materials(k, s, doc, n=None):
    out = k.section_head(s, n)
    if s.get('intro'):
        out += [k.P(s['intro'], 9.6, leading=14.5), Spacer(1, 6 * mm)]
    sw = s.get('swatches', [])
    cols = 3
    cw = BODY / cols
    rows, row = [], []
    for path, name, note in sw:
        row.append([k.img(path, cw - 8 * mm, 34 * mm, 'bound'), Spacer(1, 2 * mm), k.P(name, 9.5, True, head=True), k.P(note, 8, color=k.c['muted'], leading=11)])
        if len(row) == cols:
            rows.append(row)
            row = []
    if row:
        rows.append(row + [''] * (cols - len(row)))
    if rows:
        t = Table(rows, colWidths=[cw] * cols)
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
        out.append(t)
    if s.get('palette'):
        out += [Spacer(1, 5 * mm), k.eyebrow('Colour palette'), Spacer(1, 2 * mm)]
        cells = [[''] * len(s['palette'])]
        t = Table(cells, colWidths=[BODY / len(s['palette'])] * len(s['palette']), rowHeights=[14 * mm])
        t.setStyle(TableStyle([('BACKGROUND', (i, 0), (i, 0), C(c)) for i, (c, _) in enumerate(s['palette'])]))
        lab = Table([[k.P(f'{name}\n{c}', 7.5, color=k.c['muted'], leading=10) for c, name in s['palette']]], colWidths=[BODY / len(s['palette'])] * len(s['palette']))
        lab.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0)]))
        out += [t, Spacer(1, 1.5 * mm), lab]
    return out


def _totals_box(k, rows, width=82 * mm):
    data, st = [], [('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8), ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('BACKGROUND', (0, 0), (-1, -1), C(k.c['soft']))]
    for i, (lab, val, style) in enumerate(rows):
        if style == 'grand':
            data.append([k.P(lab, 10.5, True, '#ffffff', head=True), k.P(val, 11.5, True, '#ffffff', 2)])
            st += [('BACKGROUND', (0, i), (-1, i), C(k.c['primary'])), ('TOPPADDING', (0, i), (-1, i), 7), ('BOTTOMPADDING', (0, i), (-1, i), 7)]
        elif style == 'sub':
            data.append([k.P(lab, 9, True), k.P(val, 9, True, align=2)])
            st.append(('LINEABOVE', (0, i), (-1, i), 0.6, C(k.c['line'])))
        elif style == 'less':
            data.append([k.P(lab, 9, color=k.c['accent']), k.P(val, 9, color=k.c['accent'], align=2)])
        else:
            data.append([k.P(lab, 9, color='#4b4540'), k.P(val, 9, align=2)])
    t = Table(data, colWidths=[width - 42 * mm, 42 * mm])
    t.setStyle(TableStyle(st))
    return t


def _schedule(k, sched, total):
    rows = [[k.P(h, 7.2, True, k.c['muted'], 2 if i >= 2 else 0) for i, h in enumerate(['STAGE', 'WHEN', '%', 'AMOUNT'])]]
    for stage, when, pct in sched:
        rows.append([k.P(stage, 8.6, True), k.P(when, 8.2, color=k.c['muted']), k.P(f'{pct:g} %', 8.6, align=2), k.P(money(total * pct / 100), 8.6, align=2)])
    t = Table(rows, colWidths=[25 * mm, 27 * mm, 11 * mm, 22 * mm])
    t.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, -1), 0.4, C(k.c['line'])), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 3.5),
                           ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5)]))
    return t


def banner(k, s):
    """the opening block of a short quote: the title, the number and the customer on the main colour"""
    facts = [('Customer', '{customer}'), ('Quotation no.', '{quote_number}'), ('Date', '{date}'), ('Valid until', '{valid_until}')]
    left = [k.P((s.get('eyebrow') or 'Pricing').upper(), 7.5, True, k.c['accent']), Spacer(1, 1.5 * mm), k.h(s.get('title', 'Quotation'), 24, '#ffffff'),
            Spacer(1, 1.5 * mm), k.P(s.get('intro', ''), 9, color='#d6dce4', leading=13)]
    right = Table([[[k.P(a.upper(), 6.6, True, '#aeb9c6'), k.P(b, 9.5, True, '#ffffff')]] for a, b in facts], colWidths=[62 * mm])
    right.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
                               ('LINEBELOW', (0, 0), (-1, -2), 0.4, C('#4a5d73'))]))
    t = Table([[left, right]], colWidths=[BODY - 70 * mm, 70 * mm])
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), C(k.c['primary'])), ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 10),
                           ('TOPPADDING', (0, 0), (-1, -1), 11), ('BOTTOMPADDING', (0, 0), (-1, -1), 11), ('LINEBEFORE', (1, 0), (1, 0), 1.4, C(k.c['accent']))]))
    return [t, Spacer(1, 3 * mm)]


def s_items(k, s, doc, n=None):
    if s.get('banner'):
        out = banner(k, s)
        s = {**s, 'intro': ''}
    else:
        out = k.section_head(s, n)
    if s.get('intro'):
        out += [k.P(s['intro'], 9.4, leading=14, color=k.c['muted']), Spacer(1, 4 * mm)]
    cur = k.cur
    grand_net = 0.0
    summary = []
    widths = [26 * mm, None, 13 * mm, 23 * mm, 25 * mm]
    widths[1] = BODY - sum(w for w in widths if w)
    for gi, g in enumerate(s['groups'], 1):
        block = []
        head = [[k.P(f'{gi:02d}', 9, True, k.c['accent']), k.P(g['title'], 13, True, k.c['primary'], head=True),
                 k.P(g.get('note', ''), 8, color=k.c['muted'], align=2)]]
        ht = Table(head, colWidths=[10 * mm, BODY * 0.55, None])
        ht.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'BOTTOM'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('LINEBELOW', (0, 0), (-1, -1), 1.2, C(k.c['primary'])),
                                ('BOTTOMPADDING', (0, 0), (-1, -1), 4)]))
        block += [Spacer(1, 5 * mm), ht]
        rows = [[k.P(h, 6.8, True, k.c['muted'], 2 if i >= 2 else 0) for i, h in enumerate(['', 'ITEM', 'QTY', 'UNIT PRICE', 'AMOUNT'])]]
        sub = 0.0
        for it in g['items']:
            amt = it['qty'] * it['rate'] * (1 - it.get('disc', 0) / 100)
            sub += amt
            desc = [k.P(it['name'], 10, True, head=True), k.P(' · '.join(x for x in (it.get('code'), it.get('dims')) if x), 7.6, color=k.c['accent'])]
            if it.get('desc'):
                desc.append(k.P(it['desc'], 8.2, color='#4b4540', leading=11.5))
            if it.get('specs'):
                desc.append(k.P('   '.join(f'{a}: {b}' for a, b in it['specs']), 7.4, color=k.c['muted'], leading=10.5))
            rate = money(it['rate']) + (f"\nless {it['disc']:g} %" if it.get('disc') else '')
            rows.append([k.img(it.get('image'), 23 * mm, 17 * mm, 'bound') if it.get('image') else '', desc, k.P(f"{it['qty']:g}\n{it.get('unit', 'pc')}", 9, align=2),
                         k.P(rate, 9, align=2), k.P(money(amt), 9.5, True, align=2)])
        rows.append(['', k.P(f"Subtotal – {g['title']}", 9, True, align=2), '', '', k.P(money(sub), 9.5, True, k.c['primary'], 2)])
        t = Table(rows, colWidths=widths, repeatRows=1)
        n_ = len(rows)
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                               ('LEFTPADDING', (1, 0), (1, -1), 6), ('TOPPADDING', (0, 1), (-1, -1), 6), ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
                               ('LINEBELOW', (0, 1), (-1, -2), 0.4, C(k.c['line'])), ('SPAN', (1, n_ - 1), (3, n_ - 1)),
                               ('BACKGROUND', (0, n_ - 1), (-1, n_ - 1), C(k.c['soft']))]))
        block.append(t)
        out.append(KeepTogether(block))   # a room stays on one page with its subtotal
        summary.append((g['title'], sub, len(g['items'])))
        grand_net += sub
    # summary and totals
    out += [CondPageBreak(120 * mm), Spacer(1, 9 * mm), k.eyebrow('Summary'), Spacer(1, 2 * mm)]
    srows = [[k.P(h, 6.8, True, k.c['muted'], 2 if i >= 2 else 0) for i, h in enumerate(['#', 'AREA', 'ITEMS', 'AMOUNT'])]]
    for i, (t_, v, c) in enumerate(summary, 1):
        srows.append([k.P(f'{i:02d}', 9, True, k.c['accent']), k.P(t_, 9.5, True), k.P(str(c), 9, align=2), k.P(money(v), 9.5, align=2)])
    st = Table(srows, colWidths=[8 * mm, 46 * mm, 12 * mm, 24 * mm])
    st.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, -1), 0.4, C(k.c['line'])), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 3.5),
                            ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5)]))
    disc = grand_net * s.get('discount_pct', 0) / 100
    extras = s.get('extras', [])
    net = grand_net - disc + sum(v for _, v in extras)
    vat = net * s.get('vat_pct', 5) / 100
    total = net + vat
    am = s.get('amounts')
    if am:   # the quotation's own net, VAT and total (zero-rated lines, rounding)
        net, vat, total = am['net'], am['vat'], am['total']
    k.ctx['total'] = money(total, cur)
    trows = [('Items', money(grand_net), '')]
    if disc:
        trows.append((s.get('discount_label', f"Discount {s['discount_pct']:g} %"), '-' + money(disc), 'less'))
    trows += [(a, money(v), '') for a, v in extras]
    trows += [('Net before VAT', money(net), 'sub'), (f"VAT {s.get('vat_pct', 5):.4g} %", money(vat), ''), ('Total', money(total, cur), 'grand')]
    tt = Table([[st, _totals_box(k, trows)]], colWidths=[BODY - 86 * mm, 86 * mm])
    tt.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                            ('LEFTPADDING', (1, 0), (1, 0), 4 * mm)]))
    out.append(KeepTogether([tt]))
    if s.get('words', True):
        out += [Spacer(1, 3 * mm), k.P(f"Amount in words: {words(total)}", 8.4, color=k.c['muted'])]
    lower = []
    if s.get('schedule'):
        lower.append([k.eyebrow('Payment schedule'), Spacer(1, 2 * mm), _schedule(k, s['schedule'], total)])
    if s.get('delivery'):
        lower.append([k.eyebrow('Delivery and installation'), Spacer(1, 2 * mm)] + [k.P(x, 8.6, leading=12.5, space=3) for x in s['delivery']])
    if lower:
        lt = Table([lower], colWidths=[BODY / len(lower)] * len(lower))
        lt.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (0, 0), 8 * mm)]))
        out += [Spacer(1, 7 * mm), KeepTogether([lt])]
    return out


def s_boq(k, s, doc, n=None):
    out = k.section_head(s, n)
    if s.get('intro'):
        out += [k.P(s['intro'], 9.4, leading=14, color=k.c['muted']), Spacer(1, 3 * mm)]
    cw = [14 * mm, None, 16 * mm, 12 * mm, 22 * mm, 26 * mm]
    cw[1] = BODY - sum(w for w in cw if w)
    summary, base = [], 0.0
    for p in s['packages']:
        rows = [[k.P(p['code'], 9.5, True, '#ffffff'), k.P(p['title'], 10.5, True, '#ffffff', head=True), '', '', '', '']]
        rows.append([k.P(h, 6.8, True, k.c['muted'], 2 if i >= 2 else 0) for i, h in enumerate(['REF', 'DESCRIPTION', 'QTY', 'UNIT', 'RATE', 'AMOUNT'])])
        sub = 0.0
        for ln in p['lines']:
            amt = ln.get('amount', ln['qty'] * ln['rate'])
            sub += amt
            rows.append([k.P(ln['ref'], 8, color=k.c['muted']), k.P(ln['desc'], 8.6, leading=11.5), k.P(f"{ln['qty']:,g}", 8.6, align=2), k.P(ln['unit'], 8.2, align=1),
                         k.P(money(ln['rate']), 8.6, align=2), k.P(money(amt), 8.8, align=2)])
        rows.append(['', k.P(f"Total {p['code']} – {p['title']}", 8.8, True, align=2), '', '', '', k.P(money(sub), 9, True, k.c['primary'], 2)])
        t = Table(rows, colWidths=cw, repeatRows=2)
        n_ = len(rows)
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), C(k.c['primary'])), ('SPAN', (1, 0), (-1, 0)), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                               ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4), ('TOPPADDING', (0, 0), (-1, -1), 3.2),
                               ('BOTTOMPADDING', (0, 0), (-1, -1), 3.2), ('LINEBELOW', (0, 1), (-1, -2), 0.35, C(k.c['line'])), ('SPAN', (1, n_ - 1), (4, n_ - 1)),
                               ('BACKGROUND', (0, n_ - 1), (-1, n_ - 1), C(k.c['soft']))]))
        out += [CondPageBreak(45 * mm), Spacer(1, 4 * mm), t]
        if p.get('excluded'):
            continue
        summary.append((p['code'], p['title'], sub))
        base += sub
    # cost summary
    out += [PageBreak()] + k.section_head({'title': s.get('summary_title', 'Cost summary'), 'eyebrow': s.get('summary_eyebrow', 'Estimate')})
    srows = [[k.P(h, 6.8, True, k.c['muted'], 2 if i >= 2 else 0) for i, h in enumerate(['', 'PACKAGE', 'AMOUNT', '% OF WORKS'])]]
    for code, title, v in summary:
        pct = v / base * 100 if base else 0
        bar = Table([['', '']], colWidths=[max(0.5, 34 * mm * pct / 100), max(0.5, 34 * mm * (1 - pct / 100))], rowHeights=[3.2 * mm])
        bar.setStyle(TableStyle([('BACKGROUND', (0, 0), (0, 0), C(k.c['accent'])), ('BACKGROUND', (1, 0), (1, 0), C(k.c['line']))]))
        srows.append([k.P(code, 9, True, k.c['accent']), k.P(title, 9.5, True), k.P(money(v), 9.5, align=2),
                      Table([[bar, k.P(f'{pct:.1f} %', 8.4, align=2)]], colWidths=[36 * mm, 16 * mm], style=TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                                                                                                                      ('LEFTPADDING', (0, 0), (-1, -1), 0)]))])
    srows.append(['', k.P('Total of the works', 9.5, True), k.P(money(base), 10, True, k.c['primary'], 2), ''])
    st = Table(srows, colWidths=[14 * mm, None, 32 * mm, 54 * mm])
    st._argW[1] = BODY - 100 * mm
    st.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, -2), 0.4, C(k.c['line'])), ('LINEABOVE', (0, -1), (-1, -1), 1.2, C(k.c['primary'])),
                            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 4.5),
                            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5)]))
    out += [st, Spacer(1, 8 * mm)]
    trows = [('Total of the works', money(base), '')]
    run = base
    for lab, pct in s.get('markups', []):
        v = base * pct / 100
        run += v
        trows.append((f'{lab} {pct:g} %', money(v), ''))
    vat = run * s.get('vat_pct', 5) / 100
    total = run + vat
    am = s.get('amounts')
    if am:   # the estimate's own price and VAT
        run, vat, total = am['net'], am['vat'], am['total']
    trows.append(('Contract sum before VAT', money(run), 'sub'))
    k.ctx['total'] = money(total, k.cur)
    trows += [(f"VAT {s.get('vat_pct', 5):.4g} %", money(vat), ''), ('Contract sum', money(total, k.cur), 'grand')]
    left = []
    if s.get('basis'):
        left += [k.eyebrow('Basis of the estimate'), Spacer(1, 2 * mm)] + [k.P(f'— {x}', 8.5, leading=12.5, space=2.5) for x in s['basis']]
    tt = Table([[left or '', _totals_box(k, trows, 98 * mm)]], colWidths=[BODY - 102 * mm, 102 * mm])
    tt.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                            ('RIGHTPADDING', (0, 0), (0, 0), 8 * mm), ('LEFTPADDING', (1, 0), (1, 0), 4 * mm)]))
    out.append(tt)
    if s.get('words', True):
        out += [Spacer(1, 3 * mm), k.P(f"Amount in words: {words(total)}", 8.4, color=k.c['muted'])]
    if s.get('schedule'):
        sch = [[k.P(h, 6.8, True, k.c['muted']) for h in ('PAYMENT', 'BASIS')]]
        for a, b in s['schedule']:
            sch.append([k.P(a, 9, True), k.P(b, 8.6, color='#4b4540', leading=12)])
        t = Table(sch, colWidths=[46 * mm, BODY - 46 * mm])
        t.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, -1), 0.4, C(k.c['line'])), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 4),
                               ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
        out += [Spacer(1, 8 * mm), KeepTogether([k.eyebrow('Payment terms'), Spacer(1, 2 * mm), t])]
    return out


def s_timeline(k, s, doc, n=None):
    out = k.section_head(s, n)
    if s.get('intro'):
        out += [k.P(s['intro'], 9.4, leading=14, color=k.c['muted']), Spacer(1, 5 * mm)]
    weeks = s.get('weeks', 12)
    lw = 52 * mm
    ww = (BODY - lw) / weeks
    head = [k.P('PHASE', 6.8, True, k.c['muted'])] + [k.P(f'W{i + 1}', 6.4, True, k.c['muted'], 1) for i in range(weeks)]
    rows, st = [head], [('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                        ('LINEBELOW', (0, 0), (-1, -1), 0.3, C(k.c['line'])), ('TOPPADDING', (0, 1), (-1, -1), 5), ('BOTTOMPADDING', (0, 1), (-1, -1), 5)]
    for i in range(1, weeks):
        st.append(('LINEBEFORE', (i + 1, 0), (i + 1, -1), 0.25, C('#eeeeee')))
    for r, (name, start, length, *col) in enumerate(s['phases'], 1):
        rows.append([k.P(name, 8.6, True)] + [''] * weeks)
        c = col[0] if col else (k.c['accent'] if r % 2 else k.c['primary'])
        st += [('BACKGROUND', (start, r), (start + length - 1, r), C(c))]
    t = Table(rows, colWidths=[lw] + [ww] * weeks, rowHeights=[7 * mm] + [9 * mm] * len(s['phases']))
    t.setStyle(TableStyle(st))
    out.append(t)
    if s.get('milestones'):
        ms = [[k.P(f'W{w}', 9, True, k.c['accent']), k.P(m, 8.8, leading=12)] for w, m in s['milestones']]
        mt = Table(ms, colWidths=[14 * mm, BODY - 14 * mm])
        mt.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 2.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5)]))
        out += [Spacer(1, 7 * mm), k.eyebrow('Milestones'), Spacer(1, 2 * mm), mt]
    return out


def s_terms(k, s, doc, n=None):
    out = k.section_head(s, n)
    items = []
    for i, (title, text) in enumerate(s['clauses'], 1):
        items.append([k.P(f'{i}. {title}', 9, True, k.c['primary'], head=True), k.P(text, 8.2, color='#4b4540', leading=11.6, space=6)])
    half = (len(items) + 1) // 2
    col = lambda part: [x for pair in part for x in pair]   # noqa: E731
    t = Table([[col(items[:half]), col(items[half:])]], colWidths=[BODY / 2] * 2)
    t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (0, 0), 6 * mm),
                           ('LEFTPADDING', (1, 0), (1, 0), 6 * mm), ('LINEBEFORE', (1, 0), (1, 0), 0.5, C(k.c['line']))]))
    out.append(t)
    return out


def s_clients(k, s, doc, n=None):
    out = k.section_head(s, n)
    if s.get('intro'):
        out += [k.P(s['intro'], 9.4, leading=14, color=k.c['muted']), Spacer(1, 5 * mm)]
    logos = s.get('logos', [])
    cols = 3
    cw = BODY / cols
    rows, row = [], []
    for p in logos:
        row.append(k.img(p, cw - 10 * mm, 20 * mm, 'bound'))
        if len(row) == cols:
            rows.append(row)
            row = []
    if row:
        rows.append(row + [''] * (cols - len(row)))
    if rows:
        t = Table(rows, colWidths=[cw] * cols, rowHeights=[27 * mm] * len(rows))
        t.setStyle(TableStyle([('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('BOX', (0, 0), (-1, -1), 0.5, C(k.c['line'])),
                               ('INNERGRID', (0, 0), (-1, -1), 0.5, C(k.c['line']))]))
        out += [t, Spacer(1, 8 * mm)]
    if s.get('projects'):
        head = s.get('project_head', ['PROJECT', 'CLIENT', 'SCOPE', 'YEAR', 'VALUE'])
        rows = [[k.P(h, 6.8, True, k.c['muted'], 2 if i == len(head) - 1 else 0) for i, h in enumerate(head)]]
        for p in s['projects']:
            rows.append([k.P(p[0], 9, True), k.P(p[1], 8.6), k.P(p[2], 8.2, color='#4b4540'), k.P(p[3], 8.6), k.P(p[4], 8.6, align=2)])
        t = Table(rows, colWidths=[44 * mm, 36 * mm, None, 14 * mm, 26 * mm])
        t._argW[2] = BODY - 120 * mm
        t.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, -1), 0.4, C(k.c['line'])), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 4),
                               ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
        out += [k.eyebrow(s.get('projects_title', 'Selected projects')), Spacer(1, 2 * mm), t]
    if s.get('quote'):
        q = Table([[k.P(f"“{s['quote'][0]}”", 12, color=k.c['primary'], leading=17, head=True)], [k.P(s['quote'][1], 8.4, True, k.c['accent'])]],
                  colWidths=[BODY])
        q.setStyle(TableStyle([('LINEBEFORE', (0, 0), (0, -1), 2.5, C(k.c['accent'])), ('LEFTPADDING', (0, 0), (-1, -1), 10), ('TOPPADDING', (0, 0), (-1, -1), 3)]))
        out += [Spacer(1, 9 * mm), q]
    return out


def s_closing(k, s, doc, n=None):
    out = [Spacer(1, 14 * mm), k.eyebrow(s.get('eyebrow', 'Next steps')), Spacer(1, 3 * mm), k.h(s.get('title', 'Thank you'), 30), Spacer(1, 4 * mm)]
    for p in s.get('paragraphs', []):
        out.append(k.P(p, 10, leading=15, space=6, color='#4b4540'))
    if s.get('steps'):
        rows = [[k.P(f'{i:02d}', 16, True, k.c['accent'], head=True), [k.P(a, 10, True, head=True), k.P(b, 8.6, color=k.c['muted'], leading=12)]]
                for i, (a, b) in enumerate(s['steps'], 1)]
        t = Table(rows, colWidths=[16 * mm, BODY - 16 * mm])
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 7)]))
        out += [Spacer(1, 6 * mm), t]
    c = s.get('contact')
    if c:
        card = Table([[[k.P('YOUR CONTACT', 6.8, True, k.c['accent']), Spacer(1, 1.5 * mm), k.P(c['name'], 13, True, k.c['primary'], head=True),
                        k.P(c.get('role', ''), 8.6, color=k.c['muted']), Spacer(1, 3 * mm), k.P('\n'.join(x for x in (c.get('phone'), c.get('email')) if x), 9)],
                       [k.P('VISIT OUR SHOWROOM' if s.get('showroom') else 'OUR OFFICE', 6.8, True, k.c['accent']), Spacer(1, 1.5 * mm),
                        k.P(s.get('showroom') or s.get('office', ''), 9, leading=13)]]], colWidths=[BODY / 2, BODY / 2])
        card.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), C(k.c['soft'])), ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 10),
                                  ('TOPPADDING', (0, 0), (-1, -1), 10), ('BOTTOMPADDING', (0, 0), (-1, -1), 12), ('LINEBEFORE', (1, 0), (1, 0), 0.6, C(k.c['line']))]))
        out += [Spacer(1, 8 * mm), card]
    if s.get('accept'):
        out += [Spacer(1, 10 * mm), k.eyebrow('Acceptance'), Spacer(1, 2 * mm), k.P(s['accept'], 8.8, leading=13, color='#4b4540'), Spacer(1, 14 * mm)]
        labs = s.get('sign_boxes', ['For the customer', 'For the company'])
        cells = []
        for lab in labs:
            lt = Table([[k.P(lab, 8.6, True)], [k.P('Name, signature, stamp and date', 7.4, color=k.c['muted'])]], colWidths=[BODY / len(labs) - 8 * mm])
            lt.setStyle(TableStyle([('LINEABOVE', (0, 0), (-1, 0), 0.7, C(k.c['primary'])), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
            cells.append(lt)
        t = Table([cells], colWidths=[BODY / len(labs)] * len(labs))
        t.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0)]))
        out.append(KeepTogether([t]))
    return out


SECTIONS = {'text': s_text, 'materials': s_materials, 'items': s_items, 'boq': s_boq, 'timeline': s_timeline, 'terms': s_terms, 'clients': s_clients,
            'closing': s_closing}


def totals(s):
    """(net before VAT, VAT, total) of an items or boq section – worked out before the pages are drawn, so {total} fills the letter too"""
    if s.get('amounts'):
        a = s['amounts']
        return a['net'], a['vat'], a['total']
    if s['kind'] == 'items':
        base = sum(it['qty'] * it['rate'] * (1 - it.get('disc', 0) / 100) for g in s['groups'] for it in g['items'])
        net = base - base * s.get('discount_pct', 0) / 100 + sum(v for _, v in s.get('extras', []))
    else:
        base = sum(ln.get('amount', ln['qty'] * ln['rate']) for p in s['packages'] if not p.get('excluded') for ln in p['lines'])
        net = base + sum(base * pct / 100 for _, pct in s.get('markups', []))
    vat = net * s.get('vat_pct', 5) / 100
    return net, vat, net + vat


def render(design, ctx):
    ctx = dict(ctx)
    for s in design['sections']:
        if s['kind'] in ('items', 'boq'):
            ctx.setdefault('total', money(totals(s)[2], ctx.get('currency', 'AED')))
    k = Kit(design, ctx)
    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=M, rightMargin=M, topMargin=24 * mm, bottomMargin=18 * mm,
                          title=fill(design.get('title', '{project} – {quote_number}'), ctx), author=design.get('company', {}).get('name', ''))
    inner, cover, upload = _frames(k, design)
    frame = lambda i, w=BODY: Frame(M, 18 * mm, w, H - 30 * mm, id=f'f{i}', leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)   # noqa: E731
    secs = design['sections']
    tpls = []
    for i, s in enumerate(secs):   # a page template of its own for each cover and each uploaded page (its picture and overlay)
        if s['kind'] == 'cover':
            tpls.append(PageTemplate(f'p{i}', [frame(i, cover_width(s))], onPage=lambda c, d, s=s: cover(c, d, s)))
        elif s['kind'] == 'upload':
            tpls.append(PageTemplate(f'p{i}', [frame(i)], onPage=lambda c, d, s=s: upload(c, d, s)))
    inner_t = PageTemplate('inner', [Frame(M, 18 * mm, BODY, H - 42 * mm, id='f', leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)], onPage=inner)
    first_special = secs and secs[0]['kind'] in ('cover', 'upload')
    doc.addPageTemplates((tpls[:1] + [inner_t] + tpls[1:]) if first_special else ([inner_t] + tpls))
    story, num = [], 0
    for i, s in enumerate(secs):
        kind = s['kind']
        if i:
            story.append(NextPageTemplate(f'p{i}' if kind in ('cover', 'upload') else 'inner'))
            story.append(PageBreak())
        if kind == 'cover':
            story += s_cover(k, s, doc)
        elif kind == 'upload':
            story += s_upload(k, s, doc)
        elif kind == 'letter':
            story += s_letter(k, s, doc)
        else:
            if s.get('numbered', True):
                num += 1
            story += SECTIONS[kind](k, s, doc, num if s.get('numbered', True) else None)
    doc.build(story)
    return buf.getvalue()
