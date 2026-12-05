"""v1.93.0 (#166) people on the shop floor – Manufacturing with HR and Payroll.

  capacity     a work centre's hours of each day less the share of its qualified operators who are on approved leave, on a holiday or on
               their weekend (HR calendar); a day none of them works has no capacity
  clock on/off an operator clocks on an operation (refused while on leave, or not qualified where the work centre asks for it); clocking off
               reports the minutes, the good and rejected units – the labour is absorbed as before
  payroll rate the work centre's labour rate can come from payroll: the average salary cost per hour of its qualified operators
               (Projects' cost rate: fixed monthly pay / working days / hours a day, plus the overhead %); each time log is costed at its
               operator's own rate – absorbed minus that cost is the under / over absorption
  piece rate   good units × the work centre's piece rate, plus the incentive per unit above the target units per hour; the month is calculated,
               approved by the production manager and sent to Payroll › Monthly inputs (component ZPIECE, one line per operator)
Without HR the capacity is the work centre's own days and nothing is costed at payroll rates."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import OperatorSkill, PieceRun, ProductionOrder, TimeLog, WorkCentre
from .services import MfgError, must, r2, settings

D0 = Decimal(0)


def hr_on():
    try:
        from ZeoApps.services import is_active
        return bool(is_active('hrms'))
    except Exception:   # noqa: BLE001
        return True


def operators(wc, on=None, memo=None):
    """the employees qualified at the work centre on the date (trainees too – they are on the shop floor);
    memo (v1.106.16): the work centre's skills read once for a report that asks week by week"""
    on = on or timezone.localdate()
    if memo is not None:
        sk = memo.setdefault('skills', {})
        if wc.pk not in sk:
            sk[wc.pk] = list(OperatorSkill.objects.filter(work_centre=wc).select_related('employee'))
        return [s.employee for s in sk[wc.pk] if (s.valid_until is None or s.valid_until >= on) and getattr(s.employee, 'is_active', True)]
    return [s.employee for s in OperatorSkill.objects.filter(work_centre=wc).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=on)).select_related('employee')
            if getattr(s.employee, 'is_active', True)]


def _leave(emp, a, b):
    """the dates of approved leave of the employee between a and b"""
    try:
        from django.apps import apps
        LR = apps.get_model('calendars', 'employee_leave_request')
    except LookupError:
        return set()
    out = set()
    for r in LR.objects.filter(employee=emp, status='approved', start_date__lte=b, end_date__gte=a):
        d = max(r.start_date, a)
        while d <= min(r.end_date, b):
            out.add(d)
            d += timedelta(days=1)
    return out


def on_leave(emp, d):
    return d in _leave(emp, d, d)


def _working(emp, a, b):
    try:
        from calendars import workdays as WD
        return set(WD.working_days(emp, a, b))
    except Exception:   # noqa: BLE001
        return {a + timedelta(days=i) for i in range((b - a).days + 1) if (a + timedelta(days=i)).weekday() < 5}


def capacity(wc, a, b, memo=None):
    """[{date, hours (the work centre's), available, operators, present, absent: [names]}] for each day from a to b;
    memo (v1.106.11): {'span': (first, last)} – each operator's working days and leave read once for that whole span and kept in it,
    for a caller that asks week by week (Capacity planning asked the HR calendar again for every week and work centre: 13 s)"""
    days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
    base = Decimal(wc.capacity_hours(1))
    ops = operators(wc, a, memo) if hr_on() else []
    if memo is not None and memo.get('span') and memo['span'][0] <= a and b <= memo['span'][1]:
        A, B = memo['span']
        w_all, l_all = memo.setdefault('work', {}), memo.setdefault('leave', {})
        for e in ops:
            if e.pk not in w_all:
                w_all[e.pk], l_all[e.pk] = _working(e, A, B), _leave(e, A, B)
        work = {e.pk: w_all[e.pk] for e in ops}
        away = {e.pk: l_all[e.pk] for e in ops}
    else:
        work = {e.pk: _working(e, a, b) for e in ops}
        away = {e.pk: _leave(e, a, b) for e in ops}
    out = []
    for d in days:
        if not ops:
            h = base if d.weekday() < (wc.days_per_week or 5) else D0
            out.append({'date': d, 'hours': h, 'available': h, 'operators': 0, 'present': 0, 'absent': []})
            continue
        present = [e for e in ops if d in work[e.pk] and d not in away[e.pk]]
        absent = [f'{e.emp_first_name or ""} {e.emp_last_name or ""}'.strip() + (' (leave)' if d in away[e.pk] else '') for e in ops if e not in present]
        h = base if any(d in work[e.pk] for e in ops) else D0
        out.append({'date': d, 'hours': h, 'available': r2(h * len(present) / len(ops)), 'operators': len(ops), 'present': len(present), 'absent': absent})
    return out


# ------------------------------------------------------------------ the payroll rate
def payroll_rate(emp, on=None):
    """the operator's salary cost per hour (0 without HR / payroll)"""
    if not hr_on() or emp is None:
        return D0
    try:
        from ProjectControl import services as PC
        return Decimal(PC.salary_hour_rate(emp, on or timezone.localdate()))
    except Exception:   # noqa: BLE001
        return D0


def wc_payroll_rate(wc, on=None):
    """the average salary cost per hour of the work centre's qualified operators (None when it has none with a salary)"""
    rates = [x for x in (payroll_rate(e, on) for e in operators(wc, on)) if x > 0]
    return r2(sum(rates, D0) / len(rates)) if rates else None


def refresh_rates(on=None, user=None):
    """the labour rate of each work centre set to "from payroll" → [(work centre, old, new)]"""
    out = []
    for wc in WorkCentre.objects.filter(rate_from_payroll=True, is_active=True):
        r = wc_payroll_rate(wc, on)
        if r is not None and r != wc.labour_rate:
            out.append((str(wc), wc.labour_rate, r))
            wc.labour_rate = r
            wc.save(update_fields=['labour_rate'])
    return out


def price_log(log):
    """the cost of a time log at its operator's payroll rate and its piece-rate pay"""
    wc = log.operation.work_centre if log.operation_id else None
    hours = Decimal(log.run_min or 0) / 60
    log.labour_cost = r2(hours * payroll_rate(log.operator, log.date)) if log.operator_id else D0
    pay = D0
    if wc is not None and log.operator_id:
        good = Decimal(log.good_qty or 0)
        pay = good * Decimal(wc.piece_rate or 0)
        if Decimal(wc.target_per_hour or 0) > 0 and Decimal(wc.incentive_rate or 0) > 0:
            above = good - Decimal(wc.target_per_hour) * hours
            if above > 0:
                pay += above * Decimal(wc.incentive_rate)
    log.piece_amount = r2(pay)
    log.save(update_fields=['labour_cost', 'piece_amount'])
    return log


# ------------------------------------------------------------------ clock on / off
@transaction.atomic
def clock_on(o, op_id, operator_id, machine_id=None, user=None, at=None):
    from django.apps import apps
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    op = o.operations.filter(pk=op_id).select_related('work_centre').first() if op_id else o.operations.filter(done=False).first()
    must(op is not None, 'Choose the operation.', 'operation')
    must(not op.done, f'{op.seq} {op.name} is done.', 'operation')
    must(operator_id, 'Choose the operator.', 'operator')
    emp = apps.get_model('EmpManagement', 'emp_master').objects.filter(pk=operator_id).first()
    must(emp is not None, 'Employee not found.', 'operator')
    at = at or timezone.now()
    on = timezone.localdate()
    must(not TimeLog.objects.filter(operator_id=operator_id, started_at__isnull=False, ended_at__isnull=True).exists(),
         f'{emp.emp_first_name} is clocked on another operation – clock off there first.', 'operator')
    if hr_on():
        must(not on_leave(emp, on), f'{emp.emp_first_name} is on approved leave today.', 'operator')
    from .services import qualified
    if op.work_centre.require_qualified:
        must(qualified(op.work_centre, operator_id, on), f'{emp.emp_first_name} is not qualified at {op.work_centre}.', 'operator')
    return TimeLog.objects.create(order=o, operation=op, operator_id=operator_id, machine_id=machine_id or op.machine_id, date=on, started_at=at)


@transaction.atomic
def clock_off(log, good=0, reject=0, down=0, done=False, user=None, at=None):
    from .services import report_time
    must(log.started_at and not log.ended_at, 'This time log is not clocked on.')
    at = at or timezone.now()
    mins = r2(Decimal((at - log.started_at).total_seconds()) / 60 - Decimal(str(down or 0)))
    must(mins >= 0, 'The stopped minutes are more than the time clocked on.', 'down')
    log.ended_at = at
    log.save(update_fields=['ended_at'])
    report_time(log.order, log.operation_id, minutes=mins, on=log.date, user=user, done=done, machine_id=log.machine_id, operator_id=log.operator_id,
                good=good, reject=reject, down=down, log=log)
    log.refresh_from_db()
    return price_log(log)


# ------------------------------------------------------------------ absorption
def absorption(a, b):
    """per work centre: hours logged, absorbed at its labour rate, cost at the operators' payroll rates, under (−) / over (+) absorbed"""
    agg = defaultdict(lambda: {'hours': D0, 'absorbed': D0, 'payroll': D0, 'logs': 0})
    for lg in TimeLog.objects.filter(date__gte=a, date__lte=b, operation__isnull=False).select_related('operation__work_centre'):
        wc = lg.operation.work_centre
        h = Decimal(lg.run_min or 0) / 60
        x = agg[wc.pk]
        x['wc'] = wc
        x['hours'] += h
        x['absorbed'] += r2(h * Decimal(wc.labour_rate or 0))
        x['payroll'] += Decimal(lg.labour_cost or 0)
        x['logs'] += 1
    out = []
    for x in agg.values():
        cap = sum((c['available'] for c in capacity(x['wc'], a, b)), D0)
        out.append({'work_centre': str(x['wc']), 'hours': r2(x['hours']), 'capacity': cap, 'utilisation': r2(x['hours'] * 100 / cap) if cap else D0,
                    'rate': Decimal(x['wc'].labour_rate or 0), 'absorbed': r2(x['absorbed']), 'payroll': r2(x['payroll']),
                    'difference': r2(x['absorbed'] - x['payroll'])})
    return sorted(out, key=lambda r: r['work_centre'])


# ------------------------------------------------------------------ piece rate → payroll
def _month(m):
    m = m if isinstance(m, date) else date.fromisoformat(str(m)[:10])
    a = m.replace(day=1)
    return a, (a + timedelta(days=32)).replace(day=1) - timedelta(days=1)


@transaction.atomic
def calc_piece(month, user=None):
    a, b = _month(month)
    run = PieceRun.objects.filter(month=a).first() or PieceRun.objects.create(month=a, created_by=user)
    must(run.status == 'draft', f'{run} is {run.get_status_display().lower()} – it is not calculated again.')
    TimeLog.objects.filter(pay_run=run).update(pay_run=None)
    logs = list(TimeLog.objects.filter(date__gte=a, date__lte=b, operator__isnull=False, pay_run__isnull=True).exclude(started_at__isnull=False, ended_at__isnull=True)
                .select_related('operator', 'operation__work_centre'))
    per = defaultdict(lambda: {'units': D0, 'amount': D0})
    for lg in logs:
        if lg.piece_amount == 0 and lg.operation_id:
            price_log(lg)
        if lg.piece_amount:
            e = lg.operator
            x = per[e.pk]
            x['name'] = f'{e.emp_code} {e.emp_first_name or ""} {e.emp_last_name or ""}'.strip()
            x['units'] += Decimal(lg.good_qty or 0)
            x['amount'] += Decimal(lg.piece_amount)
            lg.pay_run = run
            lg.save(update_fields=['pay_run'])
    run.lines = [{'employee': k, 'name': v['name'], 'units': float(v['units']), 'amount': float(r2(v['amount']))} for k, v in sorted(per.items(), key=lambda t: t[1]['name'])]
    run.total = r2(sum((v['amount'] for v in per.values()), D0))
    run.save()
    return run


@transaction.atomic
def approve_piece(run, user=None):
    must(run.status == 'draft', 'Only a calculated month is approved.')
    must(run.lines, 'Nothing to pay this month.')
    run.status, run.approved_by, run.approved_at = 'approved', user, timezone.now()
    run.save()
    return run


@transaction.atomic
def send_piece(run, user=None):
    must(run.status == 'approved', 'Approve the month first.')
    try:
        from PayrollExtras import services as PX
    except ImportError:
        raise MfgError('Payroll is not installed – the piece-rate pay cannot be sent.')
    code = (settings().piece_component or 'ZPIECE').strip().upper()
    try:
        PX.send_amounts(run.month, {(int(x['employee']), code): Decimal(str(x['amount'])) for x in run.lines if x.get('amount')}, user)
    except PX.Refused as e:
        raise MfgError(e.message)
    run.status, run.sent_at = 'sent', timezone.now()
    run.save()
    return run
