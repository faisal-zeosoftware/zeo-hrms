"""v1.67.1 (companies) – a server administrator restores a deleted company within 30 days.

    python manage.py restore_company <schema>        the company is active again and its users are linked again
                                                      (" (restored)" is added when its name is taken meanwhile)
    python manage.py restore_company --list          the deleted companies and databases that can still be restored
A company deleted together with its own database comes back with `restore_database <key>`.

v1.107.2 (QA 10/16) one company back to a backup (zeo_backup), the other companies untouched (ZeoCloud/restore_backup.py):
    python manage.py restore_company acme --from-backup <backup folder> --check   # what would happen, nothing changed
    python manage.py restore_company acme --from-backup <backup folder>           # do it (--no-files: the data only)
    python manage.py restore_company --kept                                       # the data kept aside by restores
    python manage.py restore_company acme --back zrs_20261205_1012_acme            # undo a restore
    python manage.py restore_company --drop-kept zrs_20261205_1012_acme            # after checking: drop the kept data
On premise (a company not on a ZEO Cloud account) stop ZEO first and add --stopped.
"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Restore a deleted company (within 30 days)'

    def add_arguments(self, p):
        p.add_argument('schema', nargs='?', default='')
        p.add_argument('--list', action='store_true')
        p.add_argument('--from-backup', default='', help='a backup folder of zeo_backup: the company back to that backup')
        p.add_argument('--check', action='store_true', help='with --from-backup: say what would happen, change nothing')
        p.add_argument('--no-files', action='store_true', help='with --from-backup: the data only, not the uploaded files')
        p.add_argument('--stopped', action='store_true', help='ZEO is stopped (needed on premise, where a company cannot be closed alone)')
        p.add_argument('--kept', action='store_true', help='list the data kept aside by restores from a backup')
        p.add_argument('--back', default='', help='undo a restore: this kept copy becomes the company again')
        p.add_argument('--drop-kept', default='', help='drop a kept copy (after checking the restored company)')

    def handle(self, *args, **o):
        from ZeoCloud import lifecycle as L
        if o['from_backup'] or o['kept'] or o['back'] or o['drop_kept']:   # v1.107.2
            from ZeoCloud import restore_backup as RB
            say = self.stdout.write
            try:
                if o['kept']:
                    rows = RB.kept_copies()
                    for key, name in rows:
                        say(f'{name}  (database {key or "main"})')
                    if not rows:
                        say('No data kept aside.')
                elif o['drop_kept']:
                    RB.drop_kept(o['drop_kept'], out=say)
                elif o['back']:
                    RB.back(o['schema'], o['back'], out=say, stopped=o['stopped'])
                else:
                    if not o['schema']:
                        raise CommandError('Give the company (schema) to restore.')
                    r = RB.restore(o['schema'], o['from_backup'], check=o['check'], files=not o['no_files'], out=say, stopped=o['stopped'])
                    if not o['check']:
                        self.stdout.write(self.style.SUCCESS(f"{o['schema']} restored from the backup. Its data before is kept as {r['kept']} – "
                                                             f"check the company, then: restore_company --drop-kept {r['kept']}"))
            except RB.RestoreError as e:
                raise CommandError(str(e))
            return
        if o['list'] or not o['schema']:
            d = L.deleted_list()
            if not d['companies'] and not d['databases']:
                self.stdout.write('Nothing deleted to restore.')
            for c in d['companies']:
                self.stdout.write(f"company  {c['schema_name']:<30} {c['name']}  deleted {c['deleted_at'][:10] if c['deleted_at'] else ''}"
                                  f"  restore until {c['restore_until']}" + (f"  (with database {c['db_key']})" if c['db_key'] else ''))
            for x in d['databases']:
                self.stdout.write(f"database {x['key']:<30} {x['label']}  removed {x['retired_on']}  dropped on {x['delete_on']}")
            return
        try:
            life = L.restore_company(o['schema'])
        except L.LifeError as e:
            raise CommandError(e.message)
        self.stdout.write(self.style.SUCCESS(f'Company restored: {life.company.name} ({life.schema_name}); '
                                             f'{len((life.links or {}).get("tenants") or [])} user(s) linked again.'))
