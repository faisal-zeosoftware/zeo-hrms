"""Scheduled leave jobs (v1.11.0) – Celery beat entries are in zeo/settings.py; `manage.py run_leave_jobs` does the same by hand / cron."""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from ZeoApps.scheduling import hr_off as _zeo_off   # v1.67.1 (companies); v1.67.3 (apps) also the companies without HR
import logging
from datetime import date, timedelta

from celery import shared_task
from django_tenants.utils import get_tenant_model, schema_context

log = logging.getLogger(__name__)


def _tenants():
    return list(get_tenant_model().objects.exclude(schema_name__in=_zeo_off()).values_list('schema_name', flat=True))


def daily_jobs(today=None, dry=False):
    """On the 1st: close leave years that end yesterday, then credit last month. Every day: compensatory off expiry."""
    from . import engine, compoff
    from .models import LeavePolicy
    today = today or _zt_today()
    out = {'year_end': 0, 'accrual': 0, 'comp_off_lapsed': 0}
    # v1.107.2 (G7): the months that were missed are credited FIRST. On the 1st the month just ended was credited before the
    # catch-up looked; the catch-up then started after that month and the missed months before it were never credited.
    try:   # v1.65.0 (item 93): months whose accrual did not run (server down on the 1st) are credited now – never twice
        from .leave_rules import catch_up
        cu = catch_up(today, dry=dry)
        if cu['months']:
            out['catch_up'] = cu
    except Exception:
        log.exception('leave accrual catch-up failed')
    if today.day == 1:
        ids = list(LeavePolicy.objects.filter(active=True, leave_year_start=today.month).values_list('pk', flat=True))
        if ids:
            out['year_end'] = len(engine.run_year_end(today - timedelta(days=1), preview=dry, policy_ids=ids)['lines'])
        out['accrual'] = engine.run_accrual(today - timedelta(days=1), preview=dry)['count']
    try:   # v1.107.14 (QA): the yearly grants (sick leave …) of the running leave year, as soon as an employee is eligible
        out['yearly'] = engine.grant_yearly_now(today, preview=dry)['count']
    except Exception:
        log.exception('yearly leave grants failed')
    out['comp_off_lapsed'] = len(compoff.expire(today, preview=dry))
    if not dry:   # v1.67.12 (effective, item 62): employees with a probation end but no confirmation date get it
        try:
            from EmployeeProfile.services import fill_confirmation_dates
            out['confirmation_dates'] = fill_confirmation_dates(today)
        except Exception:
            log.exception('confirmation dates failed')
    if not dry:   # v1.11.0: scheduled employee transfers whose date has come
        try:
            from HRActions.transfer import due
            out['transfers'] = due(today)
        except Exception:
            log.exception('scheduled transfers failed')
    return out


@shared_task
def leave_daily_jobs():
    for t in _tenants():
        try:
            with schema_context(t):
                log.info('leave jobs %s: %s', t, daily_jobs())
        except Exception:
            log.exception('leave jobs failed for %s', t)


@shared_task
def leave_escalations():
    from .approvers import escalate_due
    for t in _tenants():
        try:
            with schema_context(t):
                done = escalate_due()
                if done:
                    log.info('leave escalations %s: %s', t, done)
        except Exception:
            log.exception('leave escalation failed for %s', t)


@shared_task
def backfill_new_employee(schema, emp_id):
    """v1.107.2: a new employee's leave for the months the company has already credited (engine.backfill_employee)."""
    from . import engine
    with schema_context(schema):
        try:
            res = engine.backfill_employee(emp_id)
            log.info('leave backfill %s employee %s: %s', schema, emp_id, res)
            return res['count']
        except Exception:
            log.exception('leave backfill failed for %s employee %s', schema, emp_id)
            return 0


@shared_task
def catch_up_company(schema):
    """v1.107.10 (QA): "Calculate from the joining date" chosen in the setup guide – the balances were made only by the night job, so
    "check the result in Leave balances before Go live" showed 0 for everybody until the next day. The catch-up runs now."""
    from .leave_rules import catch_up
    with schema_context(schema):
        try:
            res = catch_up()
            log.info('leave catch-up %s (joining date chosen): %s', schema, res)
            return res.get('count', 0)
        except Exception:
            log.exception('leave catch-up failed for %s', schema)
            return 0
