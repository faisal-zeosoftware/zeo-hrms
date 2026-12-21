"""v1.105.5 exchange rates imported (Accounting › Exchange rate imports):

* the UAE Central Bank's daily rates – read from the bank's public exchange-rate page (the table its own page shows for a day; no key, no
  fee). Rates are mid rates of 18:00 UAE time, Monday to Friday; on a holiday the previous rate applies, which the ledger does by itself
  (the latest rate up to a date). The page's address can be changed with the setting CBUAE_RATES_URL ({date} = YYYY-MM-DD).
* an Excel / CSV file of rates: columns currency, date, rate type, rate (month end, month average, budget, customs or daily).

A rate already entered is kept unless "replace" is ticked; posted documents keep their own rate either way."""
import logging
import re
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings as dj
from django.db import transaction
from django.utils import timezone

from . import services as S
from .models import RATE_TYPES, FxImport, FxRate

log = logging.getLogger(__name__)
must = S.must
CBUAE_URL = 'https://www.centralbank.ae/umbraco/Surface/Exchange/GetExchangeRateAllCurrencyDate?dateTime={date}'
TYPES = {k: k for k, _ in RATE_TYPES}
TYPES.update({'daily': 'spot', 'day': 'spot', 'central bank': 'spot', 'cbuae': 'spot', 'month average': 'average', 'avg': 'average', 'monthly average': 'average',
              'month end': 'closing', 'month-end': 'closing', 'closing rate': 'closing', 'month end (closing)': 'closing', 'budget rate': 'budget',
              'customs rate': 'customs', 'يومي': 'spot', 'متوسط': 'average', 'إقفال': 'closing', 'موازنة': 'budget', 'جمارك': 'customs'})
for _k, _v in RATE_TYPES:
    TYPES[_v.lower()] = _k

# the currency names the Central Bank's table uses (several spellings), letters only, lower case → ISO code
_NAMES = {
    'USD': ('us dollar', 'usdollar', 'united states dollar', 'دولار أمريكي'), 'EUR': ('euro', 'يورو'),
    'GBP': ('gb pound', 'british pound', 'pound sterling', 'sterling pound', 'uk pound', 'great britain pound', 'جنيه استرليني'),
    'JPY': ('japanese yen', 'japan yen', 'yen', 'ين ياباني'), 'CHF': ('swiss franc', 'فرنك سويسري'), 'CAD': ('canadian dollar', 'canada dollar'),
    'AUD': ('australian dollar', 'australia dollar'), 'NZD': ('new zealand dollar', 'newzealand dollar'), 'CNY': ('chinese yuan', 'china yuan', 'yuan renminbi', 'renminbi'),
    'CNH': ('chinese yuan offshore', 'offshore chinese yuan', 'chinese yuan off shore'), 'HKD': ('hong kong dollar', 'hongkong dollar'),
    'SGD': ('singapore dollar',), 'INR': ('indian rupee', 'india rupee', 'روبية هندية'), 'PKR': ('pakistan rupee', 'pakistani rupee', 'روبية باكستانية'),
    'LKR': ('sri lanka rupee', 'sri lankan rupee', 'srilanka rupee'), 'BDT': ('bangladesh taka', 'bangladeshi taka', 'taka'),
    'NPR': ('nepal rupee', 'nepalese rupee'), 'PHP': ('philippine peso', 'philippine piso', 'philippines peso'), 'IDR': ('indonesia rupiah', 'indonesian rupiah'),
    'MYR': ('malaysia ringgit', 'malaysian ringgit'), 'THB': ('thai baht', 'thailand baht'), 'KRW': ('korean won', 'south korean won', 'korea won'),
    'TWD': ('taiwan dollar', 'new taiwan dollar'), 'VND': ('vietnam dong', 'vietnamese dong'), 'SAR': ('saudi riyal', 'ريال سعودي'),
    'QAR': ('qatari riyal', 'qatar riyal', 'ريال قطري'), 'OMR': ('omani rial', 'oman rial', 'ريال عماني'), 'BHD': ('bahraini dinar', 'bahrain dinar', 'bahrani dinar', 'دينار بحريني'),
    'KWD': ('kuwaiti dinar', 'kuwait dinar', 'دينار كويتي'), 'JOD': ('jordan dinar', 'jordanian dinar', 'دينار أردني'), 'EGP': ('egypt pound', 'egyptian pound', 'جنيه مصري'),
    'LBP': ('lebanon pound', 'lebanese pound'), 'IQD': ('iraqi dinar', 'iraq dinar'), 'SYP': ('syrian pound',), 'YER': ('yemeni rial', 'yemen rial'),
    'LYD': ('libyan dinar',), 'TND': ('tunisian dinar',), 'DZD': ('algerian dinar',), 'MAD': ('moroccan dirham', 'morocco dirham'), 'SDG': ('sudanese pound',),
    'ILS': ('israeli new shekel', 'israeli shekel'), 'TRY': ('turkish lira', 'turkey lira'), 'RUB': ('russia rouble', 'russian rouble', 'russian ruble'),
    'BYN': ('belarus rouble', 'belarusian ruble'), 'UAH': ('ukrainian hryvnia',), 'KZT': ('kazakhstan tenge', 'kazakh tenge'), 'AZN': ('azerbaijan manat', 'azerbaijani manat'),
    'TMT': ('turkmen manat',), 'UZS': ('uzbekistani som', 'uzbekistan som'), 'SEK': ('swedish krona', 'sweden krona'), 'NOK': ('norwegian krone', 'norway krone'),
    'DKK': ('danish krone', 'denmark krone'), 'ISK': ('iceland krona', 'icelandic krona'), 'PLN': ('polish zloty', 'poland zloty'), 'CZK': ('czech koruna',),
    'HUF': ('hungarian forint',), 'RON': ('romanian leu',), 'BGN': ('bulgarian lev',), 'RSD': ('serbian dinar',), 'MKD': ('macedonia denar', 'macedonian denar'),
    'ZAR': ('south africa rand', 'south african rand'), 'KES': ('kenya shilling', 'kenyan shilling'), 'TZS': ('tanzania shilling', 'tanzanian shilling'),
    'UGX': ('uganda shilling', 'ugandan shilling'), 'NGN': ('nigerian naira', 'nigeria naira'), 'GHS': ('ghanaian cedi', 'ghana cedi'), 'ETB': ('ethiopian birr',),
    'ZMW': ('zambian kwacha',), 'BWP': ('botswana pula',), 'MUR': ('mauritian rupee', 'mauritius rupee'), 'BRL': ('brazilian real', 'brazil real'),
    'MXN': ('mexican peso',), 'ARS': ('argentine peso', 'argentina peso'), 'CLP': ('chilean peso',), 'COP': ('colombian peso',), 'PEN': ('peru sol', 'peruvian sol'),
    'TTD': ('trin tob dollar', 'trinidad and tobago dollar', 'trinidad tobago dollar'), 'BND': ('brunei dollar',),
}


def _key(txt):
    return re.sub(r'[^a-z؀-ۿ]+', '', (txt or '').lower())


NAME_CODE = {_key(n): code for code, names in _NAMES.items() for n in names}
CODES = set(_NAMES)


def code_of(txt):
    """ISO code of a currency name or code in a cell ('' when not recognised)"""
    t = (txt or '').strip()
    if re.fullmatch(r'[A-Za-z]{3}', t):
        return t.upper()
    m = re.search(r'\b([A-Z]{3})\b', t)
    if m and m.group(1) in CODES:
        return m.group(1)
    return NAME_CODE.get(_key(t), '')


def _num(txt):
    t = (str(txt) if txt is not None else '').replace(',', '').strip()
    if not re.fullmatch(r'-?\d+(\.\d+)?', t):
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def _date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = str(v or '').strip()
    for f in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%y', '%d %b %Y', '%d %B %Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ the Central Bank's table
def parse_cbuae(text):
    """[(ISO code, AED per 1 unit)] and [names not recognised] from the Central Bank's day table (HTML rows of name … rate, or JSON)"""
    out, unknown = [], []
    s = (text or '').strip()
    if not s:   # v1.107.2 (QA 7/16) an empty page ('' is "in" every text: it was read as JSON and the run stopped with a server error)
        return out, unknown
    if s[:1] in '[{':
        import json
        try:
            data = json.loads(s)
        except ValueError:   # v1.107.2 a broken answer stopped the daily run (JSONDecodeError) – now the page "could not be read"
            raise S.LedgerError('The UAE Central Bank\'s page could not be read (the answer is not complete). Try again later, or enter the rates on Accounting › Exchange rates.')
        items = data if isinstance(data, list) else (data.get('rates') or data.get('data') or data.get('items') or [])
        for it in items:
            if not isinstance(it, dict):
                continue
            name = next((str(v) for k, v in it.items() if re.search(r'curr|code|name', k, re.I) and v), '')
            rate = next((_num(v) for k, v in it.items() if re.search(r'rate|value|mid', k, re.I) and _num(v) is not None), None)
            c = code_of(name)
            if c and rate:
                out.append((c, rate))
            elif name:
                unknown.append(name)
        return out, unknown
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', s, re.I | re.S):
        cells = [re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', c)).strip() for c in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.I | re.S)]
        cells = [c.replace('&amp;', '&').replace('&nbsp;', ' ').strip() for c in cells]
        nums = [_num(c) for c in cells if _num(c) is not None]
        names = [c for c in cells if c and _num(c) is None]
        if not nums or not names:
            continue
        c = next((code_of(n) for n in names if code_of(n)), '')
        if c and nums[0] > 0:
            out.append((c, nums[0]))
        elif names and not re.search(r'currency|rate|العملة|السعر', ' '.join(names), re.I):
            unknown.append(names[0])
    return out, unknown


def fetch_cbuae(on):
    """the Central Bank's table of a day (text) – the network refusing or the page changed raise a LedgerError with the reason"""
    url = getattr(dj, 'CBUAE_RATES_URL', '') or CBUAE_URL
    req = urllib.request.Request(url.format(date=on.isoformat()), headers={'User-Agent': 'Mozilla/5.0 (ZEO Books exchange rates)',
                                                                           'Accept': 'text/html,application/json'})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:   # noqa: S310 – the fixed https address of the Central Bank (or the setting)
            return r.read().decode('utf-8', 'replace')
    except Exception as e:   # noqa: BLE001
        raise S.LedgerError(f'The UAE Central Bank\'s page could not be read ({e}). Try again later, or enter the rates on Accounting › Exchange rates.')


def wanted():
    st = S.settings()
    codes = [x.strip().upper() for x in (st.cbuae_currencies or '').replace(';', ',').split(',') if x.strip()]
    if not codes:
        from .models import Currency
        codes = list(Currency.objects.filter(is_active=True).values_list('code', flat=True))
    base = S.base_currency()
    return [c for c in dict.fromkeys(codes) if c != base]


def cbuae_rows(on, text=None):
    """rows {currency, date, rate_type 'spot', rate} of the currencies wanted, in the company currency (the Central Bank quotes AED; a company
    in another currency gets each rate through its own currency's AED rate)"""
    text = fetch_cbuae(on) if text is None else text
    got, unknown = parse_cbuae(text)
    must(got, 'The Central Bank\'s page has no rates for this day (a weekend or holiday, or the page has changed). The previous rates apply.')
    aed = dict(got)
    aed['AED'] = Decimal(1)
    base = S.base_currency()
    must(base in aed, f'The Central Bank has no rate for {base} – enter the rates on Accounting › Exchange rates.')
    rows, missing = [], []
    for c in wanted():
        if c not in aed:
            missing.append(c)
            continue
        rows.append({'currency': c, 'date': on.isoformat(), 'rate_type': 'spot', 'rate': str((aed[c] / aed[base]).quantize(Decimal('0.000001'))), 'result': ''})
    return rows, missing, unknown


# ------------------------------------------------------------------ a file of rates
HEAD = {'currency': ('currency', 'code', 'currency code', 'ccy', 'العملة'), 'date': ('date', 'from', 'rate date', 'التاريخ'),
        'rate_type': ('type', 'rate type', 'kind', 'النوع'), 'rate': ('rate', 'exchange rate', 'aed', 'value', 'السعر', 'سعر الصرف')}


def _row_date(v, default_date):
    """v1.107.2 (QA 4/16) the date of a row: empty → the import's date; not readable → kept as typed, so the import reports it"""
    if v in (None, '') or not str(v).strip():
        return default_date.isoformat()
    d = _date(v)
    return d.isoformat() if d else str(v).strip()


def file_rows(name, data, default_date, default_type):
    from DocCapture.reader import sheet_rows
    rows = sheet_rows(name or 'rates.xlsx', data)
    must(rows, 'Choose an Excel (.xlsx) or CSV file of rates: columns currency, date, rate type, rate.')
    cols = {}
    start = 0
    for i, r in enumerate(rows[:10]):
        low = [str(c or '').strip().lower() for c in r]
        found = {k: low.index(n) for k, names in HEAD.items() for n in names if n in low}
        if 'currency' in found and 'rate' in found:
            cols, start = found, i + 1
            break
    must(cols, 'The file needs a header row with at least the columns Currency and Rate (also Date and Rate type).')
    out = []
    for r in rows[start:]:
        g = lambda k: r[cols[k]] if k in cols and cols[k] < len(r) else ''   # noqa: E731
        if not any(str(c or '').strip() for c in r):
            continue
        out.append({'currency': code_of(str(g('currency'))) or str(g('currency')).strip().upper(), 'date': _row_date(g('date'), default_date),
                    'rate_type': TYPES.get(str(g('rate_type') or '').strip().lower(), str(g('rate_type') or '').strip().lower() or default_type),
                    'rate': str(g('rate')).replace(',', '').strip(), 'result': ''})
    must(out, 'No rates were found under the header row.')
    return out


# ------------------------------------------------------------------ importing
@transaction.atomic
def apply(imp, user=None):
    """each row checked and saved as an exchange rate; the result written on the row"""
    must(imp.status != 'done', 'These rates are already imported.')
    must(imp.rows, 'There are no rates to import – fetch the Central Bank rates or read a file first.')
    from .models import Currency
    known = set(Currency.objects.values_list('code', flat=True))
    base = S.base_currency()
    n, bad, kept = 0, 0, 0
    for x in imp.rows:
        c = (x.get('currency') or '').strip().upper()
        # v1.107.2 (QA 4/16) a date that cannot be read (31/02/2031) was saved silently under the import's own date – the rate of another
        # day; the import date stands in only for a row without a date
        raw_d = str(x.get('date') or '').strip()
        d_ = _date(raw_d) if raw_d else imp.date
        if d_ is None:
            x['result'], bad = f'{raw_d} is not a date', bad + 1
            continue
        t = TYPES.get(str(x.get('rate_type') or '').strip().lower(), '') or imp.rate_type
        r = _num(x.get('rate'))
        if not re.fullmatch(r'[A-Z]{3}', c) or (known and c not in known):
            x['result'], bad = f'{c or "?"} is not in Currencies', bad + 1
            continue
        if c == base:
            x['result'] = 'the company currency – left out'
            continue
        if t not in dict(RATE_TYPES):
            x['result'], bad = f'rate type {x.get("rate_type")!r} unknown', bad + 1
            continue
        if r is None or r <= 0:
            x['result'], bad = 'no rate', bad + 1
            continue
        old = FxRate.objects.filter(currency=c, date=d_, rate_type=t).first()
        if old is not None and Decimal(old.rate) == r:
            x['result'] = 'unchanged'
        elif old is not None and not imp.replace:
            x['result'], kept = f'kept – {old.rate.normalize():f} already entered', kept + 1
        elif old is not None:
            x['result'] = f'replaced {old.rate.normalize():f}'
            old.rate = r
            old.save(update_fields=['rate'])
            n += 1
        else:
            FxRate.objects.create(currency=c, date=d_, rate_type=t, rate=r)
            x['result'] = 'added'
            n += 1
        x.update({'currency': c, 'date': d_.isoformat(), 'rate_type': t, 'rate': f'{r.normalize():f}'})
    imp.imported = n
    imp.status = 'done'
    msg = f'{n} rate(s) added or changed'
    if kept:
        msg += f', {kept} kept (already entered – tick "replace" to change them)'
    if bad:
        msg += f', {bad} left out (see the result of each row)'
    imp.message = (msg + '.' + (' ' + imp.message if imp.message else ''))[:2000]
    imp.save()
    return imp


def fill_cbuae(imp, text=None):
    rows, missing, unknown = cbuae_rows(imp.date, text)
    imp.rows, imp.source = rows, 'cbuae'
    notes = []
    if missing:
        notes.append('No Central Bank rate for ' + ', '.join(missing) + ' – enter those on Accounting › Exchange rates.')
    if unknown:
        notes.append('Not recognised on the page: ' + ', '.join(unknown[:12]) + '.')
    imp.message = ' '.join(notes)
    imp.save()
    return imp


# ------------------------------------------------------------------ every working day
def _days_to_import(now):
    """the working days (Monday–Friday, UAE) still without an import, up to a week back; today only after 18:15 UAE (when the rates are out)"""
    from zoneinfo import ZoneInfo
    local = now.astimezone(ZoneInfo('Asia/Dubai'))
    upto = local.date() if (local.hour, local.minute) >= (18, 15) else local.date() - timedelta(days=1)
    days = [upto - timedelta(days=i) for i in range(7)]
    done = set(FxImport.objects.filter(source='cbuae', status='done', date__in=days).values_list('date', flat=True))
    return sorted(x for x in days if x.weekday() < 5 and x not in done)


def run_daily(now=None, fetch=None):
    """the scheduled import of the Central Bank rates when the set-up asks for it – {day: result}"""
    if not S.settings().cbuae_auto:
        return {}
    out, empty = {}, []
    for day in _days_to_import(now or timezone.now()):
        imp = FxImport.objects.filter(source='cbuae', date=day, auto=True).exclude(status='done').first() or FxImport.objects.create(source='cbuae', date=day, auto=True)
        try:
            fill_cbuae(imp, fetch(day) if fetch else None)
            apply(imp)
            out[day.isoformat()] = imp.message
        except S.LedgerError as e:
            # a day the bank published nothing (a holiday) is done: the previous rates apply; a page that cannot be read is tried again
            imp.status, imp.message = ('done' if 'has no rates for this day' in e.message else 'failed'), e.message[:2000]
            imp.save(update_fields=['status', 'message'])
            out[day.isoformat()] = 'failed: ' + e.message
            if 'has no rates for this day' in e.message:
                empty.append(imp)
            if 'could not be read' in e.message:
                break   # the page is not reachable now – the next run tries these days again
    # v1.107.2 (QA 7/16) "no rates" on every day of the run is not a week of holidays: the page changed or answered an error page
    # ("Service Unavailable") – each day was marked done and never fetched again, so the company kept using old rates without a word.
    # Such days stay open (tried again next run) unless another day of the last week did get rates.
    if empty and not FxImport.objects.filter(source='cbuae', status='done', rows__0__isnull=False,
                                             date__gte=min(i.date for i in empty) - timedelta(days=7)).exists():
        note = ('No rates on the Central Bank\'s page for any day of the last week – the page may have changed or is not answering. '
                'ZEO tries again; meanwhile enter the rates on Accounting › Exchange rates.')
        for imp in empty:
            imp.status, imp.message = 'failed', note
            imp.save(update_fields=['status', 'message'])
            out[imp.date.isoformat()] = 'failed: ' + note
    return out
