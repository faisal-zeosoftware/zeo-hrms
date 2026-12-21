"""v1.106.16 QA 16/16 item 1 – the calculations of payroll and accounting against figures worked out by hand: salary component formulas,
a salary change inside a month, the Basic of an employee, the UAE gratuity (Federal Decree-Law 33/2021 Art. 51), the GCC VAT returns
(Saudi, Bahraini and Omani forms), zakat, the minimum top-up tax (Pillar Two), corporate tax and the month-end revaluation of a foreign-
currency invoice. Everything runs in one transaction that is rolled back, so the company is left as it was.

    ZEO_TEST_SCHEMA=<company schema> python manage.py shell < tests/qa16_calculations_test.py

With coverage (the calculation files):
    coverage run --include=PayrollManagement/formula.py,PayrollManagement/salary_dates.py,PayrollManagement/basic.py,ZeoLedger/gcc.py,ZeoLedger/currency.py \
        manage.py shell < tests/qa16_calculations_test.py && coverage report
"""
import os
import traceback
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS

from django.db import transaction
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or 'qa1'
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append((name, bool(ok), detail))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {detail}'))


class Rollback(Exception):
    pass


# ====================================================================== payroll formulas (no database)
def formulas():
    from PayrollManagement import formula as F
    calc = lambda f, v=None: F.calculate(f, v or {})   # noqa: E731
    v, e, _ = calc('basic_salary / 30 * paid_days', {'basic_salary': D('9000'), 'paid_days': D('28')})
    check('formula: 9,000 ÷ 30 × 28 days = 8,400.00', v == D('8400.00') and e is None, (v, e))
    v, e, _ = calc('IF(years_of_service >= 5 AND basic_salary > 1000, 100, 0)', {'years_of_service': 6, 'basic_salary': 5000})
    check('formula: IF with AND (written in capitals)', v == D('100.00'), (v, e))
    v, e, _ = calc('IF(grade = 1, 10, grade = 2, 20, 30)', {'grade': 2})
    check('formula: IF with several conditions, single = means equals', v == D('20.00'), (v, e))
    v, e, _ = calc('IF(a <> 1, 5, 6)', {'a': 1})
    check('formula: <> means not equal', v == D('6.00'), (v, e))
    v, e, _ = calc('ROUND(10 / 3, 2) + INT(7.9) + CEIL(7.1) + FLOOR(2.5) + ABS(-5)')
    check('formula: ROUND 3.33 + INT 7 + CEIL 8 + FLOOR 2 + ABS 5 = 25.33', v == D('25.33'), (v, e))
    v, e, _ = calc('MAX(1, 4, 2) + MIN(3, 9) + SUM(1, 2, 3) + AVG(2, 4)')
    check('formula: MAX 4 + MIN 3 + SUM 6 + AVG 3 = 16', v == D('16.00'), (v, e))
    v, e, _ = calc('round(2.345, 2) + Max(1, 2)')
    check('formula: functions in any case, half-up rounding (2.35 + 2)', v == D('4.35'), (v, e))
    v, e, _ = calc('BASIC_SALARY * 2', {'basic_salary': 10})
    check('formula: names in any case', v == D('20.00'), (v, e))
    v, e, w = calc('basic_salary / days_without_pay', {'basic_salary': 1000, 'days_without_pay': 0})
    check('formula: division by zero is 0 with a warning', v == D('0.00') and e is None and w, (v, e, w))
    v, e, w = calc('7 % 0')
    check('formula: remainder by zero is 0 with a warning', v == D('0.00') and w, (v, w))
    check('formula: 17 % 5 = 2', calc('17 % 5')[0] == D('2.00'))
    check('formula: WORKHOURS() is the hours worked', calc('WORKHOURS() * 2', {'worked_hours': D('7.5')})[0] == D('15.00'))
    check('formula: a comparison gives 1 or 0', calc('basic_salary > 100', {'basic_salary': 200})[0] == D('1.00'))
    check('formula: unknown name refused', 'Unknown name "salry"' in (calc('salry * 2')[1] or ''), calc('salry * 2'))
    check('formula: unknown function refused', 'Unknown function' in (calc('WORKDAYS(1)')[1] or ''), calc('WORKDAYS(1)'))
    check('formula: typing error refused', 'not complete' in (calc('(1 + 2')[1] or ''), calc('(1 + 2'))
    check('formula: empty refused', calc('  ')[1] == 'The formula is empty.')
    check('formula: IF with 2 arguments refused', 'IF needs' in (calc('IF(1, 2)')[1] or ''), calc('IF(1, 2)'))
    check('formula: quoted formula accepted', calc('"2 + 3"')[0] == D('5.00'))
    names, funcs, err = F.names_in('IF(ot_hours > 0, ot_hours * HRLY, 0) + ROUND(basic_salary, 2)')
    check('formula: names and functions read', names == {'ot_hours', 'HRLY', 'basic_salary'} and funcs == {'IF', 'ROUND'} and err is None, (names, funcs))
    check('formula: dotted names refused', F.names_in('emp.basic * 2')[2] is not None)
    check('formula: broken formula reported by names_in', F.names_in('1 +')[2] is not None)
    known = {'basic_salary': '', 'paid_days': '', 'HRA': ''}
    check('formula: a correct formula has no problems', F.problems('basic_salary / 30 * paid_days + HRA', known=known) == [])
    p = F.problems('basic_salry * 2', known=known)
    check('formula: a typo is reported with a suggestion', p and 'did you mean basic_salary' in p[0], p)
    p = F.problems('HRA + 1', own_code='HRA', known=known)
    check('formula: a component may not use itself', p and 'itself' in p[0], p)
    p = F.problems('ROUNDUP(basic_salary)', known=known)
    check('formula: an unknown function is reported with a suggestion', p and 'ROUNDUP' in p[0] and 'did you mean' in p[0], p)
    p = F.problems('IF(basic_salary, 1)', known=known)
    check('formula: wrong IF found by the trial run', p and 'IF needs' in p[0], p)
    check('formula: true / false allowed', F.problems('IF(True, 1, 0)', known=known) == [])
    check('formula: safe name of a code', F.safe_name(' Over Time 1.5 ') == 'Over_Time_1_5', F.safe_name(' Over Time 1.5 '))
    a = NS(pk=1, code='BAS', name='Basic', formula='')
    b = NS(pk=2, code='HRA', name='Housing', formula='BAS * 0.25')
    c = NS(pk=3, code='TOT', name='Total', formula='BAS + HRA + housing')
    order, cyc = F.order_components([c, b, a])
    check('formula: components ordered after the ones they use', [x.code for x in order] == ['BAS', 'HRA', 'TOT'] and not cyc, [x.code for x in order])
    x = NS(pk=4, code='X', name='X', formula='Y + 1')
    y = NS(pk=5, code='Y', name='Y', formula='X + 1')
    order, cyc = F.order_components([a, x, y])
    check('formula: a cycle is reported', [o.code for o in order] == ['BAS'] and {o.code for o in cyc} == {'X', 'Y'}, ([o.code for o in order], [o.code for o in cyc]))
    kn = F.known_names()
    check('formula: the variables and the company\'s components are known names', 'basic_salary' in kn and 'gratuity_days' in kn, len(kn))


# ====================================================================== salary valid on a day / in a month (no database)
def salary_dates():
    from PayrollManagement import salary_dates as SD
    check('salary dates: "March2027" = 1 March 2027', SD.parse_effective('March2027') == date(2027, 3, 1))
    check('salary dates: "Mar 2027" and "march-2027"', SD.parse_effective('Mar 2027') == date(2027, 3, 1) == SD.parse_effective('march-2027'))
    check('salary dates: an ISO date', SD.parse_effective('2027-03-15') == date(2027, 3, 15))
    check('salary dates: no date', SD.parse_effective('') is None and SD.parse_effective('soon') is None)
    row = NS(employee_id=1, component_id=1, amount=D('12000'), valid_from=None, valid_until=None)
    hist = NS(revisions=[{'old_amount': '10000', 'new_amount': '12000', 'effective_period': 'March2027'}], effective_period=None, new_amount=None,
              old_amount=None)
    ch = SD._changes(row, hist)
    check('salary dates: timeline old 10,000 → 12,000 from 1 March 2027', ch == [(None, D('10000')), (date(2027, 3, 1), D('12000'))], ch)
    check('salary dates: February 2027 pays the old amount', SD.amount_on(row, date(2027, 2, 28), ch) == D('10000'))
    check('salary dates: March 2027 pays the new amount', SD.amount_in_period(row, date(2027, 3, 1), date(2027, 3, 31), ch) == D('12000'))
    row2 = NS(employee_id=1, component_id=1, amount=D('12000'), valid_from=date(2027, 3, 16), valid_until=None)
    ch2 = SD._changes(row2, hist)
    # 15 days at 10,000 and 16 days at 12,000 of 31: (150,000 + 192,000) ÷ 31 = 11,032.258 → 11,032.26
    check('salary dates: increase from 16 March shared by days = 11,032.26', SD.amount_in_period(row2, date(2027, 3, 1), date(2027, 3, 31), ch2) == D('11032.26'),
          SD.amount_in_period(row2, date(2027, 3, 1), date(2027, 3, 31), ch2))
    segs = SD.segments(row2, date(2027, 3, 1), date(2027, 3, 31), ch2)
    check('salary dates: two segments 1–15 and 16–31 March', [(s[0].day, s[1].day, s[2]) for s in segs] == [(1, 15, D('10000')), (16, 31, D('12000'))], segs)
    later = NS(revisions=[{'old_amount': '10000', 'new_amount': '12000', 'effective_period': 'March2027'},
                          {'old_amount': '12000', 'new_amount': '11000', 'effective_period': 'February2027'}], effective_period=None, new_amount=None, old_amount=None)
    row3 = NS(employee_id=1, component_id=1, amount=D('11000'), valid_from=None, valid_until=None)
    ch3 = SD._changes(row3, later)
    check('salary dates: a later instruction from an earlier day replaces the later step', ch3 == [(None, D('10000')), (date(2027, 2, 1), D('11000'))], ch3)
    undated = NS(revisions=[{'old_amount': '10000', 'new_amount': '12000', 'effective_period': ''}], effective_period=None, new_amount=None, old_amount=None)
    check('salary dates: a change without a date applies to every month', SD._changes(row, undated) == [] and SD.amount_on(row, date(2020, 1, 1), []) == D('12000'))
    single = NS(revisions=[], effective_period='April2027', new_amount=D('12000'), old_amount=D('9000'))
    check('salary dates: a single history record without revisions', SD._changes(row, single) == [(None, D('9000')), (date(2027, 4, 1), D('12000'))])
    leaver = NS(employee_id=1, component_id=1, amount=D('3100'), valid_from=None, valid_until=date(2027, 3, 10))
    check('salary dates: valid until 10 March → share 10/31', SD.valid_share(leaver, date(2027, 3, 1), date(2027, 3, 31), []) == D(10) / D(31))
    check('salary dates: nothing after valid until', SD.amount_on(leaver, date(2027, 3, 11), []) == D('0'))
    check('salary dates: segment cut after valid until', len(SD.segments(leaver, date(2027, 3, 1), date(2027, 3, 31), [])) == 2)
    joiner = NS(employee_id=1, component_id=1, amount=D('3100'), valid_from=date(2027, 3, 21), valid_until=None)
    check('salary dates: valid from 21 March → share 11/31', SD.valid_share(joiner, date(2027, 3, 1), date(2027, 3, 31), []) == D(11) / D(31))
    check('salary dates: nothing before valid from', SD.amount_on(joiner, date(2027, 3, 20), []) == D('0'))
    check('salary dates: not valid in the period at all → 0', SD.valid_share(leaver, date(2027, 4, 1), date(2027, 4, 30), []) == D('0'))
    check('salary dates: an empty period', SD.segments(row, date(2027, 3, 31), date(2027, 3, 1), []) == [] and SD.valid_share(row, None, None, []) == D('1'))
    check('salary dates: empty period keeps the amount', SD.amount_in_period(row, date(2027, 3, 31), date(2027, 3, 1), []) == D('12000'))
    emp = NS(emp_joined_date=date(2027, 3, 10))
    check('salary dates: a joiner is employed from the joining day', SD.employed_window(emp, date(2027, 3, 1), date(2027, 3, 31)) == (date(2027, 3, 10), date(2027, 3, 31)))
    check('salary dates: text amounts read as 0 when empty', SD._d('') == D('0') and SD._d('x') == D('0'))


# ====================================================================== Basic (no database)
def basic():
    from PayrollManagement import basic as B
    comp = lambda cat, typ='addition', code='', name='': NS(payroll_category=cat, component_type=typ, code=code, name=name)   # noqa: E731
    rows = [NS(component=comp('basic', code='B1', name='Basic – hourly'), amount=8000), NS(component=comp('basic', code='B2', name='Basic adj.'), amount=500),
            NS(component=comp('basic', 'deduction', 'BD', 'Basic deduction'), amount=100), NS(component=comp('allowance', code='HRA', name='Housing'), amount=2500),
            NS(component=None, amount=999)]
    check('basic: two Basic-category lines add up (8,000 + 500), deductions left out', B.basic_from_rows(rows) == D('8500.00'), B.basic_from_rows(rows))
    check('basic: the Basic rows', len(B.basic_rows(rows)) == 2)
    old = [NS(component=comp('', code='BAS', name='Basic'), amount=7000), NS(component=comp('', code='HRA', name='Housing'), amount=2000)]
    check('basic: without a category the item named / coded Basic', B.basic_from_rows(old) == D('7000.00') and len(B.basic_rows(old)) == 1)
    check('basic: no Basic at all = 0', B.basic_from_rows([NS(component=comp('allowance', code='HRA'), amount=1)]) == D('0.00'))
    check('basic: the gratuity base is the Basic when only Basic is ticked', B.base_from_rows(rows, 'gratuity') == D('8500.00'), B.base_from_rows(rows, 'gratuity'))


# ====================================================================== gratuity (UAE rule set of the company)
def gratuity():
    from CountryPack import services as CP
    from DashboardManagement.reports import gratuity_uae
    g = CP.gratuity_breakdown(7, 10000)
    if not g.get('rule_set'):
        check('gratuity: the company has a gratuity rule set (skipped – none)', True)
        return
    # 5 × 21 + 2 × 30 = 165 days × 10,000 ÷ 30 = 55,000; cap 2 years' basic = 240,000
    check('gratuity: 7 years on 10,000 basic = 165 days = 55,000', g['days'] == 165.0 and g['amount'] == 55000.0, g)
    check('gratuity: the cap is 2 years\' basic', g['cap'] == 240000.0, g['cap'])
    check('gratuity: 30 days a year after the 5th year', g['per_year_days'] == 30.0)
    g3 = CP.gratuity_breakdown(3, 10000)
    check('gratuity: 3 years = 63 days = 21,000', g3['days'] == 63.0 and g3['amount'] == 21000.0, g3)
    check('gratuity: 21 days a year in the first 5 years', g3['per_year_days'] == 21.0)
    g0 = CP.gratuity_breakdown(0.5, 10000)
    check('gratuity: nothing below 1 year of service', g0['amount'] == 0, g0)
    g30 = CP.gratuity_breakdown(30, 10000)
    check('gratuity: 30 years capped at 240,000 (855 days would be 285,000)', g30['amount'] == 240000.0 and g30['days'] == 855.0, g30)
    gr = CP.gratuity_breakdown(7, 10000, 'resignation')
    check('gratuity: resignation pays the same award (UAE law since 2022)', gr['amount'] == 55000.0, gr)
    gd = CP.gratuity_breakdown(7, 10000, daily=10000 * 12 / 365)
    check('gratuity: daily wage basic × 12 ÷ 365 → 54,246.58', gd['amount'] == 54246.58, gd['amount'])
    check('gratuity: as a Decimal', CP.gratuity_amount(7, 10000) == D('55000.0'))
    check('gratuity: 7 years of service from 1 Jan 2020 to 31 Dec 2026', CP.gratuity_service_years(date(2020, 1, 1), date(2026, 12, 31)) == D('7'),
          CP.gratuity_service_years(date(2020, 1, 1), date(2026, 12, 31)))
    yrs = CP.gratuity_service_years(date(2020, 1, 1), date(2026, 12, 31), unpaid_days=73)
    check('gratuity: 73 unpaid days take 0.2 year off', yrs == D('6.8'), yrs)
    check('gratuity: no service when the end is before the start', CP.gratuity_service_years(date(2026, 1, 1), date(2025, 1, 1)) == D('0'))
    check('gratuity: the company\'s daily basis', CP.eos_daily_basis() in ('basic_30', 'basic_365'))
    check('gratuity report: 7 years = 165 days, 54,246.58 at × 12 ÷ 365', gratuity_uae(7, 10000) == (165, 54246.58), gratuity_uae(7, 10000))
    check('gratuity report: nothing below 1 year, capped at 240,000', gratuity_uae(0.5, 10000) == (0, 0) and gratuity_uae(30, 10000)[1] == 240000)


# ====================================================================== tax figures without the ledger
def tax_rules():
    from ZeoLedger import gcc
    r = gcc.zakat_rate(date(2025, 1, 1), date(2025, 12, 31))
    check('zakat rate: 2.5 % × 365 ÷ 354 = 2.5777 %', r.quantize(D('0.0001')) == D('2.5777'), r)
    t = gcc.top_up(2025, 10_000_000, 900_000, payroll=2_000_000, tangible=5_000_000, revenue_eur=800_000_000)
    # ETR 9 % → top-up 6 %; SBIE 2,000,000 × 9.6 % + 5,000,000 × 7.6 % = 572,000; excess 9,428,000 × 6 % = 565,680
    check('top-up tax: ETR 9 %, top-up 6 %', t['etr'] == D('9.00') and t['top_up_pct'] == D('6.00'), t)
    check('top-up tax: substance exclusion 572,000 (2025 rates 9.6 % / 7.6 %)', t['sbie'] == D('572000.00'), t['sbie'])
    check('top-up tax: 9,428,000 × 6 % = 565,680', t['top_up'] == D('565680.00') and t['in_scope'], t['top_up'])
    t2 = gcc.top_up(2025, 10_000_000, 900_000, revenue_eur=100_000_000)
    check('top-up tax: not in scope below EUR 750 million', not t2['in_scope'] and t2['top_up'] == 0, t2)
    t3 = gcc.top_up(2025, 0, 0)
    check('top-up tax: no income, no tax', t3['etr'] is None and t3['top_up'] == 0)
    t4 = gcc.top_up(2040, 1_000_000, 200_000, revenue_eur=800_000_000)
    check('top-up tax: ETR 20 % above 15 % → nothing; after 2032 5 % / 5 %', t4['top_up'] == 0 and t4['payroll_pct'] == 5, t4)
    check('UAE corporate tax: (1,000,000 − 375,000) × 9 % = 56,250', gcc.cit_estimate('AE', 1_000_000)['tax'] == D('56250.00'))
    check('UAE corporate tax: nothing up to 375,000', gcc.cit_estimate('AE', 300_000)['tax'] == D('0.00'))
    check('Oman income tax: 15 % of 100,000 = 15,000', gcc.cit_estimate('OM', 100_000)['tax'] == D('15000.00'))
    check('VAT due date: Saudi Arabia / Bahrain the last day of the next month', gcc.due_date('SA', date(2018, 2, 28)) == date(2018, 3, 31) == gcc.due_date('BH', date(2018, 2, 28)))
    check('VAT due date: Oman 30 days after the period', gcc.due_date('OM', date(2018, 2, 28)) == date(2018, 3, 30))


# ====================================================================== with the ledger (rolled back)
def ledger():
    from django.db.models import Sum
    from ZeoLedger import currency as C, gcc, services as S
    from ZeoLedger.models import Document, DocumentLine, EntryLine, FxRate, GLAccount, Journal, PartnerCurrency, Tax
    from ZeoMasters.models import Partner
    st = S.settings()
    st.lock_date = None
    st.save()
    base = S.base_currency()
    gen = Journal.objects.filter(kind='general').first()
    sale_j = Journal.objects.filter(kind='sale').first()
    buy_j = Journal.objects.filter(kind='purchase').first()
    inc = GLAccount.objects.filter(type='income', is_heading=False).exclude(control__in=('receivable', 'payable')).first()
    exp = GLAccount.objects.filter(type='expense', is_heading=False).exclude(control__in=('receivable', 'payable')).first()
    cust = Partner.objects.create(name='QA Calc Customer LLC', kind='company')
    supp = Partner.objects.create(name='QA Calc Supplier LLC', kind='company')

    # ---------------------------------------------------- GCC VAT return from posted documents
    vs = Tax.objects.filter(use='sale', treatment='SR', rate=5).first()
    vp = Tax.objects.filter(use='purchase', treatment='SR', rate=5).first()
    d0, d1 = date(2018, 2, 1), date(2018, 2, 28)
    if not (vs and vp and sale_j and buy_j) or EntryLine.objects.filter(date__gte=d0, date__lte=d1, tax__isnull=False).exists():
        check('VAT return (skipped – no 5 % sale / purchase VAT codes, or February 2018 has VAT lines)', True)
    else:
        inv = Document.objects.create(kind='invoice', partner=cust, date=date(2018, 2, 10), journal=sale_j)
        DocumentLine.objects.create(doc=inv, description='QA sale', qty=2, price=D('500'), tax=vs, account=inc)
        S.post_doc(inv)
        bill = Document.objects.create(kind='bill', partner=supp, date=date(2018, 2, 12), journal=buy_j)
        DocumentLine.objects.create(doc=bill, description='QA purchase', qty=1, price=D('400'), tax=vp, account=exp)
        S.post_doc(bill)
        inv.refresh_from_db()
        bill.refresh_from_db()
        check('VAT: invoice 2 × 500 + 5 % = 1,050', inv.total == D('1050.00'), inv.total)
        check('VAT: bill 400 + 5 % = 420', bill.total == D('420.00'), bill.total)
        boxes, net = gcc.vat_return('SA', d0, d1)
        bx = {b['box']: b for b in boxes}
        check('Saudi return: box 1 standard sales 1,000 / VAT 50', bx['1']['amount'] == D('1000.00') and bx['1']['vat'] == D('50.00'), bx['1'])
        check('Saudi return: box 7 standard purchases 400 / VAT 20', bx['7']['amount'] == D('400.00') and bx['7']['vat'] == D('20.00'), bx['7'])
        check('Saudi return: totals (box 6 = 1,000, box 12 = 400)', bx['6']['amount'] == D('1000.00') and bx['12']['amount'] == D('400.00'))
        check('Saudi return: net VAT due 50 − 20 = 30 (box 13 and 16)', net == D('30.00') and bx['13']['vat'] == D('30.00') and bx['16']['vat'] == D('30.00'), net)
        boxes, net2 = gcc.vat_return('SA', d0, d1, adjustments={'14': {'vat': 5}, '15': {'vat': 10}})
        check('Saudi return: correction + 5 and credit carried forward − 10 → 25', net2 == D('25.00'), net2)
        boxes, net = gcc.vat_return('BH', d0, d1)
        bx = {b['box']: b for b in boxes}
        check('Bahrain return: box 1 VAT 50, box 8 VAT 20, box 17 net 30', bx['1']['vat'] == D('50.00') and bx['8']['vat'] == D('20.00') and net == D('30.00'), (bx['1'], bx['8'], net))
        boxes, net = gcc.vat_return('OM', d0, d1)
        bx = {b['box']: b for b in boxes}
        check('Oman return: 1(a) VAT 50, 6(a) VAT 20, 7(c) net 30', bx['1a']['vat'] == D('50.00') and bx['6a']['vat'] == D('20.00') and net == D('30.00'), (bx['1a'], bx['6a'], net))
        try:
            gcc.vat_return('XX', d0, d1)
            check('VAT return: unknown form refused', False)
        except Exception as ex:   # noqa: BLE001
            check('VAT return: unknown form refused', 'Saudi' in str(ex), ex)

    # ---------------------------------------------------- zakat from the balance sheet (a quiet year: 2010)
    eq = GLAccount.objects.filter(type='equity', is_heading=False).first()
    assets = GLAccount.objects.filter(type='asset', is_heading=False, control='').exclude(pk=getattr(S.account('receivable'), 'pk', None))
    fa = (assets.filter(name__iregex=r'equipment|furniture|vehicle|fixed|machinery').order_by('code').first()
          or assets.exclude(name__iregex=r'suspense|bank|cash|vat').order_by('-code').first())
    # v1.107.2 (QA 1) a bank whose reconciliation is not locked past 2010: the entries of the quiet year are refused on a reconciled
    # bank (correctly) and the whole suite stopped on a company with reconciled statements
    _locked = Journal.objects.filter(recon_locked__gte=date(2010, 1, 1)).values('account_id')   # the lock is on the bank's account
    bank = Journal.objects.filter(kind='bank', account__isnull=False).filter(currency__in=['', base]).exclude(account_id__in=_locked).first()
    if not (eq and fa and bank and gen) or EntryLine.objects.filter(date__lte=date(2010, 12, 31)).exists():
        check('zakat (skipped – the company has entries before 2011 or no equity / asset account)', True)
    else:
        ba = bank.account
        S.make_entry(gen, date(2010, 1, 1), [{'account': ba, 'debit': D('100000')}, {'account': eq, 'credit': D('100000')}], narration='QA capital', manager=True)
        S.make_entry(gen, date(2010, 6, 1), [{'account': ba, 'debit': D('20000')}, {'account': inc, 'credit': D('20000')}], narration='QA income', manager=True)
        S.make_entry(gen, date(2010, 7, 1), [{'account': fa, 'debit': D('30000')}, {'account': ba, 'credit': D('30000')}], narration='QA asset', manager=True)
        st.zakat_accounts = {'add': [eq.code], 'deduct': [fa.code]}
        st.save()
        z = gcc.zakat(date(2010, 1, 1), date(2010, 12, 31))
        # additions 100,000 equity + 20,000 profit; deductions 30,000 asset; base 90,000 × 2.5 % × 365 ÷ 354 = 2,319.92
        check('zakat: book profit 20,000', z['book_profit'] == D('20000.00'), z['book_profit'])
        check('zakat: base 120,000 − 30,000 = 90,000', z['additions_total'] == D('120000.00') and z['deductions_total'] == D('30000.00') and z['base'] == D('90000.00'), z)
        check('zakat: 90,000 × 2.5777 % = 2,319.92', z['zakat'] == D('2319.92'), z['zakat'])
        check('zakat: filed within 120 days of the year end', z['file_by'] == date(2011, 4, 30), z['file_by'])
        z1 = gcc.zakat(date(2010, 1, 1), date(2010, 12, 31), adjusted_profit=200000)
        # the adjusted profit replaces the book profit in the additions: 100,000 + 200,000 − 30,000 = 270,000 × 2.5777 % = 6,959.75
        check('zakat: adjusted profit 200,000 → base 270,000, zakat 6,959.75', z1['base'] == D('270000.00') and z1['zakat'] == D('6959.75') and not z1['floor_used'], z1)
        z2 = gcc.zakat(date(2010, 1, 1), date(2010, 12, 31), adjusted_profit=200000, extra_deduct=300000)
        # deductions 330,000 > additions 300,000: the base is never below the adjusted profit → 200,000 × 2.5777 % = 5,155.37
        check('zakat: the base is never below the adjusted profit (200,000 → 5,155.37)', z2['floor_used'] and z2['base'] == D('200000.00') and z2['zakat'] == D('5155.37'), z2)
        st.zakat_accounts = {'add': [eq.code], 'deduct': [fa.code], 'expense': exp.code, 'payable': eq.code}
        st.save()
        zz, e = gcc.post_zakat(date(2010, 1, 1), date(2010, 12, 31))
        tot = e.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
        check('zakat posted: Dr expense / Cr payable 2,319.92', tot['d'] == tot['c'] == D('2319.92'), tot)

    # ---------------------------------------------------- foreign currency: revaluation, ageing, currency rules (2016)
    cur = 'USD' if base != 'USD' else 'EUR'
    FxRate.objects.create(currency=cur, date=date(2016, 5, 5), rate=D('3.6725'), rate_type='spot')
    FxRate.objects.create(currency=cur, date=date(2016, 5, 31), rate=D('3.7000'), rate_type='closing')
    st.reval_rate_type = 'closing'
    st.save()
    doc = Document.objects.create(kind='invoice', partner=cust, date=date(2016, 5, 5), currency=cur, journal=sale_j)
    DocumentLine.objects.create(doc=doc, description='QA export', qty=1, price=D('1000'), account=inc)
    S.post_doc(doc)
    doc.refresh_from_db()
    mine = [x for x in C.revalue_lines(date(2016, 5, 31)) if x.get('doc') == doc]
    # 1,000 USD booked at 3.6725 = 3,672.50; at the closing rate 3.7000 = 3,700.00; unrealised gain 27.50
    check('revaluation: 1,000 USD booked 3,672.50, revalued 3,700.00, gain 27.50',
          mine and mine[0]['booked'] == D('3672.50') and mine[0]['revalued'] == D('3700.00') and mine[0]['difference'] == D('27.50'), mine)
    res = C.revalue(date(2016, 5, 31))
    if res:
        e, rv = res
        tot = e.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
        check('revaluation: posted balanced and reversed the next day', tot['d'] == tot['c'] and rv.date == date(2016, 6, 1), (tot, rv.date))
        gain = e.lines.filter(account=S.account('fx_gain')).aggregate(c=Sum('credit'))['c'] or 0
        check('revaluation: the gain of this invoice on the exchange gain account', gain >= D('27.50'), gain)
        check('revaluation: not posted twice at the same date', not [x for x in C.revalue_lines(date(2016, 5, 31)) if x.get('doc') == doc])
    else:
        check('revaluation: posted', False, 'nothing posted')
    rows, tie = C.ageing_fx(date(2016, 5, 31))
    r = next((x for x in rows if x['partner'] == cust or getattr(x['partner'], 'pk', x['partner']) == cust.pk), None)
    check('ageing in both currencies: 1,000 USD, booked 3,672.50, today 3,700.00', r and r['open_currency'] == D('1000.00') and r['booked'] == D('3672.50')
          and r['today'] == D('3700.00') and r['0-30'] == D('1000.00'), r)
    check('ageing: tied to the receivable control account', 'difference' in tie, tie)
    PartnerCurrency.objects.create(partner=supp, currency=cur, fixed=True)
    check('currency rules: a supplier fixed to USD may not be billed in EUR', 'only in' in C.currency_problem(supp.pk, 'EUR'))
    check('currency rules: …but in USD', C.currency_problem(supp.pk, cur) == '')
    PartnerCurrency.objects.create(partner=cust, currency=cur, allowed='EUR, GBP')
    check('currency rules: a customer in USD, EUR and GBP', C.currency_problem(cust.pk, 'GBP') == '' and 'not JPY' in C.currency_problem(cust.pk, 'JPY'))
    check('currency rules: no rule, any currency', C.currency_problem(Partner.objects.create(name='QA Free', kind='company').pk, 'JPY') == '')
    st.rate_rights = 'manager'
    st.save()
    check('rate rights: only the finance manager types another rate', 'Only the finance manager' in C.rate_problem(D('3.75'), cur, date(2016, 5, 5), False))
    check('rate rights: the day\'s rate is fine for everyone', C.rate_problem(D('3.6725'), cur, date(2016, 5, 5), False) == '')
    check('rate rights: the finance manager may', C.rate_problem(D('3.75'), cur, date(2016, 5, 5), True) == '')
    draft = Document.objects.create(kind='invoice', partner=cust, date=date(2016, 5, 5), journal=sale_j)
    DocumentLine.objects.create(doc=draft, description='QA draft', qty=1, price=D('3672.50'), account=inc)
    C.change_currency(draft, cur, 'convert')
    ln = draft.lines.first() if hasattr(draft, 'lines') else DocumentLine.objects.filter(doc=draft).first()
    check('change currency: 3,672.50 AED converted to 1,000 USD at the invoice-date rate', draft.currency == cur and ln.price.quantize(D('0.01')) == D('1000.00'), ln.price)
    try:
        C.change_currency(draft, 'US')
        check('change currency: a wrong code refused', False)
    except Exception as ex:   # noqa: BLE001
        check('change currency: a wrong code refused', '3-letter' in str(ex), ex)
    try:
        C.change_currency(doc, base)
        check('change currency: a posted document refused', False)
    except Exception as ex:   # noqa: BLE001
        check('change currency: a posted document refused', 'draft' in str(ex), ex)

    # ---------------------------------------------------- reporting currency: the trial balance in USD at each entry's rate
    if EntryLine.objects.filter(date__lt=date(2010, 1, 1)).exists():
        check('reporting currency (skipped – the company has entries before 2010)', True)
        return
    FxRate.objects.create(currency=cur, date=date(2010, 1, 1), rate=D('3.6725'), rate_type='spot')
    st.reporting_currency = cur
    st.save()
    n = C.fill_reporting(date(2016, 12, 31))
    check('reporting currency: the earlier entries get their USD amounts', n >= 1, n)
    rc, tb = C.tb_reporting(date(2016, 5, 31))
    total = sum((x['reporting'] for x in tb), D('0'))
    check('reporting currency: the trial balance balances in USD', rc == cur and total == 0, total)
    line = EntryLine.objects.filter(entry=doc.entry, account=inc).first()
    # 3,672.50 AED of income at 3.6725 = 1,000.00 USD (a credit: −1,000)
    check('reporting currency: the invoice income is 1,000.00 USD', line and line.amount_reporting == D('-1000.00'), line and line.amount_reporting)


# ====================================================================== the employee's own figures (when the company has employees)
def employee_figures():
    from EmpManagement.models import emp_master
    from PayrollManagement import basic as B, salary_dates as SD
    e = emp_master.objects.filter(employeesalarystructure__is_active=True).distinct().first() if hasattr(emp_master, 'employeesalarystructure_set') else None
    if e is None:
        from PayrollManagement.models import EmployeeSalaryStructure as ESS
        r = ESS.objects.filter(is_active=True).select_related('employee').first()
        e = r.employee if r else None
    if e is None:
        check('employee figures (skipped – no employee with a salary in this company)', True)
        return
    b = B.basic_of(e)
    check('employee: Basic of the employee = Basic of the map', B.basic_map([e.pk])[e.pk] == b, b)
    check('employee: gratuity base of the employee = of the map', B.base_of(e, 'gratuity') == B.base_map([e.pk], 'gratuity')[e.pk])
    t = date.today()
    rows = SD.period_rows(e, t.replace(day=1), t)
    check('employee: the salary rows of this month', isinstance(rows, list) and all(hasattr(r, 'v1622_share') for r in rows), len(rows))


with schema_context(SCHEMA):
    try:
        formulas()
        salary_dates()
        basic()
        with transaction.atomic():
            try:
                gratuity()
                tax_rules()
                ledger()
                employee_figures()
            finally:
                transaction.set_rollback(True)
    except Exception:
        traceback.print_exc()
        RESULTS.append(('crashed', False, traceback.format_exc()[-500:]))
fails = [r for r in RESULTS if not r[1]]
print(f'\nFAIL: {len(fails)} of {len(RESULTS)}')
