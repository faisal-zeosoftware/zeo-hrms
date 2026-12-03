"""Ask ZEO 1.72.0 (A6) – privacy: what is never sent to the AI, applied to EVERY result before it leaves the server.

* Never sent: IBAN and account numbers, passport, Emirates ID, visa / UID, labour card and Person ID numbers, passwords, keys,
  tokens and secrets (the value is replaced by "[hidden]").
* Salary amounts (company switch "Keep salaries from the AI", on by default): every money value of a salary / pay / cost column
  is replaced by a token ⟦V1⟧, ⟦V2⟧ … The AI writes its answer with the tokens; the server puts the real amounts back into the
  answer the user sees. Totals and groups are added up on the server before the tokens are made, so the AI can still say
  "the total is ⟦V7⟧" without ever seeing a salary.
* Masked names (switch "Mask employee names"): employee names become ⟦N1⟧ … and are put back the same way.
"""
import re
from decimal import Decimal

SECRET_KEY_RX = re.compile(r'(password|passwd|secret|token|api[_ ]?key|otp|hash|salt|private|credential|pin\b)', re.I)
# v1.106.9 (Ask ZEO check): a bare "account" is the ledger account of the accounting reports (its name and code) – it was always hidden, so
# the AI could not name an account; an account NUMBER is still hidden (key / label "account no", or a value that is a long number – ACCOUNT_NO_RX)
ID_KEY_RX = re.compile(r'(iban|account[_ ]?(no|number)|passport|emirates|\beid\b|visa|\buid\b|labour|labor|person[_ ]?id|mol[_ ]?id|routing|card[_ ]?no|national[_ ]?id)', re.I)
ACCOUNT_RX = re.compile(r'\baccount\b', re.I)
ACCOUNT_NO_RX = re.compile(r'^\s*[\d][\d \-]{7,}\s*$')
MONEY_KEY_RX = re.compile(r'(salary|basic|gross|net|pay\b|paid|amount|allowance|deduction|cost|wage|gratuity|liability|total|loan|advance|commission|bonus|'
                          r'arrears|housing|transport|earning|addition|encash|settlement|value|outstanding|repaid|instalment|installment|accrual|provision|rate|'
                          r'pension|gpssa|insurance|iloe|contribution|premium|overtime|reimburse|expense|penalt|incentive)', re.I)
IBAN_RX = re.compile(r'\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?\b')
EID_RX = re.compile(r'\b784[- ]?\d{4}[- ]?\d{7}[- ]?\d\b')
PASSPORT_RX = re.compile(r'\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{7,9}\b')
TOKEN_RX = re.compile(r'⟦([VN])(\d+)⟧')
# v1.106.9 (Ask ZEO check)
PASSPORT_CTX_RX = re.compile(r'(passport(?:\s*(?:no\.?|number|#))?\s*[:\-]?\s*)([A-Z0-9]{6,12})\b', re.I)
COUNT_RX = re.compile(r'\b(count|days?|hours?|hrs|rows|percent|pct|headcount|employees|number|qty|quantity|years?|level|ids?|codes?|age|units?)\b|%', re.I)
CURRENCY_RX = re.compile(r'\((AED|SAR|QAR|OMR|KWD|BHD|INR|USD|EUR|GBP|₹|\$)\)|\bAED\b|\bdirhams?\b', re.I)
SALARY_TITLE_RX = re.compile(r'payslip|pay slip|payroll|salar|\bwps\b|gratuity|settlement|\bloans?\b|leave liabilit|encashment|compensation|increment|'
                             r'\bwages?\b|\bbonus\b|\bcommission|\bpay\b', re.I)
# v1.106.10 check: a row of the books about salaries (1.106.10 books each payslip's salary payment: "Salaries 2026-11", the employee as
# partner) – its amounts are salaries too; narrower than SALARY_TITLE_RX so a bank loan or a settlement discount keeps its figures
SALARY_ROW_RX = re.compile(r'payslip|pay slip|payroll|salar|\bwps\b|gratuity|\bwages?\b|end of service|final settlement|leave salary', re.I)
CTX_MONEY_RX = re.compile(r'payslip|salar|\bloans?\b|settlement|gratuity|\bwages?\b|compensation|advance', re.I)
MONEY_IN_TEXT_RX = re.compile(r'(?<![\w/.\-])-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?(?![\w/])|(?<![\w/.\-])-?\d+\.\d{2}(?![\w/.])')
PAY_CODES = {'view_payslip', 'view_payrollrun', 'view_employeesalarystructure', 'view_salaryrevisionhistory', 'view_leaveencashment', 'view_loan',
             'view_loanapplication', 'view_finalsettlement', 'view_exitsettlement'}


def _money_word(key, ctx=''):
    """A money field: its key / label names money, or it sits in a pay record (a loan's balance, a payslip's lines) – never counts and days."""
    if COUNT_RX.search(key or '') or re.search(r'(count|days|hours|rows|percent|pct|%|headcount|employees|number)', key or '', re.I):
        return False
    return bool(MONEY_KEY_RX.search(key or '') or (ctx and CTX_MONEY_RX.search(ctx)))


_SALARY_REPORTS = {}


def salary_report(key):
    """A report of the report centre that shows pay (its rights are payroll rights): every amount in it is a salary."""
    if not key or not isinstance(key, str):
        return False
    if key not in _SALARY_REPORTS:
        try:
            from DashboardManagement.reports import REPORTS
            v = REPORTS.get(key)
            _SALARY_REPORTS[key] = bool(v and set(v[5] or ()) & PAY_CODES)
        except Exception:   # noqa: BLE001
            return False
    return _SALARY_REPORTS[key]


class Shield:
    """One per answer: the token tables, so the answer can be put back together."""

    def __init__(self, hide_salary=True, mask_names=False, names=None):
        self.hide_salary, self.mask_names = hide_salary, mask_names
        self.values, self.vrev = {}, {}
        self.names, self.nrev = {}, {}
        self.known_names = sorted({n for n in (names or []) if n and len(n) > 3}, key=len, reverse=True) if mask_names else []
        self.hidden = 0

    # -------------------------------------------------------------- tokens
    def vtok(self, v):
        key = str(v)
        if key not in self.vrev:
            n = len(self.values) + 1
            self.values[n] = v
            self.vrev[key] = n
        return f'⟦V{self.vrev[key]}⟧'

    def ntok(self, name):
        if name not in self.nrev:
            n = len(self.names) + 1
            self.names[n] = name
            self.nrev[name] = n
        return f'⟦N{self.nrev[name]}⟧'

    # -------------------------------------------------------------- text
    def text(self, s):
        if not isinstance(s, str) or not s:
            return s
        s = IBAN_RX.sub(self._hid, s)
        s = EID_RX.sub(self._hid, s)
        s = PASSPORT_CTX_RX.sub(lambda m: m.group(1) + self._hid(m), s)   # v1.106.9 a passport number written in a sentence
        for n in self.known_names:
            if n in s:
                s = s.replace(n, self.ntok(n))
        return s

    def _hid(self, _m):
        self.hidden += 1
        return '[hidden]'

    # -------------------------------------------------------------- any result (dict / list / value)
    def protect(self, obj, key='', ctx=''):
        """v1.106.9 (Ask ZEO check): the column LABELS decide too, not only the keys. A payroll report's columns are the salary components
        ("c_HRA", "c_Food Allowance", WPS "fixed"), a payslip's lines are a table [component, amount] – before, only keys with a money word
        were hidden, so the payroll register, the WPS data, Salary by employee and payslip records reached the AI with the real amounts.
        ctx = the words of the containers above (a loan's "balance" is money, a leave balance is days)."""
        if isinstance(obj, dict):
            label = str(obj.get('label') or '') if 'label' in obj and 'value' in obj else ''
            colmap, salary = self._columns(obj, ctx)
            out = {}
            for k, v in obj.items():
                if SECRET_KEY_RX.search(str(k)):
                    self.hidden += 1
                    continue
                if label and k == 'value':
                    kk = f'{label} {k}'
                elif k == 'rows' and isinstance(v, list) and (colmap or salary):
                    # v1.106.10 check: every line of a journal entry about salaries (its bank lines "Paid by Bank" too)
                    self._pay_entries = {str(r.get('entry')) for r in v if isinstance(r, dict) and r.get('entry') and
                                         any(isinstance(x, str) and SALARY_ROW_RX.search(x) for x in r.values())} if self.hide_salary else set()
                    out[k] = [self._row(r, colmap, salary, ctx) for r in v]
                    self._pay_entries = set()
                    continue
                elif k in ('totals', 'groups') and (colmap or salary):
                    out[k] = self._row(v, colmap, salary, ctx) if isinstance(v, dict) else [self._row(r, colmap, salary, ctx) for r in (v or [])]
                    continue
                else:
                    kk = str(k)
                sub = f'{ctx} {k}'.strip() if isinstance(v, (dict, list, tuple)) else ctx
                if salary and isinstance(v, (dict, list, tuple)):
                    sub = (sub + ' salary').strip()
                out[k] = self.protect(v, kk, sub)
            if label and isinstance(out.get('value'), str) and (ID_KEY_RX.search(label) or SECRET_KEY_RX.search(label) or
                                                                (ACCOUNT_RX.search(label) and ACCOUNT_NO_RX.match(out['value']))):
                out['value'] = '[hidden]'
                self.hidden += 1
            return out
        if isinstance(obj, (list, tuple)):
            return [self.protect(x, key, ctx) for x in obj]
        if isinstance(obj, bool) or obj is None:
            return obj
        if key and (SECRET_KEY_RX.search(key) or ID_KEY_RX.search(key) or
                    (ACCOUNT_RX.search(key) and isinstance(obj, (str, int)) and ACCOUNT_NO_RX.match(str(obj)))):
            if obj in ('', 0):
                return obj
            self.hidden += 1
            return '[hidden]'
        if self.hide_salary and key and _money_word(key, ctx):
            return self._money(obj)
        if isinstance(obj, str):
            return self.text(obj)
        return obj

    def _money(self, v):
        if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
            return self.vtok(v)
        if isinstance(v, str) and re.fullmatch(r'-?\(?[\d,]+(\.\d+)?\)?', v.strip()) and re.search(r'\d', v):
            return self.vtok(v.strip())
        return self.money_text(self.text(v)) if isinstance(v, str) else v   # a text of a money field ("employee 2,400.00 + employer …")

    def _columns(self, obj, ctx):
        """{column key or position: label} of a table result, and whether the table is about pay (a salary report or a salary record)."""
        cols = obj.get('columns')
        colmap = {}
        if isinstance(cols, list):
            for i, c in enumerate(cols):
                if isinstance(c, dict):
                    k, lab = c.get('key'), str(c.get('label') or c.get('key') or '')
                    if k is not None:
                        colmap[k] = f"{lab} {k}" + (' ⟨n⟩' if c.get('type') == 'number' else '')
                elif isinstance(c, str):
                    colmap[i] = c
        title = ' '.join(str(obj.get(x) or '') for x in ('report', 'key', 'kind', 'title'))
        salary = bool(self.hide_salary and (salary_report(obj.get('key')) or SALARY_TITLE_RX.search(title) or SALARY_TITLE_RX.search(ctx)))
        return colmap, salary

    def _row(self, r, colmap, salary, ctx):
        """One row of a table: a dict by column key, or a list in the columns' order. A row about pay ("Salary revised – Basic",
        "GPSSA … (employee 2,400.00 + employer …)") keeps the amounts written in its texts from the AI too."""
        vals = r.values() if isinstance(r, dict) else (r if isinstance(r, (list, tuple)) else [])
        pay_row = salary or (self.hide_salary and any(isinstance(v, str) and SALARY_TITLE_RX.search(v) for v in vals))
        salary_row = salary or (self.hide_salary and (any(isinstance(v, str) and SALARY_ROW_RX.search(v) for v in vals) or
                                                      (isinstance(r, dict) and r.get('entry') and str(r.get('entry')) in getattr(self, '_pay_entries', ()))))
        if isinstance(r, dict):
            out = {}
            for k, v in r.items():
                if SECRET_KEY_RX.search(str(k)):
                    self.hidden += 1
                    continue
                lab = colmap.get(k, str(k))
                out[k] = self._cell(v, f'{lab} {k}', salary_row, ctx, pay_row)
            return out
        if isinstance(r, (list, tuple)):
            return [self._cell(v, str(colmap.get(i, '')), salary_row, ctx, pay_row) for i, v in enumerate(r)]
        return self.protect(r, '', ctx)

    def _cell(self, v, label, salary, ctx, pay_row=False):
        if isinstance(v, (dict, list, tuple)):
            return self.protect(v, label, ctx)
        if isinstance(v, bool) or v is None:
            return v
        if label and (SECRET_KEY_RX.search(label) or ID_KEY_RX.search(label) or
                      (ACCOUNT_RX.search(label) and isinstance(v, (str, int)) and ACCOUNT_NO_RX.match(str(v)))):
            if v in ('', 0):
                return v
            self.hidden += 1
            return '[hidden]'
        if self.hide_salary and not COUNT_RX.search(label) and (_money_word(label, ctx) or CURRENCY_RX.search(label) or
                                                               (salary and (isinstance(v, (int, float, Decimal)) or '⟨n⟩' in label or
                                                                            (isinstance(v, str) and re.fullmatch(r'-?\(?[\d,]+\.\d{2}\)?', v.strip()))))):
            return self._money(v)
        if isinstance(v, str) and pay_row:
            return self.money_text(self.text(v))
        return self.text(v) if isinstance(v, str) else v

    def money_text(self, s, force=False):
        """v1.106.9: amounts written in a text (an earlier answer of the conversation: "net pay 45,590.00") as tokens, when salaries are kept
        from the AI. Only numbers written as money (thousands commas or two decimals) – not dates, codes or day counts."""
        if not (self.hide_salary or force) or not isinstance(s, str) or not s:
            return s
        return MONEY_IN_TEXT_RX.sub(lambda m: self.vtok(m.group(0)), s)

    # -------------------------------------------------------------- back to the user
    def restore(self, s):
        def put(m):
            kind, n = m.group(1), int(m.group(2))
            if kind == 'V' and n in self.values:
                v = self.values[n]
                try:
                    return f'{Decimal(str(v).replace(",", "")):,.2f}'
                except Exception:
                    return str(v)
            if kind == 'N' and n in self.names:
                return self.names[n]
            return m.group(0)
        return TOKEN_RX.sub(put, s or '')


def scan(text):
    """What the outgoing text still contains that should never leave the server (used by the tests and as a last check)."""
    found = []
    if IBAN_RX.search(text or ''):
        found.append('iban')
    if EID_RX.search(text or ''):
        found.append('emirates id')
    return found
