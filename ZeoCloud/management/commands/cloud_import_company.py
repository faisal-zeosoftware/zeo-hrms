"""v1.106.18 – bring a company exported from an on-premise ZEO server (zeo_export_company) into ZEO Cloud.

    python manage.py cloud_import_company acme.zeoc --check                          # what would happen, nothing changed
    python manage.py cloud_import_company acme.zeoc --account "Acme Group"           # a company in the shared cloud
    python manage.py cloud_import_company acme.zeoc --account "Acme Group" --to own  # in the account's own database (Premium)
    python manage.py cloud_import_company acme.zeoc --account 12 --to acc12_2        # in that own database of the account
      --schema acme_dubai   the schema to use (default: the company's own, with _2 … when ZEO Cloud has it)
      --name "Acme Dubai"   the company name (default: as on the on-premise server)
      --owner a@acme.ae     make the account when it does not exist yet, with this login as owner (and --plan, default advance)

The import is all or nothing (ZeoCloud/onprem.py). The console does the same: customer → Import an on-premise company.
"""
import json

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Import a company exported from an on-premise ZEO server'

    def add_arguments(self, p):
        p.add_argument('file')
        p.add_argument('--account', default='')
        p.add_argument('--to', default='shared', help="shared, own or an own database key of the account")
        p.add_argument('--schema', default='')
        p.add_argument('--name', default='')
        p.add_argument('--owner', default='')
        p.add_argument('--plan', default='advance')
        p.add_argument('--check', action='store_true')

    def handle(self, *a, **o):
        from ZeoCloud import onprem
        from ZeoCloud.models import Account
        acc = None
        if o['account']:
            acc = Account.objects.filter(pk=int(o['account'])).first() if o['account'].isdigit() else \
                Account.objects.filter(name=o['account']).first()
            if acc is None and o['owner']:
                from django.core.management import call_command
                from UserManagement.models import CustomUser
                from ZeoCloud import services as S
                from ZeoCloud.models import Plan
                S.ensure_plans()
                owner = CustomUser.objects.filter(email__iexact=o['owner']).first() or CustomUser.objects.filter(username=o['owner']).first()
                if owner is None:
                    raise CommandError(f'No login {o["owner"]}.')
                plan = Plan.objects.filter(code=o['plan']).first()
                if plan is None:
                    raise CommandError('Unknown plan.')
                acc = S.create_account(o['account'], owner.email or owner.username, plan, owner=owner, apps=[])
            if acc is None:
                raise CommandError('No such account (give --owner to make it).')
        try:
            if o['check']:
                self.stdout.write(json.dumps(onprem.check_export(o['file'], acc), indent=1, ensure_ascii=False, default=str))
                return
            if acc is None:
                raise CommandError('Give --account.')
            rep = onprem.import_company(o['file'], acc, to=o['to'], schema=o['schema'] or None, name=o['name'] or None)
        except onprem.ImportError_ as e:
            raise CommandError(f'Not imported (nothing changed): {e}')
        self.stdout.write(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
        self.stdout.write(self.style.SUCCESS(f'Imported: {rep["company"]} ({rep["schema"]}) in {rep["database"] or "the shared cloud"}'))
