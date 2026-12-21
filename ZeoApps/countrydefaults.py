"""v1.105.4 – a new company gets the rules of its country in every app it activates (user request 29 Nov: "based on each country rules
chart of accounts have to be setup … all default settings also need to be activated").

The chart of accounts and the tax codes come from the Accounting pack of the country (ZeoLedger.app.suggest_pack): UAE (by industry),
Saudi Arabia, Bahrain, Oman, India; any other country the general chart without VAT. This module sets what the packs do not:
  Accounting   VAT registered (not in a country without VAT), the VAT / GST return period, the emirate of a UAE company (from its city),
               the financial year of the company master
  Property     the country (UAE rules: Ejari / Tawtheeq, rental index …) and the standard VAT rate on commercial rent
  Job Costing  the VAT rate on claims
"""
import logging

log = logging.getLogger(__name__)

VAT = {'AE': 5, 'SA': 15, 'BH': 10, 'OM': 5, 'QA': 0, 'KW': 0, 'IN': 18}
FY_START = {'IN': (4, 1)}   # v1.107.2 (QA 13) the statutory financial year where it is not the calendar year: India 1 April – 31 March
ALIASES = {'ARE': 'AE', 'SAU': 'SA', 'BHR': 'BH', 'OMN': 'OM', 'QAT': 'QA', 'KWT': 'KW', 'IND': 'IN'}
NAMES = (('emirates', 'AE'), ('saudi', 'SA'), ('bahrain', 'BH'), ('oman', 'OM'), ('qatar', 'QA'), ('kuwait', 'KW'), ('india', 'IN'))
EMIRATES = (('abu dhabi', 'AZ'), ('al ain', 'AZ'), ('dubai', 'DU'), ('sharjah', 'SH'), ('ajman', 'AJ'), ('umm al', 'UQ'), ('ras al', 'RK'),
            ('rak', 'RK'), ('fujairah', 'FU'))


def country_code(tenant):
    c = getattr(tenant, 'country', None)
    cc = (getattr(c, 'country_code', '') or '').upper()
    cc = ALIASES.get(cc, cc)
    if cc in VAT:
        return cc
    name = (getattr(c, 'country_name', '') or '').lower()
    return next((code for w, code in NAMES if w in name), cc)


def current_country():
    """v1.107.2 (QA 13) the country of the company being worked in (inside its schema): the company record of the schema – the tenant on
    the connection is not always the company (jobs, schema_context) – else the tax country of Accounting; 'AE' when unknown"""
    try:
        from django.db import connection
        from UserManagement.models import company as _C
        co = _C.objects.filter(schema_name=connection.schema_name).select_related('country').first()
        cc = country_code(co) if co else ''
        if cc:
            return cc
    except Exception:   # noqa: BLE001
        pass
    try:
        from ZeoLedger import services as _S
        return (getattr(_S.settings(), 'tax_country', '') or 'AE').upper()
    except Exception:   # noqa: BLE001
        return 'AE'


def emirate_of(tenant):
    place = ' '.join(str(x or '') for x in (getattr(tenant, 'city', ''), getattr(getattr(tenant, 'state', None), 'state_name', '') or getattr(tenant, 'state', ''),
                                             getattr(tenant, 'address_line1', ''), getattr(tenant, 'address_line2', ''))).lower()
    return next((code for w, code in EMIRATES if w in place), '')


def apply(tenant, keys):
    """inside the company's schema, after its apps are activated"""
    from .services import KIT_KEYS, kit
    cc = country_code(tenant)
    out = {'country': cc}
    rate = VAT.get(cc)
    if 'accounting' in keys:
        try:
            s = kit('accounting').settings()
            upd = []
            if rate is not None:
                s.vat_registered = rate > 0
                s.vat_period = 'monthly' if cc == 'IN' else 'quarterly'
                upd += ['vat_registered', 'vat_period']
            if cc == 'AE':
                em = emirate_of(tenant)
                if em and em != s.emirate:
                    s.emirate = em
                    upd.append('emirate')
            fy = getattr(tenant, 'financial_year', None)
            if fy:
                s.fy_start_month, s.fy_start_day = fy.month, fy.day
                upd += ['fy_start_month', 'fy_start_day']
            elif cc in FY_START and (s.fy_start_month or 1) == 1 and (s.fy_start_day or 1) == 1:
                # v1.107.2 (QA 13) a company that did not choose its financial year gets its country's: an Indian company's
                # books, GST periods and yearly numbers ran January – December instead of April – March
                s.fy_start_month, s.fy_start_day = FY_START[cc]
                upd += ['fy_start_month', 'fy_start_day']
            if upd:
                s.save(update_fields=upd)
            out['accounting'] = {k: getattr(s, k) for k in upd}
        except Exception:   # noqa: BLE001 – the company is made anyway; Settings › Accounting
            log.exception('country defaults of Accounting')
    if 'property' in keys and 'property' in KIT_KEYS:
        try:
            s = kit('property').settings()
            s.country = cc if cc in VAT else ''
            upd = ['country']
            if rate is not None:
                s.commercial_vat_percent = rate
                upd.append('commercial_vat_percent')
            s.save(update_fields=upd)
            out['property'] = {k: getattr(s, k) for k in upd}
        except Exception:   # noqa: BLE001
            log.exception('country defaults of Property')
    try:   # v1.106.13 (QA 11) the apps' currency is the company's: a Saudi company's Accounting, Sales, Inventory … were in AED
        from CountryPack.services import settings_in_aed
        cur, rows = settings_in_aed()
        for label, row in rows:
            row.currency = cur
            row.save(update_fields=['currency'])
        if rows:
            out['currency'] = {'code': cur, 'settings': sorted({l for l, _ in rows})}
    except Exception:   # noqa: BLE001
        log.exception('country defaults: currency')
    if 'jobcosting' in keys and rate is not None:
        try:
            s = kit('jobcosting').settings()
            s.vat_pct = rate
            s.save(update_fields=['vat_pct'])
            out['jobcosting'] = {'vat_pct': rate}
        except Exception:   # noqa: BLE001
            log.exception('country defaults of Job Costing')
    return out
