"""v1.107.2 – leave balances before and after an upgrade.

The command reads only tables that 1.107.1 already has, so it can be copied onto the OLD version first:

    1. copy this file into LeavePolicy/management/commands/ of the old installation (a copy of the live database)
    2. python manage.py leave_balance_compare --save before.json
    3. apply the new version, restart, then run the leave jobs:  python manage.py run_leave_jobs
    4. python manage.py leave_balance_compare --against before.json --csv changes.csv

Step 4 lists every employee and leave type whose balance changed, with the leave ledger lines written since step 2 (why it changed).
No change is made to any data.
"""
import csv
import json
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django_tenants.utils import get_tenant_model, schema_context


def _companies(only=None):
    if only:
        return [only]
    return list(get_tenant_model().objects.exclude(schema_name='public').order_by('schema_name').values_list('schema_name', flat=True))


def _snapshot():
    """{'emp|type': {...}} for every balance row of the current company, and the newest ledger line id"""
    from django.apps import apps
    B = apps.get_model('calendars', 'emp_leave_balance')
    tables = connection.introspection.table_names()
    if B._meta.db_table not in tables:
        return None
    rows = {}
    for b in B.objects.select_related('employee', 'leave_type').order_by('employee__emp_code', 'leave_type_id'):
        e, lt = b.employee, b.leave_type
        rows[f'{b.employee_id}|{b.leave_type_id}'] = {
            'code': getattr(e, 'emp_code', '') or '', 'name': (getattr(e, 'emp_first_name', '') or '').strip(),
            'active': bool(getattr(e, 'is_active', True)), 'type': str(getattr(lt, 'name', '') or lt),
            'balance': round(float(b.balance or 0), 2)}
    last = 0
    try:
        L = apps.get_model('LeavePolicy', 'LeaveLedger')
        if L._meta.db_table in tables:
            last = L.objects.order_by('-id').values_list('id', flat=True).first() or 0
    except LookupError:
        pass
    return {'rows': rows, 'ledger_last_id': last}


def _why(emp_id, lt_id, after_id):
    from django.apps import apps
    try:
        L = apps.get_model('LeavePolicy', 'LeaveLedger')
    except LookupError:
        return []
    return [f'{x.date:%d/%m/%Y} {x.get_kind_display()} {x.days:+g}' + (f' ({x.note})' if x.note else '')
            for x in L.objects.filter(employee_id=emp_id, leave_type_id=lt_id, id__gt=after_id).order_by('date', 'id')]


class Command(BaseCommand):
    help = 'Saves every leave balance (--save) or compares them with a saved file (--against). Changes nothing.'

    def add_arguments(self, parser):
        parser.add_argument('--save', metavar='FILE', help='Save the balances of every company to this file')
        parser.add_argument('--against', metavar='FILE', help='Compare the balances now with this saved file')
        parser.add_argument('--csv', metavar='FILE', help='With --against: also write the differences to this CSV file')
        parser.add_argument('--schema', help='Only this company (schema name)')
        parser.add_argument('--tolerance', type=float, default=0.01, help='Ignore differences up to this many days (default 0.01)')

    def handle(self, *args, **o):
        if bool(o.get('save')) == bool(o.get('against')):
            raise CommandError('Give either --save FILE or --against FILE.')
        if o.get('save'):
            out = {'saved_at': datetime.now().isoformat(timespec='seconds'), 'companies': {}}
            for t in _companies(o.get('schema')):
                with schema_context(t):
                    snap = _snapshot()
                if snap is None:
                    continue
                out['companies'][t] = snap
                self.stdout.write(f'{t}: {len(snap["rows"])} balance(s) saved')
            with open(o['save'], 'w') as f:
                json.dump(out, f, indent=1)
            self.stdout.write(self.style.SUCCESS(f'Saved to {o["save"]}'))
            return

        with open(o['against']) as f:
            before = json.load(f)
        tol = o['tolerance']
        lines = []
        total = 0
        for t in _companies(o.get('schema')):
            old = (before.get('companies') or {}).get(t)
            if old is None:
                self.stdout.write(f'{t}: not in the saved file – skipped')
                continue
            with schema_context(t):
                now = _snapshot() or {'rows': {}}
                changed = []
                for k in sorted(set(old['rows']) | set(now['rows'])):
                    a, b = old['rows'].get(k), now['rows'].get(k)
                    va, vb = (a or {}).get('balance', 0.0), (b or {}).get('balance', 0.0)
                    if abs(vb - va) <= tol:
                        continue
                    r = b or a
                    emp_id, lt_id = (int(x) for x in k.split('|'))
                    why = _why(emp_id, lt_id, old.get('ledger_last_id') or 0)
                    changed.append((r, va, vb, why))
            total += len(changed)
            self.stdout.write(self.style.MIGRATE_HEADING(f'{t}: {len(changed)} of {len(old["rows"])} balance(s) changed'))
            for r, va, vb, why in changed:
                self.stdout.write(f'  {r["code"]:<10} {r["name"][:24]:<24} {r["type"][:22]:<22} {va:>8g} -> {vb:<8g} ({vb - va:+.2f})'
                                  + ('' if r['active'] else '  [inactive]'))
                for w in why[:6]:
                    self.stdout.write(f'      {w}')
                if len(why) > 6:
                    self.stdout.write(f'      … {len(why) - 6} more ledger line(s)')
                lines.append([t, r['code'], r['name'], r['type'], 'yes' if r['active'] else 'no', va, vb, round(vb - va, 2), ' | '.join(why)])
        if o.get('csv'):
            with open(o['csv'], 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['Company', 'Employee code', 'Name', 'Leave type', 'Active', 'Before', 'After', 'Change', 'Ledger lines since the save'])
                w.writerows(lines)
            self.stdout.write(f'CSV written to {o["csv"]}')
        msg = f'{total} balance(s) changed since {before.get("saved_at", "the save")}.'
        self.stdout.write(self.style.WARNING(msg) if total else self.style.SUCCESS(msg))
