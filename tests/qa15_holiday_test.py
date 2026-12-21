"""v1.106.15 QA 15 retest – calculations on public holidays and weekends (leave days, attendance, working days, overtime).

Expected figures are worked out here from the company's OWN calendars (holiday calendar, weekend) and the leave type's own rules
(include weekend / include holiday), not from the code under test. Everything is rolled back. Needs a company whose holiday calendar
has public holidays in 2026 (the generated demo companies have the UAE ones). Never on a live company.
    ZEO_TEST_SCHEMA=<schema> python manage.py shell < tests/qa15_holiday_test.py
"""
import datetime as dt
import os
from django.db import transaction
from django_tenants.utils import schema_context
D = dt.date
S = os.environ.get('ZEO_TEST_SCHEMA', 'falconridgecontractingllcdemo')
R = []


def chk(ref, name, want, got):
    R.append((ref, 'PASS' if want == got else 'FAIL', name, want, got))


class RB(Exception):
    pass


with schema_context(S):
    from EmpManagement.models import emp_master
    from calendars.models import leave_type, employee_leave_request, Attendance
    from calendars.workdays import holiday_dates, weekend_names, working_days
    from calendars.utils import get_attendance_summary
    # v1.107.2 (QA 1) an employee whose days come from the weekend and holiday calendars only: a shift roster, override or pattern
    # makes a weekend day a working day (correctly) – the expected figures here are worked out from the calendars alone
    from calendars.workdays import day as _day

    def _plain(x):
        for a0, n in ((D(2026, 12, 1), 31), (D(2026, 3, 1), 31)):
            for i in range(n):
                if getattr(_day(x, a0 + dt.timedelta(days=i)), 'source', '') in ('roster', 'override', 'pattern'):
                    return False
        return True
    e = next((x for x in emp_master.objects.order_by('pk')[:40] if _plain(x)), None) or emp_master.objects.order_by('pk').first()
    print('HOL employee', e, '(plain calendars)' if _plain(e) else '(has shifts in the months tested)')
    hol = set(holiday_dates(e, D(2026, 1, 1), D(2026, 12, 31)))
    wk = weekend_names(e, D(2026, 12, 1))

    def expected(a, b, w, h, half=False):
        n, d = 0, a
        while d <= b:
            is_w, is_h = d.strftime('%A') in wk, d in hol
            if not ((is_w and not w) or (is_h and not h)):
                n += 1
            d += dt.timedelta(days=1)
        return 0.5 if (half and n) else n

    try:
        with transaction.atomic():
            base = leave_type.objects.filter(name='Casual Leave').order_by('pk').first()
            cases = [('HL-01', 'working days: Mon 30 Nov – Fri 4 Dec 2026 (National Day Wed/Thu)', D(2026, 11, 30), D(2026, 12, 4), False, False, False),
                     ('HL-02', 'calendar days except holidays: Sun 29 Nov – Sat 5 Dec 2026', D(2026, 11, 29), D(2026, 12, 5), True, False, False),
                     ('HL-03', 'holidays counted, weekends not: Mon 30 Nov – Fri 4 Dec 2026', D(2026, 11, 30), D(2026, 12, 4), False, True, False),
                     ('HL-04', 'every calendar day: Sun 29 Nov – Sat 5 Dec 2026', D(2026, 11, 29), D(2026, 12, 5), True, True, False),
                     ('HL-05', 'holidays on a weekend (Eid 20–22 Mar 2026): Thu 19 – Mon 23 Mar, working days', D(2026, 3, 19), D(2026, 3, 23), False, False, False),
                     ('HL-06', 'half day on a public holiday (2 Dec 2026)', D(2026, 12, 2), D(2026, 12, 2), False, False, True),
                     ('HL-07', 'half day on a working day (1 Dec 2026)', D(2026, 12, 1), D(2026, 12, 1), False, False, True),
                     ('HL-08', 'leave over New Year: Wed 31 Dec 2025 – Fri 2 Jan 2026, working days', D(2025, 12, 31), D(2026, 1, 2), False, False, False)]
            for ref, name, a, b, w, h, half in cases:
                lt = leave_type.objects.get(pk=base.pk)
                lt.pk = None
                lt.name, lt.code = f'QA holiday {ref}', f'QAH{ref[-2:]}'
                lt.include_weekend, lt.include_holiday = w, h
                lt.save()
                req = employee_leave_request(employee=e, leave_type=lt, start_date=a, end_date=b, reason='QA', dis_half_day=half,
                                             half_day_period='first_half' if half else None)
                got = req.calculate_leave_days()
                from LeavePolicy import engine as _lpe
                _line = _lpe.line_for(e, lt.pk)
                if _line is None and not half:   # the days that are paid / deducted must be the days the leave screen counts
                    chk(ref, name + ' – days paid = days counted', got, len(_lpe._req_days(req, None)))
                if ref == 'HL-08':   # a 2025 date: the 2026 calendar does not cover it – expected from the 2025 calendar, if any
                    hol |= set(holiday_dates(e, D(2025, 12, 1), D(2025, 12, 31)))
                chk(ref, name, expected(a, b, w, h, half), got)
            # attendance summary: holidays are "Holiday", not absences
            Attendance.objects.filter(employee=e, date__range=(D(2026, 11, 30), D(2026, 12, 4))).delete()
            employee_leave_request.objects.filter(employee=e, start_date__lte=D(2026, 12, 4), end_date__gte=D(2026, 11, 30)).delete()
            summ = get_attendance_summary(e, D(2026, 11, 30), D(2026, 12, 4))
            rows = summ[0] if isinstance(summ, tuple) else summ
            st = {str(x.get('date')): x.get('status') for x in (rows if isinstance(rows, list) else rows.get('summary', []))} if rows else {}
            chk('HL-09', 'attendance summary: 2 and 3 Dec 2026 are Holiday', ['Holiday', 'Holiday'], [st.get('2026-12-02'), st.get('2026-12-03')])
            chk('HL-10', 'attendance summary: no attendance on Mon, Tue, Fri = Absent, holidays not absent',
                ['Absent', 'Absent', 'Absent'], [st.get('2026-11-30'), st.get('2026-12-01'), st.get('2026-12-04')])
            # payroll's working-day base for December 2026 (23 weekdays − National Day 2 days)
            chk('HL-11', 'working days of December 2026', expected(D(2026, 12, 1), D(2026, 12, 31), False, False), len(working_days(e, D(2026, 12, 1), D(2026, 12, 31))))
            chk('HL-12', 'working days of March 2026 (Eid on Fri–Sun)', expected(D(2026, 3, 1), D(2026, 3, 31), False, False), len(working_days(e, D(2026, 3, 1), D(2026, 3, 31))))
            raise RB()
    except RB:
        pass

# overtime on a public holiday, a weekend and a working day (AttendancePlus daily engine), one day each, rolled back
with schema_context(S):
    from calendars.models import Attendance as _A, EmployeeOvertime as _EO, Shift as _Sh
    from AttendancePlus.models import Punch as _P, AttendanceDay as _AD
    _days = sorted(d for d in hol if d.weekday() < 5 and d.year == 2026)[-1:] + [D(2026, 12, 5)]   # last weekday holiday, a Saturday
    try:
        with transaction.atomic():
            emp_master.objects.filter(pk=e.pk).update(emp_ot_applicable=True)
            e.refresh_from_db()
            sh = _Sh.objects.order_by('pk').first()
            for d, kind in zip(_days, ['HOLIDAY', 'WEEKEND']):
                _A.objects.filter(employee=e, date=d).delete(); _EO.objects.filter(employee=e, date=d).delete(); _P.objects.filter(employee_id=e.pk, work_date=d).delete()
                _A.objects.create(employee=e, date=d, shift=sh, check_in_time=dt.time(8, 0), check_out_time=dt.time(18, 0))
                day = _AD.objects.filter(employee_id=e.pk, date=d).first()
                brk = (day.break_minutes if day else 0) or 0
                rows = list(_EO.objects.filter(employee=e, date=d).values_list('ot_type', 'hours'))
                chk('HL-13' if kind == 'HOLIDAY' else 'HL-14', f'{kind.lower()} {d}: 08:00–18:00 is all overtime of that type (10 h less the {brk}-minute unpaid break)',
                    [(kind, round((600 - brk) / 60, 2))], [(t, float(h)) for t, h in rows])
                chk('HL-13' if kind == 'HOLIDAY' else 'HL-14', f'{kind.lower()} {d}: rate higher than normal overtime', True, bool(day) and day.ot_rate > 1)
            raise RB()
    except RB:
        pass

# unpaid leave across a public holiday: calendar after the nightly recompute, and the December payslip (QA16R-10), rolled back
with schema_context(S):
    from calendars.models import AttendanceCalendar as _AC, employee_leave_request as _LR
    from django.db.models import Sum as _Sum
    from LeavePolicy import engine as _LP
    from AttendancePlus.engine import recompute_day as _recompute
    from PayrollManagement.models import PayrollRun as _Run, Payslip as _Slip
    _hd = sorted(d for d in hol if d.weekday() < 5 and d.year == 2026 and d.month == 12)
    if not _hd:
        R.append(('HL-15', 'BLOCKED', 'unpaid leave across a holiday', 'a weekday public holiday in December 2026', 'none in the calendar'))
    else:
        a = _hd[0] - dt.timedelta(days=1)
        while a.strftime('%A') in wk or a in hol:
            a -= dt.timedelta(days=1)
        b = _hd[-1] + dt.timedelta(days=1)
        while b.strftime('%A') in wk or b in hol:
            b += dt.timedelta(days=1)
        for ref, inc_h in (('HL-15', False), ('HL-16', True)):
            try:
                with transaction.atomic():
                    base = leave_type.objects.filter(name='Casual Leave').order_by('pk').first()
                    lt = leave_type.objects.get(pk=base.pk)
                    lt.pk = None
                    lt.name, lt.code, lt.type, lt.include_weekend, lt.include_holiday = f'QA unpaid {ref}', f'QAU{ref[-2:]}', 'unpaid', False, inc_h
                    lt.save()
                    _AC.objects.filter(employee=e, date__range=(D(2026, 12, 1), D(2026, 12, 31))).exclude(date__range=(a, b)).update(unpaid_fraction=0)
                    _AC.objects.filter(employee=e, date__range=(a, b)).delete()
                    _LR.objects.filter(employee=e, start_date__lte=b, end_date__gte=a).delete()
                    _LR.objects.bulk_create([_LR(employee=e, leave_type=lt, start_date=a, end_date=b, reason='QA', status='approved', document_number=f'QA-{ref}')])
                    req = _LR.objects.get(document_number=f'QA-{ref}')
                    _LP.sync_calendar(req, approved=True)
                    d = a
                    while d <= b:
                        _recompute(e, d)   # what the nightly attendance job does for each past day
                        d += dt.timedelta(days=1)
                    want = expected(a, b, False, inc_h)
                    got = float(_AC.objects.filter(employee=e, date__range=(a, b)).aggregate(t=_Sum('unpaid_fraction'))['t'] or 0)
                    chk(ref, f'unpaid leave {a} – {b} (holidays {"counted" if inc_h else "not counted"}): unpaid days after the nightly recompute', float(want), got)
                    if not inc_h:
                        run = _Run.objects.create(name='QA holiday run', month=12, year=2026, attendance_start_date=D(2026, 12, 1), attendance_end_date=D(2026, 12, 31))
                        if hasattr(run, 'employees'):
                            try:
                                run.employees.set([e])
                            except Exception:
                                pass
                        run.save()   # as the payroll screen: choose the employees, save – that processes the run
                        slip = _Slip.objects.filter(payroll_run=run, employee=e).first()
                        chk(ref, 'December payslip: days worked = days of the month − unpaid leave days', (31, 31 - want),
                            (slip.total_working_days, float(slip.days_worked)) if slip else None)
                    raise RB()
            except RB:
                pass
print('CAL weekend', sorted(wk), 'holidays', sorted(str(x) for x in hol))
for r in R:
    print('HOL', ' | '.join(map(str, r)))
print('HOL', sum(r[1] == 'PASS' for r in R), 'passed of', len(R))
