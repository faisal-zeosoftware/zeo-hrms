"""v1.14.0 – Country packs: the resolved pack of the company and the helpers other apps use.

Other apps import these lazily and fall back to today's UAE behaviour when the app is not installed:

    try:
        from CountryPack.services import feature
        on = feature('wps_sif')
    except Exception:
        on = True

current_pack(schema_name=None) -> dict      the resolved pack (keys fixed by CONTRACT14)
label(key) / feature(key) / pack_code()    one caption / one switch / the pack code
is_national(nationality_name) -> bool      a national of the pack's country (Emirati for AE)
gratuity_amount(years, basic, termination, branch_id) -> Decimal   by the branch's country rule set
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import contextvars
import logging
import re
import time
from contextlib import contextmanager
from datetime import date as _date
from decimal import Decimal
from fractions import Fraction

from django.apps import apps
from django.core.cache import cache
from django.db import connection

from .packs import (AE_LABELS, CURRENCY_DECIMALS, FEATURE_KEYS, LABEL_KEYS, NEUTRAL_LEAVE_TYPES, PACK_ORDER, PACKS, pack_for_code,
                    pack_for_country, iso2_of, iso2)
from Translations.i18n import tr  # v1.15.0 language packs: messages in the user's language

log = logging.getLogger(__name__)
M = apps.get_model

CACHE_TTL = 300          # shared cache (redis in production)
LOCAL_TTL = 10           # per-process memo, so a report that asks for every employee does not go to the cache each time
_local = {}              # key -> (expires, value)
WPS_SIF_OFF = "The WPS SIF file is for UAE companies. Turn on 'WPS SIF' in Settings → Country settings if you need it."
TERMINATION_RESIGN = {'resignation'}


# ------------------------------------------------------------------ cache
def _schema(schema_name=None):
    return schema_name or getattr(connection, 'schema_name', None) or 'public'


def _ck(schema):
    return f'countrypack:v1:{schema}'


def clear_cache(schema_name=None):
    schema = _schema(schema_name)
    for k in [k for k in _local if k[0] == schema]:
        _local.pop(k, None)
    try:
        cache.delete(_ck(schema))
    except Exception:  # cache down: the local memo is cleared, the shared entry expires by itself
        log.warning('country pack cache could not be cleared for %s', schema)


def _memo(key, fn, ttl=LOCAL_TTL):
    hit = _local.get(key)
    now = time.monotonic()
    if hit and hit[0] > now:
        return hit[1]
    v = fn()
    if len(_local) > 5000:      # v1.59.0: keys carry the rule date – drop expired entries now and then
        for k in [k for k, h in _local.items() if h[0] <= now]:
            _local.pop(k, None)
    _local[key] = (now + ttl, v)
    return v


def on_company_saved(sender, instance, **kwargs):
    """post_save of UserManagement.company: the country (or currency) may have changed."""
    if getattr(instance, 'schema_name', None):
        clear_cache(instance.schema_name)


# ------------------------------------------------------------------ the company and its settings row
def _company(schema):
    C = M('UserManagement', 'company')
    return C.objects.select_related('country', 'currency').filter(schema_name=schema).first()


def _in_schema(schema, fn):
    if getattr(connection, 'schema_name', None) == schema:
        return fn()
    from django_tenants.utils import schema_context
    with schema_context(schema):
        return fn()


def _settings_row(schema):
    def get():
        try:
            S = M('CountryPack', 'CountryPackSettings')
            return S.objects.order_by('id').first()
        except Exception:  # table not migrated yet (company being created)
            return None
    return _in_schema(schema, get)


def _has_gratuity_table(schema):
    def get():
        try:
            return M('OrganisationManager', 'GratuityTable').objects.filter(is_active=True).exists()
        except Exception:
            return False
    return _in_schema(schema, get)


# ------------------------------------------------------------------ v1.59.0 the date the rules are read for
_RULE_DATE = contextvars.ContextVar('zeo_rule_date', default=None)


def rule_date():
    """The day whose legal rules apply: the day set by rules_on() (payroll: first day of the pay period, end of service:
    the last working day, provisions: the month end), else today."""
    d = _RULE_DATE.get()
    if d is None:
        from django.utils import timezone
        return _zt_today()
    return d


def rule_date_set():
    """True inside rules_on() (an outer caller – e.g. the payroll run – has fixed the day)."""
    return _RULE_DATE.get() is not None


@contextmanager
def rules_on(d):
    """with rules_on(date(2026, 9, 1)): … – the rule sets, statutory rates and legal rates of that day."""
    if d is not None and not isinstance(d, _date):
        try:
            d = _date.fromisoformat(str(d)[:10])
        except ValueError:
            d = None
    tok = _RULE_DATE.set(d)
    try:
        yield d
    finally:
        _RULE_DATE.reset(tok)


VERSION_PARTS = ('gratuity', 'annual_leave', 'overtime')


def policy_version(p, on=None):
    """The newest CountryPolicyVersion of a policy in force on the day (effective_from ≤ day), else None."""
    on = on or rule_date()
    try:
        return p.versions.filter(effective_from__lte=on).order_by('-effective_from').first()
    except Exception:   # table not migrated yet
        return None


# ------------------------------------------------------------------ rule sets (OrgStructure country policies)
def _norm_policy(p):
    out = {'id': p.pk, 'code': p.code, 'name': p.name, 'country_code': (p.country_code or '').upper(), 'weekend_days': list(p.weekend_days or []),
           'gratuity': dict(p.gratuity or {}), 'annual_leave': dict(p.annual_leave or {}), 'overtime': dict(getattr(p, 'overtime', None) or {}),
           'version': None}
    v = policy_version(p)
    if v is not None:
        for k in VERSION_PARTS:
            if getattr(v, k, None):
                out[k] = dict(getattr(v, k))        # a version replaces that part of the rule set as a whole
        out['version'] = {'id': v.pk, 'effective_from': v.effective_from.isoformat(), 'law_reference': v.law_reference,
                          'parts': [k for k in VERSION_PARTS if getattr(v, k, None)]}
    return out


def _seed(country_code):
    try:
        from OrgStructure.seed import STANDARD
    except Exception:
        return None
    for d in STANDARD:
        if d['country_code'] == (country_code or '').upper():
            return d
    return None


def _norm_seed(d):
    return {'id': None, 'code': d['code'], 'name': d['name'], 'country_code': d['country_code'], 'weekend_days': list(d['weekend_days']),
            'gratuity': dict(d['gratuity']), 'annual_leave': dict(d['annual_leave']), 'overtime': dict(d.get('overtime') or {}), 'version': None}


def _country_rule(country_code):
    """The active rule set of a country in this company (standard first), else the standard GCC set from the code, else None."""
    cc = iso2(country_code)
    if len(cc) != 2:
        return None
    try:
        CP = M('OrgStructure', 'CountryPolicy')
        p = CP.objects.filter(active=True, country_code=cc).order_by('-is_standard', 'id').first()
        if p is not None:
            return _norm_policy(p)
    except LookupError:
        pass
    d = _seed(cc)
    return _norm_seed(d) if d else None


def rule_set_for_branch(branch_id=None, schema_name=None):
    """Rule set in force for a branch: the one applied to the branch (OrgStructure), else the branch country's, else the
    company's (pack country). None = no rule set (neutral pack without one)."""
    schema = _schema(schema_name)

    def resolve():
        if branch_id:
            try:
                from OrgStructure.services import country_policy_for
                p = country_policy_for(branch_id)
                if p is not None:
                    return _norm_policy(p)
            except Exception:
                pass
            b = M('OrganisationManager', 'brnch_mstr').objects.filter(pk=branch_id).select_related('br_country').first()
            cc = iso2_of(getattr(b, 'br_country', None)) if b else ''
            if cc:
                r = _country_rule(cc)
                if r:
                    return r
        return company_rule_set(schema)
    return _memo((schema, 'rule', branch_id or 0, rule_date()), lambda: _in_schema(schema, resolve))


def company_rule_set(schema_name=None):
    schema = _schema(schema_name)
    p = current_pack(schema)
    cc = p['country_code'] if p['pack'] != 'GEN' else (p.get('_company_country_code') or '')
    return _in_schema(schema, lambda: _country_rule(cc))


# ------------------------------------------------------------------ the resolved pack
def _currency(comp, pack):
    cur = getattr(comp, 'currency', None) if comp else None
    if cur is None and comp is not None and comp.country_id:
        cur = M('Core', 'crncy_mstr').objects.filter(country_id=comp.country_id).order_by('id').first()
    if cur is not None:
        code = (cur.currency_code or '').upper()
        return {'code': code, 'symbol': cur.symbol or code, 'decimals': CURRENCY_DECIMALS.get(code, 2)}
    code = PACKS[pack]['currency'] or 'AED'
    return {'code': code, 'symbol': code, 'decimals': CURRENCY_DECIMALS.get(code, 2)}


def base_pack_code(comp):
    return pack_for_country(getattr(comp, 'country', None)) if comp is not None else 'AE'


def _nationality_word(country_code):
    try:
        from Core.management.commands.load_master_data import COUNTRIES
        for row in COUNTRIES:
            if row[1] == country_code:
                return row[6]
    except Exception:
        pass
    return ''


def _resolve(schema):
    comp = _company(schema) if schema and schema != 'public' else None
    row = _settings_row(schema) if comp is not None else None
    auto = base_pack_code(comp)
    override = (getattr(row, 'pack_override', '') or '').upper()
    code = override if override in PACKS else auto
    P = PACKS[code]
    country = getattr(comp, 'country', None) if comp else None
    cc = iso2_of(country) if country else 'AE'
    labels = dict(P['labels'])
    features = dict(P['features'])
    nat_words = list(P['nationality_words'])
    nat_exact = list(P['nationality_exact'])
    if code == 'GEN':
        word = _nationality_word(cc)
        if word:
            labels['nationals'] = word.title()
            labels['nationals_plural'] = f'{word.title()} nationals'
            nat_words.append(word.upper())
        if country is not None:
            nat_exact.append(country.country_name.upper())
        features['gratuity'] = _has_gratuity_table(schema) if comp is not None else False
    lo = {k: str(v) for k, v in ((getattr(row, 'label_overrides', None) or {}).items()) if k in labels and v not in (None, '')}
    fo = {k: bool(v) for k, v in ((getattr(row, 'feature_overrides', None) or {}).items()) if k in features and v is not None}
    defaults = {'labels': dict(labels), 'features': dict(features)}
    labels.update(lo)
    features.update(fo)
    out = {
        'pack': code,
        'country_code': cc if comp is not None else 'AE',
        'country_name': country.country_name if country is not None else 'United Arab Emirates',
        'currency': _currency(comp, code),
        'labels': {k: labels.get(k, '') for k in LABEL_KEYS},
        'features': {k: bool(features.get(k, False)) for k in FEATURE_KEYS},
        'rules': {'rule_set_id': None, 'rule_set_name': '', 'weekend_days': [5, 6]},
        'overridden': {'labels': sorted(k for k in lo if lo[k] != defaults['labels'].get(k)),
                       'features': sorted(k for k in fo if fo[k] != defaults['features'].get(k))},
        # internal (not part of the API payload)
        '_auto_pack': auto, '_defaults': defaults, '_company_country_code': cc if comp is not None else 'AE',
        '_nat_words': nat_words, '_nat_exact': nat_exact, '_id_format': P['id_format'], '_document_types': list(P['document_types']),
    }
    rcc = P['country_code'] if code != 'GEN' else out['_company_country_code']
    try:
        rule = _in_schema(schema, lambda: _country_rule(rcc)) if comp is not None else _norm_seed(_seed('AE'))
    except Exception:
        rule = None
    if rule:
        out['rules'] = {'rule_set_id': rule['id'], 'rule_set_name': rule['name'], 'weekend_days': rule['weekend_days']}
    return out


def current_pack(schema_name=None):
    """The resolved pack of the company (schema). Cached; cleared on a settings change or a company country change."""
    schema = _schema(schema_name)

    def load():
        try:
            v = cache.get(_ck(schema))
        except Exception:
            v = None
        if v is None:
            v = _resolve(schema)
            try:
                cache.set(_ck(schema), v, CACHE_TTL)
            except Exception:
                pass
        return v
    return _memo((schema, 'pack', 0), load)


def public_pack(p):
    """The API payload (CONTRACT14 keys only)."""
    return {k: v for k, v in p.items() if not k.startswith('_')}


def pack_code(schema_name=None):
    return current_pack(schema_name)['pack']


def label(key, schema_name=None):
    return current_pack(schema_name)['labels'].get(key, AE_LABELS.get(key, ''))


def feature(key, schema_name=None):
    return bool(current_pack(schema_name)['features'].get(key, True))


def is_ae(schema_name=None):
    return pack_code(schema_name) == 'AE'


def _country_leave(pack):
    """v1.73.23: the pack has a standard leave setup (LeavePolicy/country_setup.py)."""
    try:
        from LeavePolicy.country_setup import country_of
        return country_of(pack) is not None
    except Exception:   # noqa: BLE001  (the leave policy app not installed)
        return False


def is_national(nationality_name, schema_name=None):
    """A national of the pack's country. AE: 'Emirati' / 'UAE' / 'United Arab Emirates' (the rule the reports always used)."""
    n = str(nationality_name or '').strip().upper()
    if not n:
        return False
    p = current_pack(schema_name)
    return any(w in n for w in p['_nat_words']) or n in p['_nat_exact']


def id_format(schema_name=None):
    """'emirates_id' (AE), 'iqama' (SA) or None (no fixed format)."""
    return current_pack(schema_name)['_id_format']


# ------------------------------------------------------------------ gratuity
def _share(table, years):
    for r in table or []:
        lo, hi = r.get('from_year') or 0, r.get('to_year')
        if years >= lo and (hi is None or years < hi):
            s = float(r.get('share') or 0)
            for exact in (Fraction(1, 3), Fraction(2, 3)):      # 0.3333 / 0.6667 in the rule set = one third / two thirds
                if abs(s - float(exact)) < 0.001:
                    return float(exact)
            return s
    return 0.0


def _dated_gratuity_rows():
    try:
        from PayrollPlus.effective import gratuity_rows
        return gratuity_rows()
    except ImportError:
        return list(M('OrganisationManager', 'GratuityTable').objects.filter(is_active=True).order_by('minimum_value'))


def _table_rules():
    try:
        return [{'from_year': float(r.minimum_value) + 1, 'to_year': float(r.maximum_value) if r.maximum_value else None,
                 'days': float(r.termination_days), 'resign_days': float(r.resignation_days)}
                for r in _dated_gratuity_rows()]   # v1.67.12 (effective, item 64): the table in force on the rule day
    except Exception:
        return []


def gratuity_service_years(start, end, unpaid_days=0, branch_id=None, schema_name=None):
    """v1.20.2: eligible service in years from the joining day to `end` (both counted), less the unpaid days ÷ 365.
    The rule set's gratuity "service_basis" decides how the years are counted: "anniversary" (default – whole years by the
    calendar, the part year in days ÷ 365) or "days" (all days ÷ 365, as many payroll workbooks do)."""
    from EmpManagement.utils import service_years
    if not start or not end or end < start:
        return Decimal('0')
    rule = rule_set_for_branch(branch_id, schema_name) or {}
    if str((rule.get('gratuity') or {}).get('service_basis') or '') == 'days':
        yrs = Decimal((end - start).days + 1) / Decimal('365')
    else:
        yrs = Decimal(service_years(start, end))
    return max(yrs - Decimal(str(unpaid_days or 0)) / Decimal('365'), Decimal('0'))


def eos_daily_basis(schema_name=None):
    """v1.106.13 (QA 4/16) the company's End of service › Gratuity daily wage: 'basic_30' (basic ÷ 30, the default) or 'basic_365'
    (basic × 12 ÷ 365). The settlement followed it; the gratuity report always took × 12 ÷ 365 and the payroll accrual always ÷ 30 –
    the same employee had three figures (report 1.4 % below the settlement)."""
    try:
        from PayrollPlus.eos_settings import settings as _eos
        return 'basic_365' if _eos().get('gratuity_daily') == 'basic_365' else 'basic_30'
    except Exception:   # noqa: BLE001
        return 'basic_30'


def gratuity_breakdown(years, basic_monthly, termination='termination', branch_id=None, schema_name=None, wage_monthly=None, daily=None,
                       fixed_term=False):
    """{days, amount, per_year_days, daily, cap, rule_set, uae} – floats, amount and days rounded to 2 decimals.

    Slab {"from_year": 1, "to_year": 5, "days": 21} = 21 days for each year from the 1st to the 5th (fractions pro rata).
    Daily wage: basic × 12 / 365 for the UAE rule set (as the reports always did), else basic / 30 (a month's wage = 30 days).
    min_service_years: nothing below it (with a resignation share table, it is the share table that applies on resignation,
    and termination by the employer pays the full award for any service – Saudi Labour Law arts. 84–85)."""
    years = float(years or 0)
    basic = float(basic_monthly or 0)
    out = {'days': 0, 'amount': 0, 'per_year_days': 0.0, 'daily': 0.0, 'cap': None, 'rule_set': None, 'uae': False}
    if not feature('gratuity', schema_name):
        return out
    rule = rule_set_for_branch(branch_id, schema_name)
    if rule is None or not (rule.get('gratuity') or {}).get('slabs'):
        # neutral pack: only the company's own gratuity table (Organisation → Gratuity)
        slabs = _in_schema(_schema(schema_name), _table_rules)
        if not slabs:
            return out
        g = {'slabs': [{'from_year': s['from_year'], 'to_year': s['to_year'],
                        'days': s['resign_days'] if termination in TERMINATION_RESIGN else s['days']} for s in slabs], 'min_service_years': 0}
        out['rule_set'] = 'gratuity table'
        uae = False
    else:
        g = rule['gratuity']
        out['rule_set'] = rule['code']
        basis = str(g.get('daily_basis') or '')
        if not basis and rule['country_code'] == 'AE':   # v1.106.13 the company's EOS setting, as the settlement
            basis = '365' if eos_daily_basis(schema_name) == 'basic_365' else '30'
        uae = basis == '365'
    out['uae'] = uae
    slabs = g.get('slabs') or []
    daily = float(daily) if daily else (basic * 12 / 365 if uae else basic / 30)   # v1.59.0: a caller may keep its own daily wage
    # v1.31.0: India – 15 days per year on (basic + DA) / 26 (Payment of Gratuity Act): rule set "divisor": 26
    try:
        if g.get('divisor'):
            daily = basic / float(g['divisor'])
    except Exception:
        pass
    # the slab of the current service year (monthly accrual), also below the minimum service
    for s in slabs:
        lo = float(s.get('from_year') or 1) - 1
        hi = float(s['to_year']) if s.get('to_year') not in (None, '') else float('inf')
        if lo < max(years, 0.0001) <= hi:
            out['per_year_days'] = float(s.get('days') or 0)
    out['daily'] = daily
    cap = g.get('cap_years_of_pay')
    if cap:
        # v1.20.2: "cap_basis": "wage" = the cap is so many years of the full monthly wage (default: of the basic)
        cap_on = float(wage_monthly) if g.get('cap_basis') == 'wage' and wage_monthly else basic
        out['cap'] = cap_on * 12 * float(cap)
    if not years or not basic:
        return out
    shares = g.get('resignation_share')
    share = 1.0
    if shares and termination in TERMINATION_RESIGN:
        share = _share(shares, years)
        if share <= 0:
            return out
    elif not shares and years < _min_service(g, rule, fixed_term):
        return out
    days = 0.0
    for s in slabs:
        lo = float(s.get('from_year') or 1) - 1
        hi = float(s['to_year']) if s.get('to_year') not in (None, '') else float('inf')
        seg = min(years, hi) - lo
        if seg > 0:
            days += float(s.get('days') or 0) * seg
    amount = daily * days * share
    if cap:
        amount = min(amount, out['cap'])
    try:   # v1.31.0: absolute cap (India: ₹ 20,00,000)
        if g.get('cap_amount'):
            amount = min(amount, float(g['cap_amount']))
            out['cap'] = min(out['cap'], float(g['cap_amount'])) if out.get('cap') else float(g['cap_amount'])
    except Exception:
        pass
    out.update(days=round(days, 2), amount=round(amount, 2))
    return out


def _min_service(g, rule, fixed_term=False):
    """v1.106.17: the minimum service of the rule set; India – a fixed-term employee (Employee › Identity › contract type Limited)
    from 21/11/2025 (Code on Social Security 2020, s. 53): 1 year, pro rata."""
    m = float(g.get('min_service_years') or 0)
    try:
        if fixed_term and rule and rule.get('country_code') == 'IN' and _zt_today() >= _date(2025, 11, 21):
            m = min(m, 1.0)
    except Exception:   # noqa: BLE001
        pass
    return m


def gratuity_amount(years, basic_monthly, termination='termination', branch_id=None, schema_name=None):
    """End-of-service gratuity / award by the branch's country rule set (AE = 21 days' basic a year for 5 years, 30 after,
    nothing before 1 year, capped at 2 years' basic – the same figures as before country packs)."""
    return Decimal(str(gratuity_breakdown(years, basic_monthly, termination, branch_id, schema_name)['amount']))


def uae_version_daily(branch_id=None, schema_name=None):
    """v1.59.0: True when a dated version of the UAE gratuity is in force without its own "daily_basis" – the callers that
    always used basic ÷ 30 (end of service, payroll accrual) keep that daily wage, only the slabs / cap change."""
    try:
        r = rule_set_for_branch(branch_id, schema_name)
    except Exception:
        return False
    return bool(r and r.get('country_code') == 'AE' and r.get('version') and 'gratuity' in (r['version'].get('parts') or [])
                and not (r.get('gratuity') or {}).get('daily_basis'))


def uses_uae_gratuity(branch_id=None, schema_name=None):
    """True when the branch follows the UAE rule set – callers then keep their own (unchanged) UAE calculation."""
    try:
        if not feature('gratuity', schema_name):
            return False
        r = rule_set_for_branch(branch_id, schema_name)
        # v1.59.0: a dated version of the UAE gratuity in force → the rule set's slabs (the version) replace the fixed UAE ones
        if r and r.get('version') and 'gratuity' in (r['version'].get('parts') or []):
            return False
        return bool(r and r['country_code'] == 'AE')
    except Exception:
        log.exception('country pack: rule set lookup failed – UAE gratuity kept')
        return True


# ------------------------------------------------------------------ ID formats
def clean_iqama(v):
    """Saudi Iqama (residents, starts with 2) / national ID (Saudis, starts with 1): 10 digits."""
    s = re.sub(r'[\s\-]', '', str(v or ''))
    if not s:
        return ''
    if not s.isdigit() or len(s) != 10:
        raise ValueError(tr('Enter the Iqama / national ID as 10 digits.'))
    if s[0] not in '12':
        raise ValueError(tr('An Iqama number starts with 2 and a Saudi national ID with 1 – check the number.'))
    return s


def clean_generic_id(v, max_len=18):
    s = re.sub(r'\s+', ' ', str(v or '')).strip().upper()
    if not s:
        return ''
    if len(s) > max_len or not re.fullmatch(r'[A-Z0-9][A-Z0-9 /\-]*', s):
        raise ValueError(tr('Enter the ID number with up to {0} letters, digits and dashes.', max_len))
    return s


# ------------------------------------------------------------------ document types for a new company
def document_types_for_country(country):
    """Default document types of a new company in this country (AE: Emirates ID, Passport – as before)."""
    cc = iso2_of(country) if country is not None else ''
    code = pack_for_country(country) if country is not None else 'GEN'
    return list(PACKS[code]['document_types'])


# ------------------------------------------------------------------ report captions
_PHRASES_NON_AE = [
    ('UAE labour law: 21 / 30 days’ basic per year, capped at 2 years’ basic', 'by the country rule set in force'),
    ('(21 days’ basic a year, 30 after 5 years)', '(by the country rule set in force)'),
    ('+ GPSSA employer share 12.5% for UAE nationals.', ''),
    ('Employer pension – GPSSA', 'Employer pension'),
    ('and GPSSA pension', 'and employer pension'),
    ('UAE employee-file fields', 'employee-file fields'),
    ('Emiratisation', 'Nationals share'),
    (', labour card, work permit', ', work permit'),
]
_PROTECT = 'United Arab Emirates'


def report_replacements(schema_name=None):
    """[(old, new)] for captions built in Python. Empty for an AE company without changed captions."""
    p = current_pack(schema_name)

    def build():
        pairs = []
        if p['pack'] != 'AE':
            pairs += _PHRASES_NON_AE
            pairs += [('UAE nationals', p['labels']['nationals_plural']), ('UAE national', f"{p['labels']['nationals']} national")]
        for k in LABEL_KEYS:
            new = p['labels'].get(k) or ''
            if new and new != AE_LABELS[k]:
                pairs.append((AE_LABELS[k], new))
        if p['labels'].get('wps') and p['labels']['wps'] != AE_LABELS['wps']:   # v1.104.0 "WPS transfer list" → "Salary bank transfer list"
            pairs.append(('WPS transfer', p['labels']['wps']))
        cur = p['currency']['code']
        if cur and cur != 'AED':
            pairs.append(('AED', cur))
        seen, out = set(), []
        for a, b in sorted(pairs, key=lambda x: -len(x[0])):
            if a not in seen:
                seen.add(a)
                out.append((a, b))
        return out
    return _memo((_schema(schema_name), 'repl', 0), build)


def localize(text, pairs=None):
    if not text or not isinstance(text, str):
        return text
    pairs = report_replacements() if pairs is None else pairs
    if not pairs:
        return text
    s = text.replace(_PROTECT, '\x00')
    # v1.104.0 one pass, longest first: a phrase put in is not changed again by a later pair (and a caption already in the company's terms
    # stays as it is – "Gratuity" gave "Gratuity (Payment of Gratuity (Payment of Gratuity Act) Act)" when the text was localized twice)
    rx = _localize_rx(pairs)
    done = [(m.start(), m.end()) for m in rx[1].finditer(s)] if rx[1] is not None else []
    tbl = dict(pairs)
    s = rx[0].sub(lambda m: m.group(0) if any(a <= m.start() < b for a, b in done) else tbl.get(m.group(0), m.group(0)), s)
    return s.replace('\x00', _PROTECT).replace('  ', ' ').strip()


_RX = {}


def _localize_rx(pairs):
    key = tuple(pairs)
    if key not in _RX:
        def part(a):
            return (r'\b' if a[0].isalnum() else '') + re.escape(a) + (r'\b' if a[-1].isalnum() else '')
        keys = sorted({a for a, _b in pairs}, key=len, reverse=True)
        outs = sorted({b for _a, b in pairs if b and b not in dict(pairs)}, key=len, reverse=True)
        _RX[key] = (re.compile('|'.join(part(a) for a in keys)), re.compile('|'.join(part(b) for b in outs)) if outs else None)
    return _RX[key]


def localize_report(data):
    """Report payload (DashboardManagement ReportView): title, description, notes, column labels and row values that are exactly
    a UAE caption ("Emirates ID", "UAE national" …)."""
    pairs = report_replacements()
    if not pairs:
        return data
    exact = dict(pairs)
    for k in ('title', 'description'):
        if k in data:
            data[k] = localize(data[k], pairs)
    if data.get('notes'):
        data['notes'] = [n for n in (localize(n, pairs) for n in data['notes']) if n]
    for c in data.get('columns') or []:
        c['label'] = localize(c.get('label'), pairs)
    for r in data.get('rows') or []:
        if isinstance(r, dict):
            for k, v in r.items():
                if isinstance(v, str) and v in exact:
                    r[k] = localize(v, pairs)
    return data


# ------------------------------------------------------------------ apply defaults
UAE_COMPONENTS = [   # v1.26.0 – name, code, payroll category
    ('Housing Allowance', 'HOUSING', 'housing_allowance'),
    ('Transport Allowance', 'TRANSPORT', 'transport_allowance'),
    ('Food Allowance', 'FOOD', 'food_allowance'),
    ('Other Allowance', 'OTHER', 'other_allowance'),
]
DEFAULT_FORMULA_COMPONENTS = [   # v1.67.22 – name, code, payroll category, formula, description
    ('Overtime', 'OT', 'overtime', 'ot_hourly_rate * ot_weighted_hours',   # v1.107.9: payroll rule basis, else the company method (Payroll controls)
     'Approved overtime: hourly rate (payroll rule, or the method in Payroll controls) × hours × rate of the overtime policy'),
    ('Expense reimbursement', 'EXPREIMB', 'variable', 'expense_reimbursement_amount',
     'Approved expense reports set to be paid with the payroll'),
    ('Leave encashment', 'LVENC', 'leave_encashment', 'leave_encashment_amount', 'Approved leave encashment'),
]


def _weekday_fields():
    return ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']


def apply_defaults(user=None, schema_name=None, basic=False):
    """Loads the pack's defaults into the company: document types, the country rule set, leave types (only when the company
    has none) and the weekend of the rule set on the untouched default weekend calendar. Safe to run again."""
    schema = _schema(schema_name)
    p = current_pack(schema)
    added, kept = [], []

    def _hr_on():   # v1.67.8 (fixes) item 5
        try:
            from ZeoApps.services import is_active
            return bool(is_active('hrms'))
        except Exception:   # noqa: BLE001
            return True
    if not _in_schema(schema, _hr_on):
        # v1.67.8 (fixes) item 5: every default here is HR's or Payroll's (leave types, holidays, weekend, document types, the
        # labour-law rule set, salary components) – none without HR; they are loaded when HR is activated (ZeoApps.hrdefaults)
        return {'pack': p['pack'], 'added': [], 'kept': [], 'hr_off': True,
                'message': 'HR is not active in this company – the country defaults (leave types, public holidays, weekend, document '
                           'types) are loaded when HR is activated.'}

    def run():
        from django.db import transaction
        with transaction.atomic():
            # 1. document types
            DT = M('EmpManagement', 'document_type')
            Branch = M('OrganisationManager', 'brnch_mstr')
            branches = list(Branch.objects.all())
            for name in p['_document_types']:
                if DT.objects.filter(type_name__iexact=name).exists():
                    kept.append({'kind': 'Document type', 'name': name, 'detail': 'already there'})
                    continue
                d = DT.objects.create(type_name=name, description=f'Default {name} document type')
                d.branch.set(branches)
                added.append({'kind': 'Document type', 'name': name, 'detail': 'added for every branch'})
            # 2. the country rule set (Organisation → Country policies)
            cc = p['country_code'] if p['pack'] != 'GEN' else p['_company_country_code']
            seed = _seed(cc)
            rule_name = ''
            try:
                CP = M('OrgStructure', 'CountryPolicy')
                if seed and not CP.objects.filter(country_code=cc).exists():
                    row = CP(is_standard=True, **{k: v for k, v in seed.items()})
                    if CP.objects.filter(code=seed['code']).exists():
                        row = None
                    if row is not None:
                        row.save()
                        added.append({'kind': 'Country rule set', 'name': seed['name'], 'detail': 'Organisation → Country policies'})
                elif seed:
                    kept.append({'kind': 'Country rule set', 'name': seed['name'], 'detail': 'already there'})
                r = CP.objects.filter(active=True, country_code=cc).order_by('-is_standard', 'id').first() if cc else None
                rule = _norm_policy(r) if r else (_norm_seed(seed) if seed else None)
            except LookupError:
                rule = _norm_seed(seed) if seed else None
            rule_name = rule['name'] if rule else ''
            # 3. leave types – UAE: the UAE standard set (adds only what is missing, existing types are kept; v1.26.0 – before,
            #    nothing was loaded when the company had any leave type, and every new company has six); others: only when none
            LT = M('calendars', 'leave_type')
            if p['pack'] == 'AE':
                from LeavePolicy import setup as leave_setup
                res = leave_setup.load(user, basic=basic)   # v1.106.13 a new company: the law's leave types and the office basics only
                for n in res.get('created_leave_types', []):
                    added.append({'kind': 'Leave type', 'name': n, 'detail': 'UAE Labour Law'})
                if not res.get('created_leave_types'):
                    kept.append({'kind': 'Leave types', 'name': 'UAE standard leave types', 'detail': 'already there'})
            elif _country_leave(p['pack']):
                # v1.73.23 (item 154): SA / QA / OM / BH / KW / IN – the leave types of the country's labour law and the policy
                # "Standard staff (<country>)"; adds only what is missing (types matched by name), like the UAE set
                from LeavePolicy import country_setup as _cls
                res = _cls.load(p['pack'], user)
                for n in res.get('created_leave_types', []):
                    added.append({'kind': 'Leave type', 'name': n, 'detail': _cls.COUNTRIES[p['pack']]['law']})
                for n in res.get('created_policies', []):
                    added.append({'kind': 'Leave policy', 'name': n, 'detail': 'labour-law minimums – Leave › Policies'})
                if not res.get('created_leave_types'):
                    kept.append({'kind': 'Leave types', 'name': f'{_cls.COUNTRIES[p["pack"]]["country"]} standard leave types', 'detail': 'already there'})
            elif LT.objects.exists():
                kept.append({'kind': 'Leave types', 'name': f'{LT.objects.count()} leave types', 'detail': 'the company has leave types – not changed'})
            else:
                WF = M('calendars', 'LVApprovalWorkflow')
                for name, code, cat, typ, half, desc in NEUTRAL_LEAVE_TYPES:
                    t = LT.objects.create(name=name, code=code, type=typ, unit='days', negative=False, description=desc[:200], allow_half_day=half,
                                          include_weekend=True, include_holiday=True, leave_category=cat, use_common_workflow=False,
                                          include_dashboard=cat in ('annual', 'sick'), created_by=user)
                    if not WF.objects.filter(request_type=t).exists():
                        wf = WF.objects.create(request_type=t, approval_type=__import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind('Leave'), created_by=user)   # v1.88.0 (#203) "No approval" in a company with no approval by default
                        wf.branch.set(branches)
                    added.append({'kind': 'Leave type', 'name': name, 'detail': desc})
            # 4. v1.18.0 – UAE: the GPSSA pension deduction of Emirati employees (0 for everybody else)
            # v1.73.2 (test run): since v1.31 the statutory schemes below make the GPSSA components (ST_GPSSA employee / STE_GPSSA
            # employer), so a new company showed two "GPSSA (employee)" deductions. The old component is made only when the
            # statutory schemes are not available.
            try:
                from PayrollPlus import statutory as _st_chk   # noqa: F401
                _statutory_ok = True
            except Exception:
                _statutory_ok = False
            if p['pack'] == 'AE' and _statutory_ok:
                kept.append({'kind': 'Salary component', 'name': 'Pension – GPSSA (employee)', 'detail': 'made by the statutory scheme GPSSA (ST_GPSSA)'})
            elif p['pack'] == 'AE':
                SC = M('PayrollManagement', 'SalaryComponent')
                if SC.objects.filter(code='GPSSA').exists():
                    kept.append({'kind': 'Salary component', 'name': 'Pension – GPSSA (employee)', 'detail': 'already there'})
                else:
                    SC.objects.create(name='Pension – GPSSA (employee)', code='GPSSA', component_type='deduction', payroll_category='other_allowance',
                                      component_value_type='variable', formula='pension_salary * pension_employee_rate * is_national',
                                      deduct_leave=False, show_in_payslip=True, branch=branches[0] if len(branches) == 1 else None,
                                      description='Employee share of the GPSSA pension for UAE nationals (5 % / 11 % of basic + housing + transport)')
                    added.append({'kind': 'Salary component', 'name': 'Pension – GPSSA (employee)', 'detail': 'UAE nationals – Federal Decree-Law 57/2023'})
            # 4a. v1.31.0 – statutory schemes of the country (GOSI, GRSIA, PASI, SIO, PIFSS, EPF / ESI / PT / TDS …) and their
            #     salary components (employee deduction + hidden employer contribution)
            try:
                from PayrollPlus import statutory as _st
                a1, k1 = _st.seed(p['pack'], user)
                for n in a1:
                    added.append({'kind': 'Statutory scheme', 'name': n, 'detail': 'Payroll → Statutory schemes – verify the rate'})
                for n in k1:
                    kept.append({'kind': 'Statutory scheme', 'name': n, 'detail': 'already there'})
                a2, k2 = _st.apply_components(user)
                for n in a2:
                    added.append({'kind': 'Salary component', 'name': n, 'detail': 'statutory – formula stat_<code>_emp / _er'})
                for n in k2:
                    kept.append({'kind': 'Salary component', 'name': n, 'detail': 'already there'})
            except Exception as e:   # noqa: BLE001
                kept.append({'kind': 'Statutory schemes', 'name': '–', 'detail': f'not set: {e}'})
            # 4a. v1.106.10 (ESS check, open point 247.4): a new company had no Basic Salary component – a payroll run is refused
            #      without basic (1.106.7), and gratuity, leave salary, overtime and salary certificates are worked out from it
            try:
              with transaction.atomic():
                SC = M('PayrollManagement', 'SalaryComponent')
                if SC.objects.filter(payroll_category='basic').exists() or SC.objects.filter(code='BASIC').exists() \
                        or SC.objects.filter(name__iexact='Basic Salary').exists():
                    kept.append({'kind': 'Salary component', 'name': 'Basic Salary', 'detail': 'already there'})
                else:
                    SC.objects.create(name='Basic Salary', code='BASIC', component_type='addition', payroll_category='basic',
                                      component_value_type='fixed', deduct_leave=True, show_in_payslip=True, branch=None,
                                      description='Basic salary – fixed monthly amount (gratuity, leave salary and overtime are worked out from it)')
                    added.append({'kind': 'Salary component', 'name': 'Basic Salary', 'detail': 'fixed monthly amount'})
            except Exception as e:   # noqa: BLE001
                kept.append({'kind': 'Salary component', 'name': 'Basic Salary', 'detail': f'not set: {e}'})
            # 4b. v1.26.0 – UAE salary components every UAE payroll uses (Housing, Transport, Other / Food allowance)
            if p['pack'] == 'AE':
                SC = M('PayrollManagement', 'SalaryComponent')
                for name, code, cat in UAE_COMPONENTS:
                    if SC.objects.filter(code=code).exists() or SC.objects.filter(name__iexact=name).exists() \
                            or (cat == 'housing_allowance' and SC.objects.filter(payroll_category__in=('hra', 'housing_allowance')).exists()):   # v1.106.7 HRA = housing
                        kept.append({'kind': 'Salary component', 'name': name, 'detail': 'already there'})
                        continue
                    SC.objects.create(name=name, code=code, component_type='addition', payroll_category=cat, component_value_type='fixed',
                                      deduct_leave=True, show_in_payslip=True, branch=None,
                                      description=f'{name} – fixed monthly amount (UAE default)')
                    added.append({'kind': 'Salary component', 'name': name, 'detail': 'fixed monthly allowance'})
            # 4b2. v1.67.22 (integration test of a new company): the components that pay what other screens approve – approved
            #      overtime, expense reports "with the payroll" and approved leave encashments. Without them these were approved but
            #      never paid (1.67.15 open point 139.5). Added only when no component pays it yet (any code / name); amounts are
            #      worked out each run and are 0 when there is nothing approved. Overtime: basic wage per planned hour × the approved
            #      hours × their rate (UAE Decree-Law 33/2021 Art. 19: overtime on the basic wage with 25 % / 50 % – the rates come
            #      from the overtime policy); HR can change the formula.
            try:
              with transaction.atomic():   # own savepoint: a failure here never breaks the other defaults
                SC = M('PayrollManagement', 'SalaryComponent')
                for name, code, cat, formula, what in DEFAULT_FORMULA_COMPONENTS:
                    var = formula.split()[-1]
                    if SC.objects.filter(formula__icontains=var).exists() or SC.objects.filter(code=code).exists() \
                            or SC.objects.filter(name__iexact=name).exists() \
                            or (cat != 'variable' and SC.objects.filter(payroll_category=cat).exists()):
                        kept.append({'kind': 'Salary component', 'name': name, 'detail': 'already there'})
                        continue
                    comp = SC.objects.create(name=name, code=code, component_type='addition', payroll_category=cat, component_value_type='variable',
                                             formula=formula, deduct_leave=False, show_in_payslip=True, branch=None, description=what)
                    # every employee who already has a salary gets it (0 – worked out each run), as when a salary is entered later
                    ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
                    emp_ids = set(ESS.objects.filter(is_active=True).values_list('employee_id', flat=True))
                    ESS.objects.bulk_create([ESS(employee_id=e, component=comp, amount=0, is_active=True) for e in emp_ids], ignore_conflicts=True)   # (the component's own signal gives most of them)
                    added.append({'kind': 'Salary component', 'name': name, 'detail': what})
            except Exception as e:   # noqa: BLE001 – never block the other defaults
                kept.append({'kind': 'Salary component', 'name': 'Overtime / expense reimbursement / leave encashment', 'detail': f'not set: {e}'})
            # 4c. v1.26.0 – a payslip approval set-up for every branch that has none (no approval), so confirmed payslips
            #     reach the final pay sheet instead of disappearing; HR can change it in Payroll → Setup → Approval levels
            try:
                PW = M('PayrollManagement', 'PayslipApprovalWorkflow')
                covered = set(PW.objects.values_list('branch__id', flat=True))
                missing = [b for b in branches if b.pk not in covered]
                if missing:
                    wf = PW.objects.create(approval_type='no_approval')
                    wf.branch.set(missing)
                    added.append({'kind': 'Payslip approval', 'name': 'No approval', 'detail': ', '.join(b.branch_name for b in missing)})
            except (LookupError, Exception) as e:   # noqa: BLE001 – never block the other defaults
                kept.append({'kind': 'Payslip approval', 'name': '–', 'detail': f'not set: {e}'})
            # 4d. v1.26.0 – public holidays of the country in every holiday calendar without holidays
            try:
                from .holidays import seed_calendar
                HC = M('calendars', 'holiday_calendar')
                H = M('calendars', 'holiday')
                from datetime import date as _d
                for cal in HC.objects.all():
                    if H.objects.filter(calendar=cal).exists():
                        continue
                    a, _s = seed_calendar(cal, p['pack'], max(cal.year or _zt_today().year, _zt_today().year), user)
                    if a:
                        added.append({'kind': 'Public holidays', 'name': cal.calendar_title, 'detail': f'{len(a)} holidays'})
            except Exception as e:   # noqa: BLE001
                kept.append({'kind': 'Public holidays', 'name': '–', 'detail': f'not set: {e}'})
            # 5. weekend of the rule set on the default weekend calendar (only while it still has the standard Saturday–Sunday)
            if rule and rule.get('weekend_days'):
                want = set(int(d) for d in rule['weekend_days'])
                days = _weekday_fields()
                std = {5, 6}
                WC = M('calendars', 'weekend_calendar')
                for w in WC.objects.filter(description__startswith='Default Weekend Calendar'):
                    off = {i for i, d in enumerate(days) if getattr(w, d) == 'leave'}
                    full = all(getattr(w, d) in ('leave', 'fullday') for d in days)
                    if off == want:
                        kept.append({'kind': 'Weekend', 'name': w.description, 'detail': 'already ' + ', '.join(days[i].title() for i in sorted(want))})
                    elif off == std and full and not w.is_alternate:
                        for i, d in enumerate(days):
                            setattr(w, d, 'leave' if i in want else 'fullday')
                        w.save()
                        added.append({'kind': 'Weekend', 'name': w.description,
                                      'detail': ', '.join(days[i].title() for i in sorted(want)) + f' (from {rule_name})'})
                    else:
                        kept.append({'kind': 'Weekend', 'name': w.description, 'detail': 'changed by the company – not touched'})
    _in_schema(schema, run)
    clear_cache(schema)
    try:   # v1.67.6 (setup) item 3: the pack is fixed once its settings were applied
        _in_schema(schema, lambda: lock(p['pack'], user))
    except Exception:
        pass
    return {'pack': p['pack'], 'added': added, 'kept': kept,
            'message': (f'{len(added)} default(s) added.' if added else 'Nothing to add – the company already has the country defaults.')}


# ------------------------------------------------------------------ v1.67.6 (setup) item 3: the pack is locked
LOCK_KEY = 'country_pack_lock'


def lock(pack, user=None):
    """Record that the settings of `pack` were applied (leave types, the labour-law rule set, document types, the weekend): from
    now on the pack cannot be switched. The pack is written on the settings row too, so a later change of the company country
    does not move it either."""
    from django.utils import timezone
    CO = M('ZeoApps', 'CompanyOption')
    if CO.objects.filter(key=LOCK_KEY).exists():
        return False
    CO.objects.create(key=LOCK_KEY, value={'pack': pack, 'at': timezone.now().isoformat(), 'by': getattr(user, 'pk', None)})
    from .models import CountryPackSettings
    row = CountryPackSettings.get()
    if not row.pack_override:
        row.pack_override = pack
        row.save(update_fields=['pack_override', 'updated_at'])
    return True


def locked():
    """{pack, at} when the pack is locked, else None. A company whose defaults were applied before 1.67.6 (the labour-law rule
    set of the pack is there) counts as locked from now on."""
    try:
        CO = M('ZeoApps', 'CompanyOption')
        row = CO.objects.filter(key=LOCK_KEY).first()
        if row is not None:
            return row.value or {}
        CP = M('OrgStructure', 'CountryPolicy')
        p = current_pack()
        cc = p['country_code'] if p['pack'] != 'GEN' else p['_company_country_code']
        if cc and CP.objects.filter(country_code=cc).exists():
            lock(p['pack'])
            return CO.objects.filter(key=LOCK_KEY).first().value or {}
    except Exception:
        return None
    return None


def lock_refusal(new_pack_override):
    """The message when switching to `new_pack_override` is refused, else ''."""
    lk = locked()
    if not lk:
        return ''
    from .models import CountryPackSettings
    from .packs import PACKS
    row = CountryPackSettings.get()
    cur = (row.pack_override or '') or lk.get('pack', '')
    want = (new_pack_override or '') or current_pack()['_auto_pack']
    if want == cur:
        return ''
    from Translations.i18n import tr
    when = (lk.get('at') or '')[:10]
    try:
        y, m, d = when.split('-')
        when = f'{d}/{m}/{y}'
    except ValueError:
        pass
    return tr('The country pack is {0} – its settings were applied on {1} (leave types, the labour-law rule set, document types, weekend). '
              'It cannot be changed now: leave, payroll and documents of the company follow it. To work under another country, make a '
              'company for that country.', f"{cur} ({PACKS.get(cur, {}).get('name', cur)})", when)


def packs_list():
    return [{'code': c, 'name': PACKS[c]['name']} for c in PACK_ORDER]


def company_currency_code(schema_name=None):
    """v1.106.13 (QA 11) the company's currency code (its own, else its country's) – '' when it cannot be told"""
    try:
        return (current_pack(schema_name)['currency']['code'] or '').upper()
    except Exception:   # noqa: BLE001 – before the company is set up
        return ''


# v1.106.13 (QA 11) the settings of the apps whose "currency" is the company currency (they were made with AED in every country)
CURRENCY_SETTINGS = ('ZeoLedger.LedgerSettings', 'ZeoSales.SalesSettings', 'ZeoPurchase.PurchaseSettings', 'ZeoInventory.InvSettings',
                     'ZeoPOS.POSSettings', 'ZeoGarage.GarageSettings', 'ZeoCRM.CRMSettings', 'ZeoProperty.PropertySettings',
                     'ZeoMaintenance.MaintSettings', 'ZeoAssets.AssetSettings', 'ZeoProjects.ProjectsSettings', 'AssetPlus.AssetPlusSettings',
                     'ZeoAccounting.AccountingSettings', 'ExpenseManagement.ExpensePolicy')


APP_CURRENCY_SETTINGS = {'accounting': 'ZeoLedger.LedgerSettings', 'sales': 'ZeoSales.SalesSettings', 'purchase': 'ZeoPurchase.PurchaseSettings',
                         'inventory': 'ZeoInventory.InvSettings', 'pos': 'ZeoPOS.POSSettings', 'garage': 'ZeoGarage.GarageSettings',
                         'crm': 'ZeoCRM.CRMSettings', 'property': 'ZeoProperty.PropertySettings', 'maintenance': 'ZeoMaintenance.MaintSettings',
                         'assets': 'ZeoAssets.AssetSettings', 'projects': 'ZeoProjects.ProjectsSettings'}


def settings_in_aed(schema_name=None, labels=None):
    """[(label, settings row)] of the app settings of this company still in AED although the company currency is another one
    (labels: only these settings models)"""
    cur = company_currency_code(schema_name)
    if not cur or cur == 'AED':
        return cur, []
    from django.apps import apps as _apps
    out = []
    for label in (labels if labels is not None else CURRENCY_SETTINGS):
        try:
            m = _apps.get_model(label)
            for row in m.objects.filter(currency='AED'):
                out.append((label, row))
        except Exception:   # noqa: BLE001 – an app not installed / not migrated in this company
            continue
    return cur, out


def swap_currency(obj, schema_name=None):
    """Replaces the word AED in every string of a payload with the company currency (no change for AED companies)."""
    cur = current_pack(schema_name)['currency']['code']
    if not cur or cur == 'AED':
        return obj
    rx = re.compile(r'\bAED\b')

    def walk(o):
        if isinstance(o, str):
            return rx.sub(cur, o)
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o
    return walk(obj)
