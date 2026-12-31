"""v1.107.24 – Priority 4 (coverage of the calculations): the final settlement of a leaver (UAE), worked out again by hand from the
employee's own figures. Everything is rolled back.
Run: S=<UAE company schema> U=<administrator> python manage.py shell < tests/qa_p4_eos_1_107_24_test.py

UAE rules checked (Federal Decree-Law 33 of 2021): gratuity 21 days' basic wage a year for the first 5 years and 30 days a year after,
part years pro rata, nothing below 1 year, at most 2 years' basic (art. 51); the daily wage = basic ÷ 30 (the company's default setting);
pay in lieu of the notice not served at the full wage (art. 43); the salary of the last month on the 30-day basis; unused annual leave
paid on the basic wage (art. 29: 2 days a month in the first year after 6 months, 30 days a year after the first year)."""
import os
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_HALF_UP

from django.db import transaction
from django_tenants.utils import schema_context
from rest_framework.test import APIClient
from UserManagement.models import CustomUser

S = os.environ.get('S', 'olivetreekitchenllcdemo')
R = []


def rec(n, ok, d=''):
    R.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + ('' if ok else f'  – {str(d)[:900]}'), flush=True)


class RB(Exception):
    pass


def q2(x):
    return D(str(x)).quantize(D('0.01'), ROUND_HALF_UP)


def service_years(j, lwd):
    """whole years by the calendar, the part year in days ÷ 365 (both ends counted)"""
    y = lwd.year - j.year - (1 if (lwd.month, lwd.day) < (j.month, j.day) else 0)
    try:
        ann = j.replace(year=j.year + y)
    except ValueError:   # 29/02
        ann = j.replace(year=j.year + y, day=28)
    return D(y) + D((lwd - ann).days + 1) / D(365)


def hand_gratuity(years, basic):
    if years < 1:
        return D(0)
    days = D(21) * min(years, D(5)) + D(30) * max(years - D(5), D(0))
    return q2(min(D(basic) / 30 * days, D(basic) * 24))


c = APIClient(HTTP_HOST='localhost'); c.force_authenticate(CustomUser.objects.get(username=os.environ.get('U', 'adept_admin')))
LWD = date(date.today().year, date.today().month, 1) + timedelta(days=19)   # the 20th of this month
if LWD > date.today():
    LWD = date.today()
with schema_context(S):
    from EmpManagement.models import emp_master, EmployeeResignation
    busy = set(EmployeeResignation.objects.values_list('employee_id', flat=True))
    emps = [e for e in emp_master.objects.filter(is_active=True).exclude(emp_joined_date__isnull=True).order_by('emp_joined_date') if e.pk not in busy]
old = next((e for e in emps if service_years(e.emp_joined_date, LWD) > 5), None)
mid = next((e for e in emps if D(1) < service_years(e.emp_joined_date, LWD) < 5), None)
new = next((e for e in reversed(emps) if service_years(e.emp_joined_date, LWD) < 1), None)


def settle(emp, kind='termination', notice_date=None, notice_days=30):
    r = c.post(f'/payroll-plus/api/leavers/?schema={S}', {'employee': emp.pk, 'exit_type': kind, 'last_working_date': LWD.isoformat(),
                                                           'notice_date': (notice_date or LWD).isoformat(), 'notice_days': notice_days}, format='json')
    if r.status_code != 201:
        return None, r
    r2 = c.post(f'/payroll-plus/api/leavers/{r.json()["id"]}/calculate/?schema={S}', {}, format='json')
    return (r2.json() if r2.status_code == 200 else None), r2


def line(case, key):
    return next((x for x in case['settlement']['lines'] if x['key'] == key), None)


for label, emp, kind in (('more than 5 years, terminated', old, 'termination'), ('1–5 years, end of contract', mid, 'end_of_contract'), ('under 1 year, terminated', new, 'termination')):
    if emp is None:
        print(f'SKIP {label}: no such employee in {S}')
        continue
    try:
        with schema_context(S):
            with transaction.atomic():
                case, resp = settle(emp, kind)
                if case is None:
                    rec(f'{label}: leaver recorded and settlement calculated', False, (resp.status_code, resp.content[:400]))
                    raise RB()
                st = case['settlement']
                basic, wage = D(str(case['basic'])), D(str(case['wage']))
                yrs = service_years(emp.emp_joined_date, LWD)
                rec(f'{label} ({emp.emp_code}, joined {emp.emp_joined_date:%d/%m/%Y}): service {yrs:.2f} years = {st["service_years"]}',
                    abs(q2(yrs) - D(str(st['service_years']))) <= D('0.01'), (yrs, st['service_years']))
                g = line(case, 'gratuity')
                exp = hand_gratuity(yrs - D(str(st.get('unpaid_days') or 0)) / 365, basic)
                got = D(str(g['amount'])) if g else D(0)
                rec(f'{label}: gratuity {got} = by hand {exp} (21 / 30 days, basic {basic} ÷ 30, cap 2 years)', abs(got - exp) <= D('0.05'), (got, exp, g and g.get('calc')))
                s = line(case, 'salary')
                days = LWD.day if LWD.day <= 30 else 30
                exp_s = q2(wage * days / 30)
                rec(f'{label}: salary of the last month {s and s["amount"]} = wage {wage} × {days} ÷ 30 = {exp_s}', s and abs(D(str(s['amount'])) - exp_s) <= D('0.02'), s)
                n = line(case, 'notice')
                if kind == 'termination':
                    exp_n = q2(wage / 30 * 29)   # notice given on the last working day: 1 of 30 days served
                    rec(f'{label}: pay in lieu of notice {n and n["amount"]} = wage ÷ 30 × 29 = {exp_n}', n and abs(D(str(n['amount'])) - exp_n) <= D('0.02'), n)
                lv = line(case, 'leave')
                if lv:
                    lv_days = next((D(x.split(':')[-1].replace('days', '').strip()) for x in (lv.get('calc') or []) if x.startswith('balance on')), None)
                    if lv_days is not None:
                        exp_l = q2(basic / 30 * lv_days)
                        rec(f'{label}: unused leave {lv_days} days × basic ÷ 30 = {exp_l} ({lv["amount"]})', abs(D(str(lv['amount'])) - exp_l) <= D('0.01'), lv)
                        shown = [x for x in lv.get('calc') or [] if ' days = ' in x and ' × ' in x]
                        ok = False
                        if shown:
                            a, rest = shown[-1].split(' × ', 1)
                            b, tot_s = rest.split(' days = ', 1)
                            ok = q2(D(a.replace(',', '')) * D(b)) == D(tot_s.replace(',', ''))
                        rec(f'{label}: the leave line\'s working multiplies out ({shown[-1] if shown else None})', ok, lv.get('calc'))
                tot = sum((D(str(x['amount'])) for x in st['lines'] if x['kind'] == 'earning'), D(0)) - sum((D(str(x['amount'])) for x in st['lines'] if x['kind'] == 'deduction'), D(0))
                rec(f'{label}: net {st["net"]} = earnings − deductions {q2(tot)}', abs(q2(tot) - D(str(st['net']))) <= D('0.02'), (tot, st['net']))
                raise RB()
    except RB:
        pass
    except Exception as ex:   # noqa: BLE001
        import traceback
        rec(f'{label}: crashed', False, traceback.format_exc()[-1500:])

# ---------------------------------------------------------------- the gratuity rule itself (the company's UAE rule set)
with schema_context(S):
    from CountryPack.services import gratuity_amount
    br = emps[0].emp_branch_id_id if emps else None
    for yrs, basic, exp in ((D('0.9'), 10000, D('0')), (D('1'), 10000, D('7000')), (D('5'), 10000, D('35000')), (D('7'), 10000, D('55000')),
                            (D('25'), 10000, D('235000')), (D('30'), 10000, D('240000'))):
        got = gratuity_amount(yrs, basic, 'termination', branch_id=br, schema_name=S)
        rec(f'UAE gratuity {yrs} years, basic {basic:,}: {got} = {exp}', abs(D(str(got)) - exp) <= D('0.01'), got)

print(f'RESULT {R.count(True)} PASS {R.count(False)} FAIL', flush=True)
