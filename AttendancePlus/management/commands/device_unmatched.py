"""v1.106.13 (QA 7/16) – device punches kept because no employee had their PIN, or their time could not be read.

    python manage.py device_unmatched                  # every company: what waits, by device and PIN
    python manage.py device_unmatched --apply          # save those whose employee / PIN mapping exists now
    python manage.py device_unmatched --schema falcon
A PIN still unknown: add it in Attendance › Employee machine mapping (or give the employee that code) – the punches are then saved
by themselves."""
from django.core.management.base import BaseCommand
from django.db.models import Count
from django_tenants.utils import get_tenant_model, schema_context


class Command(BaseCommand):
    help = 'List (and with --apply save) the device punches kept because no employee had their PIN.'

    def add_arguments(self, p):
        p.add_argument('--schema')
        p.add_argument('--apply', action='store_true')

    def handle(self, *a, **o):
        from AttendancePlus import models as M
        from AttendancePlus.services import replay_unmatched
        ts = get_tenant_model().objects.exclude(schema_name='public')
        if o.get('schema'):
            ts = ts.filter(schema_name=o['schema'])
        for t in ts:
            if 'template' in t.schema_name:
                continue
            with schema_context(t.schema_name):
                try:
                    qs = M.UnmatchedPunch.objects.filter(saved_at__isnull=True)
                    rows = list(qs.values('device__serial_number', 'pin', 'reason').annotate(n=Count('id')).order_by('device__serial_number', 'pin'))
                except Exception as e:   # noqa: BLE001
                    self.stdout.write(f'{t.schema_name}: not migrated ({e.__class__.__name__}) – run migrate_schemas')
                    continue
                if not rows:
                    self.stdout.write(f'{t.schema_name}: nothing waits')
                    continue
                for r in rows:
                    self.stdout.write(f"{t.schema_name}: device {r['device__serial_number'] or '-'} PIN {r['pin']}: {r['n']} punch(es) – {r['reason']}")
                if o.get('apply'):
                    self.stdout.write(f'{t.schema_name}: {replay_unmatched()} punch(es) saved')
                else:
                    self.stdout.write(f'{t.schema_name}: run again with --apply to save those whose employee exists now')
