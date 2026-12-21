"""v1.107.2 (QA 7/16) records without a name made by an empty API call (before 1.107.2 the name was not required): a religion,
language / marketing / programming skill, a custom field of family, job history, qualification or documents, an asset report.
A nameless religion made the Employee screen's pick lists answer 500 for everyone.

    python manage.py zeo_fix_1_107_2_nameless            list them in every company
    python manage.py zeo_fix_1_107_2_nameless --apply    delete those that nothing uses (the others are named "(no name #id)")
"""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

MODELS = [('Core', 'ReligionMaster', 'religion'), ('Core', 'LanguageSkill', 'language'), ('Core', 'MarketingSkill', 'marketing'),
          ('Core', 'ProgrammingLanguageSkill', 'programming_language'), ('EmpManagement', 'EmpFamily_CustomField', 'emp_custom_field'),
          ('EmpManagement', 'EmpJobHistory_CustomField', 'emp_custom_field'), ('EmpManagement', 'EmpQualification_CustomField', 'emp_custom_field'),
          ('EmpManagement', 'EmpDocuments_CustomField', 'emp_custom_field'), ('OrganisationManager', 'AssetReport', 'file_name'),
          ('OrganisationManager', 'AssetTransactionReport', 'file_name')]


class Command(BaseCommand):
    help = 'Records without a name made by empty API calls: list, or --apply to delete / name them.'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')
        p.add_argument('--schema', default='')

    def handle(self, *a, **o):
        from django_tenants.utils import get_tenant_model, schema_context
        schemas = [o['schema']] if o['schema'] else [s for s in get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True)
                                                       if 'template' not in s]
        total = 0
        for sch in schemas:
            with schema_context(sch):
                for app, model, field in MODELS:
                    try:
                        Mo = apps.get_model(app, model)
                    except LookupError:
                        continue
                    try:
                        rows = list(Mo.objects.filter(Q(**{f'{field}__isnull': True}) | Q(**{field: ''})))
                    except Exception as e:   # noqa: BLE001
                        self.stdout.write(f'{sch}: {model}: {e}')
                        continue
                    for r in rows:
                        total += 1
                        pk = r.pk
                        done = 'listed'
                        if o['apply']:
                            try:
                                with transaction.atomic():
                                    r.delete()
                                done = 'deleted'
                            except Exception:   # noqa: BLE001 – in use: given a name
                                Mo.objects.filter(pk=pk).update(**{field: f'(no name #{pk})'})
                                done = 'named'
                        self.stdout.write(f'{sch}: {model} #{pk} {done}')
        self.stdout.write(f'{total} record(s) without a name' + ('' if o['apply'] else ' – run again with --apply'))
