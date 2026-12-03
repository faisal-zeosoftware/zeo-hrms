"""v1.106.9 – the HR defaults of companies made from a half-made company template (README-UPDATE 247.2).

    python manage.py repair_hr_defaults              show the companies without a weekend calendar, a holiday calendar or a Basic component
    python manage.py repair_hr_defaults --apply      add what is missing (only adds – nothing is changed or removed)
    python manage.py repair_hr_defaults --schema x   one company

A company with HR switched off is left alone (its defaults come when HR is switched on).
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Add the missing HR defaults (weekend and holiday calendars, leave types, Basic and the other default salary components)'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')
        p.add_argument('--schema', default='')

    def handle(self, *args, **o):
        from django.apps import apps
        from django.db import connection
        from django_tenants.utils import schema_context
        from UserManagement.models import company as Company
        from ZeoCloud.services import TEMPLATE
        connection.set_schema_to_public()
        qs = Company.objects.exclude(schema_name__in=('public', TEMPLATE)).order_by('id')
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
        found = 0
        for c in qs:
            try:
                with schema_context(c.schema_name):
                    from ZeoApps import hrdefaults as H
                    try:
                        from ZeoApps.services import is_active
                        if not is_active('hrms'):
                            continue
                    except Exception:   # noqa: BLE001 – a company before the apps: HR is on
                        pass
                    M = apps.get_model
                    miss = []
                    if not M('calendars', 'weekend_calendar').objects.exists():
                        miss.append('weekend calendar')
                    if not M('calendars', 'holiday_calendar').objects.exists():
                        miss.append('holiday calendar')
                    if not M('calendars', 'leave_type').objects.exists():
                        miss.append('leave types')
                    if not M('PayrollManagement', 'SalaryComponent').objects.filter(payroll_category='basic').exists():
                        miss.append('Basic salary component')
                    if not miss:
                        continue
                    found += 1
                    line = f'{c.name} ({c.schema_name}): no {", ".join(miss)}'
                    if not o['apply']:
                        self.stdout.write(line)
                        continue
                    real = H.deferred
                    H.deferred = lambda: True   # ensure() adds only what is missing; it normally runs once, when HR is switched on
                    try:
                        added = H.ensure(None) or []
                    finally:
                        H.deferred = real
                    self.stdout.write(self.style.SUCCESS(f'{line} → added: {", ".join(added) or "nothing"}'))
            except Exception as e:   # noqa: BLE001
                self.stdout.write(self.style.ERROR(f'{c.name} ({c.schema_name}): {e}'))
        self.stdout.write(f'{found} compan{"y" if found == 1 else "ies"} ' + ('repaired.' if o['apply'] else 'to repair – run again with --apply.'))
