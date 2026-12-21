"""v1.107.2 (QA 11/16) – install a company exported from ZEO Cloud (or from another ZEO server) on this own (on-premise) server.

    On ZEO Cloud:        Account › Export all data (the owner), or Adept: python manage.py zeo_export_company --schema acme [--db <own db>]
    On the own server:   python manage.py zeo_import_company acme.zeoc --check          # what would happen, nothing changed
                         python manage.py zeo_import_company acme.zeoc --admin it@acme.ae [--schema acme] [--name "Acme LLC"]

The same checks as the import into ZEO Cloud (ZeoCloud/onprem.py): the file's checksums; an export from an older ZEO version is brought
up to date, one from a newer version is refused; logins matched by e-mail (new ones made, nobody becomes a system administrator of this
server); roles kept per company; the uploaded files; the rows of every table counted; on any failure everything is undone.
The company counts against this server's licence (Enterprise). --admin: a login of this server who administers the new company.
On a ZEO Cloud server use cloud_import_company (it needs the customer's account).
"""
import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Install a company exported from ZEO Cloud (or another ZEO server) on this on-premise server'

    def add_arguments(self, p):
        p.add_argument('file')
        p.add_argument('--check', action='store_true', help='only check the file and say what would happen')
        p.add_argument('--admin', default='', help='login (e-mail or user name) of this server who administers the company')
        p.add_argument('--schema', default='', help='schema name here (default: the one in the file, or with _2, _3 …)')
        p.add_argument('--name', default='', help='company name here (default: the one in the file)')

    def handle(self, *a, **o):
        from ZeoCloud import onprem
        if getattr(settings, 'ZEO_CLOUD', False):
            raise CommandError('This is a ZEO Cloud server – use cloud_import_company with the customer\'s account.')
        by = None
        if o['admin']:
            from UserManagement.models import CustomUser
            by = CustomUser.objects.filter(email__iexact=o['admin']).first() or CustomUser.objects.filter(username=o['admin']).first()
            if by is None:
                raise CommandError(f'No login {o["admin"]} on this server.')
        try:
            if o['check']:
                out = onprem.check_export(o['file'], None)
                why = onprem.onprem_limit()
                if why:
                    out.update(ok=False, licence_message=why)
                self.stdout.write(json.dumps(out, indent=1, ensure_ascii=False, default=str))
                return
            rep = onprem.import_company(o['file'], None, to='shared', schema=o['schema'] or None, name=o['name'] or None, by=by)
        except onprem.ImportError_ as e:
            raise CommandError(f'Not imported (nothing changed): {e}')
        self.stdout.write(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
        self.stdout.write(self.style.SUCCESS(f'Imported: {rep["company"]} ({rep["schema"]}), {rep["rows"]:,} rows in {rep["tables"]} tables.'))
