"""1.106.16 – unit checks of the QA 1/16 fixes on 1.106.15 (nothing is kept: the one record made is rolled back):
    python manage.py shell < tests/release_1_106_16_test.py
Sales VAT codes where the books name them their own way (India, Oman), the order's VAT rate, a rule error of another app (400, not 500),
the sample-data sheet that puts the asset register in the books."""
from decimal import Decimal

from django.db import connection, transaction

RES = []


def check(name, ok, info=''):
    RES.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {str(info)[:300]}'))


# ---- 1, 2. Sales VAT codes – on a scratch set of tax codes inside a transaction that is rolled back
from UserManagement.models import company
sch = next((c.schema_name for c in company.objects.exclude(schema_name__in=('public', 'zeo_template')).order_by('id')
            if c.schema_name), None)
connection.set_schema(sch)


class _Rollback(Exception):
    pass


try:
    with transaction.atomic():
        from ZeoLedger.models import Tax
        from ZeoSales import services as S
        Tax.objects.all().update(is_active=False)
        Tax.objects.filter(code__in=('QA-GST18', 'QA-GST0')).delete()
        t18 = Tax.objects.create(code='QA-GST18', name='GST 18 % (test)', use='sale', treatment='SR', rate=18, is_active=True)
        Tax.objects.create(code='QA-GST0', name='GST exempt (test)', use='sale', treatment='EX', rate=0, is_active=True)
        has_sr = Tax.objects.filter(code='SR').exists()
        check('sale_tax_of("SR") is the company\'s standard-rated sales code', S.sale_tax_of('SR') == t18, S.sale_tax_of('SR'))
        check('a line with "SR" is accepted where no code is named SR', has_sr or S.tax_known('SR'))
        check('a code that does not exist ("XX9") is still refused', not S.tax_known('XX9'))
        check('"EX" is the exempt sales code', S.tax_known('EX'))
        check('the order takes the 18 % of that code, not 5 %', has_sr or S.vat_rate('SR') == Decimal(18), S.vat_rate('SR'))
        check('exempt: 0 %', S.vat_rate('EX') == 0)
        raise _Rollback
except _Rollback:
    pass
connection.set_schema_to_public()

# ---- 3. a rule error of a ZEO app is a 400 with its message
from zeo.exceptions import custom_exception_handler, _is_rule_error
from ZeoLedger.services import LedgerError
e = LedgerError('BNK Bank is reconciled up to 28/11/2026 – date the entry after it.', 'date')
r = custom_exception_handler(e, {})
check('LedgerError → 400 with its words and field', r is not None and r.status_code == 400 and 'reconciled' in r.data['detail'] and 'date' in r.data, getattr(r, 'data', None))
check('a plain KeyError is not taken for a rule error', not _is_rule_error(KeyError('x')))


class ZeoLikeError(Exception):
    pass


check('an error of a non-ZEO module is not taken for a rule error', not _is_rule_error(ZeoLikeError('x')))

# ---- 4. sample data: the asset register goes into the books after the feature is on
import inspect
from DataTools import demo_apps
src = inspect.getsource(demo_apps)
i, j = src.find("'asset_gl': True"), src.find('/do/post_books/')
check('sample data turns on "Fixed assets in the books" before "Post to the books"', 0 < i < j, (i, j))

print(f'\n{sum(1 for _, ok in RES if ok)} / {len(RES)} checks passed')
