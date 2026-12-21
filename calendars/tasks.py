from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from celery import shared_task
from django_tenants.utils import schema_context 
from django_tenants.utils import get_tenant_model                                 
from django.utils import timezone
from django.apps import apps
from datetime import datetime, timedelta
from EmpManagement.models import emp_master
from .models import( leave_entitlement,leave_accrual_transaction,emp_leave_balance,leave_reset_transaction,LeaveResetPolicy,LeaveEncashmentTransaction,
                    LeaveCarryForwardTransaction,LeaveApprovalLevels,LeaveApproval,LvEmailTemplate,LvApprovalNotify)
from celery.schedules import crontab
from dateutil.relativedelta import relativedelta
import calendar
from django.db.models import F
from django.db import transaction
import logging
logger = logging.getLogger(__name__)
from EmpManagement .utils import send_notification_email,get_employee_context


@shared_task
def accrue_leaves():
    tenants = get_all_tenant_schemas()
    today = _zt_today()

    for tenant_schema_name in tenants:
        try:
            with schema_context(tenant_schema_name):

                entitlements = leave_entitlement.objects.filter(accrual=True)
                try:   # v1.10.0: leave types under a leave policy are accrued by LeavePolicy.engine.run_accrual
                    from LeavePolicy.engine import managed_type_ids
                    entitlements = entitlements.exclude(leave_type_id__in=managed_type_ids())
                except ImportError:
                    pass
                employees = emp_master.objects.all()

                logger.info(
                    f"Tenant: {tenant_schema_name} | "
                    f"Employees: {employees.count()} | "
                    f"Entitlements: {entitlements.count()}"
                )

                for employee in employees:
                    leave_type_entitlements = {}

                    for entitlement in entitlements:

                        # 🔹 Base Date
                        base_date = (
                            employee.emp_joined_date
                            if entitlement.effective_after_from == "date_of_joining"
                            else employee.emp_date_of_confirmation
                        )

                        if not base_date:
                            continue

                        # 🔹 Experience Calculation
                        experience = relativedelta(today, base_date)
                        experience_months = experience.years * 12 + experience.months

                        min_exp_months = (
                            entitlement.min_experience * 12
                            if entitlement.effective_after_unit == "years"
                            else entitlement.min_experience
                        )

                        # 🔹 Filters

                        if (
                            entitlement.designations.exists()
                            and not entitlement.designations.filter(
                                pk=employee.emp_desgntn_id
                            ).exists()
                        ):
                            continue

                        if (
                            entitlement.departments.exists()
                            and not entitlement.departments.filter(
                                pk=employee.emp_dept_id
                            ).exists()
                        ):
                            continue

                        if (
                            entitlement.categories.exists()
                            and not entitlement.categories.filter(
                                pk=employee.emp_ctgry_id
                            ).exists()
                        ):
                            continue

                        if (
                            entitlement.branches.exists()
                            and employee.emp_branch_id not in entitlement.branches.all()
                            ):
                            continue

                        if experience_months >= min_exp_months:   # v1.10.0: keep the most specific (highest experience) entitlement
                            cur = leave_type_entitlements.get(entitlement.leave_type)
                            cur_min = (cur.min_experience * 12 if cur and cur.effective_after_unit == "years" else (cur.min_experience if cur else -1))
                            if cur is None or min_exp_months >= cur_min:
                                leave_type_entitlements[entitlement.leave_type] = entitlement

                    # 🔥 Process accrual
                    for leave_type, ent in leave_type_entitlements.items():

                        accrue_today = False
                        accrual_amount = ent.accrual_rate

                        # =====================
                        # 📅 MONTHLY ACCRUAL
                        # =====================
                        if ent.accrual_frequency == "months":

                            last_day = (
                                (today.replace(day=1) + timedelta(days=32))
                                .replace(day=1)
                                - timedelta(days=1)
                            )

                            if ent.accrual_day == "1st" and today.day == 1:   # v1.10.0: was day 14
                                accrue_today = True

                            elif ent.accrual_day == "last" and today == last_day:
                                accrue_today = True

                            elif ent.accrual_day == "joining_day":

                                if employee.emp_joined_date:

                                    joining_day = employee.emp_joined_date.day
                                    valid_day = min(joining_day, last_day.day)

                                    if today.day == valid_day:

                                        accrue_today = True

                                        # 🔥 PRORATION LOGIC
                                        if ent.prorate_accrual:

                                            if (
                                                employee.emp_joined_date.year == today.year
                                                and employee.emp_joined_date.month == today.month
                                            ):

                                                total_days = last_day.day
                                                worked_days = (
                                                    total_days
                                                    - employee.emp_joined_date.day
                                                    + 1
                                                )

                                                accrual_amount = (
                                                    ent.accrual_rate
                                                    * worked_days
                                                    / total_days
                                                )

                        # =====================
                        # 📅 DAILY ACCRUAL
                        # =====================
                        elif ent.accrual_frequency == "days":
                            accrue_today = True

                        # =====================
                        # 📅 YEARLY ACCRUAL
                        # =====================
                        elif ent.accrual_frequency == "years":

                            if (
                                ent.accrual_month
                                and today.month == month_name_to_number(ent.accrual_month)
                                and today.day == 1
                            ):
                                accrue_today = True

                        logger.info(
                            f"Employee={employee.emp_code} | "
                            f"Leave={leave_type.name} | "
                            f"Frequency={ent.accrual_frequency} | "
                            f"Day={ent.accrual_day} | "
                            f"Accrue={accrue_today} | "
                            f"Amount={accrual_amount}"
                        )

                        # =====================
                        # 💾 SAVE
                        # =====================
                        if accrue_today and accrual_amount > 0:

                            # Prevent duplicate accrual on the same date
                            if leave_accrual_transaction.objects.filter(
                                employee=employee,
                                leave_type=leave_type,
                                accrual_date=today,
                            ).exists():

                                logger.info(
                                    f"{employee.emp_code} already accrued "
                                    f"{leave_type.name} for {today}"
                                )
                                continue

                            leave_balance, _ = emp_leave_balance.objects.get_or_create(
                                employee=employee,
                                leave_type=leave_type,
                                defaults={"balance": 0},
                            )

                            leave_balance.balance = (leave_balance.balance or 0) + accrual_amount   # v1.10.0: empty balance
                            leave_balance._lp_kind = 'accrual'   # v1.62.4 (item 79): ledger line by the balance guard (LeavePolicy/signals.py)
                            leave_balance._lp_note = f'{today:%Y-%m} · leave entitlement accrual'
                            leave_balance.save()

                            leave_accrual_transaction.objects.create(
                                employee=employee,
                                leave_type=leave_type,
                                accrual_date=today,
                                amount=accrual_amount,
                                created_at=timezone.now(),
                            )

                            logger.info(
                                f"Credited {accrual_amount} "
                                f"{leave_type.name} to {employee.emp_code}"
                            )

        except Exception as e:
            logger.exception(
                f"Error in tenant {tenant_schema_name}: {str(e)}"
            )

    return "Leave accrual completed"


def month_name_to_number(month_name):
    """Helper function to convert month names to month numbers."""
    month_map = {
        'Jan': 1, 'Feb': 2, 'Mar': 3, 'Apr': 4, 'May': 5, 'Jun': 6,
        'Jul': 7, 'Aug': 8, 'Sep': 9, 'Oct': 10, 'Nov': 11, 'Dec': 12
    }
    return month_map.get(month_name)    
@shared_task
def reset_leave_balances():
    tenants = get_all_tenant_schemas()
    today = _zt_today()
    logger.info(f"Reset leave balances task started on {today}")

    for tenant_schema_name in tenants:
        try:
            with schema_context(tenant_schema_name):
                logger.info(f"Processing leave reset for tenant: {tenant_schema_name}")

                entitlements = leave_entitlement.objects.all().order_by("leave_type", "min_experience")
                try:   # v1.10.0: leave types under a leave policy have their own leave-year end
                    from LeavePolicy.engine import managed_type_ids
                    entitlements = entitlements.exclude(leave_type_id__in=managed_type_ids())
                except ImportError:
                    pass
                employees = emp_master.objects.all()

                if not employees.exists():
                    logger.warning(f"No employees found in tenant {tenant_schema_name}")
                    continue

                for emp in employees:
                    leave_type_entitlements = {}  # Store best entitlements per leave type

                    for entitlement in entitlements:
                        leave_type = entitlement.leave_type

                        # Determine base date (Joining Date or Confirmation Date)
                        base_date = (
                            emp.emp_joined_date
                            if entitlement.effective_after_from == "date_of_joining"
                            else emp.emp_date_of_confirmation
                        )

                        if not base_date:
                            continue

                        # Calculate experience in months
                        experience = relativedelta(today, base_date)
                        experience_in_months = experience.years * 12 + experience.months

                        # Convert entitlement's min_experience to months
                        min_experience_months = (
                            entitlement.min_experience * 12
                            if entitlement.effective_after_unit == "years"
                            else entitlement.min_experience
                        )
                        # 1️⃣ Filter by designation
                        if entitlement.designations.exists() and emp.emp_desgntn_id not in entitlement.designations.all():
                            continue

                        # 2️⃣ Filter by department
                        if entitlement.departments.exists() and emp.emp_dept_id not in entitlement.departments.all():
                            continue

                        # 3️⃣ Filter by category
                        if entitlement.categories.exists() and emp.emp_ctgry_id not in entitlement.categories.all():
                            continue

                        # 4️⃣ Filter by branch
                        if entitlement.branches.exists() and emp.emp_branch_id not in entitlement.branches.all():
                            continue

                        # Select the most specific entitlement for each leave type
                        if (
                            experience_in_months >= min_experience_months and
                            (leave_type not in leave_type_entitlements or min_experience_months > leave_type_entitlements[leave_type]['experience'])
                        ):
                            leave_type_entitlements[leave_type] = {
                                "entitlement": entitlement,
                                "experience": min_experience_months
                            }

                    # Process reset for each leave type's best entitlement
                    for leave_type, data in leave_type_entitlements.items():
                        best_entitlement = data["entitlement"]
                        
                        # v1.10.0: a reset policy may be linked to the entitlement or only to the leave type
                        reset = (LeaveResetPolicy.objects.filter(leave_entitlement=best_entitlement, reset=True).first()
                                 or LeaveResetPolicy.objects.filter(leave_type=leave_type, leave_entitlement__isnull=True, reset=True).first())
                        if reset is None:
                            continue
                        if reset.frequency not in ('years', 'months'):
                            continue   # 'days' would reset every day

                        reset_month = month_name_to_number(reset.month)
                        reset_day = 1 if reset.day == '1st' else calendar.monthrange(today.year, today.month)[1]

                        # Check reset condition based on frequency
                        if reset.frequency == 'years':
                            if today.month != reset_month or today.day != reset_day:
                                continue
                        elif reset.frequency == 'months':
                            if today.day != reset_day:
                                continue

                        # v1.107.2 (QA 4/16) the task run twice on the reset day (a restart, or by hand) reset the balance again: the carried
                        # days were capped a second time and the opening balance given twice
                        if leave_reset_transaction.objects.filter(employee=emp, leave_type=leave_type, reset_date=today).exists():
                            continue
                        logger.info(f"Resetting leave balances for {leave_type} on {today} for employee {emp.emp_code}")

                        leave_balance = emp_leave_balance.objects.filter(employee=emp, leave_type=leave_type).first()
                        if not leave_balance:
                            logger.info(f"No leave balance found for employee {emp.emp_code} and leave type {leave_type}. Creating a new one for opening balance.")
                            leave_balance = emp_leave_balance(employee=emp, leave_type=leave_type, balance=0, openings=0)

                        initial_balance = leave_balance.balance or 0
                        carry_forward_amount = 0
                        encashment_amount = 0

                        # **Carry Forward Calculation**
                        if reset.allow_cf and initial_balance > 0:
                            if reset.cf_unit_or_percentage == 'percentage':
                                calculated_cf_amount = (initial_balance * reset.cf_value / 100)
                                carry_forward_amount = min(calculated_cf_amount, reset.cf_max_limit if reset.cf_max_limit else calculated_cf_amount)
                            else:
                                carry_forward_amount = min(initial_balance, reset.cf_value or 0)
                                if reset.cf_max_limit:   # v1.10.0: the maximum applies to units too
                                    carry_forward_amount = min(carry_forward_amount, reset.cf_max_limit)

                            carry_forward_amount = max(carry_forward_amount, 0)  # Ensure no negative values

                        # Deduct Carry Forward from Leave Balance
                        remaining_balance = initial_balance - carry_forward_amount

                        # **Encashment Calculation**
                        if remaining_balance > 0 and reset.allow_encashment:
                            if reset.encashment_unit_or_percentage == 'percentage':
                                encashment_amount = min((remaining_balance * reset.encashment_value / 100), reset.encashment_max_limit or remaining_balance)
                            else:
                                encashment_amount = min(remaining_balance, reset.encashment_value or 0)
                                if reset.encashment_max_limit:   # v1.10.0
                                    encashment_amount = min(encashment_amount, reset.encashment_max_limit)

                            encashment_amount = max(encashment_amount, 0)  # Ensure no negative values
                        else:
                            encashment_amount = 0

                        # **Store Carry Forward Transaction**
                        if reset.allow_cf and carry_forward_amount > 0:
                            LeaveCarryForwardTransaction.objects.create(
                                employee=emp,
                                leave_type=leave_type,
                                reset_date=today,
                                carried_forward_units=carry_forward_amount if reset.cf_unit_or_percentage == 'unit' else 0,
                                carried_forward_percentage=reset.cf_value if reset.cf_unit_or_percentage == 'percentage' else 0,
                                max_limit=reset.cf_max_limit,
                                final_carry_forward=carry_forward_amount,
                                created_by=None
                            )

                        # **Store Encashment Transaction**
                        if reset.allow_encashment and encashment_amount > 0:
                            LeaveEncashmentTransaction.objects.create(
                                employee=emp,
                                leave_type=leave_type,
                                reset_date=today,
                                encashment_units=encashment_amount if reset.encashment_unit_or_percentage == 'unit' else 0,
                                encashment_percentage=reset.encashment_value if reset.encashment_unit_or_percentage == 'percentage' else 0,
                                max_limit=reset.encashment_max_limit,
                                encashment_amount=encashment_amount,
                                created_by=None
                            )

                        opening_balance_amount = float(reset.opening_balance or 0)
                        final_balance = float(carry_forward_amount) + opening_balance_amount
                        if initial_balance < 0:   # v1.10.0: leave taken in advance is recovered from the new year
                            final_balance += float(initial_balance)

                        # **Apply Leave Reset (Update Balance)**
                        leave_balance.balance = final_balance
                        leave_balance._lp_kind = 'reset'   # v1.62.4 (item 79): ledger line by the balance guard (LeavePolicy/signals.py)
                        leave_balance._lp_note = f'Yearly reset {today:%d/%m/%Y}: {float(initial_balance):g} → {final_balance:g}'
                        leave_balance.save()

                        # **Store Reset Transaction**
                        leave_reset_transaction.objects.create(
                            employee=emp,
                            leave_type=leave_type,
                            reset_date=today,
                            initial_balance=initial_balance,
                            carry_forward_amount=carry_forward_amount,
                            encashment_amount=encashment_amount,
                            opening_balance=opening_balance_amount,
                            final_balance=final_balance,
                            created_by=None
                        )

                        logger.info(
                            f"Reset leave balance for employee {emp.emp_code}. "
                            f"Carry Forward: {carry_forward_amount}, Encashment: {encashment_amount}, "
                            f"Opening Balance: {opening_balance_amount}, "
                            f"New Balance: {final_balance}"
                        )

        except Exception as e:
            logger.error(f"Error processing tenant {tenant_schema_name}: {e}")

    logger.info("Reset leave balances task completed.")

# @shared_task
# def reset_leave_balances():
#     tenants = get_all_tenant_schemas()
#     today = timezone.now().date()
#     logger.info(f"Reset leave balances task started on {today}")

#     for tenant_schema_name in tenants:
#         try:
#             with schema_context(tenant_schema_name):
#                 logger.info(f"Processing leave reset for tenant: {tenant_schema_name}")

#                 resets = LeaveResetPolicy.objects.filter(reset=True)
#                 if not resets.exists():
#                     logger.info(f"No reset policies found for tenant: {tenant_schema_name}")
#                     continue

#                 for reset in resets:
#                     reset_month = month_name_to_number(reset.month)
#                     reset_day = 1 if reset.day == '1st' else calendar.monthrange(today.year, today.month)[1]

#                     # Check reset condition based on frequency
#                     if reset.frequency == 'years':
#                         if today.month != reset_month or today.day != reset_day:
#                             logger.info(f"Skipping yearly reset for {reset.leave_type}, not the reset date.")
#                             continue
#                     elif reset.frequency == 'months':
#                         if today.day != reset_day:
#                             logger.info(f"Skipping monthly reset for {reset.leave_type}, not the reset date.")
#                             continue

#                     leave_type = reset.leave_type
#                     logger.info(f"Resetting leave balances for {leave_type} on {today}")

#                     employees = emp_master.objects.all()
#                     if not employees.exists():
#                         logger.warning(f"No employees found in tenant {tenant_schema_name}")
#                         continue

#                     for emp in employees:
#                         leave_balance = emp_leave_balance.objects.filter(employee=emp, leave_type=leave_type).first()
#                         if not leave_balance:
#                             logger.warning(f"No leave balance found for employee {emp.emp_code} and leave type {leave_type}")
#                             continue

#                         initial_balance = leave_balance.balance
#                         carry_forward_amount = 0
#                         encashment_amount = 0

#                         # **Carry Forward Calculation**
#                         if reset.allow_cf and initial_balance > 0:
#                             if reset.cf_unit_or_percentage == 'percentage':
#                                 calculated_cf_amount = (initial_balance * reset.cf_value / 100)
#                                 carry_forward_amount = min(calculated_cf_amount, reset.cf_max_limit if reset.cf_max_limit else calculated_cf_amount)
#                             else:
#                                 carry_forward_amount = min(initial_balance, reset.cf_value)

#                             carry_forward_amount = max(carry_forward_amount, 0)  # Ensure no negative values

#                         # Deduct Carry Forward from Leave Balance
#                         remaining_balance = initial_balance - carry_forward_amount

#                         # **Encashment Calculation**
#                         if remaining_balance > 0 and reset.allow_encashment:
#                             if reset.encashment_unit_or_percentage == 'percentage':
#                                 encashment_amount = min((remaining_balance * reset.encashment_value / 100), reset.encashment_max_limit or remaining_balance)
#                             else:
#                                 encashment_amount = min(remaining_balance, reset.encashment_value)

#                             encashment_amount = max(encashment_amount, 0)  # Ensure no negative values
#                         else:
#                             encashment_amount = 0

#                         # **Store Carry Forward Transaction**
#                         if reset.allow_cf and carry_forward_amount > 0:
#                             LeaveCarryForwardTransaction.objects.create(
#                                 employee=emp,
#                                 leave_type=leave_type,
#                                 reset_date=today,
#                                 carried_forward_units=carry_forward_amount if reset.cf_unit_or_percentage == 'unit' else 0,
#                                 carried_forward_percentage=reset.cf_value if reset.cf_unit_or_percentage == 'percentage' else 0,
#                                 max_limit=reset.cf_max_limit,
#                                 final_carry_forward=carry_forward_amount,
#                                 created_by=None
#                             )

#                         # **Store Encashment Transaction**
#                         if reset.allow_encashment and encashment_amount > 0:
#                             LeaveEncashmentTransaction.objects.create(
#                                 employee=emp,
#                                 leave_type=leave_type,
#                                 reset_date=today,
#                                 encashment_units=encashment_amount if reset.encashment_unit_or_percentage == 'unit' else 0,
#                                 encashment_percentage=reset.encashment_value if reset.encashment_unit_or_percentage == 'percentage' else 0,
#                                 max_limit=reset.encashment_max_limit,
#                                 encashment_amount=encashment_amount,
#                                 created_by=None
#                             )

#                         # **Apply Leave Reset (Update Balance)**
#                         leave_balance.balance = carry_forward_amount  # Set final balance from carry-forward
#                         leave_balance.save()

#                         # **Store Reset Transaction**
#                         leave_reset_transaction.objects.create(
#                             employee=emp,
#                             leave_type=leave_type,
#                             reset_date=today,
#                             initial_balance=initial_balance,
#                             carry_forward_amount=carry_forward_amount,
#                             encashment_amount=encashment_amount,
#                             final_balance=carry_forward_amount,  # Updated balance
#                             created_by=None
#                         )

#                         logger.info(
#                             f"Reset leave balance for employee {emp.emp_code}. "
#                             f"Carry Forward: {carry_forward_amount}, Encashment: {encashment_amount}, "
#                             f"New Balance: {carry_forward_amount}"
#                         )

#         except Exception as e:
#             logger.error(f"Error processing tenant {tenant_schema_name}: {e}")

#     logger.info("Reset leave balances task completed.")

@shared_task
def deduct_expired_carry_forward_leaves():
    from django.db import transaction
    from decimal import Decimal

    tenants = get_all_tenant_schemas()
    today = _zt_today()
    logger.info(f"Reset leave balances task started on {today}")

    for tenant_schema_name in tenants:
        try:
            with schema_context(tenant_schema_name):
                logger.info(f"Processing expired_carry_forward_leaves: {tenant_schema_name}")

                policies = LeaveResetPolicy.objects.filter(carry_forward_choice='carry_forward_with_expiry')

                for policy in policies:
                    time_unit = policy.cf_time_choice
                    expires_in = policy.cf_expires_in_value

                    # Determine expiry date based on policy settings
                    if not expires_in:
                        continue
                    if time_unit == 'days':
                        expiry_threshold = today - timedelta(days=expires_in)
                    elif time_unit == 'months':   # v1.10.0: relativedelta (the old arithmetic failed for 12+ months and on the 31st)
                        expiry_threshold = today - relativedelta(months=expires_in)
                    elif time_unit == 'years':
                        expiry_threshold = today - relativedelta(years=expires_in)
                    else:
                        continue  

                    # Fetch expired carry-forward transactions – v1.10.0: only of this policy's leave type
                    lt_id = policy.leave_type_id or (policy.leave_entitlement.leave_type_id if policy.leave_entitlement_id else None)
                    if not lt_id:
                        continue
                    try:   # v1.62.4 (item 79): leave types under a leave policy expire their carried days in LeavePolicy.engine
                        from LeavePolicy.engine import managed_type_ids   # (expire_carry_forward) – both lapsed the same days
                        if lt_id in managed_type_ids():
                            continue
                    except ImportError:
                        pass
                    expired_transactions = LeaveCarryForwardTransaction.objects.filter(
                        leave_type_id=lt_id,
                        reset_date__lte=expiry_threshold,
                        final_carry_forward__gt=0
                    )

                    with transaction.atomic():
                        # v1.62.4 (item 79): rows locked and read again, so two runs at the same time cannot lapse them twice
                        for leave_transaction in expired_transactions.select_for_update():
                            emp_balance = emp_leave_balance.objects.select_for_update().filter(
                                employee=leave_transaction.employee,
                                leave_type=leave_transaction.leave_type
                            ).first()

                            if emp_balance:
                                # Convert both values to Decimal before subtraction
                                emp_balance.balance = Decimal(str(emp_balance.balance or 0))
                                leave_transaction.final_carry_forward = Decimal(str(leave_transaction.final_carry_forward))

                                # Deduct expired carry-forward leave from employee leave balance
                                deduction = min(emp_balance.balance, leave_transaction.final_carry_forward)
                                emp_balance.balance = float(emp_balance.balance - max(deduction, 0))
                                # v1.62.4 (item 79): with a 'lapsed' ledger line (balance guard, LeavePolicy/signals.py)
                                emp_balance._lp_kind = 'lapsed'
                                emp_balance._lp_note = f'Carried-forward days expired ({leave_transaction.reset_date:%d/%m/%Y})'
                                emp_balance.save()

                                # Set carry-forward amount to 0 since it has expired
                                leave_transaction.final_carry_forward = Decimal("0")
                                leave_transaction.save()
        except Exception as e:
            logger.error(f"Error processing tenant {tenant_schema_name}: {e}")

            
def get_all_tenant_schemas(): 
    # Implement this function based on your tenant management system 
    TenantModel = get_tenant_model() 
    from ZeoApps.scheduling import hr_off   # v1.67.3 (apps) no leave jobs for companies without HR (and not for inactive companies)
    return TenantModel.objects.exclude(schema_name__in=hr_off()).values_list('schema_name', flat=True)

@shared_task
def escalate_approval_task(approval_id, schema_name):
    """
    Automatically escalates a pending approval when its escalation time expires.
    """
    from django.db import connection

    with schema_context(schema_name):
        try:
            approval = LeaveApproval.objects.get(id=approval_id)

            # Skip if approval already handled
            if approval.status != LeaveApproval.PENDING or approval.escalated:
                return

            # Find escalation rule
            level_rule = LeaveApprovalLevels.objects.filter(
                workflow__request_type=approval.leave_request.leave_type,  # v1.7.0: was request_type= (FieldError)
                workflow__branch=approval.leave_request.employee.emp_branch_id,
                level=approval.level
            ).first()

            if not level_rule or not level_rule.escalate_to:
                return  # No escalation rule defined

            old_approver = approval.approver
            new_approver = level_rule.escalate_to

            # 🔥 Mark current approval as escalated
            approval.status = LeaveApproval.ESCALATED
            approval.note = f"Escalated to {new_approver.username}"
            approval.escalated = True
            approval.escalated_at = timezone.now()
            approval.save()

            # 🔥 Create a new approval entry for the escalated user
            LeaveApproval.objects.create(
                leave_request=approval.leave_request,
                approver=new_approver,
                level=approval.level,
                employee_id=approval.employee_id,
                status=LeaveApproval.PENDING,
                note=f"Escalated from {old_approver.username}",
                is_escalation=True,
                created_by=old_approver,
            )

            # Send escalation notification email
            send_notification_email(
                user=new_approver,
                employee=None,
                message=f"This request has been escalated to you for approval: {approval.leave_request.leave_type.name}",
                template_type="request_created",
                context={
                    **get_employee_context(approval.leave_request.employee),
                    'doc_number': approval.leave_request.document_number,
                    'leave_type': approval.leave_request.leave_type.name
                },
                email_template_model=LvEmailTemplate,
                notification_model=LvApprovalNotify
            )

            print(f"⚡ Escalation triggered for {approval.leave_request.document_number} → {new_approver.username}")

        except LeaveApproval.DoesNotExist:
            print(f"⚠️ Approval {approval_id} not found for escalation.")