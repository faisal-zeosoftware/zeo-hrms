"""v1.62.0 people – Overtime and Late in / early out registers (Time › Attendance).

GET  api/overtime/?view=waiting|pending|approved|rejected|all&month=YYYY-MM&employee=&type=
        one row per overtime day (calendars.EmployeeOvertime): employee (name + code), date, OT hours (h:mm), type with its rate
        (Normal ×1.25 …), weighted hours, status (Waiting for approval / Approved / Rejected / Entered by HR / Paid in Oct 2026
        payroll), over the 2 h/day limit of UAE Labour Law Art. 19, who approved, what the signed-in user may do.
GET  api/overtime/stats/?month=   hours this month · waiting for me · approved not yet paid · days over 2 h
POST api/overtime/<id>/approve/   the reporting manager or HR (sets the row approved – payroll reads it as before)
POST api/overtime/<id>/reject/ {note}   keeps the row unapproved and records the rejection (OvertimeDecision)
GET  api/late-early/?view=waiting|pending|all&status=   late in / early out requests with names, type, stage, waiting for
POST api/late-early/<id>/approve|reject/ {note}   the current level (calendars LateinEarlyoutApproval)
How overtime hours, rates and pay are calculated is not changed here.
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import re
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps
from django.db.models import Q
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from Translations.i18n import tr

from . import engine as E
from .access import c as ctx, hr_employee_ids, is_hr, team_ids
from .models import AttendanceDay, OvertimeDecision

M = apps.get_model
OT_LABEL = {'NORMAL': 'Normal day', 'WEEKEND': 'Rest day', 'HOLIDAY': 'Public holiday', 'NIGHT': 'Night'}
OT_HR = {'change_employeeovertime', 'add_employeeovertime'}
MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']


def _person(e):
    if e is None:
        return ''
    n = ' '.join(x for x in [(e.emp_first_name or '').strip(), (e.emp_last_name or '').strip()] if x)
    return f'{n} ({e.emp_code})' if n else (e.emp_code or '')


def hm(hours):
    m = int(round(float(hours or 0) * 60))
    return f'{m // 60}:{m % 60:02d}'


def _ot_hr(request):
    x = ctx(request)
    return x.admin or bool(x.codes & OT_HR) or is_hr(request)


def _month(g):
    m = g.get('month') or ''
    if not m:   # v1.62.0 people: no month chosen = the last 31 days (a new month starts with an empty list otherwise)
        return _zt_today() - timedelta(days=31), _zt_today()
    try:
        y, mo = [int(x) for x in m.split('-')[:2]]
        d0 = date(y, mo, 1)
    except Exception:
        d0 = _zt_today().replace(day=1)
    d1 = (d0 + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return d0, d1


def overtime_rows(request, g):
    OT = M('calendars', 'EmployeeOvertime')
    d0, d1 = _month(g)
    if g.get('from'):
        d0 = date.fromisoformat(g['from'])
    if g.get('to'):
        d1 = date.fromisoformat(g['to'])
    qs = OT.objects.filter(date__range=(d0, d1))
    if not g.get('month') and not g.get('from') and not g.get('to'):
        # v1.86.1 (BUG-009): the standard list (the last 31 days) also shows the overtime HR entered in the last 31 days for an
        # earlier day – an entry for a day more than 31 days back was saved but never shown
        from django.db.models import Q as _Q
        from datetime import datetime as _dt, time as _tm
        since = timezone.make_aware(_dt.combine(_zt_today() - timedelta(days=31), _tm.min))
        qs = OT.objects.filter(_Q(date__range=(d0, d1)) | _Q(source='MANUAL', created_at__gte=since))
        d0 = min([d0] + list(qs.values_list('date', flat=True).order_by('date')[:1]))
    qs = qs.select_related('employee', 'approved_by')
    hr = _ot_hr(request)
    team = team_ids(request)
    x = ctx(request)
    if not x.admin:
        ids = hr_employee_ids(request) if hr else set()
        own = {x.emp.id} if x.emp else set()
        if hr and ids is None:
            pass
        else:
            qs = qs.filter(employee_id__in=(ids or set()) | team | own)
    if str(g.get('employee') or '').isdigit():
        qs = qs.filter(employee_id=int(g['employee']))
    if g.get('type'):
        qs = qs.filter(ot_type=g['type'])
    rows = list(qs.order_by('-date', 'employee__emp_code', 'pk')[:3000])
    dec = {(d.employee_id, d.date, d.ot_type): d for d in OvertimeDecision.objects.filter(date__range=(d0, d1))}
    days = {(a['employee_id'], a['date']): a for a in AttendanceDay.objects.filter(date__range=(d0, d1), employee_id__in={r.employee_id for r in rows})
            .values('employee_id', 'date', 'ot_rate', 'night_minutes')}
    P = M('PayrollManagement', 'Payslip')
    paid = set()
    try:
        for s in P.objects.filter(employee_id__in={r.employee_id for r in rows}, payroll_run__year__in={d0.year, d1.year}).values(
                'employee_id', 'payroll_run__year', 'payroll_run__month'):
            paid.add((s['employee_id'], int(s['payroll_run__year']), int(s['payroll_run__month'])))
    except Exception:
        pass
    from HRActions.names import user_names
    names = user_names({r.approved_by_id for r in rows if r.approved_by_id} | {d.by_id for d in dec.values() if d.by_id})
    rules = {}
    out = []
    for o in rows:
        e = o.employee
        t = o.ot_type or 'NORMAL'
        dd = days.get((o.employee_id, o.date)) or {}
        rate = dd.get('ot_rate')
        if not rate or rate == 1:
            try:
                if e.pk not in rules:
                    rules[e.pk] = E.rule_for(e)
                rate = E._ot_rate(e, rules[e.pk], t, night=bool(dd.get('night_minutes')))
            except Exception:
                rate = None
        h = Decimal(str(o.hours or 0))
        d = dec.get((o.employee_id, o.date, o.ot_type or ''))
        rejected = bool(d is not None and not o.approved and Decimal(str(d.hours)) >= h)
        manual = o.source == 'MANUAL'
        approved = bool(o.approved or manual)
        in_pay = (o.employee_id, o.date.year, o.date.month) in paid
        if rejected:
            stk, stl = 'rejected', tr('Rejected')
        elif approved and in_pay:
            stk, stl = 'paid', tr('Paid in {0} {1} payroll', tr(MONTHS[o.date.month - 1]), o.date.year)
        elif manual:
            stk, stl = 'approved', tr('Entered by HR')
        elif approved:
            stk, stl = 'approved', tr('Approved')
        else:
            stk, stl = 'pending', tr('Waiting for approval')
        mine = stk == 'pending' and (hr or e.pk in team)
        out.append({
            'id': o.pk, 'employee_id': e.pk, 'employee_display': _person(e), 'date': o.date,
            'hours': float(h), 'hours_hm': hm(h),
            'hours_label': hm(h) + (' · ' + tr('over 2 h') if h > 2 else ''),   # v1.62.0 people: UAE Art. 19 limit flagged in the list
            'type': t, 'type_label': tr(OT_LABEL.get(t, t.capitalize())),   # v1.67.16: were inside the comment above – search by text failed
            'rate': float(rate) if rate else None,
            'type_rate': f"{tr(OT_LABEL.get(t, t.capitalize()))} ×{Decimal(str(rate)).normalize():f}" if rate else tr(OT_LABEL.get(t, t)),
            'weighted_hm': hm(h * Decimal(str(rate))) if rate else '',
            'source_label': tr('Attendance') if o.source == 'ATTENDANCE' else tr('Entered by HR'),
            'status': stk, 'status_label': stl, 'over_limit': h > 2,
            'approved_by': names.get(o.approved_by_id, '') if o.approved_by_id else '',
            'decided_by': names.get(d.by_id, '') if d is not None and d.by_id else '', 'note': d.note if d is not None else '',
            'can_act': bool(mine), 'can_reject': bool((hr or e.pk in team) and not manual and stk in ('pending', 'approved')),
            'source': o.source, 'can_delete': bool(hr and manual and stk != 'paid'),   # v1.67.16: HR's own entry until it is paid
        })
    view = g.get('view', 'all')
    if view == 'waiting':
        out = [r for r in out if r['can_act']]
    elif view in ('pending', 'approved', 'rejected', 'paid'):
        out = [r for r in out if r['status'] == view]
    q = (g.get('q') or g.get('search') or '').lower().strip()
    if q:
        out = [r for r in out if q in f"{r['employee_display']} {r['type_label']}".lower()]
    return out


class OvertimeView(APIView):
    """GET the register; POST {employee, date, hours (2.5 or 2:30), ot_type, note} – v1.67.16 (bug list 11/11 item 5): HR enters
    overtime by hand (worked off the clock, on a site without a device). Kept as "Entered by HR" (source MANUAL): approved,
    paid with the payroll of its month, never changed by the attendance recalculation. DELETE <id>/ removes such an entry
    while it is not paid."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(overtime_rows(request, request.query_params))

    def post(self, request):
        OT = M('calendars', 'EmployeeOvertime')
        Emp = M('EmpManagement', 'emp_master')
        if not _ot_hr(request):
            return Response({'detail': tr('Only HR enters overtime.')}, status=403)
        d = request.data
        err = {}
        e = Emp.objects.filter(pk=d.get('employee')).first() if str(d.get('employee') or '').isdigit() else None
        ids = hr_employee_ids(request)
        if e is None or (not ctx(request).admin and ids is not None and e.pk not in ids):
            err['employee'] = [tr('Choose the employee.')]
        try:
            day = date.fromisoformat(str(d.get('date') or '')[:10])
            if day > _zt_today():
                err['date'] = [tr('Overtime cannot be entered for a future day.')]
        except ValueError:
            day = None
            err['date'] = [tr('Enter the date.')]
        raw = str(d.get('hours') or '').strip()
        hours = None
        try:
            if ':' in raw:
                hh, mm = raw.split(':', 1)
                hours = (Decimal(int(hh)) + Decimal(int(mm)) / 60).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
            elif raw:
                hours = Decimal(raw).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
        except Exception:   # noqa: BLE001
            hours = None
        if hours is None or hours <= 0 or hours > 12:
            err['hours'] = [tr('Enter the hours – more than 0 and at most 12 (for example 2:30 or 2.5).')]
        t = str(d.get('ot_type') or 'NORMAL').upper()
        if t not in dict(OT.OT_TYPE_CHOICES):
            err['ot_type'] = [tr('Choose the kind of day.')]
        # 1.107.10 (F-33, Dunefield 1.107.9 test): "Normal day" overtime on the employee's rest day or a public holiday was saved and
        # paid at the normal rate (1.25 instead of the rest-day / holiday rate). The kind of day must match the employee's calendar.
        if not err and t == 'NORMAL':
            try:
                from calendars.utils import get_employee_weekend_days, get_employee_holidays
                if day in set(get_employee_holidays(e, day, day) or []):
                    err['ot_type'] = [tr('{0:%d/%m/%Y} is a public holiday for {1} – choose Public holiday.', day, _person(e))]
                elif day.strftime('%A') in set(get_employee_weekend_days(e, day) or []):
                    err['ot_type'] = [tr('{0:%d/%m/%Y} is a rest day for {1} – choose Rest day.', day, _person(e))]
            except Exception:   # noqa: BLE001 – the calendar check never blocks an entry by failing
                import logging
                logging.getLogger(__name__).exception('overtime kind-of-day check')
        if not err and OT.objects.filter(employee=e, date=day, ot_type=t).exists():
            err['date'] = [tr('{0} already has {1} overtime on this day – change or approve that row.', _person(e), tr(OT_LABEL.get(t, t)).lower())]
        late = None   # 1.107.7 (F-32): overtime of a month already paid – "Add to <month> salary" (AttendancePlus.late_ot)
        if not err:
            try:
                from . import late_ot
                from LeavePolicy.paid_period import KEY, CHOICE
                late = late_ot.closed_payslip(e, day)
                if late is not None:
                    if str(d.get(KEY) or '') != CHOICE:
                        return Response(late_ot.ask(e, day, late, hours, t), status=409)
                elif late_ot.any_payslip(e, day):   # a payroll of the month made but not processed yet – as before
                    err['date'] = [tr('The payroll of this month is already made for the employee – enter the overtime in the next month.')]
            except Exception:   # noqa: BLE001 – if the check itself fails, refuse as before rather than record unpaid overtime
                import logging
                logging.getLogger(__name__).exception('late overtime check')
                late = None
                err['date'] = [tr('The payroll of this month is already made for the employee – enter the overtime in the next month.')]
        if err:
            return Response(err, status=400)
        o = OT.objects.create(employee=e, date=day, ot_type=t, slab='OT', hours=hours, approved=True, approved_by=request.user,
                              source='MANUAL', created_by=request.user)
        if late is not None:
            try:
                from . import late_ot
                late_ot.write_arrear(o, late, user_id=request.user.pk)
            except Exception:   # noqa: BLE001
                import logging
                logging.getLogger(__name__).exception('late overtime arrear')
        note = str(d.get('note') or '').strip()
        if note:
            OvertimeDecision.objects.update_or_create(employee_id=e.pk, date=day, ot_type=t, defaults={
                'hours': hours, 'status': 'approved', 'note': note[:255], 'by_id': request.user.pk})
        rows = [r for r in overtime_rows(request, {'from': day.isoformat(), 'to': day.isoformat(), 'employee': str(e.pk)}) if r['id'] == o.pk]
        return Response(rows[0] if rows else {'id': o.pk}, status=201)


class OvertimeOneView(APIView):
    """DELETE – v1.67.16: removes overtime HR entered by hand, while its payroll is not made."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, pk):
        OT = M('calendars', 'EmployeeOvertime')
        o = OT.objects.filter(pk=pk).first()
        if o is None:
            return Response({'detail': tr('Overtime not found.')}, status=404)
        ids = hr_employee_ids(request) if _ot_hr(request) else set()
        if not (_ot_hr(request) and (ctx(request).admin or ids is None or o.employee_id in ids)):
            return Response({'detail': tr('Only HR removes overtime.')}, status=403)
        if o.source != 'MANUAL':
            return Response({'detail': tr('Overtime from attendance is not deleted – reject it instead.')}, status=400)
        P = M('PayrollManagement', 'Payslip')
        if P.objects.filter(employee_id=o.employee_id, payroll_run__year=o.date.year, payroll_run__month=o.date.month).exists():
            return Response({'detail': tr('Already in the payroll of that month – it cannot be removed.')}, status=400)
        OvertimeDecision.objects.filter(employee_id=o.employee_id, date=o.date, ot_type=o.ot_type or '').delete()
        o.delete()
        return Response(status=204)


class OvertimeStatsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = overtime_rows(request, request.query_params)
        return Response({
            'hours': hm(sum(r['hours'] for r in rows if r['status'] in ('approved', 'paid'))),
            'waiting': sum(1 for r in rows if r['can_act']),
            'unpaid': sum(1 for r in rows if r['status'] == 'approved'),
            'over_limit': sum(1 for r in rows if r['over_limit'] and r['status'] != 'rejected'),
        })


class OvertimeActionView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, action):
        OT = M('calendars', 'EmployeeOvertime')
        o = OT.objects.filter(pk=pk).select_related('employee').first()
        if o is None:
            return Response({'detail': tr('Overtime not found.')}, status=404)
        hr = _ot_hr(request)
        ids = hr_employee_ids(request) if hr else set()
        if not (ctx(request).admin or (hr and (ids is None or o.employee_id in ids)) or o.employee_id in team_ids(request)):
            return Response({'detail': tr('Only the reporting manager or HR can decide on this overtime.')}, status=403)
        if o.source == 'MANUAL':
            return Response({'detail': tr('Overtime entered by HR is already approved.')}, status=400)
        # v1.107.3 (QA 8/16 follow-up): nobody decides on their own overtime (HR and the company administrator included)
        if o.employee.users_id and o.employee.users_id == request.user.pk:
            return Response({'detail': tr('You cannot approve or reject your own overtime – your reporting manager or HR does.')}, status=403)
        # v1.107.3: overtime of a month whose payroll is made is paid (or about to be) – it is no longer approved or rejected
        P = M('PayrollManagement', 'Payslip')
        late = None
        if P.objects.filter(employee_id=o.employee_id, payroll_run__year=o.date.year, payroll_run__month=o.date.month).exists():
            # v1.107.14 (H6): overtime that reached the list after its month was paid (the attendance of an imported month is worked
            # out after the approver looked) waited for approval for ever – Approve was refused. It is now approved like overtime
            # keyed in late (1.107.7, F-32): "Add to <first open month> salary" pays it there as an arrear line
            if action == 'approve' and not o.approved:
                try:
                    from . import late_ot
                    from LeavePolicy.paid_period import KEY, CHOICE
                    late = late_ot.closed_payslip(o.employee, o.date)
                    if late is not None and str(request.data.get(KEY) or '') != CHOICE:
                        return Response(late_ot.ask(o.employee, o.date, late, o.hours, o.ot_type or 'NORMAL'), status=409)
                except Exception:   # noqa: BLE001 – if the check fails, refuse as before
                    import logging
                    logging.getLogger(__name__).exception('late overtime approval check')
                    late = None
            if late is None:
                return Response({'detail': tr('The payroll of {0} is already made for this employee – the overtime can no longer be changed.',
                                              f'{MONTHS[o.date.month - 1]} {o.date.year}')}, status=400)
        rejected = OvertimeDecision.objects.filter(employee_id=o.employee_id, date=o.date, ot_type=o.ot_type or '', status='rejected').first()
        label = f'{hm(o.hours)} h {tr(OT_LABEL.get(o.ot_type or "NORMAL", "")).lower()} overtime on {o.date:%d/%m/%Y}'
        if action == 'approve':
            if o.approved:
                return Response({'detail': tr('This overtime is already approved.')}, status=400)
            o.approved, o.approved_by = True, request.user
            o.save(update_fields=['approved', 'approved_by'])
            OvertimeDecision.objects.filter(employee_id=o.employee_id, date=o.date, ot_type=o.ot_type or '').delete()
            if late is not None:   # v1.107.14 (H6): paid with the first open month
                try:
                    from . import late_ot
                    late_ot.write_arrear(o, late, user_id=request.user.pk)
                except Exception:   # noqa: BLE001
                    import logging
                    logging.getLogger(__name__).exception('late overtime arrear')
            _tell(o.employee, 'Overtime approved', f'Your {label} is approved.')
            return Response({'detail': tr('Overtime approved.')})
        if action == 'reject':
            note = (request.data.get('note') or '').strip()
            if not note:
                return Response({'note': [tr('Say why the overtime is rejected.')]}, status=400)
            if rejected is not None and not o.approved and rejected.hours >= o.hours:   # more hours later = asked again
                return Response({'detail': tr('This overtime is already rejected.')}, status=400)
            if o.approved:
                o.approved, o.approved_by = False, None
                o.save(update_fields=['approved', 'approved_by'])
            OvertimeDecision.objects.update_or_create(employee_id=o.employee_id, date=o.date, ot_type=o.ot_type or '',
                                                      defaults={'hours': o.hours, 'status': 'rejected', 'note': note[:255], 'by_id': request.user.pk})
            _tell(o.employee, 'Overtime rejected', f'Your {label} is rejected: {note}')
            return Response({'detail': tr('Overtime rejected.')})
        return Response({'detail': tr('Unknown action.')}, status=400)


def _tell(emp, title, message):
    """v1.107.3: the employee hears of the decision on their overtime (bell, phone and – when the company sends e-mails – e-mail)."""
    try:
        from zeo.module_helpers import notify
        notify(employee=emp, title=title, message=message, notification_type='attendance')
    except Exception:   # noqa: BLE001 – a notice never stops the decision
        pass


# ------------------------------------------------------------------ late in / early out requests
LE_LABEL = {'LATE_IN': 'Late in', 'EARLY_OUT': 'Early out'}


def _le_mine(a, user):
    return bool(a and a.status == 'PENDING' and (a.approver_id == user.pk or (a.is_deligate and a.deligate_to_id == user.pk)))


def late_early_rows(request, g):
    R = M('calendars', 'LateinEarlyoutRequest')
    A = M('calendars', 'LateinEarlyoutApproval')
    x = ctx(request)
    mine_ids = set(A.objects.filter(Q(approver=request.user) | Q(deligate_to=request.user, is_deligate=True)).values_list('lateinearlyout_request_id', flat=True))
    qs = R.objects.select_related('employee', 'branch')
    if not x.admin:
        if is_hr(request):
            ids = hr_employee_ids(request)
            if ids is not None:
                qs = qs.filter(Q(employee_id__in=ids) | Q(pk__in=mine_ids))
        else:
            qs = qs.filter(Q(employee__users=request.user) | Q(pk__in=mine_ids) | Q(employee_id__in=team_ids(request)))
    if g.get('status'):
        qs = qs.filter(status__in=[s.upper() for s in g['status'].split(',')])
    rows = list(qs.order_by('-date', '-id')[:2000])
    steps = {}
    for a in A.objects.filter(lateinearlyout_request_id__in=[r.pk for r in rows]).order_by('level', 'id'):
        steps.setdefault(a.lateinearlyout_request_id, []).append(a)
    from HRActions.names import user_names
    names = user_names({a.approver_id for v in steps.values() for a in v} | {a.deligate_to_id for v in steps.values() for a in v if a.deligate_to_id})
    day = {(d['employee_id'], d['date']): d for d in AttendanceDay.objects.filter(date__in={r.date for r in rows if r.date}, employee_id__in={r.employee_id for r in rows})
           .values('employee_id', 'date', 'late_minutes', 'early_minutes', 'first_in', 'last_out')}
    out = []
    for r in rows:
        st = steps.get(r.pk, [])
        cur = next((a for a in st if a.status == 'PENDING'), None)
        total = max([a.level for a in st] + [1])
        dd = day.get((r.employee_id, r.date)) or {}
        mins = dd.get('late_minutes') if r.request_type == 'LATE_IN' else dd.get('early_minutes')
        if r.status == 'PENDING':
            who = (names.get(cur.deligate_to_id) if cur and cur.is_deligate and cur.deligate_to_id else names.get(cur.approver_id, '')) if cur else ''
            stage = tr('Level {0} of {1} – waiting for {2}', cur.level, total, who) if cur else tr('Waiting for approval')
            short = tr('Level {0} of {1}', cur.level, total) if cur else stage
        else:
            who, stage = '', tr(r.get_status_display())
            short = stage
        out.append({
            'id': r.pk, 'number': r.document_number, 'employee_id': r.employee_id, 'employee_display': _person(r.employee), 'date': r.date,
            'type': r.request_type, 'type_label': tr(LE_LABEL.get(r.request_type, r.request_type)),
            'minutes_label': (tr('{0} min', mins) if mins else ''), 'reason': r.reason or '', 'branch': r.branch.branch_name if r.branch_id else '',
            'status': r.status.lower(), 'status_label': tr(r.get_status_display()), 'stage_label': stage, 'waiting_for': re.sub(r' \(\S+\)$', '', who or ''),   # v1.62.0 people: name only in the list
            'stage_short': short,
            'can_act': bool(cur is not None and (_le_mine(cur, request.user) or getattr(request.user, 'is_superuser', False))),
            'waiting_for_me': bool(cur is not None and _le_mine(cur, request.user)),
            'history': [{'level': a.level, 'approver': names.get(a.approver_id, ''), 'status': tr(a.get_status_display()), 'note': a.note or '',
                         'date': timezone.localtime(a.updated_at).date() if a.updated_at else None} for a in st],
        })
    view = g.get('view', 'all')
    if view == 'waiting':
        out = [r for r in out if r['waiting_for_me']]
    elif view == 'pending':
        out = [r for r in out if r['status'] == 'pending']
    q = (g.get('q') or g.get('search') or '').lower().strip()
    if q:
        out = [r for r in out if q in f"{r['employee_display']} {r['number']} {r['type_label']}".lower()]
    return out


class LateEarlyView(APIView):
    """GET the register (?mine=1 = my own requests); POST {date, request_type LATE_IN|EARLY_OUT, reason, employee (HR only)} –
    v1.67.16 (bug list 11/11 item 2): a late in / early out request made on this screen (by the employee for themself, or by HR
    for an employee). Same numbering, workflow check and approval levels as before (calendars LateinEarlyoutRequest)."""
    permission_classes = [IsAuthenticated]

    @staticmethod
    def zeo_model_for(kwargs):   # v1.105.2 its record (Design this form, Arrange fields, notes): the request of calendars
        return apps.get_model('calendars', 'LateinEarlyoutRequest')

    def get(self, request):
        rows = late_early_rows(request, request.query_params)
        if str(request.query_params.get('mine') or '') in ('1', 'true'):
            me = ctx(request).emp
            rows = [r for r in rows if me is not None and r['employee_id'] == me.id]
        return Response(rows)

    def post(self, request):
        from django.db import transaction
        from rest_framework.exceptions import APIException, ValidationError
        from calendars.serializer import LateinEarlyoutRequestSerializer
        from calendars.views import LateinEarlyoutRequestViewset
        Emp = M('EmpManagement', 'emp_master')
        x = ctx(request)
        d = request.data
        target = d.get('employee')
        if target not in (None, '') and (x.emp is None or str(target) != str(x.emp.id)):
            ids = hr_employee_ids(request) if (x.admin or is_hr(request)) else set()
            e = Emp.objects.filter(pk=target).first() if str(target).isdigit() else None
            if e is None or not (x.admin or ids is None or e.pk in ids):
                return Response({'employee': [tr('You can make a request only for yourself or for the employees you manage as HR.')]}, status=403)
        else:
            e = x.emp
            if e is None:
                return Response({'employee': [tr('Your login is not linked to an employee – choose the employee.')]}, status=400)
        err = {}
        try:
            day = date.fromisoformat(str(d.get('date') or '')[:10])
        except ValueError:
            day = None
            err['date'] = [tr('Enter the date.')]
        kind = str(d.get('request_type') or '').upper()
        if kind not in LE_LABEL:
            err['request_type'] = [tr('Choose Late in or Early out.')]
        reason = str(d.get('reason') or '').strip()
        if not reason:
            err['reason'] = [tr('Say why.')]
        R = M('calendars', 'LateinEarlyoutRequest')
        if not err and R.objects.filter(employee=e, date=day, request_type=kind).exclude(status__in=('REJECTED', 'CANCELLED')).exists():   # v1.73.1: a withdrawn one does not count
            err['date'] = [tr('There is already a {0} request for this day.', tr(LE_LABEL[kind]).lower())]
        if err:
            return Response(err, status=400)
        ser = LateinEarlyoutRequestSerializer(data={'employee': e.pk, 'date': day.isoformat(), 'request_type': kind, 'reason': reason},
                                              context={'request': request})
        try:
            ser.is_valid(raise_exception=True)
            v = LateinEarlyoutRequestViewset()
            v.request, v.format_kwarg = request, None
            with transaction.atomic():
                v.perform_create(ser)
                R.objects.filter(pk=ser.instance.pk).update(created_by=request.user)
        except ValidationError as ex:
            det = ex.detail
            if isinstance(det, list):
                det = {'detail': ' '.join(str(i) for i in det)}
            elif isinstance(det, dict) and 'approval' in det:
                det = {'detail': tr('No approval workflow is set up for late in / early out in this branch – ask HR (Settings › Approvals).')}
            return Response(det, status=400)
        except APIException as ex:
            return Response({'detail': str(ex.detail)}, status=400)
        rows = [r for r in late_early_rows(request, {}) if r['id'] == ser.instance.pk]
        return Response(rows[0] if rows else {'id': ser.instance.pk}, status=201)


class LateEarlyStatsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = late_early_rows(request, {})
        m0 = _zt_today().replace(day=1)
        return Response({'waiting': sum(1 for r in rows if r['waiting_for_me']), 'pending': sum(1 for r in rows if r['status'] == 'pending'),
                         'late_month': sum(1 for r in rows if r['type'] == 'LATE_IN' and r['date'] and r['date'] >= m0),
                         'early_month': sum(1 for r in rows if r['type'] == 'EARLY_OUT' and r['date'] and r['date'] >= m0)})


class LateEarlyActionView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, action):
        A = M('calendars', 'LateinEarlyoutApproval')
        a = A.objects.filter(lateinearlyout_request_id=pk, status='PENDING').order_by('level', 'id').first()
        if a is None:
            return Response({'detail': tr('Nothing is waiting for approval on this request.')}, status=400)
        if not (_le_mine(a, request.user) or getattr(request.user, 'is_superuser', False)):
            return Response({'detail': tr('This request is waiting for someone else.')}, status=403)
        note = (request.data.get('note') or '').strip() or None
        if action == 'approve':
            a.approve(note=note)
            return Response({'detail': tr('Approved.')})
        if action == 'reject':
            if not note:
                return Response({'note': [tr('Say why it is rejected.')]}, status=400)
            a.reject(note=note)
            return Response({'detail': tr('Rejected.')})
        return Response({'detail': tr('Unknown action.')}, status=400)


# ------------------------------------------------------------------ shift override as date ranges (v1.62.0 people)
def _override_ranges(request, g):
    """calendars.ShiftOverride keeps one row per employee and day; the list shows them as ranges: the same employee and shift on
    days that follow each other (rest days in between do not break a range)."""
    from calendars.models import ShiftOverride
    qs = ShiftOverride.objects.select_related('employee', 'override_shift', 'created_by').order_by('employee__emp_code', 'date')
    ids = hr_employee_ids(request)
    if ids is not None and not ctx(request).admin:
        qs = qs.filter(employee_id__in=ids | team_ids(request))
    if str(g.get('employee') or '').isdigit():
        qs = qs.filter(employee_id=int(g['employee']))
    if g.get('when') == 'current':
        qs = qs.filter(date__gte=_zt_today())
    out, cur = [], None
    for o in qs:
        sid = o.override_shift_id
        if cur and cur['employee_id'] == o.employee_id and cur['shift_id'] == sid and (o.date - cur['to']).days <= 3:
            cur['to'] = o.date
            cur['days'] += 1
            cur['ids'].append(o.pk)
            continue
        cur = {'employee_id': o.employee_id, 'employee_display': _person(o.employee), 'shift_id': sid,
               'shift': o.override_shift.name if sid and o.override_shift else tr('Day off'), 'from': o.date, 'to': o.date, 'days': 1, 'ids': [o.pk]}
        out.append(cur)
    today = _zt_today()
    for i, r in enumerate(out):
        r['id'] = r['ids'][0]   # the first day's row stands for the range (actions work on the whole range)
        r['period'] = r['from'].strftime('%d/%m/%Y') if r['from'] == r['to'] else f"{r['from'].strftime('%d/%m/%Y')} – {r['to'].strftime('%d/%m/%Y')}"
        r['status_label'] = tr('Current') if r['from'] <= today <= r['to'] else (tr('Coming') if r['from'] > today else tr('Past'))
        r['status'] = 'current' if r['from'] <= today <= r['to'] else ('coming' if r['from'] > today else 'past')
        r['days_label'] = tr('{0} days', r['days']) if r['days'] != 1 else tr('1 day')
    q = (g.get('q') or g.get('search') or '').lower().strip()
    if q:
        out = [r for r in out if q in f"{r['employee_display']} {r['shift']}".lower()]
    return list(reversed(sorted(out, key=lambda r: r['from'])))


def _can_override(request):
    x = ctx(request)
    return x.admin or bool(x.codes & {'add_shiftoverride', 'change_shiftoverride'}) or is_hr(request)


class OverridesView(APIView):
    permission_classes = [IsAuthenticated]
    zeo_model_for = staticmethod(lambda kwargs: __import__('django.apps', fromlist=['apps']).apps.get_model('calendars', 'ShiftOverride'))   # v1.67.15 (checklist scan): extra fields / record panel

    def get(self, request):
        return Response(_override_ranges(request, request.query_params))

    def post(self, request):
        """One override for a date range: {employee, override_shift, from, to, skip_weekends}. Existing days in the range are replaced."""
        from calendars.models import ShiftOverride, Shift
        from EmpManagement.models import emp_master
        if not _can_override(request):
            return Response({'detail': tr('You may not change shifts.')}, status=403)
        d = request.data
        e = emp_master.objects.filter(pk=d.get('employee') or 0).first()
        if e is None:
            return Response({'employee': [tr('Choose the employee.')]}, status=400)
        ids = hr_employee_ids(request)
        if ids is not None and not ctx(request).admin and e.pk not in ids:
            return Response({'detail': tr('This employee is not in your branches.')}, status=403)
        sh = Shift.objects.filter(pk=d.get('override_shift') or 0).first()
        if sh is None:
            return Response({'override_shift': [tr('Choose the shift.')]}, status=400)
        try:   # v1.67.19 (shift check 10): no shift that is switched off or limited to another branch
            from ShiftPlanner.usable import shift_problem
            why = shift_problem(sh.pk, e)
        except Exception:   # noqa: BLE001 – Shift planner not installed
            why = ''
        if why:
            return Response({'override_shift': [why]}, status=400)
        try:
            a = date.fromisoformat(str(d.get('from'))[:10])
            b = date.fromisoformat(str(d.get('to') or d.get('from'))[:10])
        except ValueError:
            return Response({'from': [tr('Give the first and last day.')]}, status=400)
        if b < a or (b - a).days > 366:
            return Response({'to': [tr('The last day must be after the first day (at most one year).')]}, status=400)
        skip = str(d.get('skip_weekends', '')).lower() in ('1', 'true', 'yes', 'on')
        n, day = 0, a
        while day <= b:
            if not (skip and day.weekday() >= 5):
                ShiftOverride.objects.update_or_create(employee=e, date=day, defaults={'override_shift': sh, 'created_by': request.user})
                n += 1
                if day <= _zt_today():
                    try:
                        E.recompute_day(e, day)
                    except Exception:
                        pass
            day += timedelta(days=1)
        return Response({'detail': tr('{0}: {1} from {2} to {3} ({4} days).', _person(e), sh.name, a.strftime('%d/%m/%Y'), b.strftime('%d/%m/%Y'), n)}, status=201)


class OverrideActionView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, action):
        from calendars.models import ShiftOverride
        if not _can_override(request):
            return Response({'detail': tr('You may not change shifts.')}, status=403)
        if action != 'remove':
            return Response({'detail': tr('Unknown action.')}, status=400)
        rng = next((r for r in _override_ranges(request, {}) if r['id'] == pk), None)
        if rng is None:
            return Response({'detail': tr('Shift override not found.')}, status=404)
        rows = list(ShiftOverride.objects.filter(pk__in=rng['ids']).select_related('employee'))
        ShiftOverride.objects.filter(pk__in=rng['ids']).delete()
        for o in rows:
            if o.date <= _zt_today():
                try:
                    E.recompute_day(o.employee, o.date)
                except Exception:
                    pass
        return Response({'detail': tr('Shift override removed ({0} days) – the normal shift applies again.', len(rows))})
