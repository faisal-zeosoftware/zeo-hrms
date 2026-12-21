# v1.67.9 (screens) item 19: dates in texts dd/mm/yyyy
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from django.db.models.signals import pre_delete   # v1.62.0 payroll
from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import PayslipComponent, LoanRepayment,SalaryStructure, EmployeeSalaryStructure,SalaryComponent,AdvanceSalaryRequest
from calendars.models import Attendance,LeaveEncashmentTransaction
from django.db.models import Q
import logging
from datetime import datetime
from datetime import timedelta
from calendar import monthrange
import re
logger = logging.getLogger(__name__)
from django.db.models import Sum
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.apps import apps
from decimal import Decimal
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.apps import apps
from decimal import Decimal
from django.db.models import Count
from django.core.exceptions import ValidationError
from EmpManagement.models import emp_master
import re
from datetime import date
import logging
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.apps import apps
from django.db.models import Sum
from datetime import datetime
from dateutil.relativedelta import relativedelta
from simpleeval import SimpleEval, NameNotDefined, FunctionNotDefined
from calendars .utils import get_employee_holidays,get_employee_weekend_days
from .utils import get_ot_rate,evaluate_formula,get_gratuity_variables
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.apps import apps
from calendar import monthrange
from datetime import datetime
from decimal import Decimal
import logging
from django.db.models.signals import m2m_changed
logger = logging.getLogger(__name__)

# PayrollManagement/signals.py
import logging
from decimal import Decimal
from calendar import monthrange
from datetime import datetime
from django.db.models import Sum, Q
from django.db.models.signals import post_save, m2m_changed,pre_save
from django.dispatch import receiver
from django.apps import apps

from datetime import date
from decimal import Decimal
from calendar import monthrange
import logging

from dateutil.relativedelta import relativedelta
from django.apps import apps
from django.db.models import Sum, Q, Count
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


# ============================================================
# PAYROLL DATE / DAYS CALCULATION
# ============================================================

def get_payroll_dates_and_days(instance, branch=None, structure=None, whole_month=False):
    # v1.79.8 (#209): whole_month=True – the calendar month with the rule's days basis, the cut-off ignored (the salary period of a rule
    # whose cut-off only decides the inputs; PayrollPlus.payrules.periods)
    try:   # v1.55.0 a period of a pay calendar (weekly, every two weeks, twice a month) has its own dates
        from PayrollPlus.cycles import period_of as _pp_period
        _p = _pp_period(instance)
        if _p:
            return _p
    except ImportError:
        pass
    PayStructure = apps.get_model(
        "PayrollManagement",
        "PayStructure"
    )

    total_days_in_month = monthrange(
        instance.year,
        instance.month
    )[1]

    start_date = date(
        instance.year,
        instance.month,
        1
    )

    end_date = date(
        instance.year,
        instance.month,
        total_days_in_month
    )

    total_days = Decimal(
        str(total_days_in_month)
    )

    pay_structure = structure

    # IMPORTANT:
    # PayrollRun.branch is ManyToMany.
    # Therefore a specific branch must be passed here.
    if pay_structure is None and branch:
        pay_structure = (
            PayStructure.objects
            .filter(branch=branch)
            .first()
        )
    pay_structure = _dated_structure(pay_structure, start_date)   # v1.67.12 (effective, item 64): as in force in the pay month

    if not pay_structure:
        return start_date, end_date, total_days

    # ========================================================
    # CUSTOM ATTENDANCE CYCLE
    # ========================================================

    if pay_structure.attendance_cycle_type == "CUSTOM" and not whole_month:
        cutoff_day = (
            pay_structure.cycle_end_day or 26
        )

        # Current payroll month cutoff
        try:
            end_date = date(
                instance.year,
                instance.month,
                cutoff_day
            )
        except ValueError:
            last_day = monthrange(
                instance.year,
                instance.month
            )[1]

            end_date = date(
                instance.year,
                instance.month,
                last_day
            )

        # Previous month cutoff + 1
        prev_month = (
            end_date -
            relativedelta(months=1)
        )

        try:
            previous_cutoff = date(
                prev_month.year,
                prev_month.month,
                cutoff_day
            )
        except ValueError:
            last_day_prev = monthrange(
                prev_month.year,
                prev_month.month
            )[1]

            previous_cutoff = date(
                prev_month.year,
                prev_month.month,
                last_day_prev
            )

        start_date = (
            previous_cutoff +
            relativedelta(days=1)
        )

    # ========================================================
    # SALARY CALCULATION
    # ========================================================

    calc_type = pay_structure.salary_calculation_type

    if calc_type == "FIXED_DAYS":

        total_days = Decimal(
            str(
                pay_structure.fixed_working_days or 30
            )
        )

    elif calc_type == "ORGANIZATION_DAYS":

        from PayrollManagement.serializer import _work_week   # v1.67.19: a work week stored as text by an edit
        config_working_days = _work_week(
            pay_structure.working_days or []
        )
        try:   # v1.80.2 (#217): the working week comes from the weekend calendar (the rule's own days only without one)
            from PayrollPlus.payrules import work_week as _pp_week
            config_working_days = _pp_week(branch, pay_structure, start_date)
        except ImportError:
            pass

        config_working_days = [
            str(day).upper()
            for day in config_working_days
        ]

        org_days_count = 0
        current = start_date

        while current <= end_date:
            if (
                current.strftime("%a").upper()
                in config_working_days
            ):
                org_days_count += 1

            current += relativedelta(days=1)

        total_days = Decimal(
            str(org_days_count)
        )

    elif calc_type == "CALENDAR_DAYS":

        total_days = Decimal(
            str(
                (end_date - start_date).days + 1
            )
        )

    return start_date, end_date, total_days



def structure_for(employee):
    """v1.18.0 – the Payroll settings (pay structure) of an employee: one of the employee's branch (or for every branch) whose
    categories / departments / designations, when set, include the employee's; the most specific wins. Before, the first
    structure of the branch was used for everyone – two payroll groups (office staff cut off on the 20th, hospital staff on
    the 26th) in one branch could not be run."""
    PayStructure = apps.get_model("PayrollManagement", "PayStructure")
    best, score = None, -1
    for ps in PayStructure.objects.prefetch_related('branch', 'department', 'category', 'designation'):
        br = {b.pk for b in ps.branch.all()}
        if br and employee.emp_branch_id_id not in br:
            continue
        sc = 1 if br else 0
        ok = True
        for rel, val in (('category', employee.emp_ctgry_id_id), ('department', employee.emp_dept_id_id), ('designation', employee.emp_desgntn_id_id)):
            ids = {x.pk for x in getattr(ps, rel).all()}
            if ids:
                if val not in ids:
                    ok = False
                    break
                sc += 2
        if ok and sc > score:
            best, score = ps, sc
    return _dated_structure(best)   # v1.67.12 (effective, item 64): as in force on the rule day (payroll: the 1st of the pay period)


def _dated_structure(ps, on=None):
    """v1.67.12 (effective, item 64): the pay structure as in force on `on` (default: the rule day); itself without dated versions."""
    if ps is None or getattr(ps, '_v16712_from', None) is not None:
        return ps
    try:
        from PayrollPlus.effective import as_of
        return as_of('pay_structure', ps, on)
    except Exception:
        return ps


def _periods(instance, branch, structure):
    """v1.79.8 (#209): (salary_from, salary_to, salary_days, inputs_from, inputs_to) – PayrollPlus.payrules.periods; without it the
    cut-off window for both (as before)."""
    try:
        from PayrollPlus.payrules import periods
        return periods(instance, branch=branch, structure=structure)
    except ImportError:
        a, b, n = get_payroll_dates_and_days(instance, branch=branch, structure=structure)
        return a, b, n, a, b


def _v1798_window(instance, start_date, end_date):
    """v1.79.8 (#209): the window of the inputs (attendance, leave, overtime, absences, late) of the group being calculated."""
    w = getattr(instance, '_v1798_inputs', None)
    return w if w else (start_date, end_date)


def last_working_days(employees):
    """v1.105.2 – last_working_day of many employees with two queries (a report of 7,000 employees asked twice per employee)."""
    emps = list(employees)
    ids = [e.pk for e in emps]
    res, info = {}, {}
    try:
        R = apps.get_model("EmpManagement", "EmployeeResignation")
        for eid, d in R.objects.filter(employee_id__in=ids, status__iexact='approved').exclude(last_working_date__isnull=True)\
                .order_by('employee_id', '-last_working_date').values_list('employee_id', 'last_working_date'):
            res.setdefault(eid, d)
    except Exception:
        pass
    try:
        EI = apps.get_model("EmployeeProfile", "EmploymentInfo")
        for eid, d, st in EI.objects.filter(employee_id__in=ids).order_by('employee_id', 'pk').values_list('employee_id', 'date_of_leaving', 'status'):
            info.setdefault(eid, (d, st))
    except Exception:
        pass
    out = {}
    for e in emps:
        days = []
        r = res.get(e.pk)
        if r:
            days.append(r)
        _j = getattr(e, 'emp_joined_date', None)
        if _j:
            days = [d for d in days if d >= _j]
        d, st = info.get(e.pk, (None, None))
        if d and st in ('on_notice', 'left', 'terminated', 'absconded', 'retired'):
            days.append(d)
        out[e.pk] = min(days) if days else None
    return out


def last_working_day(employee):
    """v1.18.0 – the employee's last working day when leaving (approved resignation / termination or Employment info).
    v1.106.17 (QA 10/16): read once per employee inside a payroll run (it was read 5 times for each payslip)."""
    from .perf import memo
    return memo(('v10617-lwd', employee.pk, getattr(employee, 'emp_joined_date', None)), lambda: _last_working_day(employee))


def _last_working_day(employee):
    days = []
    try:
        R = apps.get_model("EmpManagement", "EmployeeResignation")
        r = R.objects.filter(employee=employee, status__iexact='approved').order_by('-last_working_date').first()
        if r and r.last_working_date:
            days.append(r.last_working_date)
    except Exception:
        pass
    # v1.62.11 (item 228): a resignation of an earlier employment (last working day before the current joining date – re-hired) does
    # not end this one (the same rule as the 1.62.4 leave accrual, LeavePolicy/engine.exit_date)
    _j = getattr(employee, 'emp_joined_date', None)
    if _j:
        days = [d for d in days if d >= _j]
    try:
        EI = apps.get_model("EmployeeProfile", "EmploymentInfo")
        i = EI.objects.filter(employee_id=employee.pk).first()
        if i and i.date_of_leaving and i.status in ('on_notice', 'left', 'terminated', 'absconded', 'retired'):
            days.append(i.date_of_leaving)
    except Exception:
        pass
    return min(days) if days else None



def _settlement_pays_salary(employee, period_start):
    """v1.62.0 EOS – a leaver whose final settlement (not cancelled) already pays the salary of this period up to the last working day
    gets no payslip in the run (the salary would be paid twice)."""
    try:
        X = apps.get_model('PayrollPlus', 'ExitSettlement')
    except LookupError:
        return False
    _j = getattr(employee, 'emp_joined_date', None)   # v1.62.11 (item 228): the settlement of an earlier employment (re-hired) pays nothing now
    for st in X.objects.filter(employee_id=employee.pk).exclude(status='cancelled').only('salary_from', 'lines', 'last_working_date'):
        if _j and st.last_working_date and st.last_working_date < _j:
            continue
        if st.salary_from and st.salary_from <= period_start and any(l.get('key') == 'salary' and l.get('amount') for l in (st.lines or [])):
            return True
    return False


def _store_window(instance, windows):
    """v1.18.0: the run shows the attendance window it used (when all its employees share one)."""
    try:
        if len(windows) == 1:
            a, b = next(iter(windows))
            a = a.date() if isinstance(a, datetime) else a
            b = b.date() if isinstance(b, datetime) else b
            if (instance.attendance_start_date, instance.attendance_end_date) != (a, b):
                instance.attendance_start_date, instance.attendance_end_date = a, b
                instance.save(update_fields=['attendance_start_date', 'attendance_end_date'])
    except Exception:
        logger.debug('window not stored', exc_info=True)



PENSION_CATEGORIES = ('basic', 'hra', 'housing_allowance', 'transport_allowance')
GPSSA_NEW_LAW = date(2023, 10, 31)     # Federal Decree-Law 57/2023: 11 % employee share for those registered from this date


def is_uae_national(employee):
    """v1.18.0 – an Emirati employee of a UAE company (GPSSA pension, no Labour Law gratuity)."""
    try:
        from CountryPack import services as _cp
        return bool(_cp.is_ae() and _cp.is_national(str(getattr(employee, 'emp_nationality', '') or '')))
    except Exception:
        n = str(getattr(employee, 'emp_nationality', '') or '').upper()
        return 'EMIRAT' in n or n in ('UAE', 'UNITED ARAB EMIRATES')


def pension_variables(employee, start_date=None, end_date=None, rows=None):
    """v1.18.0 – GPSSA figures for payroll formulas:
       is_national            1 for an Emirati employee of a UAE company, else 0
       pension_salary         contribution salary: basic + housing + transport of the active salary (min 3,000, max 70,000)
       pension_employee_rate  0.11 when the employee joined on / after 31/10/2023 (new law), else 0.05
       pension_employer_rate  0.125 (employer share net of the government's 2.5 %)"""
    nat = is_uae_national(employee)
    out = {'is_national': Decimal('1' if nat else '0'), 'pension_salary': Decimal('0.00'),
           'pension_employee_rate': Decimal('0.00'), 'pension_employer_rate': Decimal('0.00')}
    if not nat:
        return out
    ESS = apps.get_model("PayrollManagement", "EmployeeSalaryStructure")
    try:   # v1.73.7: the categories ticked "counts for pension" (default: Basic, HRA, Housing, Transport – as before)
        from PayrollExtras.categories import keys_with as _kw
        _pens = tuple(_kw('pension'))
    except Exception:
        _pens = PENSION_CATEGORIES
    sal = sum((Decimal(str(r.amount or 0)) for r in ESS.objects.filter(employee=employee, is_active=True,
                                                                         component__payroll_category__in=_pens,
                                                                         component__component_type='addition')), Decimal('0'))
    if rows is not None:   # v1.62.2 (item 45): the payroll passes the rows with the salary valid in the pay period
        sal = sum((Decimal(str(r.amount or 0)) for r in rows if r.component.payroll_category in _pens
                   and r.component.component_type == 'addition'), Decimal('0'))
    # v1.59.0: the rates and limits in force on the first day of the pay period (Payroll › Legal rates; built-in values otherwise)
    try:
        from PayrollPlus.legal import rate as _rate
    except ImportError:
        _rate = lambda k, on=None, default=None: Decimal(str(default))
    on = None       # the rule date: the 1st of the pay month in a payroll run
    try:   # v1.62.11 (item 229): a branch on ADPF – the pension formulas get the ADPF figures (contract salary, 11 % / 5 % and 15 %)
        from PayrollPlus import branch_schemes as _bsch
        if _bsch.is_adpf(employee):
            from PayrollPlus.legal import adpf_terms
            _gross = (sum((Decimal(str(r.amount or 0)) for r in rows if r.component.component_type == 'addition'), Decimal('0')) if rows is not None else
                      sum((Decimal(str(r.amount or 0)) for r in ESS.objects.filter(employee=employee, is_active=True, component__component_type='addition')), Decimal('0')))
            t = adpf_terms(employee, _gross, on)
            out['pension_salary'] = t['base'].quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
            out['pension_employee_rate'], out['pension_employer_rate'] = t['emp'], t['er']
            return out
    except ImportError:
        pass
    try:   # v1.62.3: old / new law limits and the employer's 15 % from AED 20,000 (new law) – PayrollPlus.legal.gpssa_terms
        from PayrollPlus.legal import gpssa_terms
        t = gpssa_terms(employee, sal, on)
        out['pension_salary'] = t['base'].quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
        out['pension_employee_rate'], out['pension_employer_rate'] = t['emp'], t['er']
        return out
    except ImportError:
        pass
    if sal:
        sal = min(max(sal, _rate('ae_gpssa_salary_min', on, '3000')), _rate('ae_gpssa_salary_max', on, '70000'))
    joined = getattr(employee, 'emp_joined_date', None)
    out['pension_salary'] = sal.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    out['pension_employee_rate'] = _rate('ae_gpssa_employee_new', on, '0.11') if (joined and joined >= GPSSA_NEW_LAW) else _rate('ae_gpssa_employee_old', on, '0.05')
    out['pension_employer_rate'] = _rate('ae_gpssa_employer', on, '0.125')
    return out


# ============================================================
# PAYSLIP TOTALS
# ============================================================

def calculate_payslip_totals(payslip):
    """
    Calculate payslip totals using ONLY components where
    SalaryComponent.show_in_payslip=True.

    Hidden components:
        - remain stored in PayslipComponent
        - available for reports
        - do not affect additions
        - do not affect deductions
        - do not affect gross
        - do not affect net
    """

    components = (
        payslip.components
        .select_related("component")
        .all()
    )

    total_additions = Decimal("0.00")
    total_deductions = Decimal("0.00")

    for payslip_component in components:

        component = payslip_component.component

        amount = Decimal(
            str(
                payslip_component.amount or "0.00"
            )
        )

        if not component.show_in_payslip:
            continue

        if component.component_type == "addition":
            total_additions += amount

        elif component.component_type == "deduction":
            total_deductions += amount

    gross_salary = total_additions

    net_salary = (
        total_additions -
        total_deductions
    )

    payslip.total_additions = total_additions
    payslip.total_deductions = total_deductions
    payslip.gross_salary = gross_salary
    payslip.net_salary = net_salary

    payslip.save(
        update_fields=[
            "total_additions",
            "total_deductions",
            "gross_salary",
            "net_salary",
        ]
    )

    return {
        "total_additions": total_additions,
        "total_deductions": total_deductions,
        "gross_salary": gross_salary,
        "net_salary": net_salary,
    }


# ============================================================
# PROCESS COMPLETE PAYROLL RUN
# ============================================================

def process_payroll_run(instance):
    """
    Process a PayrollRun branch-by-branch.

    Each branch gets:
        - its own PayStructure
        - its own payroll dates
        - its own total days
        - its own employees

    The PayrollRun is marked processed only after all
    branches have been processed successfully.
    """

    if instance.status != "pending":
        logger.info(
            f"PayrollRun {instance.id} status is "
            f"{instance.status}; skipping."
        )
        return

    branches = list(
        instance.branch.all()
    )

    if not branches:
        logger.warning(
            f"No branches assigned to PayrollRun "
            f"{instance.id}"
        )
        return

    processed_any = False

    for branch in branches:

        logger.info(
            f"Starting PayrollRun {instance.id} "
            f"for branch {branch.id} "
            f"({branch.branch_name})"
        )

        employees_all = (
            instance
            .get_employees()
            .filter(
                is_active=True,
                emp_branch=branch
            )
            .distinct()
        )
        # v1.18.0: one pass per pay structure (payroll group) of the branch
        groups = {}
        for e in employees_all:
            ps = structure_for(e)
            groups.setdefault(ps.pk if ps else None, (ps, []))[1].append(e.pk)
        for _ps_id, (_ps, _ids) in groups.items():
            start_date, end_date, total_days, _in_a, _in_b = _periods(instance, branch, _ps)
            instance._v1798_inputs = (_in_a, _in_b)   # v1.79.8 (#209)
            employees_qs = employees_all.filter(pk__in=_ids)
            from .perf import payroll_cache as _pc
            with _pc():
                process_payroll(instance, employees_qs, start_date, end_date, total_days)
            processed_any = True
            _store_window(instance, {(_in_a, _in_b)})
        continue

        employee_count = employees_qs.count()

        if employee_count == 0:
            logger.warning(
                f"No employees found for PayrollRun "
                f"{instance.id}, branch {branch.id}"
            )
            continue

        logger.info(
            f"PayrollRun {instance.id} | "
            f"Branch={branch.branch_name} | "
            f"Employees={employee_count} | "
            f"Start={start_date} | "
            f"End={end_date} | "
            f"Days={total_days}"
        )

        from .perf import payroll_cache   # v1.16.0 (D15)
        with payroll_cache():
            process_payroll(
                instance,
                employees_qs,
                start_date,
                end_date,
                total_days
            )

        processed_any = True

    if processed_any:
        instance.status = "processed"

        instance.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        logger.info(
            f"PayrollRun {instance.id} "
            f"marked as processed."
        )


# ============================================================
# PAYROLL RUN POST SAVE
# ============================================================

@receiver(
    post_save,
    sender="PayrollManagement.PayrollRun"
)
def payrollrun_post_save(
    sender,
    instance,
    created,
    **kwargs
):
    """
    PayrollRun creation signal.

    IMPORTANT:
    Do NOT process payroll here because M2M fields such as
    branch/employees are not guaranteed to be available yet.

    Payroll processing is triggered from the ViewSet after
    all M2M relationships and branch documents are created.
    """

    if not created:
        return

    if instance.status != "pending":
        return

    logger.info(
        f"PayrollRun {instance.id} created. "
        f"Waiting for M2M assignments before processing."
    )



logger = logging.getLogger(__name__)

from django.db.models.signals import m2m_changed
from django.dispatch import receiver
@receiver(m2m_changed, sender=SalaryStructure.employees.through)
def sync_employee_components_on_employee_change(sender, instance, action, pk_set, **kwargs):
    """
    Keep EmployeeSalaryStructure rows in sync when employees are
    added to or removed from a SalaryStructure.
    """
    if kwargs.get('reverse'):   # v1.79.9 (#208): from the employee's side (emp.assigned_salary_structures.add / remove) – it crashed before
        if action in ("post_add", "post_remove") and pk_set:
            for st in SalaryStructure.objects.filter(pk__in=pk_set):
                sync_employee_components_on_employee_change(sender, st, action, {instance.pk})
        elif action == "pre_clear":
            for st in SalaryStructure.objects.filter(employees=instance):
                sync_employee_components_on_employee_change(sender, st, "post_remove", {instance.pk})
        return
    if action == "post_add":
        components = instance.components.all()
        for emp_id in pk_set:
            for component in components:
                obj, created = EmployeeSalaryStructure.objects.get_or_create(
                    employee_id=emp_id,
                    component=component,
                    defaults={'amount': 0.00, 'is_active': True}
                )
                if not created and not obj.is_active:
                    # Employee was previously detached — reactivate instead of erroring
                    obj.is_active = True
                    obj.save(update_fields=['is_active'])

    elif action in ("post_remove", "pre_clear"):
        # pk_set is None on pre_clear, so resolve it from the relation first
        emp_ids = pk_set if pk_set is not None else set(instance.employees.values_list('id', flat=True))
        components = instance.components.all()
        EmployeeSalaryStructure.objects.filter(
            employee_id__in=emp_ids,
            component__in=components
        ).update(is_active=False)  # soft-deactivate, don't hard delete (keeps payroll history intact)


@receiver(m2m_changed, sender=SalaryStructure.components.through)
def sync_employee_components_on_component_change(sender, instance, action, pk_set, **kwargs):
    """
    Keep EmployeeSalaryStructure rows in sync when components are
    added to or removed from a SalaryStructure that already has employees.
    """
    if action == "post_add":
        employees = instance.employees.all()
        components = SalaryComponent.objects.filter(pk__in=pk_set)
        for component in components:
            for emp in employees:
                obj, created = EmployeeSalaryStructure.objects.get_or_create(
                    employee=emp,
                    component=component,
                    defaults={'amount': 0.00, 'is_active': True}
                )
                if not created and not obj.is_active:
                    obj.is_active = True
                    obj.save(update_fields=['is_active'])

    elif action in ("post_remove", "pre_clear"):
        comp_ids = pk_set if pk_set is not None else set(instance.components.values_list('id', flat=True))
        employees = instance.employees.all()
        EmployeeSalaryStructure.objects.filter(
            employee__in=employees,
            component_id__in=comp_ids
        ).update(is_active=False)


import contextlib as _contextlib
import threading as _threading
_ASSIGNED_ONLY = _threading.local()


@_contextlib.contextmanager
def assigned_only():
    """v1.67.19: a component made or changed on the Salary components screen is worked out only for the employees it is
    assigned to (Salary structures / Employee salary). Before, saving a new formula component gave it to every employee of the
    branch, paid from the next run. Components made by ZEO itself (statutory schemes, GPSSA …) are still given to everybody
    (their formula is 0 for those not covered)."""
    old = getattr(_ASSIGNED_ONLY, 'on', False)
    _ASSIGNED_ONLY.on = True
    try:
        yield
    finally:
        _ASSIGNED_ONLY.on = old


# v1.107.2 (F-16): a formula paid from the month's inputs (absence, unpaid leave, late, overtime …) is 0 for everybody without
# that input, so it is given to every employee of its branch even when saved on the Salary components screen. Before, an
# "Absence deduction" changed to a formula there was only worked out for employees it had been assigned to by hand – an
# absent employee without it was paid in full.
_INPUT_NAMES = ('absent_days', 'unpaid_leave_days', 'days_without_pay', 'late_count', 'late_minutes', 'late_penalty_days',
                'early_count', 'early_minutes', 'missing_punch_days', 'half_day_count', 'ot_weighted_hours', 'ot_hours',
                'normal_ot_hours', 'weekend_ot_hours', 'holiday_ot_hours', 'night_ot_hours', 'normal_ot_weighted_hours',
                'weekend_ot_weighted_hours', 'holiday_ot_weighted_hours')


def _input_driven(formula):
    if not formula:
        return False
    names = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", formula))
    return bool(names & set(_INPUT_NAMES))


@receiver(post_save, sender=SalaryComponent)
def update_employee_salary_structure(sender, instance, created, **kwargs):
    # if not instance.is_fixed and instance.formula:
    if instance.component_value_type == "variable" and instance.formula:
        EmpMaster = apps.get_model('EmpManagement', 'emp_master')
        EmployeeSalaryStructure = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
        
        # v1.16.0 (D15): branch / department / designation / category read with the employees (used by every lookup)
        employees = EmpMaster.objects.all().select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id')
        # v1.62.1: a component of one branch is worked out for that branch's employees (and anyone it was given to by hand) –
        # it was added to every employee of the company, so each new branch (whose components are copied) gave all
        # employees a second set of rows, and the new branch could then not be deleted
        if getattr(instance, 'branch_id', None):
            from django.db.models import Q
            employees = employees.filter(Q(emp_branch_id_id=instance.branch_id) |
                                         Q(pk__in=EmployeeSalaryStructure.objects.filter(component=instance).values('employee_id'))).distinct()
        if getattr(_ASSIGNED_ONLY, 'on', False) and not _input_driven(instance.formula):   # v1.67.19
            employees = employees.filter(pk__in=EmployeeSalaryStructure.objects.filter(component=instance).values('employee_id'))

        from .perf import payroll_cache   # v1.16.0 (D15): one shift plan / rule / calendar read for all employees
        from django.db import transaction
        # v1.16.0 (D15): one transaction for all employees (was one commit per employee, ~15 ms each); same rows
        with payroll_cache(), transaction.atomic():
            _recalculate_component_for(instance, employees)


def _recalculate_component_for(instance, employees):
    """v1.16.0: body of update_employee_salary_structure (same calculation), run inside payroll_cache()."""
    EmployeeSalaryStructure = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
    for employee in employees:
        # Get variables including fixed components, calendar_days, ot_hours etc.
        variables = get_formula_variables(employee)

        try:
            amount = evaluate_formula(instance.formula, variables, employee, instance)
        except Exception as e:
            logger.error(f"Formula evaluation error for {employee}: {e}")
            amount = Decimal('0.00')

        logger.info(f"Calculated amount for {instance.name} ({instance.code}) for employee {employee}: {amount}")

        # v1.20.2: a row HR switched off (component not for this employee) stays off when the component is edited – before,
        # every save of the component switched it on again for everybody (e.g. overtime for staff not entitled to it)
        _row = EmployeeSalaryStructure.objects.filter(employee=employee, component=instance).first()
        if _row is not None:
            if _row.amount != amount:
                EmployeeSalaryStructure.objects.filter(pk=_row.pk).update(amount=amount)
        else:
            EmployeeSalaryStructure.objects.create(employee=employee, component=instance, amount=amount, is_active=True)
        logger.info(f"Updated EmployeeSalaryStructure for {employee} with component {instance.name} - Amount: {amount}")


def _roster_days(employee, start_date, end_date):
    """v1.18.0: {date: is rest day} for the days a published roster (or a day change) plans for the employee."""
    out = {}
    try:
        from ShiftPlanner.resolver import Book
        a = start_date.date() if isinstance(start_date, datetime) else start_date
        b = end_date.date() if isinstance(end_date, datetime) else end_date
        book = Book(a, b, [employee.pk])
        d = a
        while d <= b:
            r = book.get(employee, d, sources=('roster', 'override'))
            if r is not None:
                out[d] = bool(r.get('off'))
            d += timedelta(days=1)
    except Exception:
        logger.debug('roster days not available', exc_info=True)
    return out


def get_formula_variables(employee, start_date=None, end_date=None):
    """v1.59.0: every legal rule (rule sets, statutory rates, legal rates) as in force on the first day of the pay month
    (process_payroll sets it from the run's month; a direct call uses start_date)."""
    try:
        from CountryPack.services import rules_on, rule_date_set
    except ImportError:
        return _get_formula_variables(employee, start_date, end_date)
    if rule_date_set():
        return _get_formula_variables(employee, start_date, end_date)
    with rules_on(start_date):
        return _get_formula_variables(employee, start_date, end_date)


def _get_formula_variables(employee, start_date=None, end_date=None):
    EmpLeaveBalance = apps.get_model("calendars", "emp_leave_balance")
    Attendance = apps.get_model("calendars", "Attendance")
    EmployeeOvertime = apps.get_model("calendars", "EmployeeOvertime")
    EmployeeSalaryStructure = apps.get_model(
        "PayrollManagement",
        "EmployeeSalaryStructure"
    )
    AirTicketRequest = apps.get_model(
        "PayrollManagement",
        "AirTicketRequest"
    )
    LeaveEncashmentTransaction = apps.get_model(
        "calendars",
        "LeaveEncashmentTransaction"
    )
    PayStructure = apps.get_model(
        "PayrollManagement",
        "PayStructure"
    )

    if not start_date or not end_date:
        today = datetime.today().date()
        start_date = today.replace(day=1)
        end_date = today.replace(
            day=monthrange(today.year, today.month)[1]
        )

    # v1.16.0 (D15): the branch's payroll settings once per run (PayrollManagement.perf)
    from .perf import memo as _memo
    # v1.62.2 (item 59): the employee's own pay structure (most specific match: designation / category / department / branch –
    # the one the payroll run uses for the employee's days), not the first structure of the branch – with two pay structures in
    # a branch the formulas got the fixed days / overtime source of the other group
    pay_structure = _memo(('pay_structure_for', employee.pk), lambda: structure_for(employee))

    fixed_days = (
        pay_structure.fixed_working_days
        if pay_structure
        and pay_structure.fixed_working_days
        else 30
    )

    variables = {
        "calendar_days": Decimal(
            str((end_date - start_date).days + 1)
        ),
        "fixed_days": Decimal(str(fixed_days)),
        "standard_hours": Decimal("160.0"),
        "paid_days": Decimal(str(fixed_days)),   # v1.20.2: set to the payslip's paid days when payroll runs
    }

    # v1.20.2: days of the period the employee was employed (joining date / last working day inside the period) – for
    # pro-rating accruals (gratuity, leave salary, air ticket provision) of joiners and leavers
    try:
        _a0 = start_date.date() if isinstance(start_date, datetime) else start_date
        _b0 = end_date.date() if isinstance(end_date, datetime) else end_date
        _j0 = getattr(employee, 'emp_joined_date', None)
        _l0 = last_working_day(employee)
        _f0 = max(_a0, _j0) if _j0 else _a0
        _t0 = min(_b0, _l0) if _l0 else _b0
        variables["employed_days"] = Decimal(max(0, (_t0 - _f0).days + 1))
    except Exception:
        variables["employed_days"] = variables["calendar_days"]

    # ========================================================
    # OVERTIME
    # ========================================================

    ot_filter = {
        "employee": employee,
        "date__range": (start_date, end_date),
    }

    # overtime_source is optional because older PayStructure
    # records/models may not contain this field.
    overtime_source = getattr(
        pay_structure,
        "overtime_source",
        None
    )

    if overtime_source in ("ATTENDANCE", "MANUAL"):
        ot_filter["source"] = overtime_source

    # v1.12.0: only approved overtime is paid (attendance OT waits for approval; OT entered / imported
    # by HR – source MANUAL – counts as approved)
    from django.db.models import Q as _Q
    ot_filter["pk__in"] = EmployeeOvertime.objects.filter(
        _Q(approved=True) | _Q(source="MANUAL"), employee=employee, date__range=(start_date, end_date)
    ).values("pk")

    # v1.16.0 (D15): total and the normal / weekend / holiday split in one query (were four) – same sums
    _ot = (
        EmployeeOvertime.objects
        .filter(**ot_filter)
        .aggregate(
            total_hours=Sum("hours"),
            normal=Sum("hours", filter=Q(ot_type="NORMAL")),
            weekend=Sum("hours", filter=Q(ot_type="WEEKEND")),
            holiday=Sum("hours", filter=Q(ot_type="HOLIDAY")),
            night=Sum("hours", filter=Q(ot_type="NIGHT")),   # v1.20.2
        )
    )
    variables["ot_hours"] = (
        _ot["total_hours"]
        or Decimal("0.00")
    )

    # ========================================================
    # AIR TICKET ENCASHMENT
    # ========================================================

    # v1.62.3 (items 101, 102, 103): only cash payouts payroll may pay (own, approved, not expired allocation whose ticket was not
    # taken) – the same rule as the payout below, so a formula component air_ticket_encashment never pays a refused payout
    try:
        from PayrollPlus.air_rules import payout_problem as _v1623_payout_problem
    except ImportError:
        _v1623_payout_problem = lambda _t: None
    variables["air_ticket_encashment"] = sum(
        (Decimal(str(_t.allocation.amount or "0.00")) for _t in AirTicketRequest.objects
         .filter(
            employee=employee,
            request_type="ENCASHMENT",
            status="APPROVED",
            request_date__range=(start_date, end_date),
         ).select_related("allocation")
         if _v1623_payout_problem(_t) is None),
        Decimal("0.00")
    )

    # ========================================================
    # WEEKEND / HOLIDAY DAYS
    # ========================================================

    # v1.16.0 (D15): weekend / holiday calendars once per employee and run (PayrollManagement.perf), attendance days in
    # one query instead of one query per day of the period – same values as before
    from .perf import memo as _memo
    from .perf import employee_weekend_days as _wk_days, employee_holidays as _hol_days
    weekend_days = _memo(('weekend_days', employee.pk), lambda: _wk_days(employee))
    holiday_dates = _memo(('holidays', employee.pk, start_date, end_date), lambda: _hol_days(
        employee,
        start_date,
        end_date
    ))
    _att_dates = set(
        Attendance.objects.filter(employee=employee, date__range=(start_date, end_date)).values_list("date", flat=True)
    )

    weekend_ot_days = 0
    holiday_ot_days = 0
    holiday_weekend_ot_days = 0

    # v1.18.0: employees on a published roster (hospital shifts) have their rest days in the roster, not on Saturday / Sunday –
    # a rostered weekend shift is a working day and a rostered day off is their rest day
    # v1.62.6 (item 22): the roster days are part of the working-day plan below (_roster_days no longer read here)

    # v1.62.6 (item 22): one answer per day (calendars/workdays.py): roster > shift override > shift pattern > weekend calendar
    # (most specific weekend assignment wins, category counted). Before: roster / override, else the weekend calendar of the
    # first assignment by id (category ignored, a shift pattern's days off not seen).
    from .perf import working_day_plan as _wd_plan
    _plan = _wd_plan(employee, start_date, end_date)

    def _rest_day(d):
        d0 = d.date() if isinstance(d, datetime) else d
        return _plan.day(employee, d0).off

    def _holiday(d):
        d0 = d.date() if isinstance(d, datetime) else d
        return _plan.day(employee, d0).holiday

    for single_date in daterange(start_date, end_date):

        is_weekend = _rest_day(single_date)
        is_holiday = _holiday(single_date)   # v1.62.6 (item 22)

        attended = (single_date.date() if isinstance(single_date, datetime) else single_date) in _att_dates

        if is_weekend and attended:
            weekend_ot_days += 1

        elif is_holiday and attended:
            holiday_ot_days += 1

    holiday_weekend_ot_days = (
        weekend_ot_days + holiday_ot_days
    )

    variables["weekend_ot_days"] = Decimal(
        weekend_ot_days
    )

    variables["holiday_ot_days"] = Decimal(
        holiday_ot_days
    )

    variables["holiday_weekend_ot_days"] = Decimal(
        holiday_weekend_ot_days
    )

    # ========================================================
    # WORKING DAYS
    # ========================================================

    working_days = get_working_days(
        employee,
        start_date,
        end_date
    )

    variables["working_days"] = Decimal(
        str(working_days)
    )

    # v1.11.0: clearer day counts – working_days stays "days present in the attendance calendar" for existing formulas
    try:
        _wk = set(weekend_days)    # v1.16.0 (D15): same calendars as above (were read again)
        _hol = set(holiday_dates)
        variables["scheduled_working_days"] = Decimal(sum(1 for d in daterange(start_date, end_date)
                                                         if _plan.day(employee, d.date() if isinstance(d, datetime) else d).working))   # v1.62.6 (item 22)
    except Exception:
        variables["scheduled_working_days"] = Decimal("0")
    variables["present_days"] = Decimal(str(working_days))
    try:
        _AC = apps.get_model("calendars", "AttendanceCalendar")
        variables["unpaid_leave_days"] = Decimal(str(_AC.objects.filter(employee=employee, date__range=(start_date, end_date))
                                                     .aggregate(t=Sum("unpaid_fraction"))["t"] or 0))
    except Exception:
        variables["unpaid_leave_days"] = Decimal("0")
    try:   # v1.20.2: days without pay only – unpaid leave and absence (a day at half pay, e.g. maternity, is not one)
        variables["days_without_pay"] = Decimal(str(_AC.objects.filter(employee=employee, date__range=(start_date, end_date)).filter(
            Q(status="Absent") | Q(leave_type__type="unpaid")).aggregate(t=Sum("unpaid_fraction"))["t"] or 0))
    except Exception:
        variables["days_without_pay"] = variables["unpaid_leave_days"]

    # v1.11.0: hours worked in the period (WORKHOURS() / worked_hours in formulas)
    try:
        _wh = Attendance.objects.filter(employee=employee, date__range=(start_date, end_date), total_hours__isnull=False) \
            .aggregate(t=Sum("total_hours"))["t"]
        variables["worked_hours"] = (Decimal(str(round(_wh.total_seconds() / 3600, 2))) if _wh else Decimal("0.00"))
    except Exception:
        variables["worked_hours"] = Decimal("0.00")
    try:   # v1.68.0 (items 33, 34): hourly_rate / daily_rate / is_hourly / is_daily and the GCC nationals' pension (PayrollExtras)
        from PayrollExtras.services import formula_vars as _v168_vars
        variables.update(_v168_vars(employee))
    except Exception:   # noqa: BLE001
        pass

    # ========================================================
    # EMPLOYEE VARIABLES
    # ========================================================

    variables["employee.grade"] = str(
        getattr(employee, "grade", "")
    )

    variables["employee.employee_type"] = str(
        getattr(employee, "employee_type", "")
    )

    variables["employee.emp_joined_date"] = (
        employee.emp_joined_date.strftime("%Y-%m-%d")
        if getattr(employee, "emp_joined_date", None)
        else ""
    )

    # ========================================================
    # YEARS OF SERVICE
    # ========================================================

    years_of_service = Decimal("0.00")

    if employee.emp_joined_date:

        # v1.20.2: the joining day counts as a day of service (joined 2 Oct 2021 → 5.00 years on 30 Sep 2026, not 4.997)
        _end = end_date.date() if isinstance(end_date, datetime) else end_date
        _lwd = last_working_day(employee)
        if _lwd and _lwd < _end:
            _end = _lwd
        service_days = (
            _end - employee.emp_joined_date
        ).days + 1

        if service_days > 0:

            years_of_service = (
                Decimal(str(service_days))
                / Decimal("365")
            )

    variables["years_of_service"] = years_of_service

    # ========================================================
    # LEAVE ENCASHMENT
    # ========================================================

    encashment_amount = (
        LeaveEncashmentTransaction.objects
        .filter(
            employee=employee,
            reset_date__range=(start_date, end_date)
        )
        .aggregate(
            total_encashment=Sum("encashment_amount")
        )["total_encashment"]
        or Decimal("0.00")
    )

    variables["encashed_days"] = Decimal(
        str(encashment_amount)
    )

    # v1.10.0: approved leave encashments not paid yet → use in a "Leave Encashment" component
    # (payroll category leave_encashment, formula: leave_encashment_amount)
    try:
        LeaveEncashmentRequest = apps.get_model("PayrollManagement", "LeaveEncashment")
        variables["leave_encashment_amount"] = (
            LeaveEncashmentRequest.objects.filter(
                employee=employee, status="approved", payroll_run__isnull=True,
                approved_at__date__lte=end_date,
            ).aggregate(total=Sum("encashment_amount"))["total"]
            or Decimal("0.00")
        )
    except Exception:
        variables["leave_encashment_amount"] = Decimal("0.00")

    # v1.11.0: approved expense reports to be paid with payroll (component formula: expense_reimbursement_amount)
    try:
        from ExpenseManagement.services import expense_reimbursement_amount
        variables["expense_reimbursement_amount"] = expense_reimbursement_amount(employee, start_date, end_date)
    except Exception:
        variables["expense_reimbursement_amount"] = Decimal("0.00")

    # v1.89.0 (#199): approved sales commission statements of the employee not paid yet (component formula: sales_commission_amount)
    try:
        from ZeoSales.commission import sales_commission_amount
        variables["sales_commission_amount"] = sales_commission_amount(employee, start_date, end_date)
    except Exception:
        variables["sales_commission_amount"] = Decimal("0.00")
    try:   # v1.106.5: + approved CRM commissions (CRM › Commissions) not paid yet – one variable for both apps
        from ZeoCRM.payroll import crm_commission_amount
        variables["sales_commission_amount"] = variables["sales_commission_amount"] + crm_commission_amount(employee, start_date, end_date)
    except Exception:
        pass

    # v1.12.0: asset damage / loss recovery instalments due (component formula: asset_recovery_amount)
    try:
        from AssetPlus.services import asset_recovery_amount
        variables["asset_recovery_amount"] = asset_recovery_amount(employee, start_date, end_date)
    except Exception:
        variables["asset_recovery_amount"] = Decimal("0.00")

    # ========================================================
    # OVERTIME BREAKDOWN
    # ========================================================

    variables["normal_ot_hours"] = (
        _ot["normal"]
        or Decimal("0.00")
    )

    variables["weekend_ot_hours"] = (
        _ot["weekend"]
        or Decimal("0.00")
    )

    variables["holiday_ot_hours"] = (
        _ot["holiday"]
        or Decimal("0.00")
    )

    # v1.20.2: night overtime (22:00–04:00, Decree-Law 33/2021 Art. 19 – at least 50% for non-shift workers)
    variables["night_ot_hours"] = (
        _ot.get("night")
        or Decimal("0.00")
    )

    variables["ot_normal_rate"] = get_ot_rate(
        employee,
        "NORMAL"
    )

    variables["ot_weekend_rate"] = get_ot_rate(
        employee,
        "WEEKEND"
    )
    variables["ot_night_rate"] = get_ot_rate(employee, "NIGHT")   # v1.20.2

    variables["ot_holiday_rate"] = get_ot_rate(
        employee,
        "HOLIDAY"
    )

    # ========================================================
    # v1.12.0 ATTENDANCE: late / early / absent / missing punch / half day / breaks,
    # rate-weighted approved OT and standard hours from the planned shifts (AttendancePlus),
    # plus the shift planner variables (night / shift allowance ...) when installed.
    # ========================================================
    try:
        from AttendancePlus.payroll import variables as _att_vars
        variables.update(_att_vars(employee, start_date, end_date, overtime_ids=ot_filter["pk__in"]))
    except ImportError:
        from .formula import ATTENDANCE_VARIABLE_NAMES
        for _n in ATTENDANCE_VARIABLE_NAMES:
            variables.setdefault(_n, Decimal("0"))
    except Exception:
        logger.exception("attendance payroll variables failed for %s", employee.pk)
    try:
        from ShiftPlanner.payroll import variables as _shift_vars
        variables.update(_shift_vars(employee, start_date, end_date) or {})
    except ImportError:
        pass
    except Exception:
        logger.exception("shift planner payroll variables failed for %s", employee.pk)

    # ========================================================
    # SALARY STRUCTURE
    # ========================================================

    salary_structs = (
        EmployeeSalaryStructure.objects
        .filter(
            employee=employee,
            is_active=True
        )
        .select_related("component")
    )
    # v1.62.2 (item 45): the amounts valid in the pay period (valid_from / valid_until and dated salary changes, shared by days
    # when a change starts inside the period) – the current amount was used for every month, so an increase effective March
    # 2027 was already paid in November 2026. Rows are copies (never saved).
    try:
        from .salary_dates import period_rows as _v1622_period_rows
        salary_structs = _v1622_period_rows(employee, start_date, end_date, list(salary_structs))
    except Exception:
        logger.exception("salary valid in the period failed for %s – current amounts used", employee.pk)
        salary_structs = list(salary_structs)

    # ========================================================
    # FIXED COMPONENTS
    #
    # Primary variable:
    #     BAS
    #
    # Also create a safe name alias:
    #     basic_salary
    #
    # Example:
    #     Basic Salary -> BAS
    # ========================================================

    # v1.67.15 a fixed component or monthly input the employee does not have counts as 0 in a formula: one company formula such as
    # (BAS + HOUSING + FOOD) / 30 * ABSN gave "Unknown name FOOD" – and so 0 – for every employee without a food allowance
    try:
        _SC16715 = apps.get_model("PayrollManagement", "SalaryComponent")
        for _code in _SC16715.objects.filter(Q(component_value_type="fixed") | Q(component_value_type="variable", formula__isnull=True)
                                             | Q(component_value_type="variable", formula="")).exclude(code__isnull=True).exclude(code="") \
                .values_list("code", flat=True).distinct():
            variables.setdefault(_code, Decimal("0.00"))
    except Exception:
        logger.exception("component codes as 0 for %s", getattr(employee, "pk", None))

    for sc in salary_structs:

        comp = sc.component

        # v1.20.2: a variable component without a formula is a monthly input (entered or imported for the month, set back
        # to 0 after the run) – its amount can now be used in formulas too, e.g. NSHIFT (night shifts worked this month)
        # in the formula NSHIFT * 15
        is_input = (comp.component_value_type == "variable" and not (comp.formula or "").strip())
        if (
            (comp.component_value_type == "fixed" or is_input)
            and sc.amount is not None
        ):

            value = Decimal(str(sc.amount))

            # Primary formula variable = component code
            if comp.code:
                variables[comp.code] = value

            # Human-readable component name alias
            component_name = str(
                comp.name or ""
            ).strip()

            if component_name:

                safe_name = re.sub(
                    r"[^a-zA-Z0-9_]",
                    "_",
                    component_name
                )

                safe_name = re.sub(
                    r"_+",
                    "_",
                    safe_name
                ).strip("_").lower()

                if safe_name:
                    variables[safe_name] = value

    # ========================================================
    # BASIC SALARY
    # ========================================================

    basic_salary = Decimal("0.00")

    # v1.16.0 (D15): from the rows already read (was a second query; same row: the first by id, rows are unique per component)
    # v1.73.7: Basic = the sum of the Basic-category lines (was the first line by id) – PayrollManagement/basic.py
    from .basic import basic_from_rows, basic_rows
    basic_salary = basic_from_rows(salary_structs)
    for _b in basic_rows(salary_structs):
        if _b.component.code and _b.amount is not None:
            variables[_b.component.code] = Decimal(str(_b.amount))   # each Basic item's own code keeps its own amount

    variables["basic_salary"] = basic_salary

    # ========================================================
    # LEAVE BALANCES
    #
    # Example:
    # AL-UAE -> leave_balance_al_uae
    # SL-UAE -> leave_balance_sl_uae
    # ========================================================

    leave_balances = (
        EmpLeaveBalance.objects
        .filter(employee=employee)
        .select_related("leave_type")
    )

    for lb in leave_balances:

        balance = Decimal(
            str(lb.balance or "0.00")
        )

        leave_type = lb.leave_type

        leave_code = getattr(
            leave_type,
            "code",
            None
        )

        if not leave_code:

            leave_code = getattr(
                leave_type,
                "leave_type",
                ""
            )

        safe_leave_code = str(
            leave_code or ""
        ).strip()

        safe_leave_code = re.sub(
            r"[^a-zA-Z0-9_]",
            "_",
            safe_leave_code
        )

        safe_leave_code = re.sub(
            r"_+",
            "_",
            safe_leave_code
        ).strip("_").lower()

        if not safe_leave_code:
            continue

        variable_name = (
            f"leave_balance_{safe_leave_code}"
        )

        variables[variable_name] = balance

        logger.debug(
            f"Leave balance variable created: "
            f"{variable_name} = {balance}"
        )

    # ========================================================
    # GRATUITY VARIABLES
    # ========================================================

    gratuity_vars = get_gratuity_variables(
        employee=employee,
        years_of_service=years_of_service,
        gratuity_type="resignation",
        basic_salary=basic_salary
    )

    variables.update(gratuity_vars)

    # v1.31.0: statutory schemes of the company country (GOSI, PASI, EPF, ESI, TDS …)
    try:
        from PayrollPlus.statutory import variables as _stat_vars
        variables.update(_stat_vars(employee, rows=salary_structs))   # v1.62.2 (item 45): salary valid in the period
    except Exception:
        logger.exception("statutory variables failed for %s", employee.pk)

    # v1.18.0: UAE nationals – GPSSA pension instead of the Labour Law gratuity
    try:
        variables.update(pension_variables(employee, start_date, end_date, rows=salary_structs))   # v1.62.2 (item 45)
        if variables.get('is_national') == Decimal('1'):
            for _k in ('gratuity_days', 'monthly_gratuity_accrual', 'total_gratuity_liability'):
                if _k in variables:
                    variables[_k] = Decimal('0.00')
    except Exception:
        logger.exception("pension variables failed for %s", employee.pk)

    # v1.107.2 (F-07/F-20): overtime hourly rate from the payroll rule's overtime basis – basic only (default) or basic plus the
    # components the client chose, over the planned hours of the month (default, as before) or a fixed days × hours.
    #   ot_basis_amount = basic (+ chosen components)      ot_hourly_rate = ot_basis_amount / OT hours
    # Formula:  ot_hourly_rate * ot_weighted_hours  (basic_salary / standard_hours * ot_weighted_hours gives the same as before)
    # v1.107.9: one overtime hourly rate for both teams' settings – a payroll rule with an overtime basis of its own (basic + chosen
    # components, or fixed days × hours) wins; else the company method of Payroll controls (v1.107.2 F16: MOHRE ÷ 30 ÷ 8, × 12 ÷ 365 …)
    # once a company has chosen one; else basic ÷ the planned hours of the month, as before. Pay changes only when someone chooses.
    try:
        from PayrollPlus.payrules import options as _ot_opts
        from PayrollPlus import ot_rate as _OTR
        _o = _ot_opts(pay_structure) if pay_structure else {'ot_basis': 'basic', 'ot_components': [], 'ot_hours_basis': 'planned'}
        if not _OTR.rule_explicit(_o) and _OTR.company_method():
            _basic_ids = {id(_b) for _b in basic_rows(salary_structs)}
            _fixed_earn = sum((Decimal(str(_r.amount)) for _r in salary_structs
                               if _r.amount is not None and id(_r) not in _basic_ids and _r.component.component_type == "addition"
                               and _r.component.component_value_type == "fixed" and _r.component.payroll_category != "overtime"), Decimal("0"))
            _OTR.add_variables(variables, end_date, _fixed_earn)
        else:
            _amt = Decimal(str(variables.get("basic_salary") or 0))
            if _o.get('ot_basis') == 'selected':
                for _c in _o.get('ot_components') or []:
                    if _c in ('BAS',) or _c == variables.get('_basic_code'):
                        continue
                    _amt += Decimal(str(variables.get(_c) or 0))
            if _o.get('ot_hours_basis') == 'fixed':
                _hrs = Decimal(str(_o.get('ot_fixed_days') or 30)) * Decimal(str(_o.get('ot_hours_per_day') or 8))
            else:
                _hrs = Decimal(str(variables.get("standard_hours") or 0))
            variables["ot_basis_amount"] = _amt.quantize(Decimal("0.01"))
            variables["ot_divisor_hours"] = _hrs
            variables["ot_hourly_rate"] = (_amt / _hrs) if _hrs else Decimal("0")
    except Exception:
        logger.exception("overtime basis failed for %s", employee.pk)
        variables.setdefault("ot_basis_amount", Decimal(str(variables.get("basic_salary") or 0)))
        variables.setdefault("ot_divisor_hours", Decimal(str(variables.get("standard_hours") or 0)))
        _h = variables["ot_divisor_hours"]
        variables.setdefault("ot_hourly_rate", (variables["ot_basis_amount"] / _h) if _h else Decimal("0"))
    # v1.107.9: the names of both teams' formula variables always mean the same rate
    variables.setdefault("ot_basis_amount", variables.get("ot_rate_base_pay", Decimal(str(variables.get("basic_salary") or 0))))
    variables.setdefault("ot_divisor_hours", variables.get("ot_rate_hours", Decimal(str(variables.get("standard_hours") or 0))))
    variables.setdefault("ot_rate_base_pay", variables["ot_basis_amount"])
    variables.setdefault("ot_rate_hours", variables["ot_divisor_hours"])
    variables.setdefault("ot_amount", (Decimal(str(variables.get("ot_hourly_rate") or 0)) * Decimal(str(variables.get("ot_weighted_hours") or 0))).quantize(Decimal("0.01")))

    # ========================================================
    # FORMULA COMPONENTS
    #
    # Evaluate these AFTER:
    #   - fixed salary components
    #   - leave balances
    #   - gratuity variables
    #
    # Therefore formulas can use:
    #   BAS
    #   basic_salary
    #   fixed_days
    #   leave_balance_al_uae
    #   years_of_service
    #   etc.
    # ========================================================

    # v1.11.0: a formula may use another formula component – calculate them in dependency order
    from .formula import order_components
    _formula_scs = [sc for sc in salary_structs if sc.component.component_value_type != "fixed" and sc.component.formula]
    _order, _cycle = order_components([sc.component for sc in _formula_scs])
    if _cycle:
        logger.error("Formula components refer to each other (circle): %s – they are paid as 0",
                     ", ".join(c.code or c.name for c in _cycle))
    _rank = {c.pk: i for i, c in enumerate(_order)}
    _ordered_scs = sorted((sc for sc in _formula_scs if sc.component.pk in _rank), key=lambda sc: _rank[sc.component.pk])

    for sc in _ordered_scs:

        comp = sc.component

        if (
            comp.component_value_type != "fixed"
            and comp.formula
        ):

            try:

                value = evaluate_formula(
                    comp.formula,
                    variables,
                    employee,
                    comp
                )

                value = Decimal(str(value))

                if comp.code:
                    variables[comp.code] = value

                # Also make the calculated component
                # available using its safe name.
                component_name = str(
                    comp.name or ""
                ).strip()

                if component_name:

                    safe_name = re.sub(
                        r"[^a-zA-Z0-9_]",
                        "_",
                        component_name
                    )

                    safe_name = re.sub(
                        r"_+",
                        "_",
                        safe_name
                    ).strip("_").lower()

                    if safe_name:
                        variables[safe_name] = value

            except Exception as e:

                logger.error(
                    f"Formula error for "
                    f"{comp.name} "
                    f"(code={comp.code}): {e}"
                )

                if comp.code:
                    variables[comp.code] = Decimal("0.00")

    return variables


# def get_formula_variables(employee, start_date=None, end_date=None):
#     EmpLeaveBalance = apps.get_model('calendars','emp_leave_balance')

#     Attendance = apps.get_model('calendars', 'Attendance')
#     EmployeeOvertime = apps.get_model('calendars', 'EmployeeOvertime')
#     EmployeeSalaryStructure = apps.get_model(
#         'PayrollManagement',
#         'EmployeeSalaryStructure'
#     )
#     AirTicketRequest = apps.get_model(
#         'PayrollManagement',
#         'AirTicketRequest'
#     )
#     LeaveEncashmentTransaction = apps.get_model(
#         'calendars',
#         'LeaveEncashmentTransaction'
#     )

#     if not start_date or not end_date:
#         today = datetime.today().date()
#         start_date = today.replace(day=1)
#         end_date = today.replace(
#             day=monthrange(today.year, today.month)[1]
#         )

#     PayStructure = apps.get_model(
#         "PayrollManagement",
#         "PayStructure"
#     )

#     pay_structure = PayStructure.objects.filter(
#         branch=employee.emp_branch_id
#     ).first()

#     variables = {
#         'calendar_days': Decimal(
#             str((end_date - start_date).days + 1)
#         ),
#         'fixed_days': Decimal(
#             str(
#                 pay_structure.fixed_working_days
#                 if pay_structure
#                 and pay_structure.fixed_working_days
#                 else '30.0'
#             )
#         ),
#         'standard_hours': Decimal('160.0'),
#     }

#     # -----------------------------------------------------
#     # OVERTIME
#     # -----------------------------------------------------
#     ot_filter = {
#         'employee': employee,
#         'date__range': (start_date, end_date)
#     }
    
#     if pay_structure:
#         if pay_structure.overtime_source == 'ATTENDANCE':
#             ot_filter['source'] = 'ATTENDANCE'
#         elif pay_structure.overtime_source == 'MANUAL':
#             ot_filter['source'] = 'MANUAL'

#     variables['ot_hours'] = (
#         EmployeeOvertime.objects.filter(**ot_filter).aggregate(
#             total_hours=Sum('hours')
#         )['total_hours']
#         or Decimal('0.00')
#     )
#     # variables['ot_hours'] = (
#     #     EmployeeOvertime.objects.filter(
#     #         employee=employee,
#     #         date__range=(start_date, end_date)
#     #     ).aggregate(
#     #         total_hours=Sum('hours')
#     #     )['total_hours']
#     #     or Decimal('0.00')
#     # )

#     # -----------------------------------------------------
#     # AIR TICKET ENCASHMENT
#     # -----------------------------------------------------

#     variables['air_ticket_encashment'] = (
#         AirTicketRequest.objects.filter(
#             employee=employee,
#             request_type='ENCASHMENT',
#             status='APPROVED',
#             request_date__range=(start_date, end_date)
#         ).aggregate(
#             total_encashment=Sum('allocation__amount')
#         )['total_encashment']
#         or Decimal('0.00')
#     )

#     # -----------------------------------------------------
#     # WEEKEND / HOLIDAY DAYS
#     # -----------------------------------------------------

#     weekend_days = get_employee_weekend_days(employee)
#     holiday_dates = get_employee_holidays(
#         employee,
#         start_date,
#         end_date
#     )

#     weekend_ot_days = 0
#     holiday_ot_days = 0

#     for single_date in daterange(start_date, end_date):

#         weekday = single_date.strftime("%A")

#         is_weekend = weekday in weekend_days
#         is_holiday = single_date in holiday_dates

#         attended = Attendance.objects.filter(
#             employee=employee,
#             date=single_date
#         ).exists()

#         if is_weekend and attended:
#             weekend_ot_days += 1

#         elif is_holiday and attended:
#             holiday_ot_days += 1

#     variables['weekend_ot_days'] = Decimal(weekend_ot_days)
#     variables['holiday_ot_days'] = Decimal(holiday_ot_days)
#     variables['holiday_weekend_ot_days'] = Decimal(
#         weekend_ot_days + holiday_ot_days
#     )

#     working_days = get_working_days(
#         employee,
#         start_date,
#         end_date
#     )

#     variables['working_days'] = float(working_days)

#     # -----------------------------------------------------
#     # EMPLOYEE VARIABLES
#     # -----------------------------------------------------

#     variables['employee.grade'] = str(
#         getattr(employee, 'grade', '')
#     )

#     variables['employee.employee_type'] = str(
#         getattr(employee, 'employee_type', '')
#     )

#     variables['employee.emp_joined_date'] = (
#         employee.emp_joined_date.strftime('%Y-%m-%d')
#         if getattr(employee, 'emp_joined_date', None)
#         else ''
#     )

#     # -----------------------------------------------------
#     # YEARS OF SERVICE
#     # -----------------------------------------------------

#     years_of_service = Decimal('0.00')

#     if employee.emp_joined_date:

#         service_days = (
#             end_date - employee.emp_joined_date
#         ).days

#         if service_days > 0:
#             years_of_service = (
#                 Decimal(str(service_days))
#                 / Decimal('365')
#             )

#     variables['years_of_service'] = years_of_service

#     # -----------------------------------------------------
#     # LEAVE ENCASHMENT
#     # -----------------------------------------------------

#     encashment_amount = (
#         LeaveEncashmentTransaction.objects.filter(
#             employee=employee,
#             reset_date__range=(start_date, end_date)
#         ).aggregate(
#             total_encashment=Sum('encashment_amount')
#         )['total_encashment']
#         or Decimal('0.00')
#     )

#     variables['encashed_days'] = encashment_amount

#     # -----------------------------------------------------
#     # OVERTIME BREAKDOWN
#     # -----------------------------------------------------

#     # overtimes = EmployeeOvertime.objects.filter(
#     #     employee=employee,
#     #     date__range=(start_date, end_date),
#     # )
#     overtimes = EmployeeOvertime.objects.filter(**ot_filter)

#     variables['normal_ot_hours'] = (
#         overtimes.filter(
#             ot_type='NORMAL'
#         ).aggregate(
#             s=Sum('hours')
#         )['s']
#         or Decimal('0.00')
#     )

#     variables['weekend_ot_hours'] = (
#         overtimes.filter(
#             ot_type='WEEKEND'
#         ).aggregate(
#             s=Sum('hours')
#         )['s']
#         or Decimal('0.00')
#     )

#     variables['holiday_ot_hours'] = (
#         overtimes.filter(
#             ot_type='HOLIDAY'
#         ).aggregate(
#             s=Sum('hours')
#         )['s']
#         or Decimal('0.00')
#     )

#     variables['ot_normal_rate'] = get_ot_rate(
#         employee,
#         'NORMAL'
#     )

#     variables['ot_weekend_rate'] = get_ot_rate(
#         employee,
#         'WEEKEND'
#     )

#     variables['ot_holiday_rate'] = get_ot_rate(
#         employee,
#         'HOLIDAY'
#     )

#     # -----------------------------------------------------
#     # SALARY STRUCTURE
#     # -----------------------------------------------------

#     salary_structs = EmployeeSalaryStructure.objects.filter(
#         employee=employee,
#         is_active=True
#     )

#     # Fixed Components First
#     for sc in salary_structs:

#         if (
#             sc.component.component_value_type == 'fixed'
#             and sc.amount is not None
#         ):
#             variables[sc.component.code] = Decimal(
#                 str(sc.amount)
#             )

#     # -----------------------------------------------------
#     # BASIC SALARY
#     # -----------------------------------------------------

#     basic_salary = Decimal('0.00')

#     basic_component = salary_structs.filter(
#         component__payroll_category='basic'
#     ).first()

#     if basic_component and basic_component.amount:
#         basic_salary = Decimal(
#             str(basic_component.amount)
#         )

#     variables['basic_salary'] = basic_salary

#     # -----------------------------------------------------
#     # GRATUITY VARIABLES
#     # -----------------------------------------------------

#     gratuity_vars = get_gratuity_variables(
#         employee=employee,
#         years_of_service=years_of_service,
#         gratuity_type='resignation',
#         basic_salary=basic_salary
#     )

#     variables.update(gratuity_vars)

#     # -----------------------------------------------------
#     # FORMULA COMPONENTS
#     # -----------------------------------------------------

#     for sc in salary_structs:

#         comp = sc.component

#         if (
#             comp.component_value_type != 'fixed'
#             and comp.formula
#         ):
#             try:

#                 value = evaluate_formula(
#                     comp.formula,
#                     variables,
#                     employee,
#                     comp
#                 )

#                 variables[comp.code] = Decimal(
#                     str(value)
#                 )

#             except Exception as e:

#                 logger.error(
#                     f"Formula error for "
#                     f"{comp.name} : {e}"
#                 )

#                 variables[comp.code] = Decimal('0.00')
#         # ---------------------------------------------------------

#     EmpLeaveBalance = apps.get_model(
#     'calendars',
#     'emp_leave_balance'
#     )

#     leave_balances = EmpLeaveBalance.objects.filter(
#         employee=employee
#     ).select_related('leave_type')

#     for lb in leave_balances:

#         balance = Decimal(
#             str(lb.balance or 0)
#         )

#         leave_type = lb.leave_type

#         # Get leave type code
#         leave_code = getattr(
#             leave_type,
#             'code',
#             None
#         )

#         # If your leave_type model uses leave_type field
#         if not leave_code:
#             leave_code = getattr(
#                 leave_type,
#                 'leave_type',
#                 ''
#             )

#         # Make code safe for Python formula
#         safe_leave_code = str(leave_code).strip()

#         safe_leave_code = (
#             safe_leave_code
#             .replace('-', '_')
#             .replace(' ', '_')
#             .replace('/', '_')
#             .replace('.', '_')
#         )

#         # Example:
#         # AL-TRA -> al_tra
#         # Annual Leave -> annual_leave

#         safe_leave_code = safe_leave_code.lower()

#         variable_name = f'leave_balance_{safe_leave_code}'

#         variables[variable_name] = balance

#         logger.debug(
#             f"Leave balance variable created: "
#             f"{variable_name} = {balance}"
#         )
#     return variables

def daterange(start_date, end_date):
    for n in range(int((end_date - start_date).days) + 1):
        yield start_date + timedelta(n)


def get_working_days(employee, start_date, end_date):
    AttendanceCalendar = apps.get_model("calendars", "AttendanceCalendar")
    return AttendanceCalendar.objects.filter(
        employee=employee,
        date__range=(start_date, end_date),
        status='Present'
    ).count()



from decimal import Decimal
from django.apps import apps
from django.db.models import Sum, Q, Count
import logging

logger = logging.getLogger(__name__)






def _ensure_deduction_component(SalaryComponent, category, name, code, branch):
    """Return (creating if needed) the standard deduction component for loans / advance salary."""
    comp = SalaryComponent.objects.filter(code=code, branch=branch).first() or SalaryComponent.objects.filter(name=name, branch=branch).first()
    if comp:
        if comp.payroll_category != category:
            return None  # a different component already uses this code/name - leave it to HR
        return comp
    return SalaryComponent.objects.create(name=name, code=code, branch=branch, component_type='deduction',
                                          payroll_category=category, component_value_type='variable',
                                          description=f'Default {name} component', show_in_payslip=True)


# v1.62.2 (items 42, 43, 53): a payslip line that several items share (two loans, two advances …) is added up – it was
# written with update_or_create, so each item replaced the one before and only the last was deducted / paid.
def _v1622_put_line(PayslipComponent, payslip, comp, amount, add):
    """Set the line of `comp` to `amount`, or add `amount` to it when `add` (an earlier item of the same kind is on it)."""
    pc, made = PayslipComponent.objects.get_or_create(payslip=payslip, component=comp, defaults={"amount": amount})
    if not made:
        pc.amount = (Decimal(str(pc.amount or "0.00")) + amount) if add else amount
        pc.save(update_fields=["amount"])
    return pc


# v1.62.2 (item 47): the instalment of a loan is never more than what is still owed, and a rounding leftover (less than 1.00,
# e.g. 0.01 of 3 × 333.33 on 1,000) is taken with the instalment that leaves it, so the loan closes. Before, the full EMI was
# taken every month (400 × 3 = 1,200 on a 1,000 loan) and 0.01 stayed open for ever (all instalments counted).
LOAN_LEFTOVER = Decimal("1.00")
# v1.62.3 (item 108): the statuses of a running loan that payroll deducts – a loan marked Disbursed or In Progress was skipped (only
# Approved was deducted). Paused stays out (no instalment while paused); Pending / Rejected / Closed are not running.
LOAN_DEDUCTED = ("Approved", "Disbursed", "In Progress")


def _v1622_loan_instalment(loan, repayment_count, balance):
    emi = Decimal(str(loan.emi_amount or "0.00"))
    balance = Decimal(str(balance or "0.00"))
    if balance <= 0 or emi <= 0:
        return Decimal("0.00")
    # v1.62.11 (item 259): after the last planned instalment a leftover above 1.00 (rounding, a skipped / reduced month) is no longer
    # left open for ever: it is deducted at the instalment amount, the last time only the remainder, until the loan is cleared
    # (the payslip notes "Loan balance carried on", HR is told – _v16211_loan_carried). A leftover of 1.00 or less is taken with
    # the instalment that leaves it (before: only less than 1.00 – 3 × 333.00 on 1,000 left 1.00 open for ever).
    amount = min(emi, balance)
    if Decimal("0.00") < balance - amount <= LOAN_LEFTOVER:
        amount = balance
    return amount


def _v16211_loan_carried(loan, payslip, run, amount, left_before, left_after):
    """v1.62.11 (item 259): an instalment taken after the planned instalments – payslip note, loan history line, HR notice (once a
    loan and month)."""
    from Translations.i18n import tr
    ref = loan.document_number or f"#{loan.pk}"
    try:
        from . import payroll_guards as _g
        _g._add_note(payslip.pk, "loan_carry", {"loan": ref, "loan_id": loan.pk, "left": str(left_before), "deducted": str(amount),
                                              "after": str(left_after)})
    except Exception:
        logger.exception("loan carry note of payslip %s", payslip.pk)
    try:
        from PayrollPlus.models import LoanEvent
    except ImportError:
        return
    month = f"{int(run.month):02d}/{run.year}"
    tag = f"[carry {month}]"
    if LoanEvent.objects.filter(loan_id=loan.pk, kind="carry", note__startswith=tag).exists():
        return   # the run calculated again: noted and told once
    LoanEvent.objects.create(loan_id=loan.pk, kind="carry", date=run.payment_date or _zt_today(), amount=amount,
                             balance_after=left_after, old_period=loan.repayment_period, user_name="Payroll",
                             note=(f"{tag} " + tr("Balance left after the last planned instalment: {0} – {1} deducted in the {2} payroll, {3} still owed.",
                                                  f"{left_before:,.2f}", f"{amount:,.2f}", month, f"{left_after:,.2f}"))[:255])
    try:
        from SelfService.services import users_with, notify
        emp = loan.employee
        name = " ".join(x for x in (emp.emp_first_name, emp.emp_last_name) if x)
        for u in users_with(emp.emp_branch_id_id, {"change_loanapplication", "add_loanapplication", "change_payrollrun"}):
            notify(user=u, title=tr("Loan balance carried on"),
                   message=tr("Loan {0} of {1}: {2} was still owed after the last planned instalment; {3} deducted in the {4} payroll, {5} left.",
                              ref, name, f"{left_before:,.2f}", f"{amount:,.2f}", month, f"{left_after:,.2f}"))
    except Exception:
        logger.exception("HR notice of the loan carried on (%s)", loan.pk)


# v1.62.2 (item 44): what a payslip used up besides loan instalments – advances (Deducted), air-ticket encashments (PROCESSED,
# allocation used up), general requests (is_processed), monthly inputs (set back to 0) – is noted per payslip in the company's
# CompanyOption store (JSON, no new column). When the payslip is deleted (run deleted / recalculated) all of it is put back, so
# the re-run pays / deducts it again, exactly once. Leave encashments are linked by their payroll_run and put back too.
def _v1622_ticket_cash_component(SalaryComponent, branch):
    """v1.62.2 (item 53): the payslip line of an air-ticket cash payout (made once per branch, like Loan / Advance Deduction)."""
    comp = (SalaryComponent.objects.filter(code="ATENC", branch=branch).first()
            or SalaryComponent.objects.filter(code="ATENC", branch__isnull=True).first()
            or SalaryComponent.objects.filter(name="Air Ticket Encashment", branch=branch).first())
    if comp:
        return comp if comp.payroll_category == "air_ticket" else None   # the code is used for something else: leave it to HR
    return SalaryComponent.objects.create(name="Air Ticket Encashment", code="ATENC", branch=branch, component_type="addition",
                                          payroll_category="air_ticket", component_value_type="variable", show_in_payslip=True,
                                          description="Default Air Ticket Encashment component (cash payout of an air ticket)")


def _v1622_consumed_key(payslip_id):
    return f"v1622_payslip_consumed:{payslip_id}"


def _v1622_save_consumed(payslip, consumed):
    if not any(consumed.values()):
        return
    try:
        from django.db import transaction as _tx
        CO = apps.get_model("ZeoApps", "CompanyOption")
        with _tx.atomic():   # own savepoint: a failure here never breaks the payroll run's transaction
            CO.objects.update_or_create(key=_v1622_consumed_key(payslip.pk), defaults={"value": consumed})
    except Exception:
        logger.exception("could not note what payslip %s used up", payslip.pk)


def process_payroll(instance, employees_qs, start_date, end_date, total_days):
    """v1.59.0: the legal rules in force on the 1st of the run's month (a payroll period from the 26th of the month before
    still takes the rules of the pay month), so a re-run of a past month keeps that month's rates."""
    on = None
    try:
        from datetime import date as _dd
        on = _dd(int(instance.year), int(instance.month), 1)
    except Exception:
        on = start_date
    try:   # v1.75.1 live progress ("432 of 1,000 employees")
        from PayrollPlus import run_progress as _rp
    except ImportError:
        _rp = None
    if _rp is not None:
        _rp.add_total(instance, employees_qs.count())
    try:
        from CountryPack.services import rules_on
    except ImportError:
        out = _process_payroll(instance, employees_qs, start_date, end_date, total_days)
    else:
        with rules_on(on):
            out = _process_payroll(instance, employees_qs, start_date, end_date, total_days)
    if _rp is not None:
        _rp.part_done(instance)
    return out


def _process_payroll(
    instance,
    employees_qs,
    start_date,
    end_date,
    total_days
):
    """
    Create payslips for employees in a PayrollRun.

    Rules
    -----
    1. Every salary component is calculated and stored in
       PayslipComponent.

    2. show_in_payslip=True:
           - shown in normal payslip
           - included in additions/deductions
           - included in gross/net

    3. show_in_payslip=False:
           - stored in PayslipComponent
           - available in detailed reports
           - NOT included in additions
           - NOT included in deductions
           - NOT included in gross/net

    4. payroll_category is used to identify special components.
       Example:
           gratuity
           leave_encashment
           air_ticket
           loan
           advance_salary

    5. Payslip totals are calculated only once at the end
       from PayslipComponent records.

    6. Idempotent:
       Existing payslip for the same PayrollRun + Employee
       is skipped.
    """

    # ========================================================
    # RESOLVE MODELS
    # ========================================================

    SalaryComponent = apps.get_model(
        "PayrollManagement",
        "SalaryComponent"
    )

    EmployeeSalaryStructure = apps.get_model(
        "PayrollManagement",
        "EmployeeSalaryStructure"
    )

    Payslip = apps.get_model(
        "PayrollManagement",
        "Payslip"
    )

    PayslipComponent = apps.get_model(
        "PayrollManagement",
        "PayslipComponent"
    )

    PayslipLeave = apps.get_model(
        "PayrollManagement",
        "PayslipLeave"
    )

    GeneralRequest = apps.get_model(
        "EmpManagement",
        "GeneralRequest"
    )

    LoanRequest = apps.get_model(
        "PayrollManagement",
        "LoanApplication"
    )

    LoanRepayment = apps.get_model(
        "PayrollManagement",
        "LoanRepayment"
    )

    AirTicketRequest = apps.get_model(
        "PayrollManagement",
        "AirTicketRequest"
    )

    AdvanceSalaryRequest = apps.get_model(
        "PayrollManagement",
        "AdvanceSalaryRequest"
    )

    AttendanceCalendar = apps.get_model(
        "calendars",
        "AttendanceCalendar"
    )

    # ========================================================
    # PROCESS EACH EMPLOYEE
    # ========================================================

    # v1.55.0 pay calendars: who belongs to this run, and whether loans / advances are deducted in it
    try:
        from PayrollPlus import cycles as _pp_cycles
        _pp_skip_events = _pp_cycles.skip_events(instance)
    except ImportError:
        _pp_cycles, _pp_skip_events = None, False

    # v1.16.0 (D15): branch / department / designation / category read with the employees (used by every lookup)
    try:
        from PayrollPlus.run_progress import step as _rp_step   # v1.75.1
    except ImportError:
        _rp_step = None
    for employee in employees_qs.select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id'):
        if _rp_step is not None:
            _rp_step(instance, employee)
        if _pp_cycles is not None and _pp_cycles.excluded(instance, employee):
            continue

        logger.info(
            f"Processing payroll for employee "
            f"{employee.emp_code} "
            f"PayrollRun={instance.id}"
        )

        # ====================================================
        # IDEMPOTENCY
        # ====================================================

        existing_payslip = Payslip.objects.filter(
            payroll_run=instance,
            employee=employee
        ).first()

        if existing_payslip:

            logger.info(
                f"Payslip already exists for "
                f"{employee.emp_code} "
                f"PayrollRun={instance.id}. "
                f"Skipping."
            )

            continue

        try:   # v1.67.22 (pending C14): monthly inputs entered for this run's month (PayrollPlus.monthly_inputs, kept per month)
            from PayrollPlus import monthly_inputs as _pp_mi
            _pp_mi.apply_month(employee, instance)
        except ImportError:
            _pp_mi = None

        try:

            # =================================================
            # FORMULA VARIABLES
            # =================================================

            _ia, _ib = _v1798_window(instance, start_date, end_date)   # v1.79.8 (#209)
            variables = get_formula_variables(
                employee,
                _ia,
                _ib
            )

        except Exception as e:

            logger.exception(
                f"Error getting formula variables "
                f"for {employee.emp_code}: {e}"
            )

            variables = {}

        if _pp_skip_events and variables:   # v1.62.3 (item 109): cash payouts are paid once a month, like loans / advances
            variables["air_ticket_encashment"] = Decimal("0.00")

        # ====================================================
        # UNPAID LEAVE
        # ====================================================

        unpaid_leave_days_val = (
            AttendanceCalendar.objects
            .filter(
                employee=employee,
                date__range=_v1798_window(instance, start_date, end_date)   # v1.79.8 (#209)
            )
            .aggregate(
                total=Sum("unpaid_fraction")
            )["total"]
            or Decimal("0.00")
        )

        unpaid_leave_days = Decimal(
            str(unpaid_leave_days_val)
        )

        # v1.18.0: joiners and leavers – days of the period before the joining date or after the last working day are not
        # paid (before, a new joiner was paid the whole month, an employee joining next month got a full payslip, and a
        # leaver was paid to the end of the month)
        _a = start_date.date() if isinstance(start_date, datetime) else start_date
        _b = end_date.date() if isinstance(end_date, datetime) else end_date
        _joined = employee.emp_joined_date
        _lwd = last_working_day(employee)
        if (_joined and _joined > _b) or (_lwd and _lwd < _a):
            logger.info(f"{employee.emp_code} not employed in {_a}..{_b} – no payslip")
            continue
        if _lwd and _lwd <= _b and _settlement_pays_salary(employee, _a):   # v1.62.0 EOS
            logger.info(f"{employee.emp_code}: the final settlement pays the salary to {_lwd} – no payslip")
            continue
        _not_employed = 0
        _v16714_ne = Decimal('0')   # v1.67.14 (fixes): days of the period before joining / after leaving, in payroll days
        if _joined and _joined > _a:
            _not_employed += (_joined - _a).days
        if _lwd and _lwd < _b:
            _not_employed += (_b - _lwd).days
        if _not_employed:
            _window = Decimal((_b - _a).days + 1)
            # v1.20.2: Payroll controls → "Part months": share of the calendar month (default) or days employed (at most the
            # fixed days – the policy "monthly salary ÷ 30, a full month always pays 30 days")
            _pm = 'share'
            try:
                from PayrollPlus.models import PayrollPlusSettings as _PPS
                _pm = _PPS.get().part_month
            except Exception:
                pass
            if _pm == 'days':
                _employed = _window - Decimal(_not_employed)
                _v16714_ne = max(Decimal('0'), Decimal(str(total_days)) - min(_employed, Decimal(str(total_days))))
            else:
                _v16714_ne = (Decimal(_not_employed) * Decimal(str(total_days)) / _window).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
            unpaid_leave_days += _v16714_ne

        # ====================================================
        # DAYS WORKED
        # ====================================================

        days_worked = (
            Decimal(str(total_days))
            - unpaid_leave_days
        )

        if days_worked < 0:

            days_worked = Decimal("0.00")

        # ====================================================
        # CREATE PAYSLIP
        # ====================================================

        # v1.106.9 (bulk test gap 38): the payslip keeps whole days – 0.97 (a joiner on the 31st, share of the month) was cut to 0 and the
        # payslip said "0/30 days" though one day was paid; rounded, and at least 1 when any day is paid. The pay uses the exact days.
        from decimal import ROUND_HALF_UP as _RHU
        _dw_shown = int(Decimal(days_worked).quantize(Decimal('1'), rounding=_RHU))
        if _dw_shown == 0 and Decimal(days_worked) > 0:
            _dw_shown = 1
        payslip = Payslip.objects.create(
            payroll_run=instance,
            employee=employee,
            total_working_days=total_days,
            days_worked=_dw_shown,
        )
        variables["paid_days"] = days_worked   # v1.20.2: the payslip's paid days (after unpaid leave, absence, joining / leaving)

        logger.info(
            f"Created Payslip {payslip.id} "
            f"for {employee.emp_code}"
        )

        # ====================================================
        # LEAVE DETAILS
        # ====================================================

        leave_entries = (
            AttendanceCalendar.objects
            .filter(
                employee=employee,
                date__range=_v1798_window(instance, start_date, end_date),   # v1.79.8 (#209)
                status="Leave"
            )
            .values("leave_type")
            .annotate(
                total_days=Count("id")
            )
        )

        for entry in leave_entries:

            if not entry["leave_type"]:
                continue

            leave_type_id = entry["leave_type"]

            # -----------------------------------------------
            # Calculate precise leave days
            # -----------------------------------------------

            precise_days = Decimal("0.00")

            day_records = (
                AttendanceCalendar.objects
                .filter(
                    employee=employee,
                    date__range=_v1798_window(instance, start_date, end_date),   # v1.79.8 (#209)
                    status="Leave",
                    leave_type_id=leave_type_id
                )
            )

            for record in day_records:

                if record.is_half_day:

                    precise_days += Decimal("0.5")

                else:

                    precise_days += Decimal("1.0")

            PayslipLeave.objects.update_or_create(
                payslip=payslip,
                leave_type_id=leave_type_id,
                defaults={
                    "days": precise_days
                }
            )

        # ====================================================
        # SALARY STRUCTURE COMPONENTS
        # ====================================================

        salary_structs = (
            EmployeeSalaryStructure.objects
            .filter(
                employee=employee,
                is_active=True
            )
            .select_related("component")
        )
        # v1.62.2 (item 45): amounts valid in the pay period (valid_from / valid_until, dated salary changes shared by days)
        try:
            from .salary_dates import period_rows as _v1622_period_rows
            salary_structs = _v1622_period_rows(employee, start_date, end_date, list(salary_structs))
        except Exception:
            logger.exception("salary valid in the period failed for %s – current amounts used", employee.pk)
        # v1.62.0: a company with one component set per branch (BAS, GTY, GPSSA … in each branch) gave every employee the formula
        # components of every branch – each was paid / deducted once per branch. When the employee has the same component code
        # more than once, only one counts: the one of the employee's branch, else the company-wide one, else the first. A component
        # of another branch assigned on its own (no twin) still counts, as before.
        _by_code = {}
        for _s in salary_structs:
            _k = (getattr(_s.component, 'code', None) or f'#{_s.component_id}').strip().upper()
            _rank = 0 if _s.component.branch_id == employee.emp_branch_id_id else (1 if _s.component.branch_id is None else 2)
            if _k not in _by_code or _rank < _by_code[_k][0]:
                _by_code[_k] = (_rank, _s)
        salary_structs = [v[1] for v in _by_code.values()]

        # v1.62.2 (item 50): formula components in dependency order; one that uses another formula component gets that
        # component's amount on this payslip (pro-rated), unless it is pro-rated itself (Deduct leave) – then the full-month
        # values, so it is pro-rated once. (A joiner's B = A × 0.1 was 1,890 – A's first-pass full-month value – not 945.)
        # v1.62.2 (item 41): a pension formula component (pension_employee_rate …) is not deducted when the employee has the
        # statutory scheme component for the same contribution (ST_GPSSA) – the CountryPack statutory scheme wins.
        from . import payroll_guards as _v1622_guards
        try:
            salary_structs = _v1622_guards.payroll_order(salary_structs)
            _v1622_replaced = _v1622_guards.pension_duplicates(salary_structs)
        except Exception:
            logger.exception("formula order / statutory duplicates failed for %s", employee.pk)
            _v1622_replaced = {}
        _v1622_on_slip = {}

        for salary_structure in salary_structs:

            comp = salary_structure.component

            amount = Decimal("0.00")

            if comp.pk in _v1622_replaced:   # v1.62.2 (item 41): replaced by the statutory scheme – not deducted twice
                for _n in _v1622_guards.names_of(comp):
                    _v1622_on_slip[_n] = Decimal("0.00")
                try:
                    _v1622_guards.note_replaced(payslip, comp, _v1622_replaced[comp.pk])
                except Exception:
                    logger.exception("note of replaced component failed")
                logger.info(f"{employee.emp_code}: {comp.name} replaced by {_v1622_replaced[comp.pk].name} (statutory scheme)")
                continue

            # -----------------------------------------------
            # Calculate component
            # -----------------------------------------------

            try:

                # ============================================
                # FIXED COMPONENT
                # ============================================

                if comp.component_value_type == "fixed":

                    amount = Decimal(
                        str(
                            salary_structure.amount
                            or "0.00"
                        )
                    )

                # ============================================
                # VARIABLE + FORMULA COMPONENT
                # ============================================

                elif (
                    comp.component_value_type == "variable"
                    and comp.formula
                ):

                    amount = Decimal(
                        str(
                            evaluate_formula(
                                comp.formula,
                                # v1.62.2 (item 50): pro-rated amounts of the formula components before it
                                variables if (getattr(comp, "deduct_leave", False) or not _v1622_on_slip)
                                else {**variables, **_v1622_on_slip},
                                employee,
                                comp
                            )
                        )
                    )
                    # v1.62.2 (item 45): a formula component valid only part of the period (valid_from / valid_until)
                    _share = getattr(salary_structure, "v1622_share", None)
                    if _share is not None and _share < 1:
                        amount = (amount * _share).quantize(Decimal("0.01"), rounding='ROUND_HALF_UP')

                # ============================================
                # VARIABLE WITHOUT FORMULA
                # ============================================

                else:

                    amount = Decimal(
                        str(
                            salary_structure.amount
                            or "0.00"
                        )
                    )

            except Exception as e:

                logger.exception(
                    f"Error calculating component "
                    f"{comp.name} "
                    f"(category={comp.payroll_category}) "
                    f"for employee "
                    f"{employee.emp_code}: {e}"
                )

                amount = Decimal("0.00")

            # -----------------------------------------------
            # Deduct unpaid leave if configured
            # -----------------------------------------------

            # v1.67.14 (fixes): days before joining / after the last working day are never paid – also for a fixed earning whose
            # "Deduct leave" is off (Basic and HRA of a new company): a joiner on 15/07 was paid the whole of July
            if (
                not getattr(comp, "deduct_leave", False)
                and _v16714_ne > 0
                and total_days > 0
                and comp.component_type == "addition"
                and comp.component_value_type == "fixed"
            ):
                amount -= (amount / Decimal(str(total_days))) * _v16714_ne
                if amount < 0:
                    amount = Decimal("0.00")
                amount = amount.quantize(Decimal("0.01"), rounding='ROUND_HALF_UP')

            if (
                getattr(comp, "deduct_leave", False)
                and unpaid_leave_days > 0
                and total_days > 0
            ):

                per_day = (
                    amount /
                    Decimal(str(total_days))
                )

                amount -= (
                    per_day *
                    unpaid_leave_days
                )

                if amount < 0:

                    amount = Decimal("0.00")

            # -----------------------------------------------
            # ALWAYS STORE COMPONENT
            #
            # Even if show_in_payslip=False
            # -----------------------------------------------

            PayslipComponent.objects.update_or_create(
                payslip=payslip,
                component=comp,
                defaults={
                    "amount": amount
                }
            )
            if comp.component_value_type != "fixed" and comp.formula:   # v1.62.2 (item 50)
                for _n in _v1622_guards.names_of(comp):
                    _v1622_on_slip[_n] = amount

            logger.debug(
                f"Component calculated: "
                f"{employee.emp_code} | "
                f"{comp.name} | "
                f"category={comp.payroll_category} | "
                f"amount={amount} | "
                f"show_in_payslip="
                f"{comp.show_in_payslip}"
            )

        # ====================================================
        # GENERAL REQUESTS
        # ====================================================

        # v1.62.2 (item 44): what this payslip uses up – put back when the payslip is deleted (_payslip_deleted_items)
        _used = {"advances": [], "tickets": [], "requests": [], "inputs": []}

        approved_requests = (
            GeneralRequest.objects
            .filter(
                employee=employee,
                status="Approved",
                is_processed=False,
                request_type__salary_component__isnull=False,
            )
            .select_related(
                "request_type__salary_component"
            )
        )

        _v16211_req_lines = {}   # v1.62.11 (item 257): {component id: [request numbers]} paid on this payslip
        for request in approved_requests.order_by("pk"):

            comp = (
                request.request_type.salary_component
            )

            if not comp:
                continue

            if request.total is None:
                continue

            amount = Decimal(
                str(request.total)
            )

            # -----------------------------------------------
            # Store component
            # -----------------------------------------------

            # v1.62.11 (item 257): two approved requests of the same type (two expense claims) are both paid – one line with the
            # sum and both references (payslip note); before, the second request replaced the first (400 + 600 → 600) while both
            # were marked processed
            _v1622_put_line(PayslipComponent, payslip, comp, amount, add=comp.pk in _v16211_req_lines)
            _v16211_req_lines.setdefault(comp.pk, []).append(request.document_number or str(request.pk))

            # -----------------------------------------------
            # Mark request processed
            # -----------------------------------------------

            request.is_processed = True

            request.save(
                update_fields=[
                    "is_processed"
                ]
            )
            _used["requests"].append(request.pk)   # v1.62.2 (item 44)
        for _cid, _refs in _v16211_req_lines.items():   # v1.62.11 (item 257): the references of a line that pays several requests
            if len(_refs) > 1:
                try:
                    _v16211_c = SalaryComponent.objects.filter(pk=_cid).values_list("name", flat=True).first() or ""
                    from . import payroll_guards as _v16211_g
                    _v16211_g._add_note(payslip.pk, "requests", {"component_id": _cid, "name": _v16211_c, "refs": _refs})
                except Exception:
                    logger.exception("note of the requests paid on payslip %s", payslip.pk)

        # ====================================================
        # LOANS
        # ====================================================

        _v16711_end = end_date.date() if isinstance(end_date, datetime) else end_date
        active_loans = (
            LoanRequest.objects
            .filter(
                Q(status__in=LOAN_DEDUCTED)   # v1.62.3 (item 108): Disbursed / In Progress loans too (only Approved before)
                # v1.67.11 (loans, item 60): a pause that starts after this period does not stop this month's instalment
                | Q(status="Paused", pause_start_date__isnull=False, pause_start_date__gt=_v16711_end)
                # v1.107.2 (QA 4/16): a pause with a resume date ends in the period of that date
                | Q(status="Paused", resume_date__isnull=False, resume_date__lte=_v16711_end),
                employee=employee,
            )
        )
        # v1.107.2 (G2): a loan is deducted only from a pay period that ends on or after it was paid out (disbursement
        # date; without one, the day it was approved, else the day it was asked). A run for an earlier month – entered
        # later, as when two years of payroll are caught up – deducted loans asked for today from every past month.
        try:
            from django.db.models.functions import Coalesce, TruncDate
            active_loans = active_loans.annotate(
                _v1072_start=Coalesce("disbursement_date", TruncDate("approved_on"), TruncDate("applied_on"))
            ).filter(Q(_v1072_start__isnull=True) | Q(_v1072_start__lte=_v16711_end))
        except Exception:
            logger.exception("loan start filter")
        try:
            from PayrollPlus import lending as _v16711_lend
        except ImportError:
            _v16711_lend = None
        # v1.67.22 (pending C11): a pay calendar set to "every period" takes a share of the instalment in each period
        try:
            _v16722_f = _pp_cycles.instalment_factor(instance) if _pp_cycles is not None else None
        except Exception:
            _v16722_f = None
        if _pp_skip_events and _v16722_f is None:   # v1.55.0 once a month: in the last period of the month
            active_loans = LoanRequest.objects.none()

        _loan_lines = set()   # v1.62.2 (item 42): loan lines already on this payslip – the next loan's instalment is added

        for loan in active_loans.order_by("pk"):

            repayment_count = (
                LoanRepayment.objects
                .filter(
                    loan=loan
                )
                .count()
            )

            # v1.62.2 (item 47): the instalment is capped at the balance still owed; a rounding leftover closes the loan
            # (after the last instalment only a leftover below 1.00 is still taken)
            _paid_so_far = (
                LoanRepayment.objects.filter(loan=loan).aggregate(total=Sum("amount_paid"))["total"] or Decimal("0.00")
            )
            emi_amount = _v1622_loan_instalment(
                loan, repayment_count,
                Decimal(str(loan.amount_requested or "0.00")) - Decimal(str(_paid_so_far))
            )

            if _v16722_f is not None and emi_amount > 0:   # v1.67.22 (pending C11): this period's share of the instalment
                _v16722_bal = Decimal(str(loan.amount_requested or "0.00")) - Decimal(str(_paid_so_far))
                emi_amount = min((Decimal(str(loan.emi_amount or "0.00")) * _v16722_f).quantize(Decimal("0.01"), rounding='ROUND_HALF_UP'), _v16722_bal)
                if Decimal("0.00") < _v16722_bal - emi_amount <= LOAN_LEFTOVER:
                    emi_amount = _v16722_bal

            if emi_amount <= 0:

                continue

            # v1.67.11 (loans): a month skipped (item 113), a loan paid out after the period / not paid out (item 60) – no instalment,
            # a payslip note says why; an instalment cut by the deduction limit last month is added to this one (item 51)
            if _v16711_lend is not None:
                _v16711_why = _v16711_lend.loan_deductible(loan, instance, _v16711_end)
                if _v16711_why:
                    _v16711_lend.note(payslip.pk, "loan_info", {"loan": loan.document_number or str(loan.pk), "text": _v16711_why})
                    continue
                emi_amount = _v16711_lend.loan_with_carry(loan, payslip, emi_amount,
                                                          Decimal(str(loan.amount_requested or "0.00")) - Decimal(str(_paid_so_far)))

            # -----------------------------------------------
            # Find loan component using payroll_category
            # -----------------------------------------------

            loan_component = (
                SalaryComponent.objects
                .filter(
                    payroll_category="loan",
                    branch=employee.emp_branch_id
                )
                .first()
            )

            # Fallback if branch-specific component
            # doesn't exist
            if not loan_component:

                loan_component = (
                    SalaryComponent.objects
                    .filter(
                        payroll_category="loan"
                    )
                    .first()
                )

            # No component with this payroll category -> create the standard one instead of silently
            # leaving the loan deduction out of the payslip
            if not loan_component:
                loan_component = _ensure_deduction_component(SalaryComponent, 'loan', 'Loan Deduction', 'LOAN', employee.emp_branch_id)

            if loan_component:

                # v1.62.2 (item 42): each running loan deducts its own instalment – the line is the sum of them (it was
                # replaced by every loan, so only the last instalment was deducted while all were recorded as repaid)
                _v1622_put_line(PayslipComponent, payslip, loan_component, emi_amount,
                                add=loan_component.pk in _loan_lines)
                _loan_lines.add(loan_component.pk)

                # -------------------------------------------
                # Calculate remaining balance
                # -------------------------------------------

                total_paid = (
                    LoanRepayment.objects
                    .filter(
                        loan=loan
                    )
                    .aggregate(
                        total=Sum("amount_paid")
                    )["total"]
                    or Decimal("0.00")
                )

                remaining_balance = (
                    Decimal(
                        str(
                            loan.amount_requested
                            or "0.00"
                        )
                    )
                    - Decimal(str(total_paid))
                    - emi_amount
                )

                # -------------------------------------------
                # Create repayment
                # -------------------------------------------

                LoanRepayment.objects.create(
                    loan=loan,
                    payslip=payslip,
                    repayment_date=instance.payment_date,
                    amount_paid=emi_amount,
                    remaining_balance=remaining_balance,
                )

                loan.remaining_balance = (
                    remaining_balance
                )

                loan.save(
                    update_fields=[
                        "remaining_balance"
                    ]
                )

                if remaining_balance <= 0:

                    loan.status = "Closed"

                    loan.save(
                        update_fields=[
                            "status"
                        ]
                    )

                # v1.62.11 (item 259): an instalment after the planned ones – note, loan history, HR told
                if (repayment_count >= (loan.repayment_period or 0) if _v16722_f is None   # v1.67.22: shares – by the amount paid
                        else Decimal(str(_paid_so_far)) >= Decimal(str(loan.emi_amount or 0)) * (loan.repayment_period or 0)):
                    _v16211_loan_carried(loan, payslip, instance, emi_amount, remaining_balance + emi_amount,
                                         max(remaining_balance, Decimal("0.00")))

        # ====================================================
        # ADVANCE SALARY
        # ====================================================

        advance_component = (
            SalaryComponent.objects
            .filter(
                payroll_category="advance_salary",
                branch=employee.emp_branch_id
            )
            .first()
        )

        if not advance_component:

            advance_component = (
                SalaryComponent.objects
                .filter(
                    payroll_category="advance_salary"
                )
                .first()
            )

        # No component with this payroll category -> create the standard one instead of silently
        # leaving the advance salary deduction out of the payslip
        if not advance_component:
            advance_component = _ensure_deduction_component(SalaryComponent, 'advance_salary', 'Advance Salary Deduction', 'ADV', employee.emp_branch_id)

        approved_advances = (
            AdvanceSalaryRequest.objects
            .filter(
                Q(status="Approved")
                # v1.67.11 (loans, item 60): a pause that starts after this period does not stop this month's deduction
                | Q(status="Paused", pause_start_date__isnull=False, pause_start_date__gt=_v16711_end)
                # v1.107.2 (QA 4/16): a pause with a resume date ends in the period of that date
                | Q(status="Paused", resume_date__isnull=False, resume_date__lte=_v16711_end),
                employee=employee,
            )
        )
        # v1.107.2 (G2): an advance is deducted only from a pay period that ends on or after the day it was asked for
        # v1.107.10 (G5): "asked for" = the Requested On date when it is filled, else the day it was keyed in
        try:
            approved_advances = approved_advances.filter(
                Q(requested_on__isnull=False, requested_on__lte=_v16711_end)
                | Q(requested_on__isnull=True, created_at__date__lte=_v16711_end))
        except Exception:
            logger.exception("advance start filter")
        if _pp_skip_events and _v16722_f is None:   # v1.55.0 once a month: in the last period of the month (v1.67.22: unless every period)
            approved_advances = AdvanceSalaryRequest.objects.none()

        _adv_line = False   # v1.62.2 (item 43): the first advance sets the line, the next ones are added to it

        for advance in approved_advances.order_by("pk"):

            requested_amount = Decimal(
                str(
                    advance.requested_amount
                    or "0.00"
                )
            )
            # v1.67.11 (loans, item 115): an advance repaid in instalments – this month's instalment (+ what the deduction limit cut
            # last month); the advance is Deducted when its last instalment is taken
            if _v16711_lend is not None:
                requested_amount = (_v16711_lend.advance_period_due(advance, payslip, _v16722_f) if _v16722_f is not None   # v1.67.22 (C11)
                                    else _v16711_lend.advance_due(advance, payslip))

            if (
                not advance_component
                or requested_amount <= 0
            ):

                continue

            # v1.62.2 (item 43): every approved advance is deducted – the line was replaced by each advance, so only the
            # last one was deducted while all were marked Deducted (700 + 300 → 300)
            _v1622_put_line(PayslipComponent, payslip, advance_component, requested_amount, add=_adv_line)
            _adv_line = True

            _v16711_done = True
            if _v16711_lend is not None:
                _v16711_done = _v16711_lend.take_advance(advance, payslip, instance, requested_amount)
                if not _v16711_done:
                    _v16711_lend.note(payslip.pk, "advance_info", {"advance": advance.document_number or str(advance.pk),
                                                                   "amount": str(requested_amount), "left": str(_v16711_lend.advance_left(advance))})
                    continue

            advance.status = "Deducted"

            advance.save(
                update_fields=[
                    "status"
                ]
            )
            _used["advances"].append(advance.pk)   # v1.62.2 (item 44): put back to Approved if the payslip is deleted

        # ====================================================
        # AIR TICKET ENCASHMENT
        # ====================================================

        air_ticket_component = (
            SalaryComponent.objects
            .filter(
                payroll_category="air_ticket",
                branch=employee.emp_branch_id
            )
            .first()
        )

        if not air_ticket_component:

            air_ticket_component = (
                SalaryComponent.objects
                .filter(
                    payroll_category="air_ticket"
                )
                .first()
            )

        approved_tickets = (
            AirTicketRequest.objects
            .filter(
                employee=employee,
                status="APPROVED",
                request_type="ENCASHMENT"
            )
        )
        # v1.62.3 (item 109): a cash payout requested after the end of the period is paid in the period it belongs to, and a pay
        # calendar run that does not close the month pays none (once a month in the last period, like loans and advances)
        _v1623_end = end_date.date() if isinstance(end_date, datetime) else end_date
        if _v1623_end:
            approved_tickets = approved_tickets.filter(request_date__lte=_v1623_end)
        if _pp_skip_events:
            approved_tickets = AirTicketRequest.objects.none()
        # v1.62.3 (items 101, 102, 103): only the employee's own approved, active allocation, not expired on the request date and
        # whose ticket was not taken (2,200 / 1,800 / 1,800 were paid in the audit) – the others stay approved and are not paid
        try:
            from PayrollPlus.air_rules import payout_problem as _v1623_payout_problem
        except ImportError:
            _v1623_payout_problem = lambda _t: None
        _v1623_refused = []
        for _t in approved_tickets.select_related("allocation"):
            _why = _v1623_payout_problem(_t)
            if _why:
                _v1623_refused.append(_t.pk)
                logger.warning(f"Air ticket cash payout {_t.document_number or _t.pk} of {employee.emp_code} not paid: {_why}")
        if _v1623_refused:
            approved_tickets = approved_tickets.exclude(pk__in=_v1623_refused)

        # v1.62.2 (item 53): the cash payout of an air ticket must not replace the monthly air-ticket allowance of the salary
        # (250 + 2,000 was paid as 2,000). When the allowance component is already on the payslip (and is not itself the
        # encashment formula air_ticket_encashment), or it is not shown on the payslip (not paid), the payout goes on its own
        # line "Air Ticket Encashment" (code ATENC, made once per branch); payouts of several tickets are added up.
        _ticket_comp, _ticket_line = air_ticket_component, False
        if air_ticket_component and approved_tickets.exists():
            _on_slip = PayslipComponent.objects.filter(payslip=payslip, component=air_ticket_component).exists()
            if ((_on_slip and "air_ticket_encashment" not in (air_ticket_component.formula or ""))
                    or not air_ticket_component.show_in_payslip):
                _cash = _v1622_ticket_cash_component(SalaryComponent, employee.emp_branch_id)
                if _cash is not None:
                    _ticket_comp = _cash
                else:
                    _ticket_line = _on_slip   # no own line possible: add the payout to the allowance line

        for ticket in approved_tickets.order_by("pk"):

            allocation = getattr(
                ticket,
                "allocation",
                None
            )

            if (
                not air_ticket_component
                or not allocation
            ):

                continue

            _used["tickets"].append({"id": ticket.pk, "allocation": allocation.pk,   # v1.62.2 (item 44)
                                     "remaining": str(allocation.remaining_amount)})

            # pay what is left on the allocation (not the full allocation every time) and use it up,
            # otherwise the same allocation could be encashed again in the next payroll
            remaining = allocation.remaining_amount
            already_paid = AirTicketRequest.objects.filter(
                allocation=allocation, request_type="ENCASHMENT", status="PROCESSED"
            ).exclude(pk=ticket.pk).exists()
            if already_paid:
                amount = Decimal("0.00")
            else:
                amount = Decimal(str((remaining if remaining and remaining > 0 else allocation.amount) or "0.00"))
            if amount <= 0:
                ticket.status = "PROCESSED"
                ticket.save(update_fields=["status"])
                continue

            _v1622_put_line(PayslipComponent, payslip, _ticket_comp, amount, add=_ticket_line)   # v1.62.2 (item 53)
            _ticket_line = True

            allocation.remaining_amount = Decimal("0.00")
            allocation.save(update_fields=["remaining_amount"])

            ticket.status = "PROCESSED"

            ticket.save(
                update_fields=[
                    "status"
                ]
            )

        # ====================================================
        # RESET MANUAL VARIABLE COMPONENTS
        # ====================================================

        _inputs = (   # v1.62.2 (item 44): the month's inputs are noted before they are set back to 0
            EmployeeSalaryStructure.objects
            .filter(
                employee=employee,
                is_active=True,
                component__component_value_type="variable",
            )
            .filter(
                Q(
                    component__formula__isnull=True
                )
                |
                Q(
                    component__formula__exact=""
                )
            )
        )
        _used["inputs"] = [{"id": _pk, "amount": str(_amt)} for _pk, _amt in _inputs.exclude(amount=0).exclude(amount__isnull=True)
                           .values_list("pk", "amount")]
        _inputs.update(
            amount=Decimal("0.00")
        )
        _v1622_save_consumed(payslip, _used)   # v1.62.2 (item 44)
        if _pp_mi is not None:   # v1.67.22 (pending C14)
            _pp_mi.mark_used(employee, instance, payslip)

        # ====================================================
        # FINALIZE PAYSLIP TOTALS
        #
        # IMPORTANT:
        # Do this ONLY after ALL PayslipComponents have
        # been created.
        #
        # calculate_payslip_totals() checks:
        #
        #     component.show_in_payslip
        #
        # Therefore hidden components such as:
        #
        #     Gratuity
        #     Leave Salary
        #     Air Ticket
        #
        # can still be stored and reported without affecting
        # net salary.
        # ====================================================

        if _pp_cycles is not None:   # v1.55.0 prorated to a pay calendar's period; arrears of earlier months added
            try:
                _pp_cycles.adjust_payslip(instance, payslip, employee)
            except Exception:
                logger.exception('pay calendar / arrears adjustment failed for payslip %s', payslip.pk)

        # v1.63.0 (item 28): the month's recovery instalments (Payroll › Recoveries) – each its own line, within the recovery's cap and
        # the net-pay controls (what does not fit carries to the next month inside the recovery); once a month, like loans
        try:
            from PayrollPlus import recoveries as _v1630_rec
            from django.db import transaction as _v1630_tx
            with _v1630_tx.atomic(), _v10617_undo():   # v1.106.17: its history rows go with its rollback
                _v1630_rec.on_payslip(instance, payslip, employee, _pp_skip_events)
        except ImportError:
            pass
        except Exception:
            logger.exception('recovery instalments failed for payslip %s', payslip.pk)

        # v1.62.2 (item 51): deductions carried from an earlier payslip, and – when Payroll controls › "Keep net pay at or above
        # 0" is on – deductions that do not fit are carried to the next payslip (statutory → loans → advances → others)
        try:
            _v1622_guards.apply(payslip, employee)
        except Exception:
            logger.exception('net pay controls failed for payslip %s', payslip.pk)

        # v1.62.7 (item 18): "Accrue now – pay later" components – the month's amount (type Others, not in gross / net) is added to the
        # employee's accrued balance; in the payout month (the run's own month) the balance is put on the payslip as the payout line
        try:
            from PayrollPlus import accruals as _v1627_acc
            from django.db import transaction as _v1627_tx
            with _v1627_tx.atomic(), _v10617_undo():   # v1.106.17: its history rows go with its rollback   # own savepoint: a failure here never breaks the run
                _v1627_acc.on_payslip(instance, payslip, employee, _pp_skip_events)
        except ImportError:
            pass
        except Exception:
            logger.exception('accrue now – pay later failed for payslip %s', payslip.pk)

        totals = calculate_payslip_totals(
            payslip
        )

        # v1.62.11 (item 228): held salary released in this run ("Held salary released" line, totals again) and this month's holds
        # worked out on the net pay (the payslip keeps the net pay; PayrollPlus.payctl.payable_amount is what the WPS file pays)
        try:
            from PayrollPlus import payctl as _v16211_pc
            from django.db import transaction as _v16211_tx
            with _v16211_tx.atomic(), _v10617_undo():   # v1.106.17: its history rows go with its rollback
                if _v16211_pc.on_payslip(instance, payslip, employee, _pp_skip_events)['released']:
                    payslip.refresh_from_db()
                    totals = {'total_additions': payslip.total_additions, 'total_deductions': payslip.total_deductions,
                              'gross_salary': payslip.gross_salary, 'net_salary': payslip.net_salary}
        except ImportError:
            pass
        except Exception:
            logger.exception('salary hold / release failed for payslip %s', payslip.pk)

        logger.info(
            f"Payroll completed for "
            f"{employee.emp_code}: "
            f"Additions={totals['total_additions']}, "
            f"Deductions={totals['total_deductions']}, "
            f"Gross={totals['gross_salary']}, "
            f"Net={totals['net_salary']}"
        )

    # ========================================================
    # MARK PAYROLL RUN PROCESSED
    # ========================================================

    instance.status = "processed"

    instance.save(
        update_fields=[
            "status"
        ]
    )

    logger.info(
        f"PayrollRun {instance.id} "
        f"marked as processed."
    )
    # v1.15.1: the totals of the last payslip were calculated a second time here – it failed (name not defined)
    # when every employee of the call already had a payslip



# ---------- m2m_changed handler: fires after employees are added to M2M ----------
def payrollrun_m2m_changed(sender, instance, action, pk_set, **kwargs):
    """
    Triggered when M2M 'employees' changes. We only act on post_add,
    i.e. after employees have been attached to a PayrollRun.
    """
    if action != "post_add":
        return

    # Only process pending runs
    if instance.status != "pending":
        logger.info(f"PayrollRun {instance.id} status is {instance.status}; skipping m2m processing.")
        return

    # v1.75.1: a large run is calculated in the background (PayrollPlus/run_background.py) – the request only saves the run
    if getattr(_BG, 'defer', False):
        _BG.deferred = instance.pk
        return

    # employees have been added; process only those employees attached to instance
    employees_qs = instance.employees.all()
    if not employees_qs.exists():
        logger.warning(f"No employees in PayrollRun {instance.id} after m2m post_add")
        return
    calculate_run(instance, employees_qs)


import threading as _thr1751
_BG = _thr1751.local()   # v1.75.1 defer = the m2m handler leaves the calculation to the background job


def _batches(ids, batch):
    ids = list(ids)
    if not batch or batch <= 0 or len(ids) <= batch:
        return [ids]
    return [ids[i:i + batch] for i in range(0, len(ids), batch)]


def _calc_part(instance, employees_qs, ids, start_date, end_date, total_days, batch, after=None):
    """v1.75.1: one group of employees, in batches of `batch` employees each committed on its own (batch 0 = one call, as
    before). A failed batch rolls back only itself; the batches before it stay – Continue calculates only the employees
    without a payslip (process_payroll skips those that have one)."""
    from django.db import transaction as _tx
    for part in _batches(ids, batch):
        if batch:
            with _tx.atomic(), _v10617_buffered():   # v1.106.17 (QA 10/16): the batch's history rows in one insert
                process_payroll(instance, employees_qs.filter(pk__in=part), start_date, end_date, total_days)
                if after:
                    after(part)
        else:
            with _v10617_buffered():
                process_payroll(instance, employees_qs.filter(pk__in=part), start_date, end_date, total_days)
            if after:
                after(part)


def _v10617_buffered():
    try:
        from Chatter.tracking import buffered
        return buffered()
    except ImportError:
        import contextlib
        return contextlib.nullcontext()


def _v10617_undo():
    try:
        from Chatter.tracking import undo_on_error
        return undo_on_error()
    except ImportError:
        import contextlib
        return contextlib.nullcontext()


def calculate_run(instance, employees_qs, batch=0):
    """The calculation of a run's employees (was the body of payrollrun_m2m_changed); batch > 0 = background batches."""

    # v1.15.1: dates and days per branch from the branch's pay structure (Payroll settings: fixed 30 days, custom cycle …);
    # the run used to be calculated on calendar days for every branch because no branch was passed
    Branch = apps.get_model("OrganisationManager", "brnch_mstr")
    # v1.18.0: grouped by branch AND pay structure (payroll group by category / department / designation)
    by_group, structs = {}, {}
    for e in employees_qs.select_related('emp_branch_id'):
        ps = structure_for(e)
        structs[ps.pk if ps else None] = ps
        by_group.setdefault((e.emp_branch_id_id, ps.pk if ps else None), []).append(e.pk)
    windows = set()
    if not getattr(instance, 'payment_date', None):   # v1.79.8 (#209): the run's payment date from the payroll rule (same or next month)
        try:
            from PayrollPlus.payrules import pay_date as _v1798_pd
            _pds = {_v1798_pd(instance, structs.get(k)) for k in {g[1] for g in by_group}}
            if len(_pds) == 1 and None not in _pds:
                instance.payment_date = _pds.pop()
                type(instance).objects.filter(pk=instance.pk).update(payment_date=instance.payment_date)
        except Exception:   # noqa: BLE001 – never stops the run
            logger.debug('payment date not set', exc_info=True)
    from .perf import payroll_cache   # v1.16.0 (D15): shift plan / rules / calendars read once for the whole run
    with payroll_cache():
        for (br_id, ps_id), ids in by_group.items():
            try:
                start_date, end_date, total_days, _in_a, _in_b = _periods(instance, Branch.objects.filter(pk=br_id).first() if br_id else None,
                                                                          structs.get(ps_id))
            except Exception as e:
                logger.exception(f"Invalid date for PayrollRun {getattr(instance,'id', None)} in m2m handler: {e}")
                return
            instance._v1798_inputs = (_in_a, _in_b)   # v1.79.8 (#209): leave / overtime / absences from the cut-off window
            windows.add((_in_a, _in_b))
            # v1.73.7: no day paid twice, none missed after a payroll-rule change (PayrollExtras/paid.py) – each employee's
            # window starts after the days already paid to them in other runs; nothing left = left out of the run (noted)
            try:
                from PayrollExtras import paid as _paid
            except ImportError:
                _paid = None
            if _paid is None:
                _calc_part(instance, employees_qs, ids, start_date, end_date, total_days, batch)
                continue
            by_win = {}
            try:   # v1.79.9 (#208): an employee on two salary templates is left out (noted) until one is kept
                from PayrollExtras.templates import doubles as _v1799_doubles
                _v1799_two = {e.pk: n for e, n in _v1799_doubles()}
            except Exception:   # noqa: BLE001
                _v1799_two = {}
            for e in employees_qs.filter(pk__in=ids):
                if e.pk in _v1799_two:
                    _paid.skip(instance, e, 'Two salary templates (' + ', '.join(_v1799_two[e.pk]) + ') – keep one first')
                    continue
                ws, we, why = _paid.window(e, instance, start_date, end_date)
                if ws is None:
                    _paid.skip(instance, e, why)
                    continue
                by_win.setdefault((ws, we), []).append(e.pk)
            for (ws, we), wids in by_win.items():
                def _rec(part, ws=ws, we=we):
                    for ps in apps.get_model("PayrollManagement", "Payslip").objects.filter(payroll_run=instance, employee_id__in=part):
                        _paid.record(ps, ws, we, ps_id)
                _calc_part(instance, employees_qs, wids, ws, we, total_days, batch, after=_rec)
    _store_window(instance, windows)


# Connect m2m handler to the through model. We fetch PayrollRun model and connect here.
try:
    PayrollRun = apps.get_model("PayrollManagement", "PayrollRun")
    # connect handler to the through model for the employees m2m
    m2m_changed.connect(payrollrun_m2m_changed, sender=PayrollRun.employees.through)
except Exception as e:
    # When this file is imported earlier than app registry ready, apps.get_model might fail
    # but your apps.py should import signals in ready() so this normally won't happen.
    logger.exception(f"Could not connect m2m_changed for PayrollRun.employees: {e}")

# v1.73.4: an import of many salary lines recalculated every formula component of the employee after each line (0.4 s a
# line – a file of 939 lines took longer than the 300 s a request may take, so "Check" said "The file could not be checked").
# The Import (DataTools) now runs its trial saves with the recalculation skipped (they are rolled back) and its real saves
# with it deferred: once per employee, after the rows, with every changed fixed component.
import contextlib as _ctx1734
import contextvars as _cv1734
_DEP_STATE = _cv1734.ContextVar('zeo_salary_dependents', default=None)


@_ctx1734.contextmanager
def dependents_skipped():
    tok = _DEP_STATE.set('skip')
    try:
        yield
    finally:
        _DEP_STATE.reset(tok)


@_ctx1734.contextmanager
def dependents_deferred():
    if _DEP_STATE.get() is not None:   # nested: the outer one decides
        yield
        return
    pending = {}
    tok = _DEP_STATE.set(pending)
    try:
        yield
    finally:
        _DEP_STATE.reset(tok)
        for emp_id, codes in pending.items():
            try:
                employee = emp_master.objects.filter(pk=emp_id).first()
                if employee is not None:
                    _recalc_dependents(employee, codes)
            except Exception as e:   # noqa: BLE001
                logger.error(f"Error updating dependent components of employee {emp_id}: {e}")


@receiver(post_save, sender="PayrollManagement.EmployeeSalaryStructure")
def update_dependents_on_fixed_change(sender, instance, **kwargs):
    """
    If a fixed component changes (e.g. Basic), recalc dependent formula components for that employee.
    """
    if instance.component.component_value_type != "fixed":
        return
    _st = _DEP_STATE.get()
    if _st == 'skip':
        return
    if isinstance(_st, dict):
        _st.setdefault(instance.employee_id, set()).add(instance.component.code)
        return
    _recalc_dependents(instance.employee, {instance.component.code})


def _recalc_dependents(employee, codes):
    SalaryComponent = apps.get_model("PayrollManagement", "SalaryComponent")
    EmployeeSalaryStructure = apps.get_model("PayrollManagement", "EmployeeSalaryStructure")

    # formula_components = SalaryComponent.objects.filter(is_fixed=False, formula__isnull=False)
    formula_components = SalaryComponent.objects.filter(
        component_value_type="variable",
        formula__isnull=False
    ).exclude(
        formula=""
    )

    # v1.15.1: formula components (overtime, leave encashment, expense reimbursement …) are given to every employee when
    # the component is saved; an employee whose salary is entered later got none of them and was paid 0 for them.
    # Add the missing ones (inactive rows that HR switched off stay off); payroll calculates the amount every run.
    have = set(EmployeeSalaryStructure.objects.filter(employee=employee).values_list('component_id', flat=True))
    # v1.67.15 only the formula components of the employee's own branch (or of no branch), and never the gratuity accrual: every
    # formula component of every branch was added – two of each in a 2-branch company – and the default "Gratuity" (GTY, the
    # monthly gratuity accrual) was then PAID as an addition in every payslip of an employee whose salary was entered after it.
    # Gratuity is paid by the final settlement; its monthly accrual is a provision (Payroll › Accruals), not pay.
    from django.db.models import Q as _Q16715
    _br = getattr(employee, 'emp_branch_id_id', None)
    formula_components = formula_components.filter(_Q16715(branch__isnull=True) | _Q16715(branch_id=_br)).exclude(payroll_category='gratuity')
    for comp in formula_components:
        if comp.pk not in have:
            EmployeeSalaryStructure.objects.get_or_create(employee=employee, component=comp,
                                                          defaults={'amount': Decimal('0.00'), 'is_active': True})

    # v1.16.0 (D15): the variables were calculated again for every dependent component (same values: they read the fixed
    # components only, and the rows were completed above) – calculated once
    _vars = None
    for comp in formula_components:
        if comp.formula and any(c in comp.formula for c in codes):
            try:
                emp_struct, _ = EmployeeSalaryStructure.objects.get_or_create(
                    employee=employee, component=comp
                )
                if _vars is None:
                    _vars = get_formula_variables(employee, _zt_today(), _zt_today())   # v1.18.0: dates, not date-times (the preview failed)
                emp_struct.amount = evaluate_formula(
                    comp.formula, dict(_vars), employee, comp
                )
                emp_struct.save(update_fields=["amount"])
            except Exception as e:
                logger.error(f"Error updating dependent component {comp.name} for {employee}: {e}")


# ============================================================
# v1.16.0 (D17): LOAN REPAYMENTS FOLLOW THE PAYSLIP
# A loan instalment is recorded (LoanRepayment) when the payslip is processed. When the payslip is rejected the
# instalment is not paid: the repayment is reversed (loan balance back, a loan closed by it is open again). When a
# rejected payslip is approved again later, the instalment is recorded again (same rule as payroll processing).
# ============================================================

_REJECTED = ('rejected',)
_PAID_AGAIN = ('approved', 'paid', 'processed', 'pending')


@receiver(pre_save, sender="PayrollManagement.Payslip")
def _payslip_status_before(sender, instance, update_fields=None, **kwargs):
    instance._v116_old_status = None
    if instance.pk is None or (update_fields is not None and 'status' not in update_fields):
        return
    from .perf import active as _run_active
    if _run_active():          # payroll processing never rejects / re-approves a payslip – no extra read per save
        return
    instance._v116_old_status = sender.objects.filter(pk=instance.pk).values_list('status', flat=True).first()
    # v1.62.11 (item 256): rejecting (it gives back what the payslip used up) or approving a rejected payslip again (it takes them
    # back) changes the month: refused in a locked period (payctl); approving again is refused when something it gave back was taken
    # since by another payslip (it would be paid twice)
    was, now = str(instance._v116_old_status or '').lower(), str(instance.status or '').lower()
    if was != now and (now in _REJECTED) != (was in _REJECTED) and (now in _REJECTED or now in _PAID_AGAIN):
        try:
            from PayrollPlus import payctl as _v16211_pc
            _v16211_pc.guard_payslip(instance, 'change')
            if was in _REJECTED:
                from PayrollPlus.payslip_reject import problems as _v16211_problems
                _taken = _v16211_problems(instance)
                if _taken:
                    from django.core.exceptions import ValidationError as _VE
                    from Translations.i18n import tr as _tr
                    raise _VE(_tr('This rejected payslip cannot be approved again: what it gave back ({0}) has been paid / deducted by '
                                  'another payslip since. Delete it, or reverse that payslip first.', ', '.join(_taken)))
        except ImportError:
            pass


@receiver(post_save, sender="PayrollManagement.Payslip")
def _payslip_status_loans(sender, instance, created, update_fields=None, **kwargs):
    old = getattr(instance, '_v116_old_status', None)
    if created or old is None:
        return
    was, now = str(old).lower(), str(instance.status or '').lower()
    if was == now:
        return
    try:
        if now in _REJECTED and was not in _REJECTED:
            reverse_loan_repayments(instance)
        elif was in _REJECTED and now in _PAID_AGAIN:
            reapply_loan_repayments(instance)
    except Exception:
        logger.exception("loan repayment update failed for payslip %s", instance.pk)
    # v1.62.11 (item 256): the rest of what the payslip used up – advances, air-ticket / leave encashments, general requests,
    # monthly inputs, arrear and leave-pay recovery lines, holds / releases, asset recovery – given back as a delete does (and
    # taken back when a rejected payslip is approved again). Accrual entries of a rejected payslip do not count (accruals.entries).
    try:
        from PayrollPlus import payslip_reject as _v16211_rj
        from django.db import transaction as _tx
        with _tx.atomic():
            if now in _REJECTED and was not in _REJECTED:
                _v16211_rj.give_back(instance)
            elif was in _REJECTED and now in _PAID_AGAIN:
                _v16211_rj.retake(instance)
    except ImportError:
        pass
    except Exception:
        logger.exception("v1.62.11 give back / take back of payslip %s failed", instance.pk)


# v1.62.0 payroll: a payslip that is deleted (its payroll run deleted or recalculated) paid nothing – its loan instalments are
# taken back. Before, the instalments stayed (payslip link emptied) and a recalculated run took the instalment a second time,
# closing loans too early.
@receiver(pre_delete, sender="PayrollManagement.Payslip")
def _payslip_deleted_loans(sender, instance, **kwargs):
    try:
        reverse_loan_repayments(instance)
    except Exception:
        logger.exception("loan repayment reversal failed for deleted payslip %s", instance.pk)


# v1.62.2 (item 44): a deleted payslip (run deleted / recalculated) also gives back everything else it used up – before only loan
# instalments came back, and the advances, air-ticket encashments, leave encashments, monthly inputs and general requests of the
# deleted payslip were never paid / deducted by the re-run (5,650 lost in the audit).
@receiver(pre_delete, sender="PayrollManagement.Payslip")
def _payslip_deleted_items(sender, instance, **kwargs):
    try:
        from django.db import transaction as _tx
        with _tx.atomic():   # own savepoint: a failure here never breaks the delete
            restore_consumed_items(instance)
    except Exception:
        logger.exception("putting back what deleted payslip %s used up failed", instance.pk)


# v1.62.7 (item 18): a deleted payslip (run deleted / recalculated) accrued and paid nothing – its accrual / payout rows go with it
@receiver(pre_delete, sender="PayrollManagement.Payslip")
def _payslip_deleted_accruals(sender, instance, **kwargs):
    try:
        from PayrollPlus.accruals import payslip_deleted as _v1627_deleted
        from django.db import transaction as _tx
        with _tx.atomic():
            _v1627_deleted(instance)
    except ImportError:
        pass
    except Exception:
        logger.exception("accrual rows of deleted payslip %s were not taken back", instance.pk)


def restore_consumed_items(payslip):
    """v1.62.2 (item 44): put back what the payslip used up (noted by _process_payroll); returns the counts."""
    out = {"advances": 0, "tickets": 0, "requests": 0, "inputs": 0, "encashments": 0}
    row, used = None, {}
    try:
        CO = apps.get_model("ZeoApps", "CompanyOption")
        row = CO.objects.filter(key=_v1622_consumed_key(payslip.pk)).first()
        used = (row.value if row else None) or {}
    except LookupError:
        pass
    try:   # v1.67.11 (loans): advance instalments and deduction-limit cuts of the payslip come back
        from PayrollPlus.lending import give_back_payslip as _v16711_back
        _v16711_back(payslip.pk, delete=False)   # a deleted payslip's rows are removed by PayrollPlus.lending_signals
    except ImportError:
        pass
    if used.get("given_back"):   # v1.62.11 (item 256): the payslip was rejected and gave everything back then – never twice
        row.delete()
        return out
    try:   # v1.67.15 (C10): expense reports the payslip reimbursed are reimbursable again
        from ExpenseManagement.services import give_back_payslip as _v16715_exp_back
        out["expense_ids"] = _v16715_exp_back(payslip)
    except (ImportError, LookupError):
        pass
    try:   # v1.89.0 (#199): commission statements the payslip paid are payable again
        from ZeoSales.commission import give_back_payslip as _v1890_comm_back
        out["commissions"] = _v1890_comm_back(payslip)
    except (ImportError, LookupError):
        pass
    try:   # v1.106.5: CRM commissions the payslip paid are payable again
        from ZeoCRM.payroll import give_back_payslip as _v11065_crm_back
        out["crm_commissions"] = _v11065_crm_back(payslip)
    except (ImportError, LookupError):
        pass
    if used.get("advances"):
        out["advances"] = apps.get_model("PayrollManagement", "AdvanceSalaryRequest").objects.filter(
            pk__in=used["advances"], status="Deducted").update(status="Approved")
    ATR = apps.get_model("PayrollManagement", "AirTicketRequest")
    ALL = apps.get_model("PayrollManagement", "AirTicketAllocation")
    for t in reversed(used.get("tickets") or []):   # newest first: an allocation ends with the amount it had before the run
        if ATR.objects.filter(pk=t.get("id"), status="PROCESSED").update(status="APPROVED"):
            out["tickets"] += 1
            if t.get("remaining") not in (None, "", "None"):
                ALL.objects.filter(pk=t.get("allocation")).update(remaining_amount=Decimal(str(t["remaining"])))
    if used.get("requests"):
        out["requests"] = apps.get_model("EmpManagement", "GeneralRequest").objects.filter(
            pk__in=used["requests"], is_processed=True).update(is_processed=False)
    ESS = apps.get_model("PayrollManagement", "EmployeeSalaryStructure")
    for i in used.get("inputs") or []:   # an input entered again since the run is kept as it is now
        out["inputs"] += ESS.objects.filter(pk=i.get("id"), amount=0).update(amount=Decimal(str(i.get("amount") or "0")))
    if payslip.payroll_run_id:   # leave encashments paid by this run for the employee (LeavePolicy._mark_encashments_paid)
        out["encashments"] = apps.get_model("PayrollManagement", "LeaveEncashment").objects.filter(
            payroll_run_id=payslip.payroll_run_id, employee_id=payslip.employee_id, status="processed"
        ).update(status="approved", payroll_run=None, processed_at=None)
    if row is not None:
        row.delete()
    if any(out.values()):
        logger.info("Payslip %s deleted: put back %s", payslip.pk, out)
    return out


def _loan_balance(loan):
    LoanRepayment = apps.get_model("PayrollManagement", "LoanRepayment")
    paid = LoanRepayment.objects.filter(loan=loan).aggregate(t=Sum("amount_paid"))["t"] or Decimal("0.00")
    return Decimal(str(loan.amount_requested or "0.00")) - Decimal(str(paid))


def reverse_loan_repayments(payslip):
    """The instalments recorded with this payslip are taken back (the payslip was rejected – nothing was paid)."""
    LoanRepayment = apps.get_model("PayrollManagement", "LoanRepayment")
    reps = list(LoanRepayment.objects.filter(payslip=payslip).select_related("loan"))
    for rep in reps:
        loan = rep.loan
        rep.delete()
        balance = _loan_balance(loan)
        loan.remaining_balance = balance if balance > 0 else Decimal("0.00")
        fields = ["remaining_balance"]
        if str(loan.status) == "Closed" and balance > 0:
            loan.status = "Approved"
            fields.append("status")
        loan.save(update_fields=fields)
        logger.info("Loan %s: instalment %s of payslip %s reversed (payslip rejected)", loan.pk, rep.amount_paid, payslip.pk)
    return len(reps)


def reapply_loan_repayments(payslip):
    """A rejected payslip is approved again: record the instalments of the loans it deducts (same rule as processing)."""
    LoanApplication = apps.get_model("PayrollManagement", "LoanApplication")
    LoanRepayment = apps.get_model("PayrollManagement", "LoanRepayment")
    PayslipComponent = apps.get_model("PayrollManagement", "PayslipComponent")
    if not PayslipComponent.objects.filter(payslip=payslip, component__payroll_category="loan").exists():
        return 0
    loans = LoanApplication.objects.filter(employee_id=payslip.employee_id, status__in=LOAN_DEDUCTED)   # v1.62.3 (item 108)
    if payslip.created_at:
        loans = loans.filter(Q(approved_on__isnull=True) | Q(approved_on__lte=payslip.created_at))
    n = 0
    for loan in loans.order_by("pk"):
        if LoanRepayment.objects.filter(loan=loan, payslip=payslip).exists():
            continue
        # v1.62.2 (item 47): same cap as processing – never more than the balance, a rounding leftover closes the loan
        emi = _v1622_loan_instalment(loan, LoanRepayment.objects.filter(loan=loan).count(), _loan_balance(loan))
        if emi <= 0:
            continue
        remaining = _loan_balance(loan) - emi
        LoanRepayment.objects.create(loan=loan, payslip=payslip, repayment_date=payslip.payroll_run.payment_date,
                                     amount_paid=emi, remaining_balance=remaining)
        loan.remaining_balance = remaining
        loan.save(update_fields=["remaining_balance"])
        if remaining <= 0:
            loan.status = "Closed"
            loan.save(update_fields=["status"])
        n += 1
    return n



















# from django.db.models.signals import post_save
# from django.dispatch import receiver
# from .models import PayslipComponent, LoanRepayment,SalaryStructure,EmployeeSalaryStructure,SalaryComponent,AdvanceSalaryRequest
# from calendars.models import Attendance,LeaveEncashmentTransaction
# from django.db.models import Q
# import logging
# from datetime import datetime
# from datetime import timedelta
# from calendar import monthrange
# import re
# logger = logging.getLogger(__name__)
# from django.db.models import Sum
# from django.db.models.signals import post_save
# from django.dispatch import receiver
# from django.apps import apps
# from decimal import Decimal
# from django.db.models.signals import post_save
# from django.dispatch import receiver
# from django.apps import apps
# from decimal import Decimal
# from django.db.models import Count
# from django.core.exceptions import ValidationError
# from EmpManagement.models import emp_master
# from django.db.models.signals import m2m_changed

# from datetime import date
# import logging
# from django.db.models.signals import post_save
# from django.dispatch import receiver
# from django.apps import apps
# from django.db.models import Sum
# from datetime import datetime
# from dateutil.relativedelta import relativedelta
# from simpleeval import SimpleEval, NameNotDefined, FunctionNotDefined
# from calendars .utils import get_employee_holidays,get_employee_weekend_days
# from .utils import get_ot_rate,evaluate_formula

# @receiver(m2m_changed, sender=SalaryStructure.employees.through)
# def generate_employee_salary_components(sender, instance, action, pk_set, **kwargs):
#     """
#     When employees are added to a SalaryStructure, automatically create
#     EmployeeSalaryStructure records for each component with amount 0.00
#     """
#     if action == "post_add":
#         # Get all components assigned to this structure
#         components = instance.components.all()
        
#         for emp_id in pk_set:
#             for component in components:
#                 # Create the individual records with amount 0.00
#                 EmployeeSalaryStructure.objects.get_or_create(
#                     employee_id=emp_id,
#                     component=component,
#                     defaults={'amount': 0.00, 'is_active': True}
#                 )
# @receiver(post_save, sender=SalaryComponent)
# def update_employee_salary_structure(sender, instance, created, **kwargs):
#     # if not instance.is_fixed and instance.formula:
#     if instance.component_value_type == "variable" and instance.formula:
#         EmpMaster = apps.get_model('EmpManagement', 'emp_master')
#         EmployeeSalaryStructure = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
        
#         employees = EmpMaster.objects.all()

#         for employee in employees:
#             # Get variables including fixed components, calendar_days, ot_hours etc.
#             variables = get_formula_variables(employee)

#             try:
#                 amount = evaluate_formula(instance.formula, variables, employee, instance)
#             except Exception as e:
#                 logger.error(f"Formula evaluation error for {employee}: {e}")
#                 amount = Decimal('0.00')

#             logger.info(f"Calculated amount for {instance.name} ({instance.code}) for employee {employee}: {amount}")

#             EmployeeSalaryStructure.objects.update_or_create(
#                 employee=employee,
#                 component=instance,
#                 defaults={'amount': amount, 'is_active': True}
#             )
#             logger.info(f"Updated EmployeeSalaryStructure for {employee} with component {instance.name} - Amount: {amount}")

# def get_formula_variables(employee, start_date=None, end_date=None):
#     Attendance = apps.get_model('calendars', 'Attendance')
#     EmployeeOvertime = apps.get_model('calendars', 'EmployeeOvertime')
#     EmployeeSalaryStructure = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
#     AirTicketRequest = apps.get_model('PayrollManagement', 'AirTicketRequest')
#     AirTicketAllocation = apps.get_model('PayrollManagement', 'AirTicketAllocation')
#     EmployeeOvertime = apps.get_model('calendars', 'EmployeeOvertime')

#     if not start_date or not end_date:
#         today = datetime.today().date()
#         start_date = today.replace(day=1)
#         end_date = today.replace(day=monthrange(today.year, today.month)[1])
    
#     # Fetch PayStructure for branch-specific defaults
#     PayStructure = apps.get_model("PayrollManagement", "PayStructure")
#     pay_structure = PayStructure.objects.filter(branch=employee.emp_branch_id).first()

#     variables = {
#         'calendar_days': Decimal(str((end_date - start_date).days + 1)),
#         'fixed_days': Decimal(str(pay_structure.fixed_working_days if pay_structure and pay_structure.fixed_working_days else '30.0')),
#         'standard_hours': Decimal('160.0'),
#     }

#     variables['ot_hours'] = EmployeeOvertime.objects.filter(
#         employee=employee, date__range=(start_date, end_date)
#     ).aggregate(total_hours=Sum('hours'))['total_hours'] or Decimal('0.00')
    
#     # Air ticket encashment amount
#     variables['air_ticket_encashment'] = AirTicketRequest.objects.filter(
#         employee=employee,
#         request_type='ENCASHMENT',
#         status='APPROVED',
#         request_date__range=(start_date, end_date)
#     ).aggregate(total_encashment=Sum('allocation__amount'))['total_encashment'] or Decimal('0.00')
#     weekend_days = get_employee_weekend_days(employee)
#     holiday_dates = get_employee_holidays(employee, start_date, end_date)

#     weekend_ot_days = 0
#     holiday_ot_days = 0

#     for single_date in daterange(start_date, end_date):
#         weekday = single_date.strftime("%A")
#         is_weekend = weekday in weekend_days
#         is_holiday = single_date in holiday_dates
#         attended = Attendance.objects.filter(employee=employee, date=single_date).exists()

#         if is_weekend and attended:
#             weekend_ot_days += 1
#         elif is_holiday and attended:
#             holiday_ot_days += 1

#     variables['weekend_ot_days'] = Decimal(weekend_ot_days)
#     variables['holiday_ot_days'] = Decimal(holiday_ot_days)
#     variables['holiday_weekend_ot_days'] = Decimal(weekend_ot_days + holiday_ot_days)
#     # variables['holiday_weekend_days_worked'] = Decimal(str(
#     #     get_holiday_weekend_days_worked(employee, start_date, end_date)
#     # ))
#     working_days = get_working_days(employee, start_date, end_date)
#     variables['working_days'] = float(working_days)
    
#     variables['employee.grade'] = str(getattr(employee, 'grade', ''))
#     variables['employee.employee_type'] = str(getattr(employee, 'employee_type', ''))
#     variables['employee.joining_date'] = (
#         employee.emp_joined_date.strftime('%Y-%m-%d') if employee.emp_joined_date else ''
#     )
    
#     # if getattr(employee, 'joining_date', None):
#     if employee.emp_joined_date:
#         # delta = relativedelta(end_date, employee.joining_date)
#         delta = relativedelta(end_date, employee.emp_joined_date)
#         variables['years_of_service'] = round(delta.years + delta.months / 12.0, 2)
#     else:
#         variables['years_of_service'] = 0.0
#     # Add encashed_days from LeaveEncashmentTransaction
#     encashment_amount = LeaveEncashmentTransaction.objects.filter(
#         employee=employee,
#         reset_date__range=(start_date, end_date)
#     ).aggregate(total_encashment=Sum('encashment_amount'))['total_encashment'] or Decimal('0.00')
#     variables['encashed_days'] = encashment_amount
#     overtimes = EmployeeOvertime.objects.filter(
#     employee=employee,
#     date__range=(start_date, end_date),
#     # approved=True
#     )

#     variables['normal_ot_hours'] = (
#         overtimes.filter(ot_type='NORMAL')
#         .aggregate(s=Sum('hours'))['s'] or Decimal('0.00')
#     )

#     variables['weekend_ot_hours'] = (
#         overtimes.filter(ot_type='WEEKEND')
#         .aggregate(s=Sum('hours'))['s'] or Decimal('0.00')
#     )

#     variables['holiday_ot_hours'] = (
#         overtimes.filter(ot_type='HOLIDAY')
#         .aggregate(s=Sum('hours'))['s'] or Decimal('0.00')
#     )

#     # OT rate variables (Zoho-style)
#     variables['ot_normal_rate'] = get_ot_rate(employee, 'NORMAL')
#     variables['ot_weekend_rate'] = get_ot_rate(employee, 'WEEKEND')
#     variables['ot_holiday_rate'] = get_ot_rate(employee, 'HOLIDAY')
#     # salary_components = EmployeeSalaryStructure.objects.filter(employee=employee, is_active=True)
#     # for sc in salary_components:
#     #     if sc.component and sc.amount is not None:
#     #         variables[sc.component.code] = Decimal(str(sc.amount))
#     salary_structs = EmployeeSalaryStructure.objects.filter(employee=employee, is_active=True)

#     # First add fixed components
#     # for sc in salary_structs:
#     #     if sc.component.is_fixed and sc.amount is not None:
#     #         variables[sc.component.code] = Decimal(sc.amount)
#     for sc in salary_structs:
#         if (
#             sc.component.component_value_type == "fixed"
#             and sc.amount is not None
#         ):
#             variables[sc.component.code] = Decimal(str(sc.amount))
#     # Then evaluate formula-based components and add them too
#     for sc in salary_structs:
#         comp = sc.component
#         # if not comp.is_fixed and comp.formula:
#         if (
#             comp.component_value_type == "variable"
#             and comp.formula
#         ):
#             try:
#                 val = evaluate_formula(comp.formula, variables, employee, comp)
#                 # Ensure it's always Decimal
#                 variables[comp.code] = Decimal(str(val))
#             except Exception as e:
#                 logger.error(f"Formula error for {comp.name} in get_formula_variables: {e}")
#                 variables[comp.code] = Decimal("0.00")
#     ###
#     EmpLeaveBalance = apps.get_model(
#     'calendars',
#     'emp_leave_balance'
#     )

#     leave_balances = EmpLeaveBalance.objects.filter(
#         employee=employee
#     ).select_related('leave_type')

#     for lb in leave_balances:

#         balance = Decimal(
#             str(lb.balance or 0)
#         )

#         leave_type = lb.leave_type

#         # Get leave type code
#         leave_code = getattr(
#             leave_type,
#             'code',
#             None
#         )

#         # If your leave_type model uses leave_type field
#         if not leave_code:
#             leave_code = getattr(
#                 leave_type,
#                 'leave_type',
#                 ''
#             )

#         # Make code safe for Python formula
#         safe_leave_code = str(leave_code).strip()

#         safe_leave_code = (
#             safe_leave_code
#             .replace('-', '_')
#             .replace(' ', '_')
#             .replace('/', '_')
#             .replace('.', '_')
#         )

#         # Example:
#         # AL-TRA -> al_tra
#         # Annual Leave -> annual_leave

#         safe_leave_code = safe_leave_code.lower()

#         variable_name = f'leave_balance_{safe_leave_code}'

#         variables[variable_name] = balance

#         logger.debug(
#             f"Leave balance variable created: "
#             f"{variable_name} = {balance}"
#         )
#     return variables

# def daterange(start_date, end_date):
#     for n in range(int((end_date - start_date).days) + 1):
#         yield start_date + timedelta(n)

# def get_working_days(employee, start_date, end_date):
#     AttendanceCalendar = apps.get_model("calendars", "AttendanceCalendar")
#     return AttendanceCalendar.objects.filter(
#         employee=employee,
#         date__range=(start_date, end_date),
#         status='Present'
#     ).count()
# from django.db.models.signals import post_save
# from django.dispatch import receiver
# from django.apps import apps
# from calendar import monthrange
# from datetime import datetime
# from decimal import Decimal
# import logging
# from django.db.models.signals import m2m_changed
# logger = logging.getLogger(__name__)

# # PayrollManagement/signals.py
# import logging
# from decimal import Decimal
# from calendar import monthrange
# from datetime import datetime
# from django.db.models import Sum, Q
# from django.db.models.signals import post_save, m2m_changed,pre_save
# from django.dispatch import receiver
# from django.apps import apps

# logger = logging.getLogger(__name__)
# def get_payroll_dates_and_days(instance):

#     PayStructure = apps.get_model("PayrollManagement", "PayStructure")

#     total_days_in_month = monthrange(instance.year, instance.month)[1]

#     start_date = date(instance.year, instance.month, 1)
#     end_date = date(instance.year, instance.month, total_days_in_month)

#     total_days = Decimal(str(total_days_in_month))

#     pay_structure = None

#     if instance.branch:
#         pay_structure = PayStructure.objects.filter(
#             branch=instance.branch
#         ).first()

#     if pay_structure:

#         # ==========================================
#         # CUSTOM ATTENDANCE CYCLE
#         # ==========================================
#         if pay_structure.attendance_cycle_type == 'CUSTOM':

#             cutoff_day = pay_structure.cycle_end_day or 26

#             # Current payroll month cutoff date
#             try:
#                 end_date = date(
#                     instance.year,
#                     instance.month,
#                     cutoff_day
#                 )
#             except ValueError:
#                 last_day = monthrange(
#                     instance.year,
#                     instance.month
#                 )[1]

#                 end_date = date(
#                     instance.year,
#                     instance.month,
#                     last_day
#                 )

#             # Previous cutoff + 1 day
#             prev_month = end_date - relativedelta(months=1)

#             try:
#                 previous_cutoff = date(
#                     prev_month.year,
#                     prev_month.month,
#                     cutoff_day
#                 )
#             except ValueError:
#                 last_day_prev = monthrange(
#                     prev_month.year,
#                     prev_month.month
#                 )[1]

#                 previous_cutoff = date(
#                     prev_month.year,
#                     prev_month.month,
#                     last_day_prev
#                 )

#             start_date = previous_cutoff + relativedelta(days=1)

#         # ==========================================
#         # SALARY CALCULATION
#         # ==========================================
#         calc_type = pay_structure.salary_calculation_type

#         if calc_type == 'FIXED_DAYS':

#             total_days = Decimal(
#                 str(pay_structure.fixed_working_days or 30)
#             )

#         elif calc_type == 'ORGANIZATION_DAYS':

#             config_working_days = (
#                 pay_structure.working_days or []
#             )

#             config_working_days = [
#                 d.upper() for d in config_working_days
#             ]

#             org_days_count = 0

#             current = start_date

#             while current <= end_date:

#                 if current.strftime('%a').upper() in config_working_days:
#                     org_days_count += 1

#                 current += relativedelta(days=1)

#             total_days = Decimal(str(org_days_count))

#         elif calc_type == 'CALENDAR_DAYS':

#             total_days = Decimal(
#                 str((end_date - start_date).days + 1)
#             )

#     return start_date, end_date, total_days
# def process_payroll(instance, employees_qs, start_date, end_date, total_days):
#     """
#     Create payslips for employees_qs for the given PayrollRun instance.
#     Idempotent: skips employee if Payslip already exists for payroll_run+employee.
#     """
#     # Resolve models
#     SalaryComponent = apps.get_model("PayrollManagement", "SalaryComponent")
#     EmployeeSalaryStructure = apps.get_model("PayrollManagement", "EmployeeSalaryStructure")
#     Payslip = apps.get_model("PayrollManagement", "Payslip")
#     PayslipComponent = apps.get_model("PayrollManagement", "PayslipComponent")

#     GeneralRequest = apps.get_model("EmpManagement", "GeneralRequest")
#     LoanRequest = apps.get_model("PayrollManagement", "LoanApplication")
#     LoanRepayment = apps.get_model("PayrollManagement", "LoanRepayment")
#     AirTicketRequest = apps.get_model("PayrollManagement", "AirTicketRequest")
#     AdvanceSalaryRequest = apps.get_model("PayrollManagement", "AdvanceSalaryRequest")
#     employee_leave_request = apps.get_model("calendars", "employee_leave_request")

#     for employee in employees_qs:
#         # Skip if payslip already exists for this run+employee (idempotency)
#         if Payslip.objects.filter(payroll_run=instance, employee=employee).exists():
#             logger.info(f"Payslip exists, skipping employee {employee} for PayrollRun {instance.id}")
#             continue

#         try:
#             variables = get_formula_variables(employee, start_date, end_date)
#         except Exception as e:
#             logger.exception(f"Error getting formula variables for {employee}: {e}")
#             variables = {}

#         # Unpaid leave calculation: Source of Truth is AttendanceCalendar
#         AttendanceCalendar = apps.get_model("calendars", "AttendanceCalendar")
        
#         # Aggregate unpaid_fraction from the calendar for the payroll period
#         unpaid_leave_days_val = AttendanceCalendar.objects.filter(
#             employee=employee,
#             date__range=(start_date, end_date)
#         ).aggregate(total=Sum('unpaid_fraction'))['total'] or 0
        
#         unpaid_leave_days = Decimal(str(unpaid_leave_days_val))

#         days_worked = Decimal(total_days) - unpaid_leave_days
#         if days_worked < 0:
#             days_worked = Decimal("0.00")

#         # Create payslip
#         payslip = Payslip.objects.create(
#             payroll_run=instance,
#             employee=employee,
#             total_working_days=total_days,
#             days_worked=days_worked,
#         )
#         # Record Leave Details from AttendanceCalendar
#         leave_entries = AttendanceCalendar.objects.filter(
#             employee=employee,
#             date__range=(start_date, end_date),
#             status='Leave'
#         ).values('leave_type').annotate(total_days=Count('id'))

#         PayslipLeave = apps.get_model("PayrollManagement", "PayslipLeave")
#         for entry in leave_entries:
#             if entry['leave_type']:
#                 lt_id = entry['leave_type']
#                 # Calculate actual days (handling half days if they exist in calendar)
#                 # But Wait, AttendanceCalendar has is_half_day. Let's do a more precise calculation.
#                 precise_days = Decimal("0.00")
#                 day_records = AttendanceCalendar.objects.filter(
#                     employee=employee,
#                     date__range=(start_date, end_date),
#                     status='Leave',
#                     leave_type_id=lt_id
#                 )
#                 for rec in day_records:
#                     if rec.is_half_day:
#                         precise_days += Decimal("0.5")
#                     else:
#                         precise_days += Decimal("1.0")
                
#                 PayslipLeave.objects.update_or_create(
#                     payslip=payslip,
#                     leave_type_id=lt_id,
#                     defaults={'days': precise_days}
#                 )
#         total_additions = Decimal("0.00")
#         total_deductions = Decimal("0.00")

#         # Salary structure processing
#         salary_structs = EmployeeSalaryStructure.objects.filter(employee=employee, is_active=True)
#         for sc in salary_structs:
#             comp = sc.component
#             amount = Decimal("0.00")
#             try:
#                 if comp.component_value_type == "fixed":
#                 # if comp.is_fixed:
#                     amount = Decimal(str(sc.amount or "0.00"))
#                 elif comp.formula:
#                     amount = Decimal(str(evaluate_formula(comp.formula, variables, employee, comp)))
#                 else:
#                     amount = Decimal(str(sc.amount or "0.00"))
#             except Exception as e:
#                 logger.exception(f"Error calculating component {comp} for {employee}: {e}")
#                 amount = Decimal("0.00")

#             # Deduct unpaid leave only from components flagged for it
#             if getattr(comp, "deduct_leave", False) and unpaid_leave_days > 0 and total_days > 0:
#                 per_day = amount / Decimal(total_days)
#                 amount -= per_day * unpaid_leave_days

#             PayslipComponent.objects.update_or_create(
#                 payslip=payslip, component=comp, defaults={"amount": amount}
#             )

#             if getattr(comp, "component_type", "") == "addition":
#                 total_additions += amount
#             elif getattr(comp, "component_type", "") == "deduction":
#                 total_deductions += amount

#         # GeneralRequests that affect salary
#         approved_requests = GeneralRequest.objects.filter(
#             employee=employee,
#             status="Approved",
#             is_processed=False,
#             request_type__salary_component__isnull=False,
#         ).select_related("request_type__salary_component")

#         for request in approved_requests:
#             comp = request.request_type.salary_component
#             if comp and request.total is not None:
#                 amount = Decimal(str(request.total))
#                 PayslipComponent.objects.update_or_create(
#                     payslip=payslip, component=comp, defaults={"amount": amount}
#                 )
#                 if getattr(comp, "component_type", "") == "addition":
#                     total_additions += amount
#                 else:
#                     total_deductions += amount
#                 request.is_processed = True
#                 request.save(update_fields=["is_processed"])

#         # Loans
#         active_loans = LoanRequest.objects.filter(employee=employee, status="Approved")
#         for loan in active_loans:
#             repayment_count = LoanRepayment.objects.filter(loan=loan).count()
#             if repayment_count < loan.repayment_period:
#                 emi_amount = loan.emi_amount
#                 # loan_component = SalaryComponent.objects.filter(is_loan_component=True).first()
#                 loan_component = SalaryComponent.objects.filter(payroll_category='loan').first()
#                 if loan_component:
#                     PayslipComponent.objects.update_or_create(
#                         payslip=payslip, component=loan_component, defaults={"amount": emi_amount}
#                     )
#                     total_deductions += emi_amount

#                     total_paid = LoanRepayment.objects.filter(loan=loan).aggregate(
#                         total=Sum("amount_paid")
#                     )["total"] or Decimal("0.00")
#                     remaining_balance = loan.amount_requested - total_paid - emi_amount

#                     LoanRepayment.objects.create(
#                         loan=loan,
#                         payslip=payslip,
#                         repayment_date=instance.payment_date,
#                         amount_paid=emi_amount,
#                         remaining_balance=remaining_balance,
#                     )
#                     loan.remaining_balance = remaining_balance
#                     loan.save(update_fields=["remaining_balance"])
#                     if remaining_balance <= 0:
#                         loan.status = "Closed"
#                         loan.save()

#         # Advance Salary
#         # advance_component = SalaryComponent.objects.filter(is_advance_salary=True).first()
#         advance_component = SalaryComponent.objects.filter(payroll_category='advance_salary').first()
#         approved_advances = AdvanceSalaryRequest.objects.filter(employee=employee, status="Approved")
#         for advance in approved_advances:
#             if advance_component and advance.requested_amount > 0:
#                 amount = Decimal(str(advance.requested_amount))
#                 PayslipComponent.objects.update_or_create(
#                     payslip=payslip, component=advance_component, defaults={"amount": amount}
#                 )
#                 total_deductions += amount
#                 advance.status = "Deducted"
#                 advance.save(update_fields=["status"])

#         # Air tickets
#         # air_ticket_component = SalaryComponent.objects.filter(is_air_ticket=True).first()
#         air_ticket_component = SalaryComponent.objects.filter(payroll_category='air_ticket').first()
#         approved_tickets = AirTicketRequest.objects.filter(
#             employee=employee, status="APPROVED", request_type="ENCASHMENT"
#         )
#         for ticket in approved_tickets:
#             if air_ticket_component and getattr(ticket, "allocation", None):
#                 amount = Decimal(str(ticket.allocation.amount))
#                 PayslipComponent.objects.update_or_create(
#                     payslip=payslip, component=air_ticket_component, defaults={"amount": amount}
#                 )
#                 total_additions += amount
#                 ticket.status = "PROCESSED"
#                 ticket.save(update_fields=["status"])

#         # Reset manual variable components
#         EmployeeSalaryStructure.objects.filter(
#             employee=employee,
#             is_active=True,
#             component__component_value_type='variable',
#         ).filter(
#             Q(component__formula__isnull=True) | Q(component__formula__exact="")
#         ).update(amount=Decimal("0.00"))

#         # Finalize payslip totals
#         payslip.total_additions = total_additions
#         payslip.total_deductions = total_deductions
#         payslip.gross_salary = total_additions
#         payslip.net_salary = total_additions - total_deductions
#         payslip.save()

#     # Mark run processed (caller may prefer to control this; keep as you had)
#     instance.status = "processed"
#     instance.save(update_fields=["status"])


# # ---------- post_save handler: for runs that are NOT employee-wise (no M2M provided) ----------
# @receiver(post_save, sender="PayrollManagement.PayrollRun")
# def payrollrun_post_save(sender, instance, created, **kwargs):
#     """
#     Trigger payroll when a PayrollRun is created and employees M2M is not used.
#     If employees are later added via M2M, m2m_changed handler will handle that case.
#     """
#     if not created:
#         return

#     # Only trigger if status is pending (your original check)
#     if instance.status != "pending":
#         return

#     EmpMaster = apps.get_model("EmpManagement", "emp_master")

#     # Calculate dates and total days based on PayStructure
#     try:
#         start_date, end_date, total_days = get_payroll_dates_and_days(instance)
#     except Exception as e:
#         logger.exception(f"Invalid date for PayrollRun {getattr(instance, 'id', None)}: {e}")
#         return

#     # If employees were set already (unlikely in post_save because M2M isn't saved yet),
#     # prefer employee list. Otherwise use branch/department/all approach.
#     if hasattr(instance, "employees") and instance.employees.exists():
#         employees_qs = instance.employees.all()
#     elif getattr(instance, "branch", None):
#         EmpMaster = apps.get_model("EmpManagement", "emp_master")
#         employees_qs = EmpMaster.objects.filter(is_active=True, emp_branch_id=instance.branch_id)
#     elif getattr(instance, "department", None):
#         EmpMaster = apps.get_model("EmpManagement", "emp_master")
#         employees_qs = EmpMaster.objects.filter(is_active=True, emp_dept_id=instance.department_id)
#     else:
#         EmpMaster = apps.get_model("EmpManagement", "emp_master")
#         employees_qs = EmpMaster.objects.filter(is_active=True)

#     if not employees_qs.exists():
#         logger.warning(f"No employees found for PayrollRun {instance.id} in post_save path")
#         return

#     # Process payroll for the chosen set
#     process_payroll(instance, employees_qs, start_date, end_date, total_days)


# # ---------- m2m_changed handler: fires after employees are added to M2M ----------
# def payrollrun_m2m_changed(sender, instance, action, pk_set, **kwargs):
#     """
#     Triggered when M2M 'employees' changes. We only act on post_add,
#     i.e. after employees have been attached to a PayrollRun.
#     """
#     if action != "post_add":
#         return

#     # Only process pending runs
#     if instance.status != "pending":
#         logger.info(f"PayrollRun {instance.id} status is {instance.status}; skipping m2m processing.")
#         return

#     # Calculate dates and total days based on PayStructure
#     try:
#         start_date, end_date, total_days = get_payroll_dates_and_days(instance)
#     except Exception as e:
#         logger.exception(f"Invalid date for PayrollRun {getattr(instance,'id', None)} in m2m handler: {e}")
#         return

#     # employees have been added; process only those employees attached to instance
#     employees_qs = instance.employees.all()
#     if not employees_qs.exists():
#         logger.warning(f"No employees in PayrollRun {instance.id} after m2m post_add")
#         return

#     process_payroll(instance, employees_qs, start_date, end_date, total_days)


# # Connect m2m handler to the through model. We fetch PayrollRun model and connect here.
# try:
#     PayrollRun = apps.get_model("PayrollManagement", "PayrollRun")
#     # connect handler to the through model for the employees m2m
#     m2m_changed.connect(payrollrun_m2m_changed, sender=PayrollRun.employees.through)
# except Exception as e:
#     # When this file is imported earlier than app registry ready, apps.get_model might fail
#     # but your apps.py should import signals in ready() so this normally won't happen.
#     logger.exception(f"Could not connect m2m_changed for PayrollRun.employees: {e}")

# @receiver(post_save, sender="PayrollManagement.EmployeeSalaryStructure")
# def update_dependents_on_fixed_change(sender, instance, **kwargs):
#     """
#     If a fixed component changes (e.g. Basic), recalc dependent formula components for that employee.
#     """
#     # if not instance.component.is_fixed:
#     #     return
#     if instance.component.component_value_type != "fixed":
#         return
#     SalaryComponent = apps.get_model("PayrollManagement", "SalaryComponent")
#     EmployeeSalaryStructure = apps.get_model("PayrollManagement", "EmployeeSalaryStructure")

#     # formula_components = SalaryComponent.objects.filter(is_fixed=False, formula__isnull=False)
#     formula_components = SalaryComponent.objects.filter(
#         component_value_type="variable",
#         formula__isnull=False
#     ).exclude(
#         formula=""
#     )

#     for comp in formula_components:
#         if comp.formula and instance.component.code in comp.formula:
#             try:
#                 emp_struct, _ = EmployeeSalaryStructure.objects.get_or_create(
#                     employee=instance.employee, component=comp
#                 )
#                 emp_struct.amount = evaluate_formula(
#                     comp.formula, get_formula_variables(instance.employee, datetime.today(), datetime.today()), instance.employee, comp
#                 )
#                 emp_struct.save(update_fields=["amount"])
#             except Exception as e:
#                 logger.error(f"Error updating dependent component {comp.name} for {instance.employee}: {e}")

