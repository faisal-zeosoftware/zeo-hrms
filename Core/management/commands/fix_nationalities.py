"""v1.26.0 – clean the shared nationality list.

The list (Core.Nationality, one table for all companies) held duplicates (AMERICAN twice, CHINESE twice) and country
names typed by hand ("Bangladesh", "Philippines", "UK"), and missed FILIPINO, PAKISTANI, EMIRATI … because the seed list
stopped at "NIUEAN".

    python manage.py fix_nationalities            # dry run: lists what would change
    python manage.py fix_nationalities --apply    # adds the missing nationalities, moves every employee of every
                                                  # company from a duplicate / country-name row to the right
                                                  # nationality, then removes the extra rows
"""
from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = 'Merge duplicate / country-name nationalities'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')

    def handle(self, *args, **o):
        from django_tenants.utils import schema_context
        from Core.models import Nationality
        from EmpManagement.bulk_import import NAT_SYNONYMS
        from UserManagement.models import company as Company
        try:
            from Core.management.commands.load_master_data import COUNTRIES
        except Exception:
            COUNTRIES = []
        word_for = dict(NAT_SYNONYMS)
        for row in COUNTRIES:
            word_for[row[0].upper()] = row[6].upper()
            word_for[row[6].upper()] = row[6].upper()
        connection.set_schema_to_public()
        rows = list(Nationality.objects.all().order_by('id'))
        keep, moves = {}, {}
        for n in rows:
            name = ' '.join((n.N_name or '').split()).upper()
            if not name:
                continue
            target = word_for.get(name, name)
            if target in keep:
                if keep[target].pk != n.pk:   # v1.107.2: the proper row came after its country-name row – it was "merged
                    moves[n.pk] = (n.N_name, keep[target])   # into itself" and deleted while employees still used it
            else:
                if target != name:   # a country name row: is there already a proper row?
                    proper = next((x for x in rows if ' '.join((x.N_name or '').split()).upper() == target), None)
                    if proper is not None:
                        keep[target] = proper
                        if proper.pk != n.pk:
                            moves[n.pk] = (n.N_name, proper)
                        continue
                    if o['apply']:
                        n.N_name = target
                        n.save(update_fields=['N_name'])
                    self.stdout.write(f'rename {name!r} -> {target!r}')
                keep[target] = n
        for pk, (old, new) in moves.items():
            self.stdout.write(f'merge {old!r} (#{pk}) -> {new.N_name!r} (#{new.pk})')
        if not o['apply']:
            self.stdout.write(self.style.WARNING(f'Dry run: {len(moves)} row(s) to merge. Add --apply.'))
            return
        from django.db import transaction

        def here(schema):   # v1.107.2: companies kept in their own database are not in this one – skip them, don't stop
            with connection.cursor() as cur:
                cur.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = %s AND table_name = 'EmpManagement_emp_master'", [schema])
                return cur.fetchone() is not None
        connection.set_schema_to_public()
        skipped = [c.schema_name for c in Company.objects.exclude(schema_name='public') if not here(c.schema_name)]
        from django.apps import apps
        from django_tenants.utils import get_public_schema_name
        refs = [(f.model, f.column) for m in apps.get_models() for f in m._meta.concrete_fields
                if getattr(f, 'related_model', None) is Nationality and not f.model._meta.proxy]
        shared = {a.split('.')[-1] for a in __import__('django.conf', fromlist=['settings']).settings.SHARED_APPS}
        with transaction.atomic():   # all companies or none
            for c in Company.objects.exclude(schema_name='public').exclude(schema_name__in=skipped):
                with schema_context(c.schema_name):
                    for model, col in refs:   # every field that points at a nationality (employees, candidates, dependants …)
                        for pk, (_, new) in moves.items():
                            try:
                                with transaction.atomic():
                                    model.objects.filter(**{col: pk}).update(**{col: new.pk})
                            except Exception as e:   # noqa: BLE001 – a table this company does not have
                                self.stderr.write(f'{c.schema_name} {model.__name__}: {e}')
            connection.set_schema_to_public()
            with schema_context(get_public_schema_name()):
                for model, col in refs:
                    if model._meta.app_label in shared:
                        for pk, (_, new) in moves.items():
                            model.objects.filter(**{col: pk}).update(**{col: new.pk})
                # v1.107.2: deleted directly – Django's delete looked for linked employees in the shared schema and failed
                Nationality.objects.filter(pk__in=list(moves))._raw_delete(Nationality.objects.db)
        if skipped:
            self.stdout.write(f'Not in this database (own company database – run cloud_migrate / the command there): {", ".join(skipped)}')
        self.stdout.write(self.style.SUCCESS(f'{len(moves)} duplicate nationality row(s) merged.'))
