"""v1.73.15 – demo data from the command line (the same job as Create company › "Do you want demo data?").

    python manage.py make_demo_data --level simple                    14 demo companies (7 countries, 14 industries), 1 month
    python manage.py make_demo_data --level heavy                     the same, 6 months
    python manage.py make_demo_data --level simple --industry HC --country QA     one industry in one country
    python manage.py make_demo_data --level simple --industry RET:pharmacy        v1.105.4 one type of business (industry:type)
    python manage.py make_demo_data --level heavy --from 2025-10 --to 2026-03      v1.101.0 a fixed period of full months
    python manage.py make_demo_data --refresh [--level heavy]         the demo companies again with fresh dates
    python manage.py make_demo_data --remove                          delete every demo company (only companies marked as demo)
    python manage.py make_demo_data --remove --industry TRD --country AE   only that one (v1.106.9)
    python manage.py make_demo_data --list                            the demo companies on this server

Industries: CON FM PM OG RET HC MFG FIN EDU IT AUT FNB TRD SRV (v1.101.0 automotive – Garage, food and beverage – POS; v1.105.4 trading,
services and the types of business of ZeoApps.starter.SUBS, e.g. TRD:food, CON:mep, SRV:HVAC). Countries: AE SA QA OM BH KW IN.
"""
import argparse
import time

from django.core.management.base import BaseCommand, CommandError


def argparse_hidden():
    return argparse.SUPPRESS


class Command(BaseCommand):
    help = 'Make, refresh, list or remove the demo companies (7 countries, 12 industries).'
    requires_system_checks = []   # the job starts one process per company: no system checks each time

    def add_arguments(self, p):
        p.add_argument('--level', choices=['simple', 'heavy'], default=None)
        p.add_argument('--industry', default='')
        p.add_argument('--country', default='AE')
        p.add_argument('--user', default='', help='the administrator who makes them (default: the first system administrator)')
        p.add_argument('--refresh', action='store_true')
        p.add_argument('--remove', action='store_true')
        p.add_argument('--list', action='store_true')
        p.add_argument('--from', dest='period_from', default='', help='v1.101.0 first month of a fixed period (YYYY-MM)')
        p.add_argument('--to', dest='period_to', default='', help='v1.101.0 last month of a fixed period (YYYY-MM)')
        p.add_argument('--all-apps', action='store_true', help='v1.105.0 every app on in the demo company (Manufacturing, Job Costing, POS and Garage too)')
        p.add_argument('--apps', default='', help='v1.105.0 demo data of these apps only (keys, comma-separated, e.g. accounting,sales)')
        # used by the demo job itself: one company in its own process
        p.add_argument('--one-company', default='', help=argparse_hidden())
        p.add_argument('--job', default='', help=argparse_hidden())
        p.add_argument('--user-id', default='', help=argparse_hidden())

    def handle(self, *a, **o):
        from DataTools import demo_jobs as J
        from UserManagement.models import CustomUser
        if o['one_company']:   # a worker of the demo job (DataTools.demo_jobs._run)
            import json
            J.make_one_safe(o['job'], tuple(json.loads(o['one_company'])), o['level'] or 'simple', int(o['user_id']) if o['user_id'] else None)
            return
        if o['list']:
            for d in J.demo_companies():
                self.stdout.write(f"{d['name']:45} {d['schema']:40} {d.get('level', '')}: {d.get('from', '')} – {d.get('to', '')} "
                                  f"rows {d.get('rows', 0)}, skipped {d.get('failed', 0)}")
            return
        if o['remove']:   # v1.106.9 with --industry / --country: only those demo companies
            gone = J.remove(industry=o['industry'], country=o['country'] if any(a.startswith('--country') for a in __import__('sys').argv) else '')
            self.stdout.write(self.style.SUCCESS(f'{len(gone)} demo companies removed.'))
            return
        user = CustomUser.objects.filter(username=o['user']).first() if o['user'] else \
            CustomUser.objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
        if user is None:
            raise CommandError('No administrator found – use --user.')
        t0 = time.time()
        if o['refresh']:
            have = J.demo_companies()
            if not have:
                raise CommandError('There are no demo companies to refresh.')
            # v1.106.13 (QA 1, B12-13): --all-apps / --apps on a refresh, else the apps of the last demo (as Refresh on the screen does). Before,
            # the command dropped both: a refreshed demo company had no Manufacturing, POS or Garage (their dashboards: "not activated yet")
            last = J.status() or {}
            own = None if o['level'] else {d['key']: d.get('level') for d in have if d.get('key')}   # v1.106.13 (QA 13) each keeps its own level
            only = [a.strip().lower() for a in (o.get('apps') or '').split(',') if a.strip()] or last.get('only') or None
            job = J.start(o['level'] or have[0].get('level') or 'simple', user, specs=[tuple(d['spec']) for d in have if d.get('spec')], run_now=True,
                          only=only, all_apps=bool(o.get('all_apps')) or (not o.get('apps') and bool(last.get('all_apps'))), levels=own)
        else:
            if not o['level']:
                raise CommandError('Give --level simple or --level heavy.')
            scope = 'one' if o['industry'] else 'all'
            period = None
            if o.get('period_from') or o.get('period_to'):
                from DataTools.demo_data import months_between
                try:
                    months_between(o['period_from'], o['period_to'])
                except (ValueError, TypeError):
                    raise CommandError('Give --from and --to as YYYY-MM (at most 24 months).')
                period = (o['period_from'], o['period_to'])
            job = J.start(o['level'], user, scope=scope, industry=o['industry'].upper(), country=o['country'].upper(), run_now=True, period=period,
                          all_apps=bool(o.get('all_apps')), only=[a.strip().lower() for a in (o.get('apps') or '').split(',') if a.strip()] or None)
        st = J.status(job) or {}
        for c in st.get('companies', []):
            self.stdout.write(f"{c['state']:7} {c['name']:45} {c['country']} – {c['industry']}: {c.get('rows', 0)} rows, "
                              f"{c.get('failed', 0)} skipped, {c.get('seconds', 0)} s {c.get('step', '')}")
        self.stdout.write(self.style.SUCCESS(f"Demo data {st.get('state')} in {int(time.time() - t0)} s."))
