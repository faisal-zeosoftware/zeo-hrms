"""v1.107.2 (QA 13) – the service flow of a service company's demo: AMC contract → preventive visits → tax invoices → payments.

The demo companies of the service trades (HVAC, MEP, fire and safety, lifts, cleaning, pest control …), Facility management and IT
had no AMC contract, no service visit and no AMC billing: the main flow of a service company was missing. This job (sheet
"Service – AMC", job demo-service, run in the company's schema after the business flow) makes, as a service manager would:

  * the customers of the business flow as service customers, one site each in the company's cities, two units of equipment each
    (the trade's equipment, a preventive visit every month);
  * one AMC contract per customer from the first day of the period for a year, billed monthly, activated (the instalments are made);
  * every month of the period a preventive-visit ticket per unit, a technician's job on a working day, the visit started and finished
    with its checklist and work done (the ticket resolved, the hours logged, the next preventive date set);
  * each instalment due by today invoiced (tax invoice in Accounting) on its due date, paid three weeks later except the last month's.

Every date is inside the period and never after today. Everything is invented."""
import datetime
import logging
from decimal import Decimal

log = logging.getLogger(__name__)
D = Decimal


def _day(y, m, d):
    import calendar
    return datetime.date(y, m, min(d, calendar.monthrange(y, m)[1]))


def _working(day, weekend=(4, 5)):
    while day.weekday() in weekend:
        day += datetime.timedelta(days=1)
    return day


def from_row(row):
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from django.utils import timezone
    from EmpManagement.models import emp_master
    from ZeoMasters.models import Partner
    from ZeoProjects import field_service as FS, services as S
    from ZeoProjects.models import (AMCContract, Customer, CustomerEquipment, CustomerSite, EquipmentCategory, SupportAllocation,
                                    Ticket)
    from .demo_screens import chosen_apps
    keys = chosen_apps(row)
    if keys and 'projects' not in keys:
        return {'preventive_jobs': 1, 'created': 0}
    try:
        from ZeoApps.services import is_active
        if not is_active('projects'):
            return {'preventive_jobs': 1, 'created': 0}
    except Exception:   # noqa: BLE001
        return {'preventive_jobs': 1, 'created': 0}
    today = timezone.localdate()
    start = datetime.date.fromisoformat(str(row.get('start'))[:10])
    equipment_names = [x for x in str(row.get('equipment') or '').split('|') if x] or ['Main unit', 'Standby unit']
    fee = D(str(row.get('fee') or 2500))
    user = get_user_model().objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
    techs = list(emp_master.objects.filter(is_active=True, emp_desgntn_id__desgntn_job_title__iregex=r'technician|engineer|consultant|supervisor')
                 .order_by('pk')[:4]) or list(emp_master.objects.filter(is_active=True).order_by('pk')[:2])
    if not techs:
        return {'preventive_jobs': 1, 'created': 0}
    try:   # the customers the company sells to (its invoices), else partners that are customers
        from ZeoLedger.models import Document
        ids = list(Document.objects.filter(kind='invoice').values_list('partner_id', flat=True).distinct()[:20])
    except Exception:   # noqa: BLE001
        ids = []
    parts = list(Partner.objects.filter(pk__in=ids).order_by('pk')[:3]) or list(Partner.objects.filter(roles_text__icontains='customer').order_by('pk')[:3])
    if not parts:
        return {'preventive_jobs': 1, 'created': 0}
    cat = (EquipmentCategory.objects.filter(is_active=True, pm_months=1).first()
           or EquipmentCategory.objects.filter(is_active=True, pm_months__isnull=False).order_by('pm_months').first())
    if cat is None:
        cat = EquipmentCategory.objects.create(code='DEMO-PM', name='Serviced equipment', pm_months=1,
                                               checklist=['Visual inspection', 'Clean and test', 'Readings recorded'])
    elif not cat.pm_months or cat.pm_months > 1:
        cat.pm_months = 1   # a visit every month in the demo
        cat.save(update_fields=['pm_months'])
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(S.settings().timezone or 'Asia/Dubai')
    except Exception:   # noqa: BLE001
        tz = ZoneInfo('Asia/Dubai')
    made = 0
    for k, p in enumerate(parts):
        with transaction.atomic():
            cust = Customer.objects.filter(partner=p).first() or S.ensure_customer(p.pk, user)
            if AMCContract.objects.filter(customer=cust, title__startswith='Service contract').exists():
                continue
            site = CustomerSite.objects.create(code=S.next_number('site'), customer=cust, name=f'{p.city or "Main"} site', city=p.city or '', address=p.address or '',
                                               country=p.country or '', default_technician=techs[k % len(techs)])
            units = []
            for j, nm in enumerate(equipment_names[:2]):
                units.append(CustomerEquipment.objects.create(number=S.next_number('eqp'), customer=cust, site=site, category=cat, name=nm, make='Demo', serial_no=f'SN{p.pk}{j}{k}',
                                                              install_date=start - datetime.timedelta(days=400), status='in_service'))
            end = _day(start.year + 1, start.month, start.day) - datetime.timedelta(days=1)
            c = AMCContract(customer=cust, title=f'Service contract – {cust.name}'[:200], start_date=start, end_date=end, value=fee * 12,
                            billing_frequency='monthly', contract_type='comprehensive', currency=S.settings().currency or 'AED')
            c.number = S.next_number('amc')
            c.save()
            S.activate_contract(c, user)
            made += 1
        # the preventive visits of every month of the period
        y, m = start.year, start.month
        while _day(y, m, 1) <= today:
            for j, x in enumerate(units):
                day = _working(_day(y, m, 8 + 7 * j + k))
                if day >= today:
                    continue
                tech = techs[(k + j) % len(techs)]
                with transaction.atomic():
                    t = S.create_ticket(subject=f'Preventive visit – {x.name} ({cust.name})', description='Monthly preventive maintenance.', user=user,
                                        customer=cust, contract=c, site=site, equipment=x, ticket_kind='visit', priority='low')
                    at0 = datetime.datetime.combine(day, datetime.time(9, 30)).replace(tzinfo=tz)
                    Ticket.objects.filter(pk=t.pk).update(created_at=at0 - datetime.timedelta(days=2))
                    al = SupportAllocation.objects.create(ticket=t, employee=tech, planned_date=day, start_time=datetime.time(9, 30), hours=D('2.5'),
                                                          created_by=user)
                    v = FS.visit_for(al)
                    FS.start(v, user, at=at0)
                    v.checklist = [dict(r, result='ok') for r in (v.checklist or [])]
                    v.save(update_fields=['checklist'])
                    FS.finish(v, {'work_done': f'Monthly service of {x.name}: cleaned, tested, readings recorded.', 'findings': 'Working normally.',
                                  'customer_name': cust.name[:60], 'rating': 4 + (j + k) % 2, 'job_completed': True},
                              user, at=at0 + datetime.timedelta(hours=2, minutes=20))
                    Ticket.objects.filter(pk=t.pk).update(resolved_at=at0 + datetime.timedelta(hours=2, minutes=20))
            m += 1
            if m > 12:
                y, m = y + 1, 1
        # the instalments due by today: invoiced on the due date, paid three weeks later (not the last month's)
        _bill(c, today, user)
    # a contract made earlier whose instalments were not all invoiced (the job run again on an existing demo company)
    for c in AMCContract.objects.filter(title__startswith='Service contract', status__in=('active', 'expiring')):
        _bill(c, today, user)
    return {'preventive_jobs': 1, 'created': made}


def _bill(c, today, user):
    """The instalments due by today not invoiced yet: invoiced on the due date, paid three weeks later (not the last month's).
    The invoice and the payment are kept apart: a payment the books refuse (a bank reconciled past that day) leaves the invoice open."""
    from django.db import transaction
    from ZeoProjects import billing as B
    from ZeoProjects.models import AMCBilling
    due = list(AMCBilling.objects.filter(contract=c, due_date__lte=today).order_by('due_date'))
    for i, b in enumerate(due):
        if b.invoice_no or b.status not in ('planned', 'pi_to_create', 'pi_created', 'pi_sent', 'to_invoice'):
            continue
        try:
            with transaction.atomic():
                doc = B.create_invoice(user, refs=[{'kind': 'amc', 'id': b.pk}], date=b.due_date, supply_date=b.due_date,
                                       notes=f'{c.title} – {b.period_label or f"{b.due_date:%m/%Y}"}')
        except Exception:   # noqa: BLE001 – one instalment that cannot be invoiced does not stop the others
            log.exception('demo service: instalment %s', b.pk)
            continue
        paid_on = b.due_date + datetime.timedelta(days=21)
        if i < len(due) - 1 and paid_on < today:
            try:
                with transaction.atomic():
                    B.add_payment(doc, doc.total if hasattr(doc, 'total') else b.amount, date=paid_on, method='transfer',
                                  reference=f'TRF{doc.pk:05d}', user=user)
            except Exception as ex:   # noqa: BLE001
                log.info('demo service: payment of %s not recorded: %s', b.pk, ex)
