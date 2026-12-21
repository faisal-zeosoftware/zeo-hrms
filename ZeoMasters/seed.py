"""v1.33.0 – standard masters per country: tax codes (VAT / GST), units of measure, payment terms. Only adds what is missing."""
from decimal import Decimal

from django.db import transaction

from .models import UOM, PaymentTerm, TaxCode

UOMS = [('PCS', 'Pieces', 'unit'), ('BOX', 'Box', 'unit'), ('SET', 'Set', 'unit'), ('KG', 'Kilogram', 'weight'), ('G', 'Gram', 'weight'),
        ('TON', 'Tonne', 'weight'), ('M', 'Metre', 'length'), ('CM', 'Centimetre', 'length'), ('SQM', 'Square metre', 'area'), ('SQFT', 'Square foot', 'area'),
        ('L', 'Litre', 'volume'), ('ML', 'Millilitre', 'volume'), ('HR', 'Hour', 'time'), ('DAY', 'Day', 'time'), ('MONTH', 'Month', 'time'),
        ('YEAR', 'Year', 'time'), ('JOB', 'Job / lump sum', 'other')]

TERMS = [('ADV', '100% in advance', 0, 'advance', 1), ('COD', 'On delivery', 0, 'net', 1), ('NET15', 'Net 15 days', 15, 'net', 1),
         ('NET30', 'Net 30 days', 30, 'net', 1), ('NET45', 'Net 45 days', 45, 'net', 1), ('NET60', 'Net 60 days', 60, 'net', 1),
         ('NET90', 'Net 90 days', 90, 'net', 1), ('5050', '50% advance, 50% on delivery', 0, 'advance', 2), ('PDC4', '4 post-dated cheques', 90, 'cheques', 4),
         # v1.89.0 (#198) the common UAE terms
         ('IMM', 'Immediate', 0, 'net', 1), ('EOM30', 'End of month + 30 days', 30, 'eom', 1), ('PDC3', '3 post-dated cheques (monthly)', 90, 'cheques', 3),
         ('PDC6', '6 post-dated cheques (monthly)', 180, 'cheques', 6), ('304030', '30% advance, 40% on delivery, 30% after 60 days', 0, 'split', 3)]
TERM_AR = {'ADV': 'مقدمًا بالكامل', 'COD': 'عند التسليم', 'NET15': 'صافي 15 يومًا', 'NET30': 'صافي 30 يومًا', 'NET45': 'صافي 45 يومًا', 'NET60': 'صافي 60 يومًا',
           'NET90': 'صافي 90 يومًا', '5050': '50% مقدمًا و50% عند التسليم', 'PDC4': '4 شيكات مؤجلة', 'IMM': 'فوري', 'EOM30': 'نهاية الشهر + 30 يومًا',
           'PDC3': '3 شيكات مؤجلة (شهرية)', 'PDC6': '6 شيكات مؤجلة (شهرية)', '304030': '30% مقدمًا، 40% عند التسليم، 30% بعد 60 يومًا'}
SPLIT = {'304030': [(30, 'advance', 0, 'Advance'), (40, 'delivery', 0, 'On delivery'), (30, 'invoice', 60, 'After 60 days')]}

# country → [(code, name, kind, rate, default)]
TAX = {
    # v1.107.2 (Retail test): VAT5I – shop shelf prices are with VAT; an item on VAT5 had 5 % added on top of its list price at the till
    'AE': [('VAT5', 'VAT 5%', 'vat', 5, True), ('VAT5I', 'VAT 5% – price includes VAT', 'vat', 5, False, True), ('VAT0', 'Zero-rated 0%', 'vat', 0, False),
           ('EXEMPT', 'Exempt', 'none', 0, False), ('OOS', 'Out of scope', 'none', 0, False)],
    'SA': [('VAT15', 'VAT 15%', 'vat', 15, True), ('VAT15I', 'VAT 15% – price includes VAT', 'vat', 15, False, True), ('VAT0', 'Zero-rated 0%', 'vat', 0, False),
           ('EXEMPT', 'Exempt', 'none', 0, False)],
    'OM': [('VAT5', 'VAT 5%', 'vat', 5, True), ('VAT5I', 'VAT 5% – price includes VAT', 'vat', 5, False, True), ('VAT0', 'Zero-rated 0%', 'vat', 0, False),
           ('EXEMPT', 'Exempt', 'none', 0, False)],
    'BH': [('VAT10', 'VAT 10%', 'vat', 10, True), ('VAT10I', 'VAT 10% – price includes VAT', 'vat', 10, False, True), ('VAT0', 'Zero-rated 0%', 'vat', 0, False),
           ('EXEMPT', 'Exempt', 'none', 0, False)],
    'QA': [('NOTAX', 'No VAT (not yet introduced)', 'none', 0, True)],
    'KW': [('NOTAX', 'No VAT (not yet introduced)', 'none', 0, True)],
    # v1.94.0 (#224) GST 2.0 from 22 September 2025: 5 % and 18 %, 40 % for luxury and sin goods; the 12 % and 28 % slabs removed
    'IN': [('GST18', 'GST 18%', 'gst', 18, True), ('GST5', 'GST 5%', 'gst', 5, False), ('GST40', 'GST 40% (luxury and sin goods)', 'gst', 40, False),
           ('GST0', 'GST 0% / exempt', 'gst', 0, False)],
    'GEN': [('STD', 'Standard tax', 'vat', 0, True), ('NOTAX', 'No tax', 'none', 0, False)],
}
VERIFY = 'Standard rates at the time of the release – verify with the tax authority before use.'


def seed(country='GEN', user=None):
    """Adds the missing standard masters; returns {added: [...], kept: n}."""
    country = (country or 'GEN').upper()
    rows = TAX.get(country) or TAX['GEN']
    added, kept = [], 0
    with transaction.atomic():
        for code, name, cat in UOMS:
            if UOM.objects.filter(code=code).exists():
                kept += 1
            else:
                UOM.objects.create(code=code, name=name, category=cat)
                added.append(f'Unit {name}')
        for code, name, days, kind, n in TERMS:
            if PaymentTerm.objects.filter(code=code).exists():
                kept += 1
                PaymentTerm.objects.filter(code=code, text_ar='').update(text_ar=TERM_AR.get(code, ''))   # v1.89.0 the Arabic printed text
            else:
                t = PaymentTerm.objects.create(code=code, name=name, days=days, kind='net' if kind == 'split' else kind, instalments=n, text_ar=TERM_AR.get(code, ''),
                                               is_default=(code == 'NET30' and not PaymentTerm.objects.filter(is_default=True).exists()))
                for i, (pct, basis, dd, lbl) in enumerate(SPLIT.get(code, [])):
                    t.lines.create(sequence=i + 1, percent=pct, basis=basis, days=dd, label=lbl)
                added.append(f'Term {name}')
        has_default = TaxCode.objects.filter(is_default=True, is_active=True).exists()
        for code, name, kind, rate, default, *more in rows:
            if TaxCode.objects.filter(code=code).exists():
                kept += 1
                continue
            TaxCode.objects.create(code=code, name=name, kind=kind, rate=Decimal(str(rate)), country=country, is_default=default and not has_default,
                                   inclusive=bool(more and more[0]))
            if default and not has_default:
                has_default = True
            added.append(f'Tax {name}')
    return {'added': added, 'kept': kept, 'note': VERIFY}


def country_code():
    """ISO code of the company's country pack (CountryPack) or GEN."""
    try:
        from CountryPack.services import pack_code
        return (pack_code() or 'GEN').upper()
    except Exception:
        return 'GEN'
