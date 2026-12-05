"""One-time correction of 1.106.16 (QA 8/16): the HR request e-mails that companies got from the start.

    python manage.py zeo_fix_1_107_1_mail                     # every company and the company template, dry run
    python manage.py zeo_fix_1_107_1_mail --schema acme --apply

The e-mail templates made with a company (general, document, leave, late in / early out, loan, salary advance, air ticket, asset and
resignation requests – created, approved, rejected) said "Your general request has been created." to the approver and gave the
employee no request number, no name and no reason of a rejection. A template whose subject and text are still exactly the ones a
company got is given the new texts (UserManagement.signals.default_mail_texts); a template the company changed is left alone.
"""
from django.core.management.base import BaseCommand
from django_tenants.utils import get_tenant_model, schema_context

MODELS = (('EmpManagement.EmailTemplate', 'general request', ('request_created', 'request_approved', 'request_rejected')),
          ('EmpManagement.DocRequestEmailTemplate', 'document request', ('request_created', 'request_approved', 'request_rejected')),
          ('EmpManagement.ResignationEmailTemplate', 'resignation request', ('resignation_created', 'resignation_approved', 'resignation_rejected')),
          ('calendars.LvEmailTemplate', 'leave request', ('request_created', 'request_approved', 'request_rejected')),
          ('calendars.LatinEarlyoutEmailTemplate', 'late in / early out request', ('request_created', 'request_approved', 'request_rejected')),
          ('OrganisationManager.AssetEmailTemplate', 'asset request', ('asset_created', 'asset_approved', 'asset_rejected')),
          ('PayrollManagement.LoanEmailTemplate', 'loan request', ('request_created', 'request_approved', 'request_rejected')),
          ('PayrollManagement.AdvanceSalaryEmailTemplate', 'salary advance request', ('request_created', 'request_approved', 'request_rejected')),
          ('PayrollManagement.AirticketEmailTemplate', 'air ticket request', ('request_created', 'request_approved', 'request_rejected')))


def fix(apply=False):
    """{label: number of templates given the new texts (or that would be)} for the current schema."""
    from django.apps import apps
    from UserManagement.signals import default_mail_texts, old_mail_texts
    out = {}
    for label, kind, types in MODELS:
        try:
            M = apps.get_model(label)
        except LookupError:
            continue
        n = 0
        for t in types:
            old, new = old_mail_texts(kind, t), default_mail_texts(kind, t)
            qs = M.objects.filter(template_type=t, subject=old['subject'], body__in=[old['body'], old['body'].replace('\n', '\r\n')])
            n += qs.count()
            if apply:
                qs.update(**new)
        if n:
            out[label.split('.')[1]] = n
    return out


class Command(BaseCommand):
    help = 'One-time correction of 1.106.16: the HR request e-mail templates a company got (unchanged ones only).'

    def add_arguments(self, parser):
        parser.add_argument('--schema')
        parser.add_argument('--apply', action='store_true', help='make the changes (without it: only list them)')

    def handle(self, *args, **o):
        schemas = [o['schema']] if o.get('schema') else list(
            get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True))
        for sch in schemas:
            with schema_context(sch):
                found = fix(o.get('apply'))
            total = sum(found.values())
            if total:
                self.stdout.write(f'{sch}: {total} e-mail templates {"given" if o.get("apply") else "would get"} the new texts ({", ".join(f"{k} {v}" for k, v in found.items())})')
            else:
                self.stdout.write(f'{sch}: no unchanged e-mail template of the old texts')
        if not o.get('apply'):
            self.stdout.write('Dry run – add --apply to make the changes.')
