"""v1.80.1 (#211) Ask ZEO in the formula writer – works offline, no AI connection.

Three ways to get a formula without knowing the formula language:

* **Build a sentence** – parts like "[25] [% of] [Basic]", "[Basic] [÷] [30] [×] [unpaid leave days]", plus / minus, optional
  round; build() turns them into the formula and the formula into words.
* **Type in words** – "deucut unpaid leve at basci devided by 30": ask() corrects the spelling against the company's words
  (salary component names and codes, the formula variables, operator words – English and Arabic), says which words it
  corrected, asks when a word could mean two things, and turns the sentence into a formula.
* **Ready formulas** – common UAE formulas (HRA % of basic, unpaid leave and absence deductions, overtime, late minutes, a
  service bonus, GPSSA) with the company's component codes.

Every result goes through PayrollManagement.formula.problems(), the same check as Check formula, and comes back with the
formula in words. Nothing is saved here – the writer puts the formula in the formula box ("Use this formula").
"""
import difflib
import re
from decimal import Decimal

from django.apps import apps

try:
    from Translations.i18n import tr as _tr
except ImportError:   # pragma: no cover
    def _tr(x, *a):
        return x.format(*a) if a else x

M = apps.get_model

# ------------------------------------------------------------------ the built-in words
# phrase → formula name (variables of PayrollManagement.formula.VARIABLES); longest phrases are matched first
VAR_WORDS = {
    'basic': 'basic_salary', 'basic salary': 'basic_salary', 'basic pay': 'basic_salary', 'basic wage': 'basic_salary',
    'unpaid leave days': 'unpaid_leave_days', 'unpaid leave': 'unpaid_leave_days', 'unpaid days': 'unpaid_leave_days',
    'leave without pay': 'unpaid_leave_days', 'lwp': 'unpaid_leave_days', 'unpaid leaves': 'unpaid_leave_days',
    'days without pay': 'days_without_pay', 'absent days': 'absent_days', 'absence days': 'absent_days', 'absences': 'absent_days',
    'absent': 'absent_days', 'absence': 'absent_days',
    'paid days': 'paid_days', 'working days': 'working_days', 'present days': 'present_days', 'calendar days': 'calendar_days',
    'days in the month': 'calendar_days', 'days of the month': 'calendar_days', 'days in month': 'calendar_days',
    'fixed days': 'fixed_days', 'employed days': 'employed_days', 'scheduled working days': 'scheduled_working_days',
    'overtime hours': 'ot_hours', 'ot hours': 'ot_hours', 'overtime': 'ot_hours',
    'normal overtime hours': 'normal_ot_hours', 'normal overtime': 'normal_ot_hours', 'normal ot hours': 'normal_ot_hours',
    'weekend overtime hours': 'weekend_ot_hours', 'weekend overtime': 'weekend_ot_hours', 'weekend ot hours': 'weekend_ot_hours',
    'holiday overtime hours': 'holiday_ot_hours', 'holiday overtime': 'holiday_ot_hours', 'holiday ot hours': 'holiday_ot_hours',
    'night overtime hours': 'night_ot_hours', 'night overtime': 'night_ot_hours',
    'overtime rate': 'ot_normal_rate', 'ot rate': 'ot_normal_rate', 'normal overtime rate': 'ot_normal_rate',
    'weekend overtime rate': 'ot_weekend_rate', 'holiday overtime rate': 'ot_holiday_rate', 'night overtime rate': 'ot_night_rate',
    'worked hours': 'worked_hours', 'hours worked': 'worked_hours', 'standard hours': 'standard_hours',
    'years of service': 'years_of_service', 'service years': 'years_of_service', 'years in service': 'years_of_service',
    'late days': 'late_count', 'late count': 'late_count', 'times late': 'late_count', 'late minutes': 'late_minutes',
    'minutes late': 'late_minutes', 'early minutes': 'early_minutes', 'missing punch days': 'missing_punch_days',
    'daily wage': 'daily_wage', 'daily rate': 'daily_wage', 'per day salary': 'daily_wage',
    'pension salary': 'pension_salary', 'pension employee rate': 'pension_employee_rate', 'pension employer rate': 'pension_employer_rate',
    'shift days': 'shift_days', 'night shift days': 'night_shift_days',
    # Arabic
    'الأساسي': 'basic_salary', 'الراتب الأساسي': 'basic_salary', 'أيام الإجازة بدون راتب': 'unpaid_leave_days',
    'إجازة بدون راتب': 'unpaid_leave_days', 'أيام الغياب': 'absent_days', 'الغياب': 'absent_days', 'أيام الدفع': 'paid_days',
    'ساعات العمل الإضافي': 'ot_hours', 'العمل الإضافي': 'ot_hours', 'معدل العمل الإضافي': 'ot_normal_rate',
    'سنوات الخدمة': 'years_of_service', 'دقائق التأخير': 'late_minutes', 'أيام الشهر': 'calendar_days',
}
# payroll category words → the category (the company's component of that category)
CAT_WORDS = {
    'hra': 'housing_allowance', 'housing': 'housing_allowance', 'housing allowance': 'housing_allowance', 'accommodation': 'housing_allowance',
    'accomodation': 'housing_allowance', 'acom': 'housing_allowance', 'rent allowance': 'housing_allowance',
    'transport': 'transport_allowance', 'transportation': 'transport_allowance', 'transport allowance': 'transport_allowance',
    'travel allowance': 'transport_allowance', 'conveyance': 'transport_allowance',
    'food': 'food_allowance', 'food allowance': 'food_allowance', 'meal allowance': 'food_allowance',
    'phone': 'telephone_allowance', 'telephone': 'telephone_allowance', 'mobile allowance': 'telephone_allowance',
    'other allowance': 'other_allowance', 'other allowances': 'other_allowance',
    'السكن': 'housing_allowance', 'بدل السكن': 'housing_allowance', 'المواصلات': 'transport_allowance', 'بدل المواصلات': 'transport_allowance',
}
OP_WORDS = {
    'plus': '+', 'add': '+', 'added to': '+', 'and also': '+', '+': '+', 'زائد': '+',
    'minus': '-', 'less': '-', 'subtract': '-', 'take off': '-', '-': '-', 'ناقص': '-',
    'times': '*', 'multiplied by': '*', 'multiply by': '*', 'multiplied with': '*', 'x': '*', '×': '*', '*': '*', 'into': '*',
    'ضرب': '*', 'في': '*',
    'divided by': '/', 'divide by': '/', 'divided': '/', '÷': '/', '/': '/', 'مقسوم على': '/', 'قسمة': '/', 'على': '/',
    '(': '(', ')': ')',
}
KW_WORDS = {
    '%': 'percent', 'percent': 'percent', 'per cent': 'percent', 'pct': 'percent', 'percentage': 'percent', 'بالمئة': 'percent', 'بالمائة': 'percent',
    'of': 'of', 'من': 'of', 'at': 'at', 'at the rate of': 'at', 'by': 'by',
    'if': 'if', 'when': 'if', 'إذا': 'if', 'then': 'then', 'else': 'else', 'otherwise': 'else', 'وإلا': 'else',
    'more than': '>', 'greater than': '>', 'above': '>', 'over': 'over', 'less than': '<', 'below': '<', 'under': '<',
    'at least': '>=', 'at most': '<=', 'not more than': '<=', 'not less than': '>=', 'equal to': '==', 'equals': '==',
    'round to': 'round', 'rounded to': 'round', 'round': 'round', 'decimals': 'decimals', 'decimal places': 'decimals', 'decimal': 'decimals',
    'maximum': 'max', 'max': 'max', 'up to': 'max', 'minimum': 'min', 'min': 'min',
}
FILLER = {'the', 'a', 'an', 'is', 'are', 'be', 'should', 'will', 'shall', 'amount', 'pay', 'paid', 'give', 'calculate', 'deduct', 'deduction',
          'for', 'employee', 'employees', 'with', 'on', 'each', 'every', 'per', 'day', 'days', 'hour', 'hours', 'month', 'monthly', 'a day',
          'an hour', 'it', 'its', 'his', 'her', 'their', 'salary', 'value', 'equal', 'as', 'to', 'which', 'that', 'whole', 'all', '=', ':', ',',
          'please', 'make', 'formula', 'component', 'allowance', 'get', 'gets', 'value', 'و', 'هو', 'يساوي', 'خصم', 'اخصم', 'المبلغ'}
NUM_WORDS = {'half': '0.5', 'quarter': '0.25', 'double': '2', 'twice': '2', 'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5',
             'six': '6', 'seven': '7', 'eight': '8', 'nine': '9', 'ten': '10', 'twelve': '12', 'fifteen': '15', 'twenty': '20',
             'twenty five': '25', 'thirty': '30', 'fifty': '50', 'hundred': '100', 'thousand': '1000'}
LABELS = {'basic_salary': 'Basic', 'unpaid_leave_days': 'unpaid leave days', 'days_without_pay': 'days without pay', 'absent_days': 'absent days',
          'paid_days': 'paid days', 'working_days': 'working days', 'present_days': 'present days', 'calendar_days': 'days in the month',
          'fixed_days': 'fixed days', 'employed_days': 'employed days', 'ot_hours': 'overtime hours', 'normal_ot_hours': 'normal overtime hours',
          'weekend_ot_hours': 'weekend overtime hours', 'holiday_ot_hours': 'holiday overtime hours', 'night_ot_hours': 'night overtime hours',
          'ot_normal_rate': 'overtime rate', 'ot_weekend_rate': 'weekend overtime rate', 'ot_holiday_rate': 'holiday overtime rate',
          'ot_night_rate': 'night overtime rate', 'worked_hours': 'hours worked', 'standard_hours': 'standard hours',
          'years_of_service': 'years of service', 'late_count': 'days late', 'late_minutes': 'minutes late', 'daily_wage': 'daily wage',
          'pension_salary': 'pension salary', 'pension_employee_rate': 'pension employee rate', 'pension_employer_rate': 'pension employer rate'}
_TOK = re.compile(r'\d[\d,]*(?:\.\d+)?%?|[%()+\-*/×÷=:,]|[^\s%()+\-*/×÷=:,]+')


# ------------------------------------------------------------------ the company's words
def company_words(own_code=None):
    """(phrase → name, name → label): the built-in words, the company's salary components (name, code, category words) and its
    own words (AskZeo vocabulary, #214) – a component is written with its code in a formula"""
    words, labels = dict(VAR_WORDS), dict(LABELS)
    SC = M('PayrollManagement', 'SalaryComponent')
    by_cat = {}
    for c in SC.objects.exclude(code__isnull=True).exclude(code='').order_by('id'):
        if own_code and c.code == own_code:
            continue
        labels.setdefault(c.code, c.name)
        for ph in {c.name.lower().strip(), c.code.lower()}:
            if ph and ph not in VAR_WORDS:
                words.setdefault(ph, c.code)
        by_cat.setdefault(c.payroll_category, c.code)
    for ph, cat in CAT_WORDS.items():
        code = by_cat.get(cat) or (by_cat.get('hra') if cat == 'housing_allowance' else None)
        if code and ph not in words:
            words[ph] = code
    try:   # #214 the company's own words (spelling, synonyms) – optional
        from AskZeo.vocabulary import formula_words
        for ph, name in formula_words().items():
            words.setdefault(ph.lower(), name)
    except Exception:   # noqa: BLE001
        pass
    return words, labels


def _vocab_single(words):
    out = set()
    for ph in list(words) + list(OP_WORDS) + list(KW_WORDS) + list(NUM_WORDS) + list(FILLER):
        out.update(ph.split())
    return {w for w in out if len(w) > 1 or not w.isalpha()}


# ------------------------------------------------------------------ type in words
def _norm_num(t):
    return t.replace(',', '')


def ask(text, own_code=None, own_name=None, choices=None):
    """{text, fixed:[{from,to}], unsure:[{word, options}], unknown:[], formula, words, problems, ok}"""
    words, labels = company_words(own_code)
    vocab = _vocab_single(words)
    choices = {k.lower(): v for k, v in (choices or {}).items()}   # "acom" → "accommodation" chosen by the user
    txt = (text or '').strip().lower().replace('’', "'")
    m = re.match(r'^(?!if\b|when\b)([^=]{1,40}?)\s*(?:\bamount\b\s*)?(?:\bis\b|=|\bequals\b)\s+(.+)$', txt)
    if m and len(m.group(1).split()) <= 4 and not re.search(r'\d', m.group(1)):   # "HRA amount is 25 % of basic": the part before "is" names the component
        txt = m.group(2)
    raw = _TOK.findall(txt)
    fixed, unsure, unknown, clean = [], [], [], []
    for w in raw:
        if w in vocab or re.match(r'^\d', w) or w in choices:
            clean.append(choices.get(w, w))
            continue
        cut = 0.84 if len(w) <= 4 else 0.78
        best = difflib.get_close_matches(w, vocab, n=3, cutoff=cut)
        if best:
            fixed.append({'from': w, 'to': best[0]})
            clean.append(best[0])
            continue
        maybe = [m for m in difflib.get_close_matches(w, vocab, n=4, cutoff=0.6) if m not in FILLER]
        if maybe:
            unsure.append({'word': w, 'options': maybe[:3]})
        elif len(w) > 2:
            unknown.append(w)
        clean.append(w)
    toks = _phrases(clean, words)
    formula, err = _to_formula(toks, own_code, own_name, labels)
    out = {'text': text, 'fixed': fixed, 'unsure': unsure, 'unknown': [u for u in unknown if not any(u == x['word'] for x in unsure)],
           'formula': formula, 'words': in_words(formula, labels) if formula else '', 'problems': [], 'ok': False}
    if err:
        out['problems'].append(err)
    if formula:
        from PayrollManagement.formula import problems
        out['problems'] += problems(formula, own_code=own_code, own_name=own_name)
    if out['unsure']:
        out['problems'].append(_tr('Not sure about: {0} – choose what you meant.', ', '.join(f'“{u["word"]}”' for u in out['unsure'])))
    out['ok'] = bool(formula) and not out['problems']
    return out


def _phrases(clean, words):
    """the cleaned words → tokens: ('name', n) ('op', o) ('num', x) ('kw', k); longest phrases first"""
    table = {}
    for d, kind in ((words, 'name'), (OP_WORDS, 'op'), (KW_WORDS, 'kw'), (NUM_WORDS, 'num')):
        for ph, v in d.items():
            table.setdefault(ph, (kind, v))
    longest = max((len(p.split()) for p in table), default=1)
    out, i = [], 0
    while i < len(clean):
        w = clean[i]
        if re.match(r'^\d', w):
            pct = w.endswith('%')
            out.append(('num', _norm_num(w.rstrip('%'))))
            if pct:
                out.append(('kw', 'percent'))
            i += 1
            continue
        hit = None
        for n in range(min(longest, len(clean) - i), 0, -1):
            ph = ' '.join(clean[i:i + n])
            if ph in table:
                hit = (n, table[ph])
                break
        if hit:
            out.append(hit[1])
            i += hit[0]
            continue
        if w not in FILLER:
            out.append(('word', w))
        i += 1
    return out


def _expr(toks):
    """tokens → an expression in the formula language (no if)"""
    parts, prev = [], None
    i = 0
    while i < len(toks):
        k, v = toks[i]
        if k == 'num' and i + 1 < len(toks) and toks[i + 1] == ('kw', 'percent'):
            val = f'{Decimal(v) / 100:f}'.rstrip('0').rstrip('.') or '0'
            if prev in ('val',):
                parts.append('*')
            parts.append(val)
            prev = 'val'
            i += 2
            if i < len(toks) and toks[i] == ('kw', 'of'):
                parts.append('*'); prev = 'op'; i += 1
            continue
        if k in ('name', 'num'):
            if prev == 'val':
                parts.append('*')
            parts.append(v); prev = 'val'
        elif k == 'op':
            if v == '(':
                if prev == 'val':
                    parts.append('*')
                parts.append('('); prev = 'op'
            elif v == ')':
                parts.append(')'); prev = 'val'
            else:
                if prev == 'op' and v != '-':
                    i += 1
                    continue
                parts.append(v); prev = 'op'
        elif k == 'kw' and v in ('of', 'over'):
            if prev == 'val':
                parts.append('*' if v == 'of' else '/'); prev = 'op'
        elif k == 'kw' and v == 'percent':
            parts.append('/ 100'); prev = 'val'
        elif k == 'word':
            raise ValueError(_tr('“{0}” is not a salary component, a variable or a word ZEO knows.', v))
        i += 1
    while parts and parts[-1] in '+-*/':
        parts.pop()
    while parts and parts[0] in '+*/':
        parts.pop(0)
    return ' '.join(parts)


def _split(toks, kw):
    for i, t in enumerate(toks):
        if t == ('kw', kw):
            return toks[:i], toks[i + 1:]
    return toks, None


def _to_formula(toks, own_code, own_name, labels):
    if not toks:
        return '', None
    # "HRA amount is 25 % of Basic": drop the component itself at the start
    while toks and toks[0][0] == 'name' and own_code and toks[0][1] == own_code:
        toks = toks[1:]
    if len(toks) > 3 and toks[0][0] == 'name' and toks[1][0] == 'num' and toks[2] == ('kw', 'percent'):   # "acom 20 % of basic"
        toks = toks[1:]
    try:
        # round to N decimals
        rnd = None
        for i, t in enumerate(toks):
            if t == ('kw', 'round'):
                n = next((x[1] for x in toks[i + 1:] if x[0] == 'num'), '2')
                rnd = n
                toks = toks[:i]
                break
        # a cap: "up to / maximum N" → MIN(expr, N); "minimum N" → MAX(expr, N)
        cap = None
        for key, fn in (('max', 'MIN'), ('min', 'MAX')):
            a, b = _split(toks, key)
            if b is not None and not any(t == ('kw', 'if') for t in toks):
                cap = (fn, _expr(b))
                toks = a
                break
        if any(t == ('kw', 'if') for t in toks):
            f = _if(toks)
        else:
            a, b = _split(toks, 'at')   # "unpaid leave days at basic ÷ 30" → basic ÷ 30 × unpaid leave days
            if b is not None:
                fa, fb = _expr(a), _expr(b)
                f = f'{_wrap(fb)} * {_wrap(fa)}' if fa and fb else fa or fb
            else:
                f = _expr(toks)
        if cap and cap[1]:
            f = f'{cap[0]}({f}, {cap[1]})'
        if rnd is not None and f:
            f = f'ROUND({f}, {rnd})'
        return f, None
    except ValueError as e:
        return '', str(e)


def _wrap(x):
    return f'({x})' if any(o in x for o in (' + ', ' - ')) else x


def _if(toks):
    a, rest = _split(toks, 'if')
    pre = _expr(a) if a else ''
    cond, rest2 = _split(rest or [], 'then')
    if rest2 is None:   # "500 if years of service more than 5 else 300"
        cond, rest2 = rest, []
    yes, no = _split(rest2, 'else')
    if not yes and pre:
        yes = None
    c = _cond(cond)
    fy = _expr(yes) if yes else pre
    fn = _expr(no) if no else '0'
    if not c or not fy:
        raise ValueError(_tr('Write it as: if <condition> then <value> else <value>.'))
    return f'IF({c}, {fy}, {fn})'


def _cond(toks):
    for i, (k, v) in enumerate(toks):
        if k == 'kw' and v in ('>', '<', '>=', '<=', '==', 'over'):
            return f'{_expr(toks[:i])} {">" if v == "over" else v} {_expr(toks[i + 1:])}'
    return _expr(toks)


# ------------------------------------------------------------------ the formula in words
def in_words(formula, labels=None):
    if labels is None:
        _w, labels = company_words()
    s = formula
    s = re.sub(r'[A-Za-z_][A-Za-z0-9_]*', lambda m: labels.get(m.group(0), labels.get(m.group(0).upper(), m.group(0))) if m.group(0) not in ('IF', 'ROUND', 'MIN', 'MAX') else m.group(0), s)
    m = re.match(r'^ROUND\((.+), (\d+)\)$', s)
    if m:
        return in_words(m.group(1), labels) + f', rounded to {m.group(2)} decimals'
    m = re.match(r'^IF\(([^(),]+), ([^(),]+), ([^(),]+)\)$', s)
    if m:
        return f'if {in_words(m.group(1), labels)} then {in_words(m.group(2), labels)} else {in_words(m.group(3), labels)}'
    s = s.replace(' * ', ' × ').replace(' / ', ' ÷ ').replace('IF(', 'if (').replace('ROUND(', 'round (').replace('MIN(', 'the smaller of (').replace('MAX(', 'the larger of (')
    s = re.sub(r'(\d+(?:\.\d+)?) × ', lambda m: f'{_pct(m.group(1))} of ' if Decimal(m.group(1)) < 1 else m.group(0), s)
    s = re.sub(r' × (0\.\d+)\b', lambda m: f' × {_pct(m.group(1))}', s)
    return s


def _pct(x):
    v = (Decimal(x) * 100).normalize()
    return f'{v:f} %'


# ------------------------------------------------------------------ build a sentence
UNITS = {'pct': '% of', 'div': '÷', 'mul': '×', 'fixed': 'fixed', 'name': 'just'}


def build(parts, rnd=None, own_code=None):
    """parts [{sign:'+'|'-', unit:'pct'|'div'|'mul'|'fixed'|'name', value, of, times}] → {formula, words, problems}"""
    _w, labels = company_words(own_code)
    bits = []
    for p in parts or []:
        unit, val, of, times = p.get('unit') or 'pct', str(p.get('value') or '').strip(), p.get('of') or '', p.get('times') or ''
        try:
            if val:
                Decimal(val)
        except Exception:   # noqa: BLE001
            return {'formula': '', 'words': '', 'problems': [_tr('“{0}” is not a number.', val)]}
        if unit == 'pct':
            if not (val and of):
                continue
            x = f'{of} * {(Decimal(val) / 100).normalize():f}'
        elif unit == 'div':
            if not (val and of):
                continue
            x = f'{of} / {val}'
        elif unit == 'mul':
            if not (val and of):
                continue
            x = f'{of} * {val}'
        elif unit == 'name':
            if not of:
                continue
            x = of
        else:
            if not val:
                continue
            x = val
        if times:
            x = f'{x} * {times}'
        sign = '-' if p.get('sign') == '-' else '+'
        bits.append((sign, x))
    if not bits:
        return {'formula': '', 'words': '', 'problems': [_tr('Fill in the first part.')]}
    out = []
    for i, (s, x) in enumerate(bits):
        if i == 0:
            out.append(('-' + x) if s == '-' else x)
        else:
            out.append(f'{s} {x}')
    f = ' '.join(out)
    if rnd not in (None, ''):
        f = f'ROUND({f}, {int(rnd)})'
    from PayrollManagement.formula import problems
    return {'formula': f, 'words': in_words(f, labels), 'problems': problems(f, own_code=own_code)}


# ------------------------------------------------------------------ ready formulas
def ready(own_code=None):
    SC = M('PayrollManagement', 'SalaryComponent')
    code = {}
    for c in SC.objects.exclude(code__isnull=True).exclude(code='').order_by('id'):
        code.setdefault(c.payroll_category, c.code)
    rows = [
        ('HRA – 25 % of Basic', 'basic_salary * 0.25', 'Housing allowance as a share of Basic'),
        ('Unpaid leave deduction', 'basic_salary / 30 * unpaid_leave_days', 'Basic ÷ 30 for each unpaid leave day'),
        ('Absence deduction', 'basic_salary / 30 * absent_days', 'Basic ÷ 30 for each day absent'),
        ('Normal overtime (UAE)', 'basic_salary / 30 / 8 * ot_normal_rate * normal_ot_hours', 'Hourly basic × the overtime rate (1.25) × normal overtime hours'),
        ('Weekend overtime', 'basic_salary / 30 / 8 * ot_weekend_rate * weekend_ot_hours', 'Hourly basic × the weekend rate × weekend overtime hours'),
        ('Holiday overtime', 'basic_salary / 30 / 8 * ot_holiday_rate * holiday_ot_hours', 'Hourly basic × the holiday rate × holiday overtime hours'),
        ('Late deduction by the minute', 'basic_salary / 30 / 8 / 60 * late_minutes', 'Basic per minute × minutes late'),
        ('Pay for the days paid', 'basic_salary / fixed_days * paid_days', 'Basic for the days paid of the month (joiners, leavers)'),
        ('Service bonus', 'IF(years_of_service >= 5, 500, 0)', '500 after five years of service'),
        ('GPSSA pension – employee share', 'pension_salary * pension_employee_rate', 'UAE nationals: pension salary × the employee rate'),
    ]
    if code.get('housing_allowance'):
        rows.append(('Housing for the days paid', f"{code['housing_allowance']} / fixed_days * paid_days", 'Housing for the days paid of the month'))
    _w, labels = company_words(own_code)
    from PayrollManagement.formula import problems
    out = []
    for t, f, d in rows:
        if problems(f, own_code=own_code):
            continue
        out.append({'title': _tr(t), 'formula': f, 'words': in_words(f, labels), 'detail': _tr(d)})
    return out


def names(own_code=None):
    """the names the sentence builder offers: salary components first, then the variables people use most"""
    _w, labels = company_words(own_code)
    SC = M('PayrollManagement', 'SalaryComponent')
    comps = [{'name': c.code, 'label': c.name, 'group': 'Salary components'} for c in SC.objects.exclude(code__isnull=True).exclude(code='').order_by('name')
             if c.code != own_code]
    seen, comp_codes = set(), {c['name'] for c in comps}
    comps = [c for c in comps if not (c['name'] in seen or seen.add(c['name']))]
    var = [{'name': k, 'label': v, 'group': 'Variables'} for k, v in LABELS.items() if k not in comp_codes]
    return comps + var


# ------------------------------------------------------------------ the API
from rest_framework.permissions import IsAuthenticated  # noqa: E402
from rest_framework.response import Response  # noqa: E402
from rest_framework.views import APIView  # noqa: E402


class FormulaAskView(APIView):
    """GET  → {names, ready, units}  (the sentence builder's lists and the ready formulas)
    POST {text, code?, name?, choices?} → ask();  POST {parts, round?, code?} → build()"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        code = request.query_params.get('code') or None
        return Response({'names': names(code), 'ready': ready(code), 'offline': True,
                         'units': [{'value': k, 'label': _tr(v)} for k, v in UNITS.items()]})

    def post(self, request):
        d = request.data
        code = d.get('code') or None
        if 'parts' in d:
            return Response(build(d.get('parts') or [], d.get('round'), code))
        text = (d.get('text') or '').strip()
        if not text:
            return Response({'detail': _tr('Write what the component should do.')}, status=400)
        return Response(ask(text[:500], code, d.get('name') or None, d.get('choices') or {}))
