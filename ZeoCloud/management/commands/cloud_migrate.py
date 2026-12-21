"""v1.24.0 – update every database after copying a new version.

    python manage.py cloud_migrate

1. shared migrations in the main database (same as migrate_schemas --shared);
2. shared migrations in every own database;
3. company migrations in every company, wherever it lives;
4. the shared rows every own database needs (masters, content types, users).
Use it instead of migrate_schemas on a ZEO Cloud server. Safe to run again.

v1.107.2 (QA 11/16) – rolling out a new version to every cloud customer:

    python manage.py cloud_migrate --backup --notice "ZEO Books is being updated – about 15 minutes. Save your work." --minutes 30
    python manage.py cloud_migrate --check            # only list the companies that still have updates to run (nothing changed)

--backup      a full backup first (zeo_backup --tag before-<version>, every database incl. own databases) – the roll-back point
--notice      the maintenance notice every user sees (Console › Settings) from now for --minutes (default 30); removed at the end
--each        every company migrated on its own: one that fails is listed at the end and the others still go (the default);
              --all-at-once runs the old single migrate_schemas --tenant (stops at the first failing company)
At the end every company is checked: none may have an update left (the command exits with an error listing them otherwise).
Roll-back: README-UPDATE.md › "Rolling out to ZEO Cloud" (the previous release folder + zeo_backup --decrypt / pg_restore).
"""
from datetime import timedelta

from django.core.management import BaseCommand, CommandError, call_command


def pending(schema):
    """The company migrations not yet applied in one schema (wherever it lives)."""
    import contextlib
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader
    from ZeoCloud import dbrouting, owndb
    key = owndb.where_is(schema)   # v1.107.10 (QA 10/16 repeat): read a company in its own database there – it showed every update as left
    with (dbrouting.pin(key) if key else contextlib.nullcontext()):
        connection.set_schema(schema)
        try:
            loader = MigrationLoader(connection, ignore_no_migrations=True)
            from django.conf import settings
            tenant = {a.split('.')[-1] for a in settings.TENANT_APPS}
            applied = set(loader.applied_migrations)
            return sorted(k for k in loader.graph.nodes if k not in applied and k[0] in tenant)
        finally:
            connection.set_schema_to_public()


def companies():
    from UserManagement.models import company
    return list(company.objects.exclude(schema_name='public').order_by('id').values_list('schema_name', flat=True))


class Command(BaseCommand):
    help = 'Migrate the main database, every own database and every company'

    def add_arguments(self, p):
        p.add_argument('--backup', action='store_true', help='a full backup first (the roll-back point)')
        p.add_argument('--notice', default='', help='the maintenance notice shown to every user while this runs')
        p.add_argument('--minutes', type=int, default=30, help='how long the notice says the maintenance lasts')
        p.add_argument('--check', action='store_true', help='only list the companies with updates left')
        p.add_argument('--all-at-once', action='store_true', help='one migrate_schemas --tenant (stops at the first failure)')

    def handle(self, *a, **o):
        from ZeoCloud import owndb
        from ZeoCloud.models import DatabaseServer
        if o['check']:
            left = {s: pending(s) for s in companies()}
            left = {s: v for s, v in left.items() if v}
            for s, v in left.items():
                self.stdout.write(f'{s}: {len(v)} update(s) – {", ".join(".".join(x) for x in v[:5])}')
            self.stdout.write(self.style.SUCCESS('Every company is up to date.') if not left else f'{len(left)} companies have updates left.')
            return
        notice_set = False
        if o['notice']:
            from django.core.cache import cache
            from django.utils import timezone
            from ZeoCloud.models import CloudSettings
            c = CloudSettings.get()
            c.maintenance_text, c.maintenance_from = o['notice'][:300], timezone.now()
            c.maintenance_until = timezone.now() + timedelta(minutes=max(1, o['minutes']))
            c.save(update_fields=['maintenance_text', 'maintenance_from', 'maintenance_until'])
            cache.delete('zeo:cloud:maint')
            notice_set = True
            self.stdout.write(f'Maintenance notice shown until {timezone.localtime(c.maintenance_until):%d/%m/%Y %H:%M}.')
        try:
            if o['backup']:
                import os
                from django.conf import settings
                try:
                    ver = open(os.path.join(str(settings.BASE_DIR), 'VERSION')).read().strip()
                except OSError:
                    ver = ''
                self.stdout.write('Backup first (the roll-back point) …')
                call_command('zeo_backup', tag=f'before-{ver or "update"}', keep=0, stdout=self.stdout)
            self.stdout.write('Main database – shared tables …')
            call_command('migrate_schemas', '--shared', interactive=False, verbosity=1)
            for srv in DatabaseServer.objects.filter(state='ready'):
                self.stdout.write(f'Own database {srv.key} ({srv.name}) – shared tables …')
            if o['all_at_once']:
                out = owndb.migrate_all()
                failed = {}
            else:
                out, failed = owndb.migrate_all_each(stdout=self.stdout)
            for k, v in out.items():
                self.stdout.write(f'  {k}: {v}')
            left = {s: pending(s) for s in companies()}
            left = {s: v for s, v in left.items() if v}
            for s, e in failed.items():
                self.stdout.write(self.style.ERROR(f'FAILED {s}: {e}'))
            for s, v in left.items():
                if s not in failed:
                    self.stdout.write(self.style.ERROR(f'NOT UP TO DATE {s}: {len(v)} update(s) left'))
            if failed or left:
                raise CommandError(f'{len(set(failed) | set(left))} companies are not up to date – see above; the others are. '
                                   'Fix and run cloud_migrate again (safe), or roll back (README-UPDATE.md).')
            self.stdout.write(self.style.SUCCESS(f'Done – {len(out)} own database(s), every company migrated and checked, shared rows copied.'))
        finally:
            if notice_set:
                from django.core.cache import cache
                from ZeoCloud.models import CloudSettings
                c = CloudSettings.get()
                c.maintenance_text, c.maintenance_from, c.maintenance_until = '', None, None
                c.save(update_fields=['maintenance_text', 'maintenance_from', 'maintenance_until'])
                cache.delete('zeo:cloud:maint')
                self.stdout.write('Maintenance notice removed.')
