"""v1.106.10 – asset types made before 1.106.10 got a "No approval" chain with no branch (every asset request was approved
the moment it was sent). For Adept staff on the server, after updating an existing company:

  python manage.py asset_approvals                       lists, for every company, the asset types whose chain is "No approval"
  python manage.py asset_approvals --schema acme         one company
  python manage.py asset_approvals --schema acme --apply those chains → the reporting manager (or the company's default
                                                         approval when it chose "No approval by default"), with the type's
                                                         branches (every branch when the type names none)
  --type Laptop --type "SIM card"                        only these types (a type HR set to "No approval" on purpose is left out)
"""
from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import schema_context


class Command(BaseCommand):
    help = 'List or fix asset types whose approval chain is "No approval" (v1.106.10).'

    def add_arguments(self, parser):
        parser.add_argument('--schema', help='one company (default: every company)')
        parser.add_argument('--apply', action='store_true', help='change the chains (without it only listed)')
        parser.add_argument('--type', action='append', default=[], help='only this asset type name (repeatable)')

    def handle(self, *a, **o):
        from UserManagement.models import company
        qs = company.objects.exclude(schema_name='public')
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
            if not qs.exists():
                raise CommandError(f"No company with schema {o['schema']}.")
        total = 0
        for c in qs.order_by('schema_name'):
            with schema_context(c.schema_name):
                total += self._one(c, o)
        verb = 'changed' if o['apply'] else 'to check'
        self.stdout.write(self.style.SUCCESS(f'{total} asset approval chain(s) {verb}.'))
        if not o['apply'] and total:
            self.stdout.write('Run again with --apply (and --schema / --type) to send them to the reporting manager.')

    def _one(self, c, o):
        from django.apps import apps
        from django.db import transaction
        W = apps.get_model('OrganisationManager', 'AssetApprovalWorkflow')
        B = apps.get_model('OrganisationManager', 'brnch_mstr')
        try:
            from ZeoAdmin.approval_defaults import new_kind
            kind = new_kind('Asset requests')
        except Exception:   # noqa: BLE001
            kind = 'reporting_manager'
        rows = W.objects.filter(approval_type='no_approval').select_related('asset_type')
        if o['type']:
            names = [n.lower() for n in o['type']]
            rows = [w for w in rows if w.asset_type and w.asset_type.name.lower() in names]
        rows = list(rows)
        for w in rows:
            t = w.asset_type
            brs = list(t.branch.all()) if t is not None else []
            self.stdout.write(f"  {c.schema_name}: {t.name if t else '(no type)'} – No approval, branches: "
                              f"{', '.join(b.branch_name for b in w.branch.all()) or 'none'}")
            if o['apply'] and kind != 'no_approval':
                with transaction.atomic():
                    w.approval_type = kind
                    w.save(update_fields=['approval_type'])
                    if not w.branch.exists():
                        w.branch.set(brs or list(B.objects.all()))
        if o['apply'] and kind == 'no_approval' and rows:
            self.stdout.write(f'  {c.schema_name}: the company chose "No approval by default" – left as it is.')
            return 0
        return len(rows)
