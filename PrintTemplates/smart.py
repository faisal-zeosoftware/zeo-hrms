"""v1.103.0 – designing the business documents without programming.

  clean(doc_type, settings)            every value of a design checked: known blocks / columns / fields only, colours #rrggbb, sizes in range,
                                       texts cut to length (a design from a user, from a file or from the AI is always cleaned)
  copy_design(request, doc_type, name, data)  "Copy my current invoice": a PDF, photo or Word file of the invoice the company uses today →
                                       a design (colours, header, logo side, title, columns and their names, bank details, English / Arabic).
                                       With the company's AI switched on for documents it reads the file; without it, the built-in reader
                                       (text, table headings, colours of the page) – never an outside service.
  ask_change(request, doc_type, settings, language, text)  "Tell ZEO what to change": a sentence → the changed design and what changed.
                                       The company's AI when it is on, else built-in rules (hide / show / rename a column, colour, font size,
                                       move a block, add a text, bank details, title, logo side, landscape, English / Arabic …).
"""
import copy as _copy
import io
import json
import logging
import re

from . import trade as T

log = logging.getLogger(__name__)
HEX = re.compile(r'^#[0-9a-fA-F]{6}$')
AR = re.compile(r'[؀-ۿ]')
LOOK_KEYS = ('classic', 'modern', 'minimal', 'compact', 'formal', 'arabic', 'bilingual')
HEADER_KEYS = ('letterhead', 'band', 'line', 'bilingual')


def _s(v, n=200):
    return str(v or '').replace('\x00', '')[:n]


def clean(doc_type, s):
    """a design's settings with every value checked (unknown keys of the trade lists dropped, missing ones added switched off)"""
    from .engine import FONT_KEYS
    base = T.defaults(doc_type, (s or {}).get('look') if (s or {}).get('look') in LOOK_KEYS else 'classic')
    s = dict(s or {})
    out = dict(base)
    out['look'] = s.get('look') if s.get('look') in LOOK_KEYS else base['look']
    out['header'] = s.get('header') if s.get('header') in HEADER_KEYS else base['header']
    for k in ('font', 'heading_font'):
        out[k] = s.get(k) if s.get(k) in FONT_KEYS else base[k]
    try:
        out['font_size'] = max(6.5, min(13.0, float(s.get('font_size') or base['font_size'])))
    except (TypeError, ValueError):
        pass
    for k in ('primary', 'accent'):
        v = str(s.get(k) or '').strip()
        out[k] = v if HEX.match(v) else ''
    out['logo_position'] = s.get('logo_position') if s.get('logo_position') in ('left', 'right', 'center') else ''
    out['paper'] = 'letter' if str(s.get('paper', 'A4')).lower() == 'letter' else 'A4'
    out['orientation'] = 'landscape' if s.get('orientation') == 'landscape' else 'portrait'
    m = s.get('margins') if isinstance(s.get('margins'), dict) else {}
    mm = {}
    for k, d in base['margins'].items():
        try:
            mm[k] = max(0.0, min(60.0, float(m.get(k, d))))
        except (TypeError, ValueError):
            mm[k] = d
    out['margins'] = mm
    allowed = {b['key'] for b in base['blocks']}
    seen, blocks = set(), []
    for b in s.get('blocks') or []:
        if not isinstance(b, dict) or b.get('key') not in allowed or b['key'] in seen:
            continue
        seen.add(b['key'])
        w = b.get('when') if b.get('when') in {k for k, _ in T.WHEN} else ''
        row = {'key': b['key'], 'on': bool(b.get('on')), 'when': w}
        if w == 'min':
            try:
                row['min'] = max(0.0, float(b.get('min') or 0))
            except (TypeError, ValueError):
                row['min'] = 0.0
        blocks.append(row)
    blocks += [dict(b, on=False) for b in base['blocks'] if b['key'] not in seen]
    out['blocks'] = blocks

    def lst(name, ref):
        known = {r['key']: r for r in base[name]}
        seen, rows = set(), []
        for r in s.get(name) or []:
            if not isinstance(r, dict) or r.get('key') not in known or r['key'] in seen:
                continue
            seen.add(r['key'])
            rows.append({'key': r['key'], 'on': bool(r.get('on')), 'en': _s(r.get('en'), 60) or known[r['key']]['en'],
                         'ar': _s(r.get('ar'), 60) or known[r['key']]['ar']})
        return rows + [dict(r, on=False) for r in base[name] if r['key'] not in seen]
    out['columns'] = lst('columns', T.COL)
    out['fields'] = lst('fields', T.FLD)
    out['totals'] = lst('totals', T.TOT)
    tx = s.get('texts') if isinstance(s.get('texts'), dict) else {}
    out['texts'] = {k: {f: _s((tx.get(k) or {}).get(f), 80 if f.startswith('title') else 2000) for f in ('title_en', 'title_ar', 'en', 'ar')}
                    for k in T.TEXT_KEYS}
    for k in T.TEXT_KEYS:
        if not out['texts'][k]['title_en'] and not out['texts'][k]['title_ar'] and k == 'bank':
            out['texts'][k].update(title_en=T.TEXT_TITLES['bank'][0], title_ar=T.TEXT_TITLES['bank'][1])
    dt = s.get('doc_title') if isinstance(s.get('doc_title'), dict) else {}
    out['doc_title'] = {'en': _s(dt.get('en'), 60), 'ar': _s(dt.get('ar'), 60)}
    out['watermark'] = None
    if s.get('sample_version'):
        out['sample_version'] = s['sample_version']
    return out


def _block(s, key):
    return next((b for b in s['blocks'] if b['key'] == key), None)


def _ai_on():
    try:
        from AISettings.service import feature_mode, server_allows_external
        return server_allows_external() and feature_mode('documents')[0] == 'external'
    except Exception:   # noqa: BLE001
        return False


def _ai_json(request, system, content, max_tokens=2500):
    from AISettings.service import chat
    r = chat(request, 'documents', system, [{'role': 'user', 'content': content}], max_tokens=max_tokens)
    t = '\n'.join(b.get('text', '') for b in (r or {}).get('content') or [] if b.get('type') == 'text')
    m = re.search(r'```(?:json)?\s*(\{.*\})\s*```', t, re.S) or re.search(r'(\{.*\})', t, re.S)
    if not m:
        raise ValueError('The AI did not answer in the expected form.')
    return json.loads(m.group(1))


# ------------------------------------------------------------------ the page as a picture: colours, header, logo side
def page_image(name, data):
    """the first page as a PIL image (PDF or picture), or None"""
    try:
        from PIL import Image
        if data[:5] == b'%PDF-':
            import pypdfium2 as pdfium
            doc = pdfium.PdfDocument(data)
            img = doc[0].render(scale=80 / 72).to_pil()
            doc.close()
            return img.convert('RGB')
        return Image.open(io.BytesIO(data)).convert('RGB')
    except Exception:   # noqa: BLE001
        return None


def _hex(c):
    return '#%02x%02x%02x' % tuple(int(x) for x in c[:3])


def _hue_gap(a, b):
    import colorsys
    ha = colorsys.rgb_to_hsv(*(x / 255 for x in a))[0] * 360
    hb = colorsys.rgb_to_hsv(*(x / 255 for x in b))[0] * 360
    d = abs(ha - hb)
    return min(d, 360 - d)


def look_of_page(img):
    """{primary, accent, header, logo_position} read from the page: the strongest colours that are not grey, a coloured band at the top,
    where the ink of the top area is (the logo side)"""
    out = {}
    if img is None:
        return out
    w, h = img.size
    sm = img.resize((max(1, w // 2), max(1, h // 2)), 0)   # nearest: no blended edge colours
    sw, sh = sm.size
    px = list(sm.getdata())
    buckets = {}
    for (r, g, b) in px:
        mx, mn = max(r, g, b), min(r, g, b)
        if mx - mn < 45 or mx < 40 or mn > 225:   # grey, black or white
            continue
        k = (r // 24, g // 24, b // 24)
        e = buckets.setdefault(k, [0, 0, 0, 0])
        e[0] += r
        e[1] += g
        e[2] += b
        e[3] += 1
    tops = sorted(buckets.values(), key=lambda e: -e[3])
    cols = []
    for e in tops:
        c = (e[0] / e[3], e[1] / e[3], e[2] / e[3])
        if e[3] < max(6, len(px) // 2000):
            break
        if all(_hue_gap(c, o) > 30 for o in cols):   # the second colour: another hue, not a lighter shade of the first
            cols.append(c)
        if len(cols) == 2:
            break
    if cols:
        out['primary'] = _hex(cols[0])
        if len(cols) > 1:
            out['accent'] = _hex(cols[1])
    top = [px[y * sw + x] for y in range(0, max(1, sh // 7)) for x in range(sw)]
    if top:
        coloured = sum(1 for (r, g, b) in top if max(r, g, b) - min(r, g, b) >= 45 or max(r, g, b) < 90)
        if coloured / len(top) > .45:
            out['header'] = 'band'
        ink = [(i % sw) for i, (r, g, b) in enumerate(top) if min(r, g, b) < 200]
        if ink and out.get('header') != 'band':
            left = sum(1 for x in ink if x < sw * .4)
            right = sum(1 for x in ink if x > sw * .6)
            mid = len(ink) - left - right
            out['logo_position'] = 'center' if mid > max(left, right) else ('right' if right > left * 1.4 else 'left')
    return out


# ------------------------------------------------------------------ "Copy my current invoice"
COL_WORDS = {   # our column → words of a table heading (English and Arabic)
    'no': ('#', 'no', 'no.', 's.no', 'sl', 'sl.', 'sr', 'sr.', 'م', 'الرقم التسلسلي'),
    'code': ('code', 'item code', 'item no', 'sku', 'part no', 'part number', 'ref', 'article', 'product code', 'الرمز', 'رمز الصنف', 'الكود'),
    'description': ('description', 'item', 'items', 'product', 'particulars', 'details', 'item description', 'service', 'الوصف', 'البيان', 'الصنف'),
    'qty': ('qty', 'quantity', 'qnty', 'qty.', 'pcs', 'الكمية'),
    'unit': ('unit', 'uom', 'u/m', 'الوحدة'),
    'price': ('price', 'unit price', 'rate', 'unit rate', 'u/price', 'unit cost', 'السعر', 'سعر الوحدة'),
    'discount': ('disc', 'disc.', 'discount', 'disc %', 'discount %', 'الخصم'),
    'net': ('amount', 'net', 'net amount', 'taxable amount', 'amount excl. vat', 'amount before vat', 'value', 'المبلغ', 'المبلغ الخاضع للضريبة'),
    'vat_rate': ('vat %', 'vat rate', 'tax %', 'tax rate', 'نسبة الضريبة'),
    'vat': ('vat', 'vat amount', 'tax', 'tax amount', 'الضريبة', 'قيمة الضريبة'),
    'total': ('total', 'line total', 'total amount', 'amount incl. vat', 'gross', 'الإجمالي', 'المجموع'),
}
TITLE_WORDS = [('tax invoice', 'فاتورة ضريبية'), ('tax credit note', 'إشعار دائن ضريبي'), ('credit note', 'إشعار دائن'), ('proforma invoice', 'فاتورة مبدئية'),
               ('quotation', 'عرض سعر'), ('sales order', 'أمر بيع'), ('purchase order', 'أمر شراء'), ('request for quotation', 'طلب عرض أسعار'),
               ('receipt voucher', 'سند قبض'), ('payment voucher', 'سند صرف'), ('debit note', 'إشعار مدين'), ('invoice', 'فاتورة'), ('quote', 'عرض سعر')]


def _norm(c):
    return re.sub(r'\s+', ' ', re.sub(r'[()\[\]:]', '', c.strip().lower()))


def _col_of(cell):
    c = _norm(cell)
    if not c or len(c) > 40:
        return None
    for k, words in COL_WORDS.items():
        if c in words:
            return k
    for k, words in COL_WORDS.items():   # "unit price (aed)" …
        if any(len(w) > 3 and c.startswith(w) for w in words):
            return k
    return None


def _split_cells(line):
    parts = [p for p in re.split(r'\s*\|\s*|\t|\s{2,}', line.strip()) if p.strip()]
    return parts


def heading_row(text, rows=None):
    """the table heading of the document: [(our column, the label as printed)] in the printed order"""
    cands = []
    for r in (rows or [])[:80]:
        cands.append([str(c) for c in r])
    for line in (text or '').splitlines()[:250]:
        cands.append(_split_cells(line))
    best = []
    for cells in cands:
        found, used = [], set()
        for cell in cells:
            k = _col_of(cell)
            if k and k not in used:
                used.add(k)
                found.append((k, cell.strip()))
        if len(found) > len(best) and len(found) >= 3:
            best = found
    return best


def bank_text(text):
    lines = [x.strip() for x in (text or '').splitlines()]
    keep = []
    for i, x in enumerate(lines):
        low = x.lower()
        if re.search(r'\b(iban|swift|bic|account (no|number|name|#)|a/c|bank name|beneficiary)\b', low) or re.search(r'\bAE\d{2}\s?\d{3}', x):
            keep.append(x)
        elif low.startswith('bank') and len(x) < 90:
            keep.append(x)
    out = []
    for x in keep:
        if x not in out and _norm(x) not in ('bank details', 'bank detail', 'bank', 'bank account details'):
            out.append(x)
    return '\n'.join(out[:6])


def closing_note(text):
    """a fixed sentence printed at the bottom (thank you, goods not returnable …)"""
    for x in reversed([x.strip() for x in (text or '').splitlines() if x.strip()][-12:]):
        if re.search(r'thank you|goods once sold|not (be )?(taken back|returnable|refundable)|computer[- ]generated|e\.?\s?&\s?o\.?\s?e', x, re.I) and len(x) < 240:
            return x
    return ''


def builtin_read(name, data):
    """what the built-in reader finds in the file"""
    from DocCapture.reader import file_text
    try:
        text, rows, how = file_text(name, data)
    except Exception:   # noqa: BLE001
        text, rows, how = '', None, ''
    found = {'columns': [], 'title_en': '', 'title_ar': '', 'arabic': False, 'english': False, 'bank': '', 'how': how or ''}
    found['columns'] = [{'key': k, 'en': '' if AR.search(lab) else lab, 'ar': lab if AR.search(lab) else ''} for k, lab in heading_row(text, rows)]
    low = (text or '').lower()
    for en, ar in TITLE_WORDS:
        if en in low or ar in (text or ''):
            found['title_en'], found['title_ar'] = en.title() if en != 'quote' else 'Quotation', ar
            break
    found['arabic'] = len(AR.findall(text or '')) > 25
    found['english'] = len(re.findall(r'[A-Za-z]', text or '')) > 60
    found['bank'] = bank_text(text)
    found['note'] = closing_note(text)
    found['text'] = text or ''
    return found


AI_COPY = ('You look at the invoice / business document a company prints today and describe its DESIGN (not its data) for a no-code '
           'template designer. Answer ONLY with JSON: {"primary": "#rrggbb main colour or empty", "accent": "#rrggbb second colour or empty", '
           '"header": "letterhead|band|line|bilingual", "logo_position": "left|right|center", "serif": true|false, '
           '"title_en": "the document title in English", "title_ar": "the title in Arabic if printed, else empty", '
           '"language": "en|ar|bi (bi when English and Arabic labels are both printed)", '
           '"columns": [{"key": "no|code|description|qty|unit|price|discount|net|vat_rate|vat|total|hs_code", "en": "label as printed in English", '
           '"ar": "label as printed in Arabic"}] in the printed order, '
           '"fields": [{"key": "number|date|due_date|valid_until|expected_date|reference|order|payment_term|salesperson|currency|place", "en": "label", "ar": "label"}], '
           '"blocks": ["header","title","parties","info","lines","totals","words","payment","notes","terms","bank","qr","signatures","footer"] in the printed order (only those present), '
           '"bank": "the bank details text as printed, or empty", "footer_note": "a fixed sentence printed at the bottom (not the address), or empty", '
           '"summary": "one sentence describing the design"}. Never copy customer names, amounts or item lines.')


def copy_design(request, doc_type, name, data):
    """(settings, language, how, notes) – a design for doc_type that looks like the file"""
    if doc_type not in T.BY_KEY:
        raise ValueError('Copying a design is for the Sales, Purchase and Accounting documents.')
    if not data:
        raise ValueError('Choose the PDF, photo or Word file of the document you print today.')
    if len(data) > 15 * 1024 * 1024:
        raise ValueError('The file is too big (15 MB at most).')
    found = builtin_read(name, data)
    img = page_image(name, data)
    pic = look_of_page(img)
    how, notes, ai = 'built-in', [], None
    if _ai_on():
        try:
            from AISettings.service import settings_row
            content = [{'type': 'text', 'text': f'Our document type: {T.BY_KEY[doc_type][1]}. Text of the file (may be empty for a scan):\n\n'
                                                + (found.get('text') or '')[:12000]}]
            if settings_row().provider == 'anthropic' and img is not None:
                import base64
                buf = io.BytesIO()
                im = img.copy()
                im.thumbnail((1400, 1400))
                im.save(buf, 'PNG')
                content.insert(0, {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': base64.b64encode(buf.getvalue()).decode()}})
            ai = _ai_json(request, AI_COPY, content)
            how = 'ai'
        except Exception as e:   # noqa: BLE001 – the built-in reader carries on
            log.info('copy design: AI not used (%s)', e)
            notes.append('The company\'s AI could not read the file – the built-in reader was used.')
            ai = None
    s = T.defaults(doc_type, 'classic')
    lang = 'en'
    src = ai or {}
    # colours and header from the page (the AI's answer first)
    for k in ('primary', 'accent'):
        v = str(src.get(k) or pic.get(k) or '')
        if HEX.match(v):
            s[k] = v.lower()
    hdr = src.get('header') if src.get('header') in HEADER_KEYS else pic.get('header')
    if hdr:
        s['header'] = hdr
        s['look'] = {'band': 'modern', 'line': 'minimal', 'bilingual': 'formal'}.get(hdr, 'classic')
        if hdr == 'band' and not src.get('blocks'):   # the colour band prints the title
            (_block(s, 'title') or {})['on'] = False
    lp = src.get('logo_position') if src.get('logo_position') in ('left', 'right', 'center') else pic.get('logo_position')
    if lp:
        s['logo_position'] = lp
    if src.get('serif') is True:
        s['font'] = s['heading_font'] = 'Source Serif 4'
    elif src.get('serif') is False or s['look'] in ('modern', 'minimal'):
        s['font'] = s['heading_font'] = 'Inter'
    # English, Arabic or both
    if src.get('language') in ('en', 'ar', 'bi'):
        lang = src['language']
    elif found['arabic'] and found['english']:
        lang = 'bi'
    elif found['arabic']:
        lang = 'ar'
    if lang != 'en':
        s['font'] = s['heading_font'] = 'Cairo'
        if lang == 'bi' and s['header'] == 'letterhead':
            s['header'] = 'bilingual'
    # title
    te, ta = _s(src.get('title_en') or found['title_en'], 60), _s(src.get('title_ar') or found['title_ar'], 60)
    own_en = T.BY_KEY[doc_type][1].split(' (')[0]
    if te and te.lower() != own_en.lower():
        s['doc_title'] = {'en': te.title() if te.isupper() or te.islower() else te, 'ar': ta}
    # columns in the printed order, with the printed names
    cols = src.get('columns') if isinstance(src.get('columns'), list) and src.get('columns') else found['columns']
    known = {c['key']: c for c in s['columns']}
    picked = []
    for c in cols:
        if isinstance(c, dict) and c.get('key') in known and c['key'] not in [p['key'] for p in picked]:
            k = known[c['key']]
            picked.append({'key': c['key'], 'on': True, 'en': _s(c.get('en'), 60) or k['en'], 'ar': _s(c.get('ar'), 60) or k['ar']})
    if len(picked) >= 3:
        s['columns'] = picked + [dict(c, on=False) for c in s['columns'] if c['key'] not in [p['key'] for p in picked]]
        notes.append(('{0} columns copied in the order of your document.', len(picked)))
    else:
        notes.append('The table headings were not found – the usual columns are kept; tick or rename them in Lines.')
    flds = src.get('fields') if isinstance(src.get('fields'), list) else []
    if flds:
        kf = {f['key']: f for f in s['fields']}
        pf = []
        for f in flds:
            if isinstance(f, dict) and f.get('key') in kf and f['key'] not in [p['key'] for p in pf]:
                pf.append({'key': f['key'], 'on': True, 'en': _s(f.get('en'), 60) or kf[f['key']]['en'], 'ar': _s(f.get('ar'), 60) or kf[f['key']]['ar']})
        if pf:
            s['fields'] = pf + [dict(f, on=False) for f in s['fields'] if f['key'] not in [p['key'] for p in pf]]
    # the order of the blocks
    order = [b for b in dict.fromkeys(src.get('blocks') or []) if isinstance(b, str) and _block(s, b) is not None]
    if len(order) >= 3:
        must = ['header', 'title', 'parties', 'info'] + (['voucher'] if doc_type in T.VOUCHERS else ['lines'] + ([] if doc_type == 'zp_rfq' else ['totals']))
        for i, k in enumerate(must):   # never lost: the essentials go where they usually are
            if k not in order and _block(s, k) is not None:
                order.insert(min(i, len(order)), k)
        if 'footer' not in order:
            order.append('footer')
        s['blocks'] = [dict(_block(s, k), on=True) for k in order] + [dict(b, on=False) for b in s['blocks'] if b['key'] not in order]

    def put_before(key, before):
        b = _block(s, key)
        if b is None:
            return
        b['on'] = True
        s['blocks'].remove(b)
        at = next((i for i, x in enumerate(s['blocks']) if x['key'] in before and x['on']), len(s['blocks']))
        s['blocks'].insert(at, b)
    bank = _s(src.get('bank') or found['bank'], 2000)
    if bank.strip():
        s['texts']['bank'] = {'title_en': 'Bank details', 'title_ar': 'تفاصيل البنك', 'en': '' if AR.search(bank) and not re.search('[A-Za-z]', bank) else bank,
                              'ar': bank if AR.search(bank) and not re.search('[A-Za-z]', bank) else ''}
        if not (_block(s, 'bank') or {}).get('on'):
            put_before('bank', ('signatures', 'footer'))
        notes.append('The bank details were copied.')
    fn = _s(src.get('footer_note') or found.get('note'), 400)
    if fn.strip():
        s['texts']['text1'] = {'title_en': '', 'title_ar': '', 'en': fn, 'ar': ''}
        put_before('text1', ('footer',))
    if s.get('primary'):
        notes.append(('Main colour {0} and {1}.', s['primary'], s['accent']) if s.get('accent') else ('Main colour {0}.', s['primary']))
    if src.get('summary'):
        notes.insert(0, _s(src['summary'], 300))
    if img is None and how == 'built-in':
        notes.append('The colours could not be read from this file – the company\'s branding colours are used.')
    return clean(doc_type, s), lang, how, notes


# ------------------------------------------------------------------ "Tell ZEO what to change"
COLOURS = {'blue': '#1f4e9a', 'navy': '#1f2f5c', 'dark blue': '#1f2f5c', 'light blue': '#3b82c4', 'green': '#1f7a4d', 'dark green': '#14532d',
           'teal': '#0f766e', 'red': '#b42318', 'maroon': '#7a1f2b', 'burgundy': '#7a1f2b', 'orange': '#c2570c', 'gold': '#b38b2d', 'yellow': '#b7950b',
           'purple': '#5b3a8e', 'violet': '#6d3fb5', 'pink': '#b83280', 'grey': '#4b5563', 'gray': '#4b5563', 'black': '#111827', 'brown': '#7c4a21',
           'أزرق': '#1f4e9a', 'أخضر': '#1f7a4d', 'أحمر': '#b42318', 'ذهبي': '#b38b2d', 'أسود': '#111827', 'رمادي': '#4b5563', 'بنفسجي': '#5b3a8e'}
BLOCK_WORDS = {'bank': ('bank', 'bank details', 'iban', 'البنك'), 'qr': ('qr', 'qr code', 'رمز qr', 'الباركود'), 'signatures': ('signature', 'signatures', 'stamp', 'sign', 'التوقيع'),
               'words': ('amount in words', 'words', 'كتابة'), 'terms': ('terms', 'terms and conditions', 'الشروط'), 'notes': ('notes', 'note', 'ملاحظات'),
               'footer': ('footer', 'التذييل'), 'header': ('header', 'letterhead', 'الترويسة'), 'payment': ('payment term', 'instalments', 'installments', 'payment schedule'),
               'optional': ('optional items', 'optional'), 'totals': ('totals', 'total box'), 'parties': ('customer box', 'address', 'addresses', 'customer address', 'delivery address'),
               'info': ('details', 'document details', 'info'), 'lines': ('lines', 'table', 'items table', 'line items'), 'title': ('title',),
               'allocations': ('invoices settled', 'allocations'), 'voucher': ('amount box',)}


def _find_col(s, word):
    w = _norm(word).rstrip('s') if len(word) > 4 else _norm(word)
    for c in s['columns']:
        if _norm(c['en']).rstrip('s') == w or _norm(c['ar']) == _norm(word) or c['key'] == w:
            return c
    k = _col_of(word) or _col_of(word + 's')
    return next((c for c in s['columns'] if c['key'] == k), None)


def _find_named(s, word):
    """a column, a document detail or a total by its name"""
    c = _find_col(s, word)
    if c:
        return 'columns', c
    w = _norm(word)
    for lst in ('fields', 'totals'):
        for f in s[lst]:
            if _norm(f['en']) == w or _norm(f['ar']) == w or f['key'] == w.replace(' ', '_'):
                return lst, f
    for lst in ('fields', 'totals'):
        for f in s[lst]:
            if len(w) >= 3 and re.search(r'\b' + re.escape(w) + r'\b', _norm(f['en'])):
                return lst, f
    return None, None


def _find_block(s, word):
    w = _norm(word)
    for k, words in BLOCK_WORDS.items():
        if w in words or w.rstrip('s') in words or any(w == x + ' block' or w == 'the ' + x for x in words):
            return _block(s, k)
    for b in s['blocks']:
        if _norm(T.BLK.get(b['key'], '')) == w:
            return b
    return None


def builtin_change(doc_type, s, lang, text):
    """(settings, language, changes, not understood) – the sentence split at "and" / commas / full stops, each part one rule"""
    s = _copy.deepcopy(s)
    done, missed = [], []
    parts = []
    for seg in re.split(r'\s*(?:[;\n]|(?<=[A-Za-z0-9"”)\u0600-\u06FF])\.(?:\s+|$))\s*', text or ''):
        seg = seg.strip()
        if not seg:
            continue
        if re.match(r'^(?:add\s+|set\s+)?(?:our\s+|the\s+)?bank\s+details?\b', seg, re.I) or re.search(r'["“].*["”]', seg):
            parts.append(seg)   # a text of the user's own: kept whole (commas and "and" inside it)
            continue
        keep = {}   # phrases with "and" that are one thing
        for k, ph in enumerate(('terms and conditions', 'english and arabic', 'arabic and english', 'prepared and approved', 'name and address', 'bank and cash')):
            seg = re.sub(re.escape(ph), lambda m: keep.setdefault(f'\x01{k}\x01', m.group(0)) and f'\x01{k}\x01', seg, flags=re.I)
        pieces = re.split(r'\s*(?:,(?!\d)|\band then\b|\band\b|\s+و\s*(?=(?:أخف|أظهر|غير|اجعل|أضف|اطبع|انقل|ضع|احذف)))\s*', seg)
        for p in pieces:
            for ph_key, ph in keep.items():
                p = p.replace(ph_key, ph)
            if p and p.strip():
                parts.append(p.strip())
    parts = [re.sub(r'^(?:and|then|also|please|و)\s+', '', p, flags=re.I).strip() for p in parts]
    parts = [p for p in parts if p]
    for p in parts:
        low = p.lower().strip()
        ok = False
        # rename: rename X to Y / call X Y / change X to Y / X should be called Y
        m = re.match(r'^(?:rename|change)\s+(?:the\s+)?["“]?(.+?)["”]?\s+(?:column\s+|field\s+|label\s+)?(?:to|into|as)\s+["“]?(.+?)["”]?$', p, re.I) or \
            re.match(r'^call\s+(?:the\s+)?["“]?(.+?)["”]?\s+(?:column\s+)?["“](.+?)["”]$', p, re.I) or \
            re.match(r'^(?:the\s+)?["“]?(.+?)["”]?\s+(?:column\s+)?should\s+(?:be\s+called|say|read)\s+["“]?(.+?)["”]?$', p, re.I)
        if m and not re.match(r'^(?:the\s+)?(?:colou?r|font|title|logo|paper|page)\b', m.group(1), re.I):
            what, new = re.sub(r'\s+(column|field|label)$', '', m.group(1).strip(), flags=re.I), m.group(2).strip()
            lst, f = _find_named(s, what)
            if f:
                if AR.search(new):
                    f['ar'] = new[:60]
                else:
                    f['en'] = new[:60]
                f['on'] = True
                done.append(f'"{what}" is now "{new}".')
                ok = True
        # conditions
        if not ok:
            m = re.search(r'(?:show|print)\s+(?:the\s+)?(.+?)\s+only\s+(?:when|if)\s+(.+)$', low)
            if m:
                b = _find_block(s, m.group(1))
                cond = m.group(2)
                w = 'unpaid' if re.search(r'unpaid|not paid|balance|due', cond) else 'trn' if re.search(r'trn|tax (registration )?number|vat registered', cond) else \
                    'credit' if re.search(r'credit|payment term|not cash', cond) else 'min' if re.search(r'\d', cond) else ''
                if b is not None and w:
                    b['on'], b['when'] = True, w
                    if w == 'min':
                        b['min'] = float(re.search(r'(\d[\d,]*(?:\.\d+)?)', cond).group(1).replace(',', ''))
                    done.append(f'{T.BLK.get(b["key"])} printed only {dict(T.WHEN)[w].lower().replace("only ", "")}' + (f' {b["min"]:,.0f}' if w == 'min' else '') + '.')
                    ok = True
        # hide / show
        if not ok:
            m = re.match(r'^(hide|remove|delete|drop|don\'?t show|do not show|no|without|أخف|احذف)\s+(?:the\s+)?(.+?)(?:\s+(?:column|block|section|box))?$', low) or \
                re.match(r'^(show|add|display|include|put back|print|أظهر|أضف)\s+(?:the\s+)?(.+?)(?:\s+(?:column|block|section|box))?$', low)
            if m and not re.match(r'^(?:a\s+)?(?:text|note|line|sentence)\b', m.group(2)) and not m.group(2).startswith(('bank details:', 'bank details -')):
                on = m.group(1) in ('show', 'add', 'display', 'include', 'put back', 'print', 'أظهر', 'أضف')
                what = re.sub(r'^(?:عمود|قسم|خانة)\s+', '', m.group(2).strip())
                b = _find_block(s, what)
                lst, f = (None, None) if b else _find_named(s, what)
                if b is not None:
                    b['on'] = on
                    done.append(f'{T.BLK.get(b["key"], b["key"])} {"shown" if on else "hidden"}.')
                    ok = True
                elif f is not None:
                    f['on'] = on
                    done.append(f'"{f["en"]}" {"shown" if on else "hidden"}.')
                    ok = True
        # colour
        if not ok:
            m = re.search(r'(#[0-9a-f]{6})\b', low) or re.search(r'\b(' + '|'.join(sorted((re.escape(k) for k in COLOURS if not AR.search(k)), key=len, reverse=True)) + r')\b', low) \
                or re.search('(' + '|'.join(k for k in COLOURS if AR.search(k)) + ')', p)
            if m and re.search(r'colou?r|theme|make it|use|لون|اللون|accent|second|' + re.escape(m.group(1)), low):
                v = m.group(1) if m.group(1).startswith('#') else COLOURS[m.group(1)]
                key = 'accent' if re.search(r'\b(accent|second|secondary)\b', low) else 'primary'
                s[key] = v
                done.append(f'{"Second" if key == "accent" else "Main"} colour {v}.')
                ok = True
        # font size
        if not ok:
            m = re.search(r'font\s*size\s*(?:to\s*)?(\d+(?:\.\d+)?)', low) or re.search(r'(\d+(?:\.\d+)?)\s*(?:pt|points?)\b', low)
            if m:
                s['font_size'] = max(6.5, min(13.0, float(m.group(1))))
                done.append(f"Font size {s['font_size']:g} pt.")
                ok = True
            elif re.search(r'\b(bigger|larger|increase)\b.*\b(text|font|letters)\b|\b(text|font)\b.*\b(bigger|larger)\b', low):
                s['font_size'] = min(13.0, float(s.get('font_size') or 9) + 1)
                done.append(f"Font size {s['font_size']:g} pt.")
                ok = True
            elif re.search(r'\b(smaller|decrease|reduce)\b.*\b(text|font|letters)\b|\b(text|font)\b.*\bsmaller\b', low):
                s['font_size'] = max(6.5, float(s.get('font_size') or 9) - 1)
                done.append(f"Font size {s['font_size']:g} pt.")
                ok = True
        # font family
        if not ok:
            m = re.search(r'\b(serif|classic font|modern font|sans|arabic font)\b', low)
            if m and 'font' in low or (m and m.group(1) == 'serif'):
                f = {'serif': 'Source Serif 4', 'classic font': 'Source Serif 4', 'modern font': 'Inter', 'sans': 'Inter', 'arabic font': 'Cairo'}[m.group(1)]
                s['font'] = s['heading_font'] = f
                done.append(f'Font {f}.')
                ok = True
        # paper
        if not ok and re.search(r'\blandscape\b', low):
            s['orientation'] = 'landscape'
            done.append('Landscape page.')
            ok = True
        if not ok and re.search(r'\bportrait\b', low):
            s['orientation'] = 'portrait'
            done.append('Portrait page.')
            ok = True
        if not ok and re.search(r'\b(us )?letter (paper|size)\b', low):
            s['paper'] = 'letter'
            done.append('Letter paper.')
            ok = True
        if not ok and re.search(r'\ba4\b', low):
            s['paper'] = 'A4'
            done.append('A4 paper.')
            ok = True
        # logo
        if not ok:
            m = re.search(r'logo.*\b(left|right|cent(?:er|re)|middle)\b|\b(left|right|cent(?:er|re)|middle)\b.*logo', low)
            if m:
                pos = (m.group(1) or m.group(2)).replace('centre', 'center').replace('middle', 'center')
                s['logo_position'] = pos
                done.append(f'Logo on the {pos}.')
                ok = True
        # header style
        if not ok:
            m = re.search(r'\b(colou?r band|band|letterhead|thin line|line header|bilingual header)\b', low)
            if m and ('header' in low or 'band' in low or 'letterhead' in low):
                s['header'] = {'colour band': 'band', 'color band': 'band', 'band': 'band', 'letterhead': 'letterhead', 'thin line': 'line',
                               'line header': 'line', 'bilingual header': 'bilingual'}[m.group(1)]
                done.append(f"Header: {s['header']}.")
                ok = True
        # title
        if not ok:
            m = re.match(r'^(?:change\s+|set\s+|make\s+)?(?:the\s+)?(?:document\s+)?title\s+(?:to|as|=|:)?\s*["“]?(.+?)["”]?$', p, re.I) or \
                re.match(r'^(?:call|name)\s+(?:the\s+|this\s+)?(?:document|invoice|quotation|order|voucher|bill)\s+["“]?(.+?)["”]?$', p, re.I)
            if m:
                t = m.group(1).strip()[:60]
                s['doc_title'] = {'en': '' if AR.search(t) else t, 'ar': t if AR.search(t) else (s.get('doc_title') or {}).get('ar', '')}
                done.append(f'Title "{t}".')
                ok = True
        # bank details
        if not ok:
            m = re.match(r'^(?:add\s+|set\s+)?(?:our\s+|the\s+)?bank\s+details?\s*(?:[:\-–]|are|is|as)\s*(.+)$', p, re.I | re.S)
            if m:
                s['texts']['bank']['en'] = m.group(1).strip()[:2000]
                _block(s, 'bank')['on'] = True
                done.append('Bank details added.')
                ok = True
        # add a text
        if not ok:
            m = re.match(r'^(?:add|put|print|write)\s+(?:a\s+|the\s+)?(?:text|note|line|sentence|message)?\s*(?:at the (?:bottom|end)|at the top|below the totals)?\s*[:\-–]?\s*["“](.+?)["”](?:\s+(at the (?:bottom|end|top)|below the totals|above the lines))?$', p, re.I | re.S)
            if m:
                slot = next((k for k in ('text1', 'text2', 'text3') if not s['texts'][k]['en'] and not s['texts'][k]['ar']), 'text3')
                val = m.group(1).strip()[:2000]
                s['texts'][slot] = {'title_en': '', 'title_ar': '', 'en': '' if AR.search(val) and not re.search('[A-Za-z]', val) else val,
                                    'ar': val if AR.search(val) and not re.search('[A-Za-z]', val) else ''}
                b = _block(s, slot)
                b['on'] = True
                s['blocks'].remove(b)
                where = (m.group(2) or '') + ' ' + low
                if 'top' in where:
                    at = next((i + 1 for i, x in enumerate(s['blocks']) if x['key'] == 'title'), 1)
                elif 'below the totals' in where:
                    at = next((i + 1 for i, x in enumerate(s['blocks']) if x['key'] == 'totals'), len(s['blocks']))
                else:
                    at = next((i for i, x in enumerate(s['blocks']) if x['key'] in ('signatures', 'footer')), len(s['blocks']))
                s['blocks'].insert(at, b)
                done.append('Text added.')
                ok = True
        # move
        if not ok:
            m = re.match(r'^(?:move|put|place)\s+(?:the\s+)?(.+?)\s+(above|before|below|after|under|to the top|to the bottom|at the top|at the bottom)\s*(?:the\s+)?(.*)$', low)
            if m:
                a = _find_block(s, m.group(1))
                where = m.group(2)
                c = _find_block(s, m.group(3)) if m.group(3) else None
                if a is not None and (c is not None or 'top' in where or 'bottom' in where) and a is not c:
                    s['blocks'].remove(a)
                    a['on'] = True
                    if 'top' in where:
                        at = next((i + 1 for i, x in enumerate(s['blocks']) if x['key'] == 'header'), 0)
                    elif 'bottom' in where:
                        at = next((i for i, x in enumerate(s['blocks']) if x['key'] == 'footer'), len(s['blocks']))
                    else:
                        at = s['blocks'].index(c) + (0 if where in ('above', 'before') else 1)
                    s['blocks'].insert(at, a)
                    done.append(f'{T.BLK.get(a["key"])} moved {where}' + (f' {T.BLK.get(c["key"])}' if c is not None else '') + '.')
                    ok = True
        # language
        if not ok:
            if re.search(r'\b(english and arabic|arabic and english|bilingual|both languages)\b|بالعربية والإنجليزية|ثنائي', low):
                lang = 'bi'
                done.append('English and Arabic.')
                ok = True
            elif re.search(r'\b(in arabic|arabic only|only arabic)\b|بالعربية', low):
                lang = 'ar'
                done.append('Arabic.')
                ok = True
            elif re.search(r'\b(in english|english only|only english)\b', low):
                lang = 'en'
                done.append('English.')
                ok = True
        # look
        if not ok:
            m = re.search(r'\b(classic|modern|minimal|compact|formal)\b\s*(?:look|style|design)?', low)
            if m and re.search(r'look|style|design|make it', low):
                look = m.group(1)
                d = T.defaults(doc_type, look)
                s.update({k: d[k] for k in ('look', 'header', 'font', 'heading_font', 'font_size', 'margins')})
                done.append(f'{look.title()} look.')
                ok = True
        if not ok:
            missed.append(p)
    return clean(doc_type, s), lang, done, missed


AI_ASK = ('You change the design of a printed business document for a no-code template designer. You get the design as JSON and one '
          'request of the user. Answer ONLY with JSON: {"settings": <the whole design, changed>, "language": "en|ar|bi", '
          '"changes": ["one short sentence per change"], "not_done": ["parts of the request you could not do with this designer"]}. '
          'Keep every key and every list entry of the design; only change values, the order of "blocks" / "columns" / "fields", "on", labels '
          '("en" / "ar"), "when" (""|trn|unpaid|credit|min with "min"), texts (bank, text1-3: title_en, title_ar, en, ar; they may use '
          '{customer} {number} {date} {due_date} {total} {currency} {company}), colours as #rrggbb, font_size 6.5-13, header '
          'letterhead|band|line|bilingual, logo_position left|right|center, orientation portrait|landscape, doc_title {en, ar}. '
          'Never invent new keys, never write HTML or code.')


def ask_change(request, doc_type, settings, language, text):
    """(settings, language, changes, not understood, how)"""
    if doc_type not in T.BY_KEY:
        raise ValueError('Changes by asking are for the Sales, Purchase and Accounting documents.')
    text = (text or '').strip()[:1500]
    if not text:
        raise ValueError('Write what to change, for example: hide the discount column and make the colour green.')
    s = clean(doc_type, settings)
    lang = language if language in ('en', 'ar', 'bi') else 'en'
    if _ai_on():
        try:
            cat = T.catalogue(doc_type)
            ans = _ai_json(request, AI_ASK, [{'type': 'text', 'text': json.dumps({'document': T.BY_KEY[doc_type][1], 'language': lang, 'design': s,
                                                                                   'blocks': cat['blocks'], 'request': text}, ensure_ascii=False)}], 4000)
            new = ans.get('settings') if isinstance(ans.get('settings'), dict) else None
            if new:
                out = clean(doc_type, new)
                nl = ans.get('language') if ans.get('language') in ('en', 'ar', 'bi') else lang
                return out, nl, [_s(x, 200) for x in (ans.get('changes') or [])][:12], [_s(x, 200) for x in (ans.get('not_done') or [])][:6], 'ai'
        except Exception as e:   # noqa: BLE001
            log.info('ask change: AI not used (%s)', e)
    out, nl, done, missed = builtin_change(doc_type, s, lang, text)
    return out, nl, done, missed, 'built-in'
