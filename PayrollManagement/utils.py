import re
from decimal import Decimal
from django.db import transaction
from .models import PayrollRun, Payslip, PayslipComponent, EmployeeSalaryStructure, SalaryComponent
import calendar
import logging
from datetime import datetime
from calendar import monthrange
from django_tenants.utils import connection
from django.apps import apps
from django.db.models import Q
from simpleeval import SimpleEval, NameNotDefined, FunctionNotDefined
from OrganisationManager.models import GratuityTable


def get_gratuity_variables(
    employee,
    years_of_service,
    gratuity_type="resignation",
    basic_salary=Decimal("0.00")
):
    """
    Returns gratuity-related variables for:
    - Payroll monthly accrual
    - EOS settlement

    Uses GratuityTable dynamically.
    """

    years_of_service = Decimal(str(years_of_service))

    daily_wage = (
        basic_salary / Decimal("30")
        if basic_salary
        else Decimal("0.00")
    )
    try:   # v1.106.13 (QA 4/16) the company's End of service › Gratuity daily wage – the accrual followed basic ÷ 30 whatever it said
        from CountryPack.services import eos_daily_basis as _edb
        if basic_salary and _edb() == 'basic_365':
            daily_wage = Decimal(basic_salary) * 12 / Decimal("365")
    except ImportError:
        pass

    # ------------------------------------------------
    # CALCULATE TOTAL GRATUITY DAYS BAND-WISE
    # ------------------------------------------------

    gratuity_days = Decimal("0.00")

    # v1.16.0 (D15): the table is read once per payroll run / component save (PayrollManagement.perf), as before otherwise
    from .perf import memo as _memo
    rules = _memo(('gratuity_rules', str(_rule_day())), lambda: _gratuity_rows())   # v1.67.12 (effective): the table of the rule day

    if not rules:
        # v1.14.0: another country's rule set (branch / company country pack) → its formula; UAE keeps the code below
        try:
            from CountryPack import services as _cp
            _branch = getattr(employee, 'emp_branch_id_id', None)
            if not _cp.uses_uae_gratuity(_branch):
                g = _cp.gratuity_breakdown(years_of_service, basic_salary, gratuity_type, _branch,
                                           daily=(daily_wage if _cp.uae_version_daily(_branch) else None),
                                           fixed_term=_fixed_term(employee))   # v1.106.17 India fixed-term: from 1 year
                _q = lambda v: Decimal(str(v or 0))
                liability = _q(g['amount'])
                return {
                    "daily_wage": _q(g['daily']) if g['daily'] else daily_wage,
                    "per_year_days": _q(g['per_year_days']),
                    "gratuity_days": _q(g['days']),
                    "monthly_gratuity_accrual": (_q(g['daily']) * _q(g['per_year_days'])) / Decimal("12"),
                    "total_gratuity_liability": liability,
                    "max_gratuity": _q(g['cap']) if g['cap'] else liability,
                }
        except ImportError:
            pass
        # v1.11.0: no gratuity table set up → UAE Labour Law (Art. 51): 21 days' basic a year for the first
        # 5 years, 30 days after; nothing is due before 1 year of service; capped at 2 years' basic.
        from types import SimpleNamespace as _NS
        rules = [_NS(minimum_value=0, maximum_value=5, resignation_days=21, termination_days=21),
                 _NS(minimum_value=5, maximum_value=99, resignation_days=30, termination_days=30)]
    else:
        # v1.62.0 a leading "0–1 year: 0 days" band = the minimum service, not an unpaid first year (EmpManagement.utils)
        from EmpManagement.utils import normalize_gratuity_rules as _norm
        _eligible, _rules = _norm(rules, years_of_service)
        if _eligible:
            rules = _rules

    current_rule = None

    for rule in rules:

        rule_min = Decimal(str(rule.minimum_value))
        rule_max = Decimal(str(rule.maximum_value))

        # find current rule
        if (
            years_of_service >= rule_min
            and years_of_service <= rule_max
        ):
            current_rule = rule

        # no service in this band
        if years_of_service <= rule_min:
            continue

        service_in_band = (
            min(years_of_service, rule_max)
            - rule_min
        )

        if service_in_band <= 0:
            continue

        if gratuity_type == "termination":
            days_per_year = Decimal(
                str(rule.termination_days)
            )
        else:
            days_per_year = Decimal(
                str(rule.resignation_days)
            )

        gratuity_days += (
            service_in_band
            * days_per_year
        )

    # ------------------------------------------------
    # CURRENT BAND DAYS (for monthly accrual formula)
    # ------------------------------------------------

    per_year_days = Decimal("0.00")

    if current_rule:

        if gratuity_type == "termination":
            per_year_days = Decimal(
                str(current_rule.termination_days)
            )
        else:
            per_year_days = Decimal(
                str(current_rule.resignation_days)
            )

    # ------------------------------------------------
    # MONTHLY GRATUITY ACCRUAL
    # ------------------------------------------------

    monthly_gratuity_accrual = (
        daily_wage
        * per_year_days
    ) / Decimal("12")

    # ------------------------------------------------
    # EOS GRATUITY LIABILITY
    # ------------------------------------------------

    total_gratuity_liability = (
        daily_wage
        * gratuity_days
    )
    if years_of_service < 1 and not GratuityTable.objects.filter(is_active=True).exists():
        total_gratuity_liability = Decimal("0.00")   # UAE: no gratuity before 1 year of service

    max_gratuity = (
        basic_salary
        * Decimal("24")
    )

    if total_gratuity_liability > max_gratuity:
        total_gratuity_liability = max_gratuity

    return {
        "daily_wage": daily_wage,
        "per_year_days": per_year_days,
        "gratuity_days": gratuity_days,
        "monthly_gratuity_accrual": monthly_gratuity_accrual,
        "total_gratuity_liability": total_gratuity_liability,
        "max_gratuity": max_gratuity,
    }
# Set up logging
logger = logging.getLogger(__name__)

# v1.106.13 eval_formula (plain eval() of a formula, used nowhere) removed – formulas go through evaluate_formula.

def evaluate_formula(formula, variables, employee, component):
    """v1.11.0: calculated by PayrollManagement.formula (same rules as the check when the component is saved)."""
    from .formula import calculate
    value, error, warnings = calculate(formula, variables)
    if error:
        logger.error(f"Formula error in {getattr(component, 'name', component)} for employee {employee}: {error} – formula '{formula}' (paid as 0)")
    for w in warnings:
        logger.warning(f"Formula {getattr(component, 'name', component)} for employee {employee}: {w}")
    return value

# PayrollManagement/utils.py or PayrollManagement/pdf_utils.py
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from django.http import HttpResponse
from .models import Payslip, PayslipComponent
from calendars.models import EmployeeOvertime
import io
def generate_payslip_pdf(request, payslip):
    """Generate a PDF payslip for the given Payslip instance."""
    try:  # v1.50.0: English and Arabic on the same payslip – asked for (?lang=en_ar) or set in Payroll controls
        _want = (getattr(request, 'GET', None) or {}).get('lang', '') if request is not None else ''
        if not _want:
            from PayrollPlus.models import PayrollPlusSettings
            _want = PayrollPlusSettings.get().payslip_language
        if _want == 'en_ar':
            from Translations.payslip_bi import payslip_bilingual_response
            return payslip_bilingual_response(request, payslip)
    except ImportError:
        _want = ''
    except Exception:
        _want = ''
        logging.getLogger(__name__).exception('bilingual payslip failed')
    try:  # v1.15.0: payslip in the reader's language (Arabic font, right to left); the English payslip below is unchanged
        from Translations.i18n import current_lang
        _lang = current_lang(request)
        if _want == 'en' or (getattr(request, 'GET', None) or {}).get('lang') == 'en':   # v1.50.0 English chosen
            _lang = 'en'
        if _lang and _lang != 'en':
            from Translations.payslip import payslip_pdf_response
            return payslip_pdf_response(request, payslip, _lang)
    except ImportError:
        pass
    except Exception:
        logging.getLogger(__name__).exception('translated payslip failed – English payslip sent')
    buffer = io.BytesIO()
    pdf = SimpleDocTemplate(buffer, pagesize=letter)
    elements = []

    styles = getSampleStyleSheet()
    title_style = styles['Heading1']
    normal_style = styles['Normal']
    heading2_style = styles['Heading2']

    # Company and Payslip Header
    company_name = request.tenant.name if hasattr(request, 'tenant') else "Default Company Name"
    elements.append(Paragraph(f"Company Name: {company_name}", title_style))
    elements.append(Paragraph(f"Payslip for {payslip.employee.emp_first_name} {payslip.employee.emp_last_name or ''}", normal_style))
    payroll_period = f"{payslip.payroll_run.get_month_display()} {payslip.payroll_run.year}"
    elements.append(Paragraph(f"Payroll Period: {payroll_period}", normal_style))
    elements.append(Paragraph(f"Working Days: {payslip.days_worked}/{payslip.total_working_days}", normal_style))

    # Add overtime hours if applicable
    overtime_component = PayslipComponent.objects.filter(payslip=payslip, component__code='OT').first()
    if overtime_component:
        start_date = datetime(payslip.payroll_run.year, payslip.payroll_run.month, 1).date()
        _, last_day = monthrange(payslip.payroll_run.year, payslip.payroll_run.month)
        end_date = datetime(payslip.payroll_run.year, payslip.payroll_run.month, last_day).date()
        overtime_records = EmployeeOvertime.objects.filter(
            employee=payslip.employee,
            date__gte=start_date,
            date__lte=end_date,
            approved=True
        )
        total_overtime_hours = sum(record.hours for record in overtime_records)
        elements.append(Paragraph(f"Overtime Hours: {total_overtime_hours}", normal_style))
    elements.append(Spacer(1, 12))

    # Employee Details Table
    employee_details = [
        ["Employee Code", payslip.employee.emp_code],
        ["First Name", payslip.employee.emp_first_name],
        ["Last Name", payslip.employee.emp_last_name or "N/A"],
        ["Department", payslip.employee.emp_dept_id.dept_name if payslip.employee.emp_dept_id else "N/A"],
        ["Branch", payslip.employee.emp_branch_id.branch_name if payslip.employee.emp_branch_id else "N/A"],
        ["Designation", payslip.employee.emp_desgntn_id.desgntn_job_title if payslip.employee.emp_desgntn_id else "N/A"],  # v1.13.0: was desgntn_name (500)
        ["Joining Date", payslip.employee.emp_joined_date.strftime("%Y-%m-%d") if payslip.employee.emp_joined_date else "N/A"],
    ]
    employee_table = Table(employee_details, colWidths=[200, 200])
    employee_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
    ]))
    elements.append(employee_table)
    elements.append(Spacer(1, 12))

    # Salary Components: Additions
    elements.append(Paragraph("Additions", heading2_style))
    additions_data = [["Component", "Original Amount", "Final Amount"]]
    additions_total = 0
    components = PayslipComponent.objects.filter(
        payslip=payslip,
        component__show_in_payslip=True,  # v1.13.0: field is show_in_payslip
        component__component_type='addition'
    )
    for component in components:
        original_amount = EmployeeSalaryStructure.objects.filter(
            employee=payslip.employee,
            component=component.component,
            is_active=True
        ).first()
        original = f"{original_amount.amount:.2f}" if original_amount else "N/A"
        if component.component.deduct_leave:
            additions_data.append([component.component.name, original, f"{component.amount:.2f}"])
        else:
            additions_data.append([component.component.name, f"{component.amount:.2f}", f"{component.amount:.2f}"])
        additions_total += component.amount
    additions_data.append(["Gross Salary", "", f"{payslip.gross_salary:.2f}"])
    additions_data.append(["Net Salary", "", f"{payslip.net_salary:.2f}"])

    additions_table = Table(additions_data, colWidths=[200, 100, 100])
    additions_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -3), colors.white),
        ('BACKGROUND', (0, -2), (-1, -1), colors.lightgrey),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('ALIGN', (1, 1), (-1, -1), 'RIGHT'),
        ('FONTNAME', (0, -2), (0, -1), 'Helvetica-Bold'),
    ]))
    elements.append(additions_table)
    elements.append(Spacer(1, 12))

    # Salary Components: Deductions
    elements.append(Paragraph("Deductions", heading2_style))
    deductions_data = [["Component", "Original Amount", "Final Amount"]]
    deductions_total = 0
    deductions = PayslipComponent.objects.filter(
        payslip=payslip,
        component__show_in_payslip=True,  # v1.13.0: field is show_in_payslip
        component__component_type='deduction'
    )
    for component in deductions:
        original_amount = EmployeeSalaryStructure.objects.filter(
            employee=payslip.employee,
            component=component.component,
            is_active=True
        ).first()
        original = f"{original_amount.amount:.2f}" if original_amount else "N/A"
        if component.component.deduct_leave:
            deductions_data.append([component.component.name, original, f"{component.amount:.2f}"])
        else:
            deductions_data.append([component.component.name, f"{component.amount:.2f}", f"{component.amount:.2f}"])
        deductions_total += component.amount
    deductions_data.append(["Gross Salary", "", f"{payslip.gross_salary:.2f}"])
    deductions_data.append(["Net Salary", "", f"{payslip.net_salary:.2f}"])

    deductions_table = Table(deductions_data, colWidths=[200, 100, 100])
    deductions_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -3), colors.white),
        ('BACKGROUND', (0, -2), (-1, -1), colors.lightgrey),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('ALIGN', (1, 1), (-1, -1), 'RIGHT'),
        ('FONTNAME', (0, -2), (0, -1), 'Helvetica-Bold'),
    ]))
    elements.append(deductions_table)
    elements.append(Spacer(1, 12))

    # Summary
    elements.append(Paragraph("Summary", heading2_style))
    summary_data = [
        ["Gross Salary", f"{payslip.gross_salary:.2f}"],
        ["Total Additions", f"{additions_total:.2f}"],
        ["Total Deductions", f"{deductions_total:.2f}"],
        ["Net Salary", f"{payslip.net_salary:.2f}"]
    ]
    summary_table = Table(summary_data, colWidths=[200, 200])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 12),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 12))
    try:   # v1.67.22 (pending C3): a salary split over two methods – each part with its amount
        from PayrollPlus.paysplit import payslip_parts as _v16722_parts
        _parts = _v16722_parts(payslip)
    except ImportError:
        _parts = []
    if _parts:
        elements.append(Paragraph("Paid in parts", heading2_style))
        _pt = Table([["Paid by", "Account", "Amount"]] + [[x['method'], x['account'] or '', f"{x['amount']:.2f}"] for x in _parts], colWidths=[200, 100, 100])
        _pt.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.grey), ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                                 ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'), ('GRID', (0, 0), (-1, -1), 1, colors.black),
                                 ('ALIGN', (2, 0), (2, -1), 'RIGHT')]))
        elements.append(_pt)
        elements.append(Spacer(1, 12))

    elements.append(Paragraph("Generated by ZEO Books", normal_style))
    pdf.build(elements)

    buffer.seek(0)
    pdf_data = buffer.getvalue()
    buffer.close()

    filename = f"payslip_{payslip.employee.emp_code}_{payslip.payroll_run.year}{payslip.payroll_run.month:02d}.pdf"
    response = HttpResponse(pdf_data, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response

from django.core.mail import EmailMessage
from django.conf import settings
logger = logging.getLogger(__name__)   # v1.67.5 (bugs)

def payslip_recipient(payslip):
    """v1.67.5 (bugs): the address a payslip goes to – the personal e-mail, else the company e-mail, else the e-mail of the
    employee's login. '' when there is none."""
    e = payslip.employee
    u = getattr(e, 'users', None)
    for v in (e.emp_personal_email, e.emp_company_email, getattr(u, 'email', None)):
        if v and '@' in str(v):
            return str(v).strip()
    return ''


def _payslip_pdf_bytes(payslip):
    """v1.67.5 (bugs): the payslip PDF to attach – the company's payslip design, else the PDF saved on the payslip, else the
    standard PDF made now. Before, a payslip without an uploaded PDF was never e-mailed."""
    try:
        from PrintTemplates.hooks import payslip_pdf as _tpl_pdf
        data = _tpl_pdf(payslip)
        if data:
            return data
    except ImportError:
        pass
    except Exception:
        logger.exception('payslip design PDF of payslip %s', payslip.pk)
    if payslip.payslip_pdf:
        try:
            with payslip.payslip_pdf.open('rb') as fh:
                return fh.read()
        except Exception:
            logger.exception('saved PDF of payslip %s', payslip.pk)
    try:
        resp = generate_payslip_pdf(None, payslip)
    except Exception:   # noqa: BLE001 – e.g. a payslip that was never calculated; the caller reports "could not be made"
        logger.exception('standard PDF of payslip %s', payslip.pk)
        return None
    return getattr(resp, 'content', None) or None


def send_payslip_email_detail(payslip, connection=None, sender=None):
    """v1.67.5 (bugs): e-mail one payslip to its employee. Returns (state, text): state 'sent', 'skipped' (no e-mail address,
    or a password-protected payslip without a password) or 'failed' (the error). Nothing is swallowed: the caller reports it.

    The company's mail connection is used (Settings › E-mail configuration, else the server's mail settings), as for the
    sign-in code (ZeoAdmin.schedules.mail_connection). Before: an active e-mail configuration was required but its server was
    not used (only its user name as the sender), and a payslip without an uploaded PDF was skipped."""
    emp = payslip.employee
    to = payslip_recipient(payslip)
    if not to:
        from Translations.i18n import tr as _tr
        return 'skipped', _tr('{0}: no e-mail address', emp.emp_code)
    run = payslip.payroll_run
    try:
        if connection is None:
            from ZeoAdmin.schedules import mail_connection
            connection, sender = mail_connection()
        # v1.67.7 (admin): subject and text in the employee's language (the login's own choice, else the company default);
        # Arabic is right-to-left in the HTML part; a missing term stays English
        from ZeoCloud.mailtext import T, lang_of, message
        from django.db import connection as _dbc
        _L = lang_of(emp.users, _dbc.schema_name) if getattr(emp, 'users_id', None) else lang_of(None, _dbc.schema_name)
        month = T(run.get_month_display(), _L) if hasattr(run, 'get_month_display') else ''
        period = f'{month} {run.year}' if month else f'{run.month:02d}/{run.year}'
        name = ' '.join(x for x in (emp.emp_first_name, emp.emp_last_name) if x) or emp.emp_code
        email = message(T('Your payslip for {0}', _L, period),
                        T('Dear {0},', _L, name) + '\n\n' + T('Please find attached your payslip for {0}.', _L, period) + '\n\n'
                        + T('This e-mail was sent by ZEO Books.', _L), _L, sender, [to], connection)
        email._zeo_lang = _L
        data = _payslip_pdf_bytes(payslip)
        try:   # v1.62.11 (item 230): password-protected payslip (company setting) – never sent unprotected when the password cannot be made
            from PayrollPlus import payslip_lock as _lock
            if _lock.for_email(payslip):
                try:
                    data = _lock.protect(payslip, data)
                except _lock.NoPassword as _np:
                    return 'skipped', f'{emp.emp_code}: {_np}'
                try:   # v1.67.7 (admin) the note in the employee's language (email_note uses the request language)
                    _note = T(_lock.HINT[_lock.settings()['rule']], _L)
                except Exception:
                    _note = _lock.email_note(payslip)
                email.body = email.body + '\n\n' + _note
                from ZeoCloud.mailtext import html_of   # v1.67.7 (admin) the HTML part follows the text
                email.alternatives = []
                email.attach_alternative(html_of(email.body, _L), 'text/html')
        except ImportError:
            pass
        if not data:
            return 'failed', f'{emp.emp_code}: the payslip PDF could not be made'
        email.attach(f'payslip_{emp.emp_code}_{run.year}{run.month:02d}.pdf', data, 'application/pdf')
        email.send(fail_silently=False)
        logger.info('Payslip e-mail sent to %s for employee %s', to, emp.emp_code)
        return 'sent', f'{emp.emp_code}: sent to {to}'
    except Exception as e:   # noqa: BLE001 – reported to the caller and logged
        logger.warning('Payslip e-mail to %s for employee %s failed: %s', to, emp.emp_code, e)
        return 'failed', f'{emp.emp_code}: {e}'[:300]


def send_payslip_email(payslip):
    """Kept for the old callers (PDF upload with "also e-mail it", the Celery task): True when sent."""
    state, text = send_payslip_email_detail(payslip)   # v1.67.5 (bugs)
    if state != 'sent':
        logger.warning('Payslip e-mail not sent: %s', text)
    return state == 'sent'

def schedule_escalation(approval, level_rule):
    from .tasks import advance_salary_escalate_approval_task
    # v1.7.0: common-workflow levels have no escalation fields (AttributeError when a loan reached level 2)
    if level_rule is None or not hasattr(level_rule, 'escalate_after_days'):  # no escalation rule for this level
        return
    """
    Schedule a Celery countdown task for automatic escalation.
    """
    total_seconds = (
        (level_rule.escalate_after_days or 0) * 86400 +
        (level_rule.escalate_after_hours or 0) * 3600 +
        (level_rule.escalate_after_minutes or 0) * 60
    )

    if total_seconds > 0 and level_rule.escalate_to:
        schema_name = connection.schema_name
        __import__('zeo.enqueue', fromlist=['enqueue']).enqueue(advance_salary_escalate_approval_task, (approval.id, schema_name), countdown=total_seconds, what='advance escalation')   # v1.106.18
        print(f"🕒 Escalation task scheduled for approval {approval.id} after {total_seconds} seconds.")
def loan_schedule_escalation(approval, level_rule):
    from .tasks import loan_escalate_approval_task
    # v1.7.0: common-workflow levels have no escalation fields (AttributeError when a loan reached level 2)
    if level_rule is None or not hasattr(level_rule, 'escalate_after_days'):  # no escalation rule for this level
        return
    """
    Schedule a Celery countdown task for automatic escalation.
    """
    total_seconds = (
        (level_rule.escalate_after_days or 0) * 86400 +
        (level_rule.escalate_after_hours or 0) * 3600 +
        (level_rule.escalate_after_minutes or 0) * 60
    )

    if total_seconds > 0 and level_rule.escalate_to:
        schema_name = connection.schema_name
        __import__('zeo.enqueue', fromlist=['enqueue']).enqueue(loan_escalate_approval_task, (approval.id, schema_name), countdown=total_seconds, what='loan escalation')   # v1.106.18
        print(f"🕒 Escalation task scheduled for approval {approval.id} after {total_seconds} seconds.")
def airticket_schedule_escalation(approval, level_rule):
    from .tasks import airticket_escalate_approval_task
    # v1.7.0: common-workflow levels have no escalation fields (AttributeError when a loan reached level 2)
    if level_rule is None or not hasattr(level_rule, 'escalate_after_days'):  # no escalation rule for this level
        return
    """
    Schedule a Celery countdown task for automatic escalation.
    """
    total_seconds = (
        (level_rule.escalate_after_days or 0) * 86400 +
        (level_rule.escalate_after_hours or 0) * 3600 +
        (level_rule.escalate_after_minutes or 0) * 60
    )

    if total_seconds > 0 and level_rule.escalate_to:
        schema_name = connection.schema_name
        __import__('zeo.enqueue', fromlist=['enqueue']).enqueue(airticket_escalate_approval_task, (approval.id, schema_name), countdown=total_seconds, what='air ticket escalation')   # v1.106.18
        print(f"🕒 Escalation task scheduled for approval {approval.id} after {total_seconds} seconds.")

def get_ot_rate(employee, ot_type):
    from .perf import memo, active
    if not active():
        return _get_ot_rate(employee, ot_type)
    # v1.16.0 (D15): the active policies of the type are read once per run and matched here – same rule as the query in
    # _get_ot_rate (a target list that is empty or holds the employee's value; the first matching policy by id)
    vals = (employee.emp_branch_id_id, employee.emp_dept_id_id, employee.emp_desgntn_id_id, employee.emp_ctgry_id_id)
    for rate, targets in memo(('ot_policies', ot_type, str(_rule_day())), lambda: _ot_policy_table(ot_type)):   # v1.67.12 (effective): per rule day
        if all(not ids or (v is not None and v in ids) for ids, v in zip(targets, vals)):
            return rate
    return Decimal('0.00')


def _ot_policy_table(ot_type):
    """v1.16.0: [(rate, (branch ids, department ids, designation ids, category ids))] of the active policies, by id."""
    OvertimePolicy = apps.get_model('calendars', 'OvertimePolicy')
    out = []
    for p in OvertimePolicy.objects.filter(ot_type=ot_type, is_active=True).order_by('pk').prefetch_related(
            'branch', 'department', 'designation', 'category'):
        out.append((_dated_ot(p).rate_multiplier, tuple({x.pk for x in getattr(p, f).all()} for f in ('branch', 'department', 'designation', 'category'))))
    return out


def _gratuity_rows(on=None):
    """v1.67.12 (effective, item 64): the active gratuity bands in force on `on` (default: the rule day)."""
    try:
        from PayrollPlus.effective import gratuity_rows
        return gratuity_rows(on)
    except ImportError:
        return list(GratuityTable.objects.filter(is_active=True).order_by('minimum_value'))


def _rule_day():
    try:
        from CountryPack.services import rule_date
        return rule_date()
    except Exception:
        return None


def _dated_ot(p):
    """v1.67.12 (effective, item 64): the overtime policy as in force on the rule day (payroll: the 1st of the pay period)."""
    try:
        from PayrollPlus.effective import as_of
        return as_of('overtime_policy', p)
    except Exception:
        return p


def _get_ot_rate(employee, ot_type):
    OvertimePolicy = apps.get_model(
        'calendars', 'OvertimePolicy'
    )

    qs = OvertimePolicy.objects.filter(
        ot_type=ot_type,
        is_active=True
    ).filter(
        Q(branch__isnull=True) | Q(branch=employee.emp_branch_id),
        Q(department__isnull=True) | Q(department=employee.emp_dept_id),
        Q(designation__isnull=True) | Q(designation=employee.emp_desgntn_id),
        Q(category__isnull=True) | Q(category=employee.emp_ctgry_id),
    )

    policy = qs.first()
    return _dated_ot(policy).rate_multiplier if policy else Decimal('0.00')   # v1.67.12 (effective)

def get_unused_annual_leave_balance(employee, as_of_date):
    from calendars .models import emp_leave_balance
    from decimal import Decimal
    from django.db.models import Sum
    """
    Returns the employee's unused annual leave balance.

    Uses emp_leave_balance.balance for the leave type
    whose leave_category is 'annual'.
    """

    balance = (
        emp_leave_balance.objects
        .filter(
            employee=employee,
            leave_type__leave_category__in=__import__('LeavePolicy.categories', fromlist=['x']).keys_like('annual')
        )
        .aggregate(
            total_balance=Sum("balance")
        )
    )

    return Decimal(
        str(balance["total_balance"] or 0)
    )
def get_employee_benefit_liability(employee, as_of_date):
    """
    Returns benefit liability details for one employee.

    Includes:
        - Gratuity liability
        - Unused annual leave liability
    """

    result = {}

    joining_date = employee.emp_joined_date

    service_days = (
        as_of_date - joining_date
    ).days

    years_of_service = (
        Decimal(str(service_days))
        / Decimal("365")
    )

    # --------------------------------
    # Salary Components
    # --------------------------------

    salary_structures = (
        EmployeeSalaryStructure.objects.filter(
            employee=employee,
            is_active=True
        )
        .select_related("component")
    )

    component_values = {}

    total_salary = Decimal("0.00")
    basic_salary = Decimal("0.00")

    for structure in salary_structures:

        amount = Decimal(
            str(structure.amount or 0)
        )

        component_values[
            structure.component.name
        ] = amount

        total_salary += amount

    # v1.73.7: the bases the payroll categories' ticks make (default: every Basic line added up – was the last one)
    from .basic import base_from_rows as _bfr
    _ss = list(salary_structures)
    basic_salary = _bfr(_ss, 'gratuity')
    leave_basic = _bfr(_ss, 'leave_salary')

    # --------------------------------
    # Gratuity
    # --------------------------------

    gratuity_data = get_gratuity_variables(
        employee=employee,
        years_of_service=years_of_service,
        gratuity_type="resignation",
        basic_salary=basic_salary
    )

    # --------------------------------
    # Gratuity Bands
    # --------------------------------

    from OrganisationManager.models import GratuityTable

    gratuity_bands = []

    rules = _gratuity_rows(as_of_date)   # v1.67.12 (effective, item 64): the table in force on the day

    for rule in rules:

        minimum = Decimal(
            str(rule.minimum_value)
        )

        maximum = Decimal(
            str(rule.maximum_value)
        )

        if years_of_service <= minimum:
            continue

        service_in_band = (
            min(years_of_service, maximum)
            - minimum
        )

        if service_in_band <= 0:
            continue

        gratuity_bands.append({
            "from_year": minimum,
            "to_year": maximum,
            "service_years": service_in_band,
            "days_per_year": rule.resignation_days
        })

    # --------------------------------
    # Leave Salary Accrued
    # --------------------------------

    unused_annual_leave_days = (
        get_unused_annual_leave_balance(
            employee=employee,
            as_of_date=as_of_date
        )
    )
    # --------------------------------
    # Dynamic Leave Salary Calculation
    # --------------------------------
    from .models import SalaryComponent, PayStructure

    leave_component = SalaryComponent.objects.filter(
        payroll_category='leave_encashment', 
        branch=employee.emp_branch_id
    ).first()

    try:   # v1.62.2 (item 59): the employee's own pay structure (most specific match), not the branch's first
        from .signals import structure_for
        pay_structure = structure_for(employee)
    except Exception:
        pay_structure = PayStructure.objects.filter(branch=employee.emp_branch_id).first()
    fixed_days = Decimal(str(pay_structure.fixed_working_days)) if pay_structure and pay_structure.fixed_working_days else Decimal("30")
    calendar_days = Decimal("30")  # Default to 30, could be updated based on calendar month

    if leave_component and leave_component.formula:
        variables = {
            "basic_salary": leave_basic,   # v1.73.7 the categories ticked for leave salary (default: Basic)
            "total_salary": total_salary,
            "encashment_days": unused_annual_leave_days,
            "leave_balance": unused_annual_leave_days,
            "fixed_days": fixed_days,
            "calendar_days": calendar_days,
        }
        try:
            leave_salary_accrued = evaluate_formula(
                leave_component.formula, 
                variables, 
                employee, 
                leave_component
            )
        except Exception as e:
            logger.error(f"Error evaluating leave encashment formula: {e}")
            leave_salary_accrued = unused_annual_leave_days * (basic_salary / Decimal("30"))
    else:
        ##
        leave_salary_accrued = (
            unused_annual_leave_days
            * (
                basic_salary
                / Decimal("30")
            )
        )

        leave_salary_accrued = (
            leave_salary_accrued.quantize(
                Decimal("0.01")
            )
        )

    # --------------------------------
    # Result
    # --------------------------------

    result.update({

        "employee_id":
            employee.id,

        "employee_code":
            employee.emp_code,

        "employee_name":
            f"{employee.emp_first_name} "
            f"{employee.emp_last_name or ''}",

        "joining_date":
            joining_date,

        "as_of_date":
            as_of_date,

        "service_days":
            service_days,

        "years_of_service":
            years_of_service.quantize(
                Decimal("0.01")
            ),

        "basic_salary":
            basic_salary,

        "total_salary":
            total_salary,

        "salary_components":
            component_values,

        # Gratuity
        "gratuity_days":
            gratuity_data[
                "gratuity_days"
            ],

        "gratuity_amount":
            gratuity_data[
                "total_gratuity_liability"
            ],

        "gratuity_bands":
            gratuity_bands,

        # Leave Salary
        "unused_annual_leave_days":
            unused_annual_leave_days,

        "leave_salary_accrued":
            leave_salary_accrued,
    })

    return result


def _fixed_term(employee):
    """v1.106.17: a fixed-term (Limited) contract on Employee › Identity – the same test as the final settlement (PayrollPlus.country170)"""
    try:
        from PayrollPlus.country170 import is_fixed_term
        return bool(is_fixed_term(employee))
    except Exception:   # noqa: BLE001
        return False
