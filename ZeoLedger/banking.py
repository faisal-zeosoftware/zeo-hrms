"""v1.83.2.1 bank and cash (#150): bank accounts with their bank, kind, overdraft and signatories; statements read from CSV / Excel, MT940 and
CAMT.053 and checked; suggestions with a confidence (one book line or several adding up to the line, or a bank rule); one-click entering of a
statement line (an expense with VAT and dimensions, a transfer, a customer receipt or a supplier payment); reconciliation at any date with a
difference that must be 0 and the reconciled period locked; cheque books and the UAE cheque print with the amount in words (English and
Arabic); dual release of payments by signatories within their limits; PDC deposit slips, returned cheques with charges and their replacement;
petty cash top-ups and cash counts; card and gateway settlements net of fees; IBAN checks and controlled IBAN changes."""
import csv
import io
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import combinations

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import services as S
from .models import (Bank, BankLine, BankRule, BankStatement, CashCount, ChequeBook, DepositSlip, Entry, EntryLine, GatewaySettlement, GLAccount,
                     IbanChange, Journal, Payment, PettyTopUp, Signatory, Tax)

D0 = Decimal(0)
must, r2 = S.must, S.r2


def _gj():
    from .closing import general_journal
    return general_journal()


def _role(role, code, name, group, ar):
    from .closing import role_account
    return role_account(role, code, name, group, ar)


def charges_account():
    return _role('bank_charges', '6700', 'Bank charges', 'expense', 'رسوم بنكية')


def other_income():
    return _role('other_income', '4900', 'Other income', 'other_income', 'إيرادات أخرى')


def cash_short_account():
    return _role('cash_short', '6980', 'Cash over and short', 'expense', 'عجز وزيادة النقدية')


# ------------------------------------------------------------------ IBAN
IBAN_LENGTHS = {'AE': 23, 'SA': 24, 'BH': 22, 'KW': 30, 'QA': 29, 'OM': 23, 'JO': 30, 'EG': 29, 'LB': 28, 'GB': 22, 'DE': 22, 'FR': 27, 'IN': 0}


def iban_problem(iban):
    """'' when the IBAN is right: country length and the ISO 13616 check digits (mod 97 = 1)"""
    x = re.sub(r'\s+', '', str(iban or '')).upper()
    if not x:
        return ''
    if not re.fullmatch(r'[A-Z]{2}\d{2}[A-Z0-9]{8,30}', x):
        return 'An IBAN is two letters, two check digits and the account (letters and digits).'
    n = IBAN_LENGTHS.get(x[:2])
    if n and len(x) != n:
        return f'An IBAN of {x[:2]} has {n} characters, this one {len(x)}.'
    num = ''.join(str(int(c, 36)) for c in x[4:] + x[:4])
    if int(num) % 97 != 1:
        return 'The check digits of the IBAN are wrong – check it with the bank letter.'
    return ''


def clean_iban(iban):
    return re.sub(r'\s+', '', str(iban or '')).upper()


# ------------------------------------------------------------------ reading statements
def _num(v):
    t = str(v or '').strip().replace(',', '').replace(' ', '')
    if not t:
        return None
    neg = t.startswith('(') and t.endswith(')')
    t = t.strip('()')
    if t.endswith('-'):
        neg, t = True, t[:-1]
    try:
        x = Decimal(t)
    except InvalidOperation:
        return None
    return -x if neg else x


def _date(v):
    t = str(v or '').strip()
    for f in ('%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d', '%d.%m.%Y', '%d/%m/%y', '%d-%b-%Y', '%d %b %Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(t[:11].strip(), f).date()
        except ValueError:
            continue
    return None


HEAD = {'date': ('date', 'transaction date', 'txn date', 'posting date', 'value date', 'التاريخ'),
        'description': ('description', 'narration', 'details', 'particulars', 'transaction details', 'البيان', 'الوصف'),
        'reference': ('reference', 'ref', 'cheque no', 'cheque number', 'ref no', 'المرجع'),
        'debit': ('debit', 'withdrawal', 'withdrawals', 'money out', 'dr', 'مدين', 'سحب'),
        'credit': ('credit', 'deposit', 'deposits', 'money in', 'cr', 'دائن', 'إيداع'),
        'amount': ('amount', 'المبلغ'), 'balance': ('balance', 'running balance', 'الرصيد')}


def parse_csv(text):
    """rows of a CSV (or an Excel sheet saved as CSV): the header names are recognised in English and Arabic; amount or debit / credit"""
    rows = list(csv.reader(io.StringIO(text.lstrip('﻿'))))
    hdr_i, cols = None, {}
    for i, r in enumerate(rows[:15]):
        low = [str(c or '').strip().lower() for c in r]
        found = {k: low.index(n) for k, names in HEAD.items() for n in names if n in low}
        if 'date' in found and ('amount' in found or 'debit' in found or 'credit' in found):
            hdr_i, cols = i, found
            break
    must(hdr_i is not None, 'The file needs a header row with Date and Amount (or Debit and Credit) – save the bank\'s Excel file as CSV.')
    out = []
    for r in rows[hdr_i + 1:]:
        if not any(str(c).strip() for c in r):
            continue
        g = lambda k: r[cols[k]] if k in cols and cols[k] < len(r) else ''   # noqa: E731
        d = _date(g('date'))
        if d is None:
            continue
        if 'amount' in cols:
            amt = _num(g('amount')) or D0
        else:
            amt = (_num(g('credit')) or D0) - (_num(g('debit')) or D0)
        out.append({'date': d, 'description': str(g('description')).strip()[:255], 'reference': str(g('reference')).strip()[:80], 'amount': r2(amt),
                    'balance': _num(g('balance'))})
    return {'lines': out, 'opening': None, 'closing': None, 'number': ''}


def _mt_amount(t):
    return Decimal(t.replace(',', '.'))


def parse_mt940(text):
    """SWIFT MT940: :20: reference, :60F: opening, :61: lines (date, C / D, amount, reference), :86: details, :62F: closing"""
    t = text.replace('\r', '')
    out = {'lines': [], 'opening': None, 'closing': None, 'number': ''}
    tags = re.findall(r'^:(\d{2}[A-Z]?):(.*?)(?=^:\d{2}[A-Z]?:|^-}|\Z)', t, flags=re.M | re.S)
    must(tags, 'This is not an MT940 statement (no :20: / :61: tags).')
    last = None
    for tag, val in tags:
        v = val.strip()
        if tag == '20':
            out['number'] = v[:30]
        elif tag in ('60F', '60M'):
            m = re.match(r'([CD])(\d{6})([A-Z]{3})([\d,\.]+)', v)
            if m and out['opening'] is None:
                out['opening'] = _mt_amount(m.group(4)) * (1 if m.group(1) == 'C' else -1)
        elif tag in ('62F', '62M'):
            m = re.match(r'([CD])(\d{6})([A-Z]{3})([\d,\.]+)', v)
            if m:
                out['closing'] = _mt_amount(m.group(4)) * (1 if m.group(1) == 'C' else -1)
                out['date'] = datetime.strptime(m.group(2), '%y%m%d').date()
        elif tag == '61':
            m = re.match(r'(\d{6})(\d{4})?(R?[CD])[A-Z]?([\d,\.]+)N?[A-Z0-9]{0,3}([^/\n]*)(?://([^\n]*))?\n?(.*)', v, flags=re.S)
            must(m, f'MT940 line not understood: {v[:40]}')
            amt = _mt_amount(m.group(4))
            sign = 1 if m.group(3) in ('C', 'RD') else -1
            last = {'date': datetime.strptime(m.group(1), '%y%m%d').date(), 'amount': r2(amt * sign), 'reference': (m.group(5) or '').strip()[:80],
                    'description': (m.group(7) or '').strip()[:255], 'balance': None}
            if m.group(6) and not last['reference']:
                last['reference'] = m.group(6).strip()[:80]
            out['lines'].append(last)
        elif tag == '86' and last is not None:
            last['description'] = ' '.join(v.split())[:255]
    return out


def parse_camt053(text):
    """ISO 20022 CAMT.053: Stmt/Bal (OPBD / CLBD), each Ntry with Amt, CdtDbtInd, BookgDt, NtryRef and the remittance text"""
    try:
        root = ET.fromstring(text.encode('utf-8') if isinstance(text, str) else text)
    except ET.ParseError:
        must(False, 'This is not a CAMT.053 statement (the XML cannot be read).')
    ns = {'n': root.tag.split('}')[0].strip('{')} if root.tag.startswith('{') else {}
    p = 'n:' if ns else ''

    def f(el, path):
        x = el.find(path.replace('/', '/' + p).replace('./', './' + p) if ns else path, ns)
        return x

    stmt = root.find(f'.//{p}Stmt', ns)
    must(stmt is not None, 'The CAMT.053 file has no statement (Stmt).')
    out = {'lines': [], 'opening': None, 'closing': None, 'number': (stmt.findtext(f'{p}Id', default='', namespaces=ns) or '')[:30]}
    for bal in stmt.findall(f'{p}Bal', ns):
        code = bal.findtext(f'{p}Tp/{p}CdOrPrtry/{p}Cd', default='', namespaces=ns)
        amt = Decimal(bal.findtext(f'{p}Amt', default='0', namespaces=ns))
        sign = -1 if bal.findtext(f'{p}CdtDbtInd', default='CRDT', namespaces=ns) == 'DBIT' else 1
        if code in ('OPBD', 'PRCD'):
            out['opening'] = amt * sign
        elif code in ('CLBD',):
            out['closing'] = amt * sign
            dt = bal.findtext(f'{p}Dt/{p}Dt', default='', namespaces=ns)
            if dt:
                out['date'] = _date(dt)
    for n in stmt.findall(f'{p}Ntry', ns):
        amt = Decimal(n.findtext(f'{p}Amt', default='0', namespaces=ns))
        sign = -1 if n.findtext(f'{p}CdtDbtInd', default='CRDT', namespaces=ns) == 'DBIT' else 1
        dt = n.findtext(f'{p}BookgDt/{p}Dt', default='', namespaces=ns) or n.findtext(f'{p}ValDt/{p}Dt', default='', namespaces=ns)
        txt = (n.findtext(f'.//{p}RmtInf/{p}Ustrd', default='', namespaces=ns) or n.findtext(f'{p}AddtlNtryInf', default='', namespaces=ns) or '')
        ref = n.findtext(f'{p}NtryRef', default='', namespaces=ns) or n.findtext(f'.//{p}EndToEndId', default='', namespaces=ns) or ''
        cp = n.findtext(f'.//{p}RltdPties/{p}Dbtr/{p}Nm', default='', namespaces=ns) or n.findtext(f'.//{p}RltdPties/{p}Cdtr/{p}Nm', default='', namespaces=ns)
        out['lines'].append({'date': _date(dt), 'amount': r2(amt * sign), 'reference': ref.strip()[:80], 'description': ' '.join(txt.split())[:255],
                             'counterparty': (cp or '').strip()[:120], 'balance': None})
    return out


# ------------------------------------------------------------------ v1.94.0 (#225) Excel and PDF statements
def parse_sheet(data, name):
    """the bank's Excel file as it is (no saving as CSV first): its rows go through the same header recognition as a CSV"""
    from DocCapture.reader import sheet_rows
    rows = sheet_rows(name or 'statement.xlsx', data) or []
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return parse_csv(buf.getvalue())


def _pdf_text(data):
    """all pages of a PDF statement with its columns kept on one line; a scanned statement is read by OCR (or the company's AI reader)"""
    import shutil
    import subprocess
    import tempfile
    exe = shutil.which('pdftotext')
    t = ''
    if exe:
        with tempfile.NamedTemporaryFile(suffix='.pdf') as f:
            f.write(data)
            f.flush()
            try:
                t = subprocess.run([exe, '-layout', f.name, '-'], capture_output=True, timeout=120).stdout.decode('utf-8', 'replace')
            except Exception:   # noqa: BLE001
                t = ''
    if len(re.sub(r'\s', '', t)) < 40:
        try:
            from AISettings.docread import extract_text
            t, _src = extract_text('statement.pdf', data)
        except Exception:   # noqa: BLE001
            t = t or ''
    return t or ''


PDF_DATE = re.compile(r'^\s*(\d{1,2}[/\-.](?:\d{1,2}|[A-Za-z]{3})[/\-.]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2} [A-Za-z]{3} \d{4})\s+(.*)$')
PDF_NUM = re.compile(r'\(?-?[\d,]+\.\d{2}\)?-?(?:\s?(?:CR|DR|Cr|Dr))?')
PDF_OPEN = re.compile(r'(opening balance|balance brought forward|balance b/f|previous balance|الرصيد الافتتاحي)\D*?(\(?-?[\d,]+\.\d{2}\)?)', re.I)
PDF_CLOSE = re.compile(r'(closing balance|balance carried forward|balance c/f|الرصيد الختامي)\D*?(\(?-?[\d,]+\.\d{2}\)?)', re.I)


def _pdf_amount(tok):
    t = tok.strip()
    neg = t.upper().endswith('DR')
    t = re.sub(r'\s?(CR|DR)$', '', t, flags=re.I)
    v = _num(t)
    return -v if (v is not None and neg) else v


def parse_pdf(data):
    """a PDF statement: each line that starts with a date and ends with amounts is a transaction; the last amount on the line is the
    running balance and the line's amount is the change of the balance (so debit / credit columns need no guessing); the opening balance
    is read from "Opening balance" / "Balance brought forward" (or worked back from the first line). The statement is checked as any
    other (opening + lines = closing) before anything is used."""
    text = _pdf_text(data)
    must(text.strip(), 'No text could be read from this PDF.')
    out = {'lines': [], 'opening': None, 'closing': None, 'number': ''}
    m = PDF_OPEN.search(text)
    if m:
        out['opening'] = _num(m.group(2))
    m = PDF_CLOSE.search(text)
    if m:
        out['closing'] = _num(m.group(2))
    prev = out['opening']
    for raw in text.splitlines():
        dm = PDF_DATE.match(raw)
        if not dm:
            continue
        d = _date(dm.group(1).replace('.', '/'))
        if d is None:
            continue
        rest = dm.group(2)
        nums = [(x.start(), x.group(0)) for x in PDF_NUM.finditer(rest)]
        if not nums:
            continue
        desc = rest[:nums[0][0]].strip()
        vals = [_pdf_amount(t) for _, t in nums]
        bal = vals[-1]
        if len(vals) >= 2 and prev is not None and bal is not None:
            amt = r2(bal - prev)
        elif len(vals) >= 3:   # debit, credit, balance without an opening: the line's own columns
            amt = r2((vals[-2] or D0) - (vals[-3] or D0))
        elif len(vals) == 2 and prev is None:
            amt = None
        else:
            amt = None
        if amt is None:
            if bal is not None and re.search(r'balance|رصيد', desc, re.I):   # a dated "Opening balance" line
                prev = bal
                if out['opening'] is None:
                    out['opening'] = bal
            continue
        if re.search(r'closing balance|balance carried|رصيد ختامي|الرصيد الختامي', desc, re.I):
            continue
        ref = ''
        rm = re.search(r'\b(?:REF|Ref|CHQ|Chq|Cheque)[\s:#]*([A-Za-z0-9/-]{3,})', desc)
        if rm:
            ref = rm.group(1)
        out['lines'].append({'date': d, 'description': re.sub(r'\s{2,}', ' ', desc)[:255], 'reference': ref[:80], 'amount': amt, 'balance': bal})
        prev = bal
    must(out['lines'], 'No transaction lines were found in the PDF – each line needs a date at the start and the balance at the end.')
    if out['closing'] is None:
        out['closing'] = out['lines'][-1]['balance']
    return out


def read_statement(content, fmt, file_name=''):
    low = (file_name or '').lower()
    if isinstance(content, bytes):
        if fmt == 'pdf' or content[:5] == b'%PDF-':
            data = parse_pdf(content)
            data['format'] = 'pdf'
            return data
        if fmt == 'xlsx' or low.endswith(('.xlsx', '.xlsm', '.xls')) or content[:2] == b'PK':
            data = parse_sheet(content, file_name if low.endswith(('.xlsx', '.xlsm', '.xls')) else 'statement.xlsx')
            data['format'] = 'xlsx'
            return data
        for enc in ('utf-8-sig', 'cp1256', 'latin-1'):
            try:
                content = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    fmt = fmt if fmt in ('csv', 'mt940', 'camt053') else ('camt053' if '<Document' in content[:400] or 'camt.053' in content[:600] else 'mt940' if ':20:' in content[:200] else 'csv')
    data = {'csv': parse_csv, 'mt940': parse_mt940, 'camt053': parse_camt053}[fmt](content)
    data['format'] = fmt
    return data


@transaction.atomic
def import_statement(journal, content, fmt='', file_name='', user=None):
    """a statement read from the bank's file and checked: the opening is the closing of the last statement, opening + lines = closing,
    lines already read before are left out; the bank rules and the matching suggestions are applied"""
    must(journal.kind in ('bank', 'cash') and journal.account_id, 'Choose a bank account (a bank journal with its GL account).')
    data = read_statement(content, fmt, file_name)
    rows = [x for x in data['lines'] if x.get('date') and x.get('amount')]
    must(rows, 'No statement lines were found in the file.')
    prev = BankStatement.objects.filter(journal=journal).order_by('-date', '-id').first()
    opening = data['opening']
    if opening is None:
        if rows[0].get('balance') is not None:
            opening = r2(rows[0]['balance'] - rows[0]['amount'])
        else:
            opening = prev.closing if prev else D0
    opening = r2(opening)
    seen = set(BankLine.objects.filter(statement__journal=journal).values_list('date', 'amount', 'reference', 'description'))
    new, skipped = [], 0
    for x in rows:
        k = (x['date'], r2(x['amount']), x['reference'], x['description'])
        if k in seen:
            skipped += 1
            continue
        new.append(x)
    must(new, f'Every line of the file was read before ({skipped} lines).')
    if prev and not skipped:
        must(r2(prev.closing) == opening, f'The statement starts at {opening:,.2f} but the last statement ({prev}) closed at {prev.closing:,.2f} – a statement is missing in between.')
    total = r2(sum((x['amount'] for x in new), D0))
    closing = data['closing']
    if closing is None:
        closing = rows[-1]['balance'] if rows[-1].get('balance') is not None else r2(opening + total)
    closing = r2(closing)
    if skipped:
        opening = r2(closing - total)
    must(r2(opening + total) == closing, f'The lines do not add up: opening {opening:,.2f} + lines {total:,.2f} = {r2(opening + total):,.2f}, '
                                         f'but the statement closes at {closing:,.2f}.')
    st = BankStatement.objects.create(journal=journal, number=(data.get('number') or file_name or '')[:30], date=data.get('date') or max(x['date'] for x in new),
                                      opening=opening, closing=closing, source=data['format'], file_name=(file_name or '')[:120])
    for x in new:
        BankLine.objects.create(statement=st, date=x['date'], description=x['description'], reference=x['reference'], amount=r2(x['amount']),
                                counterparty=(x.get('counterparty') or '')[:120])
    suggest(st)
    auto = auto_enter(st, user)
    return st, skipped, auto


# ------------------------------------------------------------------ suggestions, matching and entering lines
def _rule_for(bl):
    j = bl.statement.journal
    txt = f'{bl.description} {bl.reference} {bl.counterparty}'.lower()
    for r in BankRule.objects.filter(is_active=True).filter(Q(journal__isnull=True) | Q(journal=j)).order_by('seq', 'id'):
        if r.contains.lower() not in txt:
            continue
        if r.direction == 'in' and bl.amount < 0 or r.direction == 'out' and bl.amount > 0:
            continue
        a = abs(bl.amount)
        if r.amount_from is not None and a < r.amount_from or r.amount_to is not None and a > r.amount_to:
            continue
        return r
    return None


def _fcur(j):
    """v1.105.5 the currency of a bank account kept in a foreign currency ('' for the company currency): its statement is in that currency, so
    matching and the reconciliation use the lines' amounts in that currency"""
    c = (j.currency or '').upper()
    return c if c and c != S.base_currency() else ''


def _bamt(x, fc):
    """a book line's signed amount in the bank's currency (money in > 0)"""
    if fc:
        return r2(x.amount_currency) if (x.currency or '').upper() == fc else D0
    return r2(x.debit - x.credit)


def _side(x, bl, fc):
    v = _bamt(x, fc)
    return v if bl.amount > 0 else -v


def book_balance(journal, on, date_from=None):
    """the book balance of a bank account in its own currency"""
    fc = _fcur(journal)
    if not fc:
        return S.balance(journal.account, on, date_from)
    q = EntryLine.objects.filter(posted=True, account=journal.account, currency__iexact=fc, date__lte=on)
    if date_from:
        q = q.filter(date__gte=date_from)
    return r2(q.aggregate(s=Sum('amount_currency'))['s'] or D0)


def _open_book_lines(j, d0, d1):
    return EntryLine.objects.filter(posted=True, account=j.account, bank_line__isnull=True, date__gte=d0, date__lte=d1)


def _ref_text(ln):
    txt = f'{ln.entry.number} {ln.entry.reference} {ln.description} {ln.entry.narration}'
    if ln.entry.source == 'payment' and str(ln.entry.source_ref).isdigit():   # the receipt / payment number and its cheque
        p = Payment.objects.filter(pk=int(ln.entry.source_ref)).only('number', 'cheque_no', 'reference').first()
        if p:
            txt += f' {p.number} {p.cheque_no} {p.reference}'
    return txt.lower()


def _ref_hit(bl, ln):
    ref = (bl.reference or '').strip().lower()
    return bool(ref and len(ref) >= 3 and ref in _ref_text(ln))


def _score(bl, ln):
    s = 60
    days = abs((ln.date - bl.date).days)
    s += max(0, 15 - 2 * days)
    if _ref_hit(bl, ln):
        s += 25
    elif ln.partner_id and ln.partner and ln.partner.name and ln.partner.name.lower()[:12] in f'{bl.description} {bl.counterparty}'.lower():
        s += 15
    return min(100, s)


def suggest(stmt):
    """each line to sort gets a suggestion: one book line of the same amount (± 7 days), several book lines adding up to it, or a bank rule"""
    j = stmt.journal
    fc = _fcur(j)
    used = set()
    n = 0
    for bl in stmt.lines.filter(matched=False).order_by('date', 'id'):
        cand = list(_open_book_lines(j, bl.date - timedelta(days=7), bl.date + timedelta(days=7)).exclude(pk__in=used).select_related('entry', 'partner'))
        same = [x for x in cand if _side(x, bl, fc) == abs(bl.amount) and _side(x, bl, fc) > 0]
        sug, conf, rule = {}, 0, None
        if same:
            best = max(same, key=lambda x: (_score(bl, x), -abs((x.date - bl.date).days)))
            sug, conf = {'kind': 'match', 'lines': [best.pk]}, _score(bl, best)
            used.add(best.pk)
        else:
            side = [x for x in cand if _side(x, bl, fc) > 0]
            side = sorted(side, key=lambda x: abs((x.date - bl.date).days))[:12]
            hit = None
            for k in (2, 3, 4):
                for combo in combinations(side, k):
                    if r2(sum((_side(x, bl, fc) for x in combo), D0)) == abs(bl.amount):
                        hit = combo
                        break
                if hit:
                    break
            if hit:
                sug, conf = {'kind': 'match', 'lines': [x.pk for x in hit]}, 85 if any(_ref_hit(bl, x) for x in hit) else 70
                used.update(x.pk for x in hit)
            else:
                rule = _rule_for(bl)
                if rule:
                    sug, conf = {'kind': 'rule', 'account': rule.account.code, 'tax': rule.tax.code if rule.tax_id else ''}, 90
        bl.suggestion, bl.confidence, bl.rule = sug, conf, rule
        bl.save(update_fields=['suggestion', 'confidence', 'rule'])
        n += 1 if sug else 0
    return n


def _check_lock(j, on):
    if j.recon_locked and on <= j.recon_locked:
        must(False, f'{j} is reconciled up to {j.recon_locked:%d/%m/%Y} – nothing on or before that date changes (unlock the reconciliation first).')


@transaction.atomic
def match(bl, line_ids, user=None):
    """a statement line matched with one or more posted book lines of its bank account that add up to it"""
    must(not bl.matched, 'The line is already sorted.')
    j = bl.statement.journal
    _check_lock(j, bl.date)
    must(j.account_id, f'{j} has no GL account – set it on the journal first.')   # v1.106.10 fix: read "Choose posted lines of None."
    ls = list(EntryLine.objects.filter(pk__in=line_ids, posted=True, account=j.account))
    must(ls and len(ls) == len(set(line_ids)), f'Choose posted lines of {j.account}.')
    must(all(x.bank_line_id is None for x in ls), 'A book line is already matched with another statement line.')
    tot = r2(sum((_bamt(x, _fcur(j)) for x in ls), D0))
    must(tot == r2(bl.amount), f'The book lines add up to {tot:,.2f}, the statement line is {bl.amount:,.2f}.')
    for x in ls:
        x.bank_line = bl
        x.save(update_fields=['bank_line'])
    bl.matched = True
    bl.save(update_fields=['matched'])
    return bl


@transaction.atomic
def unmatch(bl, user=None):
    must(bl.matched, 'The line is not sorted.')
    _check_lock(bl.statement.journal, bl.date)
    EntryLine.objects.filter(bank_line=bl).update(bank_line=None)
    if bl.entry_id and bl.entry.status == 'posted':
        S.reverse_entry(bl.entry, bl.date, user, f'Statement line undone: {bl.description}'[:120])
    bl.matched, bl.entry = False, None
    bl.save(update_fields=['matched', 'entry'])
    return bl


def auto_match(stmt, minimum=70, user=None):
    """the suggestions of at least the confidence matched"""
    n = 0
    for bl in stmt.lines.filter(matched=False, confidence__gte=minimum):
        sg = bl.suggestion or {}
        if sg.get('kind') == 'match':
            try:
                match(bl, sg['lines'], user)
                n += 1
            except S.LedgerError:
                continue
    return n


def auto_enter(stmt, user=None):
    """lines of a rule with "enter in ZEO on import" are entered with the rule's account and VAT"""
    n = 0
    for bl in stmt.lines.filter(matched=False, rule__auto_post=True).select_related('rule'):
        if (bl.suggestion or {}).get('kind') != 'rule':
            continue
        r = bl.rule
        enter_line(bl, 'account', user, account=r.account, tax=r.tax, dims=r.dims or {})
        n += 1
    return n


def _vat_lines(amount_incl, tax, sale, desc, dims):
    """(net line amount, [VAT line]) – the amount includes the VAT of the tax code"""
    if not tax or not tax.rate:
        return r2(amount_incl), [], None
    net = r2(amount_incl * 100 / (100 + tax.rate))
    vat = r2(amount_incl - net)
    acc = tax.account or S.account('vat_out' if sale else 'vat_in')
    box = (S.EMIRATE_BOX.get(S.settings().emirate, '1b') if tax.treatment == 'SR' else '') if sale else ('9' if tax.treatment == 'SR' else '')
    return net, [{'account': acc, 'vat': vat, 'tax': tax, 'vat_box': box, 'description': f'VAT {tax.rate:g} % – {desc}'[:255], 'dims': dims}], box


@transaction.atomic
def enter_line(bl, how, user=None, *, account=None, tax=None, dims=None, to_journal=None, partner=None, description=''):
    """the statement line entered in ZEO and matched: 'account' (an expense, income, charge, interest, owner drawing – VAT included in the
    amount), 'transfer' (to / from another bank or cash account), 'receipt' (a customer pays – allocated to the oldest invoices),
    'payment' (a supplier is paid – allocated to the oldest bills)"""
    must(not bl.matched, 'The line is already sorted.')
    j = bl.statement.journal
    _check_lock(j, bl.date)
    amt = abs(bl.amount)
    inflow = bl.amount > 0
    desc = (description or bl.description or bl.reference or 'Bank')[:255]
    dims = dims or {}
    if how == 'account':
        must(account is not None, 'Choose the account.', 'account')
        must(not account.is_heading and account.control not in ('receivable', 'payable'),
             f'{account} is not for this – customers and suppliers are entered as a receipt or a payment.')
        net, vls, box = _vat_lines(amt, tax, inflow, desc, dims)
        fc = _fcur(j)
        rate = S.fx(fc, bl.date) if fc else Decimal(1)   # v1.105.5 a bank in a foreign currency: the line's amount is in that currency
        net_b = r2(net * rate)
        vat_b = [r2(v['vat'] * rate) for v in vls]
        amt_b = r2(net_b + sum(vat_b, D0))
        cur_kw = (lambda a_: {'currency': fc, 'amount_currency': a_}) if fc else (lambda a_: {})
        ls = [{'account': j.account, 'debit': amt_b if inflow else D0, 'credit': D0 if inflow else amt_b, 'description': desc, **cur_kw(amt if inflow else -amt)},
              {'account': account, 'debit': D0 if inflow else net_b, 'credit': net_b if inflow else D0, 'description': desc, 'dims': dims,
               'tax': tax if vls else None, 'tax_base': net_b if vls else None, 'vat_box': box or '', **cur_kw(-net if inflow else net)}]
        for v, vb in zip(vls, vat_b):
            ls.append({'account': v['account'], 'debit': D0 if inflow else vb, 'credit': vb if inflow else D0, 'description': v['description'],
                       'tax': v['tax'], 'vat_box': v['vat_box'], 'currency': ''})
        e = S.make_entry(j, bl.date, ls, narration=desc, reference=bl.reference, source='bank', source_ref=bl.pk, user=user,
                         currency=fc, rate=rate if fc else None)
        bline = e.lines.get(account=j.account)
    elif how == 'transfer':
        must(to_journal is not None and to_journal.pk != j.pk and to_journal.account_id, 'Choose the other bank or cash account.', 'to_journal')
        amount_, to_amount_ = amt, None
        bc = S.base_currency()
        jc, oc = (j.currency or bc).upper(), (to_journal.currency or bc).upper()
        if inflow and jc != oc:   # v1.105.4 money in from a bank in another currency: what this bank received, the other bank's amount at the day's rates
            amount_, to_amount_ = S.r2(Decimal(amt) * S.fx(jc, bl.date) / S.fx(oc, bl.date)), amt
        p = Payment.objects.create(kind='transfer', date=bl.date, journal=j if not inflow else to_journal, to_journal=to_journal if not inflow else j,
                                   method='transfer', amount=amount_, to_amount=to_amount_, reference=(bl.reference or desc)[:80], created_by=user)
        S.post_payment(p, user)
        e = p.entry
        bline = e.lines.get(account=j.account)
    elif how in ('receipt', 'payment'):
        must(partner is not None, 'Choose the customer or supplier.', 'partner')
        must((how == 'receipt') == inflow, 'Money in is a receipt from a customer; money out is a payment to a supplier.')
        p = Payment.objects.create(kind=how, partner=partner, date=bl.date, journal=j, method='transfer', amount=amt, reference=(bl.reference or desc)[:80],
                                   created_by=user)
        S.auto_allocate(p)
        S.post_payment(p, user)
        e = p.entry
        bline = e.lines.get(account=j.account)
    else:
        must(False, 'Choose how to enter the line.')
    bline.bank_line = bl
    bline.save(update_fields=['bank_line'])
    bl.matched, bl.entry = True, e
    bl.save(update_fields=['matched', 'entry'])
    return e


# ------------------------------------------------------------------ reconciliation at any date
def bank_balance(journal, on):
    """the balance on the bank's statements at a date: the first statement's opening + every statement line up to the date"""
    first = BankStatement.objects.filter(journal=journal).order_by('date', 'id').first()
    if first is None:
        return None, None
    start = BankLine.objects.filter(statement=first).order_by('date').values_list('date', flat=True).first() or first.date
    tot = BankLine.objects.filter(statement__journal=journal, date__lte=on).aggregate(s=Sum('amount'))['s'] or D0
    return r2(first.opening + tot), start


def reconcile_at(journal, on):
    """book balance − receipts not yet on the bank + payments not yet on the bank + statement lines not yet in the books = bank balance;
    the difference must be 0"""
    bank, start = bank_balance(journal, on)
    fc = _fcur(journal)
    book = book_balance(journal, on)
    if bank is None:
        return {'book': book, 'bank': None, 'difference': None, 'start': None, 'outstanding': [], 'unentered': []}
    out = EntryLine.objects.filter(posted=True, account=journal.account, date__gte=start, date__lte=on).filter(
        Q(bank_line__isnull=True) | Q(bank_line__date__gt=on)).select_related('entry')
    unent = BankLine.objects.filter(statement__journal=journal, date__lte=on).filter(
        Q(matched=False) | Q(matched_lines__date__gt=on)).distinct()
    if fc:   # v1.105.5 a bank in a foreign currency: its amounts in that currency (the statement's)
        out = out.filter(currency__iexact=fc)
        o_in = r2(out.filter(amount_currency__gt=0).aggregate(s=Sum('amount_currency'))['s'] or D0)
        o_out = r2(-(out.filter(amount_currency__lt=0).aggregate(s=Sum('amount_currency'))['s'] or D0))
    else:
        o_in = r2(out.aggregate(s=Sum('debit'))['s'] or D0)
        o_out = r2(out.aggregate(s=Sum('credit'))['s'] or D0)
    u = r2(unent.aggregate(s=Sum('amount'))['s'] or D0)
    # the book balance before the first statement line is the bank's opening (the opening balance of the account)
    before = book_balance(journal, start - timedelta(days=1))
    first = BankStatement.objects.filter(journal=journal).order_by('date', 'id').first()
    opening_gap = r2(before - first.opening)
    adjusted = r2(book - o_in + o_out + u - opening_gap)
    return {'book': book, 'bank': bank, 'currency': fc or S.base_currency(), 'outstanding_in': o_in, 'outstanding_out': o_out, 'unentered': u, 'opening_gap': opening_gap,
            'adjusted': adjusted, 'difference': r2(bank - adjusted), 'start': start, 'outstanding_lines': list(out[:300]), 'unentered_lines': list(unent[:300])}


@transaction.atomic
def finish_statement(stmt, user=None):
    """every line sorted and the difference 0 at the statement date: the statement is reconciled and the bank account locked up to its date"""
    must(stmt.status == 'open', 'The statement is already reconciled.')
    left = stmt.lines.filter(matched=False).count()
    must(not left, f'{left} line(s) still to sort – match them or enter them in ZEO.')
    rec = reconcile_at(stmt.journal, stmt.date)
    must(rec['difference'] == 0, f'The reconciliation at {stmt.date:%d/%m/%Y} has a difference of {rec["difference"]:,.2f} – it must be 0.')
    stmt.status = 'done'
    stmt.save(update_fields=['status'])
    j = stmt.journal
    if not j.recon_locked or j.recon_locked < stmt.date:
        j.recon_locked = stmt.date
        j.save(update_fields=['recon_locked'])
    return stmt


def check_entry_lock(e):
    """called when an entry posts: nothing dated on or before a bank account's reconciled date goes to its account"""
    accs = {ln.account_id for ln in e.lines.all()}
    for j in Journal.objects.filter(account_id__in=accs, recon_locked__isnull=False):
        if e.date <= j.recon_locked:
            must(False, f'{j} is reconciled up to {j.recon_locked:%d/%m/%Y} – date the entry after it, or unlock the reconciliation (finance manager).')


# ------------------------------------------------------------------ cheques
def cheque_book_for(j):
    return ChequeBook.objects.filter(journal=j, status='active').order_by('first_no').first()


def used_numbers(book):
    return set(Payment.objects.filter(cheque_book=book).exclude(status='draft').values_list('cheque_no', flat=True))


def assign_cheque(p):
    """a cheque paid from a bank account with a cheque book takes the next number (or the number typed, if it is in the book and free)"""
    if p.kind != 'payment' or p.method != 'cheque':
        return
    book = p.cheque_book or cheque_book_for(p.journal)
    if book is None:
        return
    used = used_numbers(book) | {str(x) for x in (book.voided or [])}
    if p.cheque_no:
        try:
            n = int(re.sub(r'\D', '', p.cheque_no))
        except ValueError:
            n = -1
        must(book.first_no <= n <= book.last_no, f'Cheque {p.cheque_no} is not in the cheque book {book}.', 'cheque_no')
        must(str(n).zfill(book.digits) not in used, f'Cheque {p.cheque_no} is already used or cancelled.', 'cheque_no')
    else:
        n = book.next_no or book.first_no
        while str(n).zfill(book.digits) in used and n <= book.last_no:
            n += 1
        must(n <= book.last_no, f'The cheque book {book} is finished – add the next one.')
    p.cheque_no = str(n).zfill(book.digits)
    p.cheque_book = book
    if not p.cheque_date:
        p.cheque_date = p.date
    p.cheque_bank = p.cheque_bank or (str(p.journal.bank) if p.journal.bank_id else '')
    nxt = n + 1
    if not book.next_no or nxt > book.next_no:
        book.next_no = nxt
    if nxt > book.last_no:
        book.status = 'done'
    book.save(update_fields=['next_no', 'status'])


def void_cheque(book, number, reason=''):
    digits = re.sub(r'\D', '', str(number or ''))
    S.must(digits, 'Enter the cheque number to cancel (its digits).', 'number')   # v1.106.9 letters only: a message, not a server error
    n = str(int(digits)).zfill(book.digits)
    must(book.first_no <= int(n) <= book.last_no, f'{number} is not in this cheque book.')
    must(n not in used_numbers(book), f'Cheque {n} is used by a payment – reverse the payment instead.')
    v = list(book.voided or [])
    must(n not in v, f'Cheque {n} is already cancelled.')
    v.append(n)
    book.voided = v
    book.save(update_fields=['voided'])
    return n


def words(amount, lang):
    from PayrollPlus.services import amount_words
    return amount_words(amount, lang)


def cheque_text(p):
    amt = r2(p.amount)
    return {'date': (p.cheque_date or p.date).strftime('%d/%m/%Y'), 'payee': str(p.partner) if p.partner_id else (p.reference or ''),
            'amount': f'{amt:,.2f}', 'words_en': words(amt, 'en'), 'words_ar': words(amt, 'ar')}


UAE_POS = {'date': (150, 12), 'payee': (22, 30), 'words': (22, 40), 'words2': (22, 48), 'amount': (150, 47), 'crossing': (6, 8)}


def cheque_pdf(p):
    """the cheque printed on the bank's leaf (203 × 89 mm): date, payee, amount in words (English and / or Arabic) and in figures;
    "A/C Payee Only" crossing"""
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas
    from ZeoCRM.pdf import _font, _sh
    must(p.method == 'cheque' and p.kind == 'payment', 'Only a cheque payment is printed as a cheque.')
    must(p.status in ('posted', 'pdc', 'cleared'), 'Post the payment first – the cheque number is given when it posts.')
    book = p.cheque_book
    pos = dict(UAE_POS)
    if book and book.layout == 'custom':
        pos.update({k: tuple(v) for k, v in (book.positions or {}).items() if isinstance(v, (list, tuple)) and len(v) == 2})
    lang = book.words_lang if book else 'en'
    t = cheque_text(p)
    reg, bold = _font()
    buf = io.BytesIO()
    w, h = 203 * mm, 89 * mm
    c = canvas.Canvas(buf, pagesize=(w, h))

    def put(key, text, size=10, f=reg, right=False):
        x, y = pos[key]
        c.setFont(f, size)
        if right:
            c.drawRightString(x * mm + 40 * mm, h - y * mm, text)
        else:
            c.drawString(x * mm, h - y * mm, text)
    put('crossing', 'A/C Payee Only', 8, bold)
    put('date', t['date'], 11, bold)
    put('payee', t['payee'][:70], 11, bold)
    if lang in ('en', 'en_ar'):
        put('words', (t['words_en'] + ' only')[:95], 9)
    if lang in ('ar', 'en_ar'):
        put('words2' if lang == 'en_ar' else 'words', _sh(t['words_ar'] + ' فقط')[:95], 9)
    put('amount', f'**{t["amount"]}**', 11, bold)
    c.showPage()
    c.save()
    p.printed_at = p.printed_at or timezone.now()
    p.save(update_fields=['printed_at'])
    return buf.getvalue()


# ------------------------------------------------------------------ dual release by signatories
def release_needed(p):
    st = S.settings()
    if not st.dual_release_above or p.kind == 'receipt':
        return False
    base = r2(p.amount * (p.rate or S.fx((p.currency or p.journal.currency or '').upper(), p.date)))
    return base > st.dual_release_above


def approve_payment(p, user):
    """a signatory of the bank account releases the payment (within the signatory's limit, never the maker, each signatory once;
    with groups A and B on the account, one of each)"""
    must(p.status == 'draft', 'Only a draft payment is released.')
    sig = Signatory.objects.filter(journal=p.journal, user=user, is_active=True).first()
    must(sig is not None, f'You are not a signatory of {p.journal}.')
    must(sig.limit is None or p.amount <= sig.limit, f'The payment ({p.amount:,.2f}) is above your signing limit ({(sig.limit or 0):,.2f}).')
    must(p.created_by_id != user.pk, 'The person who made the payment cannot release it.')
    ap = list(p.approvals or [])
    must(all(a.get('user') != user.pk for a in ap), 'You have already released this payment.')
    groups = set(Signatory.objects.filter(journal=p.journal, is_active=True).values_list('group', flat=True))
    if len(groups) > 1 and ap:
        must(any(a.get('group') != sig.group for a in ap), f'The second signature comes from the other group (not group {sig.group}).')
    name = (user.get_full_name() if hasattr(user, 'get_full_name') else '') or getattr(user, 'email', '') or str(user)
    ap.append({'user': user.pk, 'name': name, 'group': sig.group, 'at': timezone.now().isoformat(timespec='minutes')})
    p.approvals = ap
    p.save(update_fields=['approvals'])
    return len(ap)


def check_release(p):
    if release_needed(p):
        n = len(p.approvals or [])
        must(n >= 2, f'Payments above {S.settings().dual_release_above:,.2f} are released by two signatories of {p.journal} before posting '
                     f'({n} of 2 so far).')


# ------------------------------------------------------------------ PDC deposit slips, returned cheques and replacements
@transaction.atomic
def fill_slip(slip, upto=None):
    must(slip.status == 'draft', 'Only a draft slip is changed.')
    upto = upto or slip.date
    qs = Payment.objects.filter(kind='receipt', status='pdc', deposit__isnull=True, journal=slip.journal, cheque_date__lte=upto)
    n = qs.update(deposit=slip)
    slip.total = r2(Payment.objects.filter(deposit=slip).aggregate(s=Sum('amount'))['s'] or D0)
    if not slip.number:
        slip.number = S.next_number('DEP', on=getattr(slip, 'date', None))
    slip.save(update_fields=['total', 'number'])
    return n


def deposit_slip(slip):
    must(slip.status == 'draft', 'The slip is already deposited.')
    must(slip.payments.exists(), 'Add the cheques first.')
    slip.status = 'deposited'
    slip.save(update_fields=['status'])
    return slip


@transaction.atomic
def clear_slip(slip, on=None, user=None):
    must(slip.status == 'deposited', 'Deposit the slip first.')
    n = 0
    for p in slip.payments.filter(status='pdc'):
        S.clear_pdc(p, on or max(slip.date, p.cheque_date or slip.date), user)
        n += 1
    slip.status = 'cleared'
    slip.save(update_fields=['status'])
    return n


@transaction.atomic
def bounce_with_charges(p, on=None, user=None, charges=D0, recharge=False, note=''):
    """the cheque returned (the payment reversed, the invoices open again); the bank's charges booked, and charged on to the customer when chosen"""
    S.bounce(p, on, user)
    on = on or timezone.localdate()
    charges = r2(Decimal(str(charges or 0)))
    if charges:
        fc = _fcur(p.journal)   # v1.105.5 a bank in a foreign currency charges in its currency: converted at the day's rate, the amount in currency kept
        rate = S.fx(fc, on) if fc else None
        ch_b = r2(charges * rate) if fc else charges
        ls = [{'account': charges_account(), 'debit': ch_b, 'description': f'Returned cheque {p.cheque_no} – bank charges', 'currency': ''},
              {'account': p.journal.account, 'credit': ch_b, 'description': f'Returned cheque {p.cheque_no} – bank charges',
               **({'currency': fc, 'amount_currency': -charges} if fc else {})}]
        S.make_entry(p.journal, on, ls, narration=f'Returned cheque {p.cheque_no} ({p.number}) – charges' + (f': {note}' if note else ''),
                     reference=p.cheque_no, source='payment', source_ref=p.pk, partner=p.partner, user=user, currency=fc, rate=rate)
        p.bounce_charges = charges
        p.save(update_fields=['bounce_charges'])
        if recharge and p.kind == 'receipt':   # charged on as an invoice of the customer – an open item like any other
            from .models import Document, DocumentLine
            inv = Document.objects.create(kind='invoice', partner=p.partner, date=on, due_date=on, reference=f'Returned cheque {p.cheque_no}'[:60],
                                          emirate=S.settings().emirate, branch=p.branch, created_by=user, currency=fc, rate=rate)
            DocumentLine.objects.create(doc=inv, description=f'Charges of the returned cheque {p.cheque_no}', account=other_income(), qty=1, price=charges, tax=None)
            S.calc_doc(inv)
            S.post_doc(inv, user)
    return p


@transaction.atomic
def replace_cheque(p, cheque_no, cheque_date, user=None):
    """a new cheque for a returned one: a draft receipt for the same customer and the same invoices"""
    must(p.status == 'bounced', 'Only a returned cheque is replaced.')
    must(not p.replaced_by_id, f'The cheque is already replaced by {p.replaced_by}.')
    n = Payment.objects.create(kind=p.kind, partner=p.partner, date=timezone.localdate(), journal=p.journal, method='cheque', amount=p.amount,
                               currency=p.currency, cheque_no=cheque_no, cheque_date=cheque_date, cheque_bank=p.cheque_bank,
                               reference=f'Replaces {p.cheque_no}', branch=p.branch, created_by=user)
    from .models import Allocation
    for a in p.allocations.select_related('doc'):
        if a.doc.balance > 0:
            Allocation.objects.create(payment=n, doc=a.doc, amount=min(a.amount, a.doc.balance))
    p.replaced_by = n
    p.save(update_fields=['replaced_by'])
    return n


# ------------------------------------------------------------------ petty cash and cash counts
def topup_amount(j, on=None):
    on = on or timezone.localdate()
    must(j.float_amount and j.float_amount > 0, f'{j} has no petty cash float – enter it on the cash account.')
    return r2(max(D0, j.float_amount - S.balance(j.account, on)))


def request_topup(j, from_journal, user=None, on=None):
    on = on or timezone.localdate()
    amt = topup_amount(j, on)
    must(amt > 0, f'{j} is at its float ({j.float_amount:,.2f}) – nothing to top up.')
    return PettyTopUp.objects.create(journal=j, from_journal=from_journal, date=on, amount=amt, requested_by=user, number=S.next_number('PTU', on=on))


def approve_topup(t, user):
    must(t.status == 'draft', 'Only a request is approved.')
    must(t.requested_by_id != getattr(user, 'pk', None), 'The person who asked for the top-up cannot approve it.')
    t.status, t.approved_by = 'approved', user
    t.save(update_fields=['status', 'approved_by'])
    return t


@transaction.atomic
def pay_topup(t, user=None):
    must(t.status == 'approved', 'Approve the top-up first.')
    p = Payment.objects.create(kind='transfer', date=t.date, journal=t.from_journal, to_journal=t.journal, method='cash' if t.from_journal.kind == 'cash' else 'transfer',
                               amount=t.amount, reference=t.number, created_by=user)
    S.post_payment(p, user)
    t.payment, t.status = p, 'paid'
    t.save(update_fields=['payment', 'status'])
    return t


def count_total(counts):
    tot = D0
    for x in counts or []:
        tot += Decimal(str(x.get('denomination') or 0)) * Decimal(str(x.get('qty') or 0))
    return r2(tot)


def refresh_count(cc):
    cc.counted = count_total(cc.counts)
    cc.book = S.balance(cc.journal.account, cc.date)
    cc.difference = r2(cc.counted - cc.book)
    return cc


@transaction.atomic
def finish_count(cc, user=None):
    """the count saved; a difference to the book is posted to cash over and short"""
    must(cc.status == 'draft', 'The count is already done.')
    # v1.106.13 (QA 13) counts finished out of date order: the 30/11 count was put right against a book that the 26/11 count changed
    # afterwards, the two corrections added up and Cash in hand went below zero. Counts of a journal are finished in date order
    later = cc.__class__.objects.filter(journal_id=cc.journal_id, status='done', date__gt=cc.date).order_by('-date').first()
    must(later is None, f'The count of {later.date:%d/%m/%Y} is done already – counts of {cc.journal} are finished in date order: '
                        f'date this count on or after {later.date:%d/%m/%Y}.' if later else '')
    refresh_count(cc)
    if cc.difference:
        d = cc.difference
        a = cash_short_account()
        ls = [{'account': cc.journal.account, 'debit': d if d > 0 else D0, 'credit': -d if d < 0 else D0, 'description': 'Cash count difference'},
              {'account': a, 'debit': -d if d < 0 else D0, 'credit': d if d > 0 else D0, 'description': 'Cash count difference'}]
        cc.entry = S.make_entry(cc.journal, cc.date, ls, narration=f'Cash count {cc.journal.code} {cc.date:%d/%m/%Y}: counted {cc.counted:,.2f}, book {cc.book:,.2f}',
                                source='bank', user=user)
    cc.status, cc.counted_by = 'done', user
    cc.save()
    return cc


# ------------------------------------------------------------------ card and gateway settlements
@transaction.atomic
def post_settlement(g, user=None):
    """the gateway pays the card sales net of its fees: Dr bank (net), Dr fees, Dr VAT on the fees / Cr the card clearing account (gross)"""
    must(g.status == 'draft', 'Only a draft is posted.')
    must(g.journal.account_id and g.bank.account_id, 'Both accounts need their GL account.')
    g.net = r2(g.gross - g.fees - g.vat)
    must(g.net > 0, 'The fees are more than the sales.')
    fee_acc = g.journal.fee_account or charges_account()
    ls = [{'account': g.bank.account, 'debit': g.net, 'description': f'Settlement {g.reference}'},
          {'account': fee_acc, 'debit': g.fees, 'description': f'Card / gateway fees {g.reference}', 'tax_base': g.fees if g.vat else None, 'vat_box': '9' if g.vat else ''},
          {'account': g.journal.account, 'credit': g.gross, 'description': f'Card sales settled {g.reference}'}]
    if g.vat:
        ls.append({'account': S.account('vat_in'), 'debit': g.vat, 'description': f'VAT on the fees {g.reference}', 'vat_box': '9'})
    g.number = g.number or S.next_number('STL', on=getattr(g, 'date', None))
    g.entry = S.make_entry(g.bank, g.date, ls, narration=f'Card / gateway settlement {g.number}', reference=g.reference, source='bank', user=user)
    g.status = 'posted'
    g.save()
    return g


# ------------------------------------------------------------------ IBAN changes
def request_iban(j, new, reason, user=None):
    new = clean_iban(new)
    pb = iban_problem(new)
    must(not pb, pb, 'new_iban')
    must(new != clean_iban(j.iban), 'This is the IBAN already on the account.')
    must(not IbanChange.objects.filter(journal=j, status='waiting').exists(), 'A change of this IBAN is already waiting for approval.')
    return IbanChange.objects.create(journal=j, old_iban=j.iban, new_iban=new, reason=reason[:255], requested_by=user)


@transaction.atomic
def decide_iban(ch, user, approve=True):
    must(ch.status == 'waiting', 'Already decided.')
    must(ch.requested_by_id != getattr(user, 'pk', None), 'The person who asked for the change cannot approve it.')
    ch.status, ch.decided_by, ch.decided_at = ('approved' if approve else 'rejected'), user, timezone.now()
    ch.save()
    if approve:
        j = ch.journal
        j.iban = ch.new_iban
        j.save(update_fields=['iban'])
    return ch


# ------------------------------------------------------------------ position and alerts
def position(on):
    """every bank and cash account: book balance, overdraft, available, cheques received and issued due within 7 days"""
    rows = []
    soon = on + timedelta(days=7)
    for j in Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True).exclude(account__isnull=True).select_related('account', 'bank'):
        b = S.balance(j.account, on)
        pin = r2(Payment.objects.filter(journal=j, kind='receipt', status='pdc', cheque_date__gt=on, cheque_date__lte=soon).aggregate(s=Sum('amount'))['s'] or D0)
        pout = r2(Payment.objects.filter(journal=j, kind='payment', status='pdc', cheque_date__gt=on, cheque_date__lte=soon).aggregate(s=Sum('amount'))['s'] or D0)
        rows.append({'journal': j, 'balance': b, 'overdraft': r2(j.overdraft_limit or 0), 'available': r2(b + (j.overdraft_limit or 0)), 'pdc_in': pin,
                     'pdc_out': pout, 'after': r2(b + pin - pout)})
    return rows


def pdcs_due(days=None, on=None):
    on = on or timezone.localdate()
    days = S.settings().pdc_alert_days if days is None else days
    return Payment.objects.filter(status='pdc', cheque_date__lte=on + timedelta(days=days)).select_related('partner', 'journal').order_by('cheque_date')


# ------------------------------------------------------------------ the voucher printed in English and Arabic
def voucher_pdf(p):
    """receipt or payment voucher, bilingual: the company, the voucher number and date, received from / paid to, the amount in figures and in
    words (English and Arabic), the method and cheque, what it settles (invoices or general-ledger lines), the signatures"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from ZeoCRM.pdf import _company, _font, _sh
    must(p.status != 'draft', 'Post the voucher first.')
    reg, bold = _font()

    def P(t, size=9.5, b=False, align=0):
        return Paragraph(_sh(str(t if t is not None else '')).replace('\n', '<br/>'), ParagraphStyle('x', fontName=bold if b else reg, fontSize=size,
                                                                                                   leading=size * 1.35, alignment=align))
    sale = p.kind == 'receipt'
    title = ('Receipt voucher', 'سند قبض') if sale else (('Payment voucher', 'سند صرف') if p.kind == 'payment' else ('Transfer voucher', 'سند تحويل'))
    co = _company()
    cname = getattr(co, 'name', '') or getattr(co, 'company_name', '') or ''
    cur = (p.currency or p.journal.currency or S.base_currency()).upper()
    party = str(p.partner) if p.partner_id else (str(p.to_journal) if p.kind == 'transfer' else (p.reference or ''))
    rows = [[P('Voucher no.', b=True), P(p.number), P(p.number, align=2), P('رقم السند', b=True, align=2)],
            [P('Date', b=True), P(p.date.strftime('%d/%m/%Y')), P(p.date.strftime('%d/%m/%Y'), align=2), P('التاريخ', b=True, align=2)],
            [P('Received from' if sale else 'Paid to', b=True), P(party), P(party, align=2), P('استلمنا من' if sale else 'صرفنا إلى', b=True, align=2)],
            [P('Amount', b=True), P(f'{cur} {p.amount:,.2f}', b=True), P(f'{p.amount:,.2f} {cur}', b=True, align=2), P('المبلغ', b=True, align=2)],
            [P('Amount in words', b=True), P(words(p.amount, 'en') + ' only'), P(words(p.amount, 'ar') + ' فقط', align=2), P('المبلغ كتابة', b=True, align=2)],
            [P('Method', b=True), P(p.get_method_display() + (f' – cheque {p.cheque_no} dated {p.cheque_date:%d/%m/%Y} {p.cheque_bank}' if p.cheque_no and p.cheque_date else '')),
             P(f'{p.journal}', align=2), P('الطريقة / الحساب', b=True, align=2)]]
    t1 = Table(rows, colWidths=[34 * mm, 58 * mm, 58 * mm, 30 * mm])
    t1.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b8c2cc')), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                            ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#eef2f6')), ('BACKGROUND', (3, 0), (3, -1), colors.HexColor('#eef2f6'))]))
    det = [[P('For / عن', b=True), P('Amount / المبلغ', b=True, align=2)]]
    for a in p.allocations.select_related('doc'):
        det.append([P(f'{a.doc.number} ({a.doc.date:%d/%m/%Y})'), P(f'{a.amount:,.2f}', align=2)])
    for x in p.gl_lines.select_related('account'):
        det.append([P(f'{x.account} – {x.description}'), P(f'{(x.amount + x.vat):,.2f}', align=2)])
    if p.unallocated:
        det.append([P('On account / تحت الحساب'), P(f'{p.unallocated:,.2f}', align=2)])
    story = [P(cname, 13, True), Spacer(1, 2 * mm), P(f'{title[0]}  ·  {title[1]}', 15, True, 1), Spacer(1, 5 * mm), t1, Spacer(1, 5 * mm)]
    if len(det) > 1:
        t2 = Table(det, colWidths=[140 * mm, 40 * mm])
        t2.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b8c2cc')), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#eef2f6'))]))
        story += [t2, Spacer(1, 12 * mm)]
    sig = Table([[P('Prepared by / أعده'), P('Approved by / اعتمده'), P('Received by / المستلم')], [P(' '), P(' '), P(' ')]],
                colWidths=[60 * mm, 60 * mm, 60 * mm], rowHeights=[8 * mm, 16 * mm])
    sig.setStyle(TableStyle([('LINEBELOW', (0, 1), (-1, 1), 0.6, colors.black)]))
    story.append(sig)
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm, title=f'{title[0]} {p.number}').build(story)
    return buf.getvalue()
