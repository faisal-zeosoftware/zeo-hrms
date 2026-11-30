"""v1.92.1 – a database that ran the other team's 1.81 – 1.83.4.2 migrations moves onto the ZEO Books migration chain (once, before migrate_schemas).

Their Accounting, Sales, Purchase, Manufacturing and Masters migrations have other names and numbers than ours, so `migrate_schemas` stops on such a
database ("table already exists" / "inconsistent history"). For every company (and the public schema) this command:

  1. finds the migrations recorded for ZeoMasters, ZeoLedger, ZeoSales, ZeoPurchase and ZeoMfg that are not ZEO Books migrations (theirs) –
     when there are any, the five apps are brought over together (their tables point at each other) and their records are removed;
  2. makes the tables those five apps need that can be made now (missing tables and columns, with their defaults);
  3. goes through the ZEO Books migrations in their order: the other apps' are applied as usual, the five apps' are recorded as done;
  4. makes what is still missing of the five apps (it pointed at tables of step 3); a column only the other version has stays, but no longer
     needs a value (so ZEO Books can save rows); a column of the same name but another type keeps its data as <name>_other and ours is made;
     nothing is dropped – no data is lost;
  5. runs our data steps that the new tables need (salespeople from the sellers, the line order, the UAE payment terms, the saved addresses, the
     Arabic account names, the currencies) – each only when it applies, so it never doubles anything.

Then run `migrate_schemas` as usual (nothing should be left). --dry-run lists what would change and changes nothing. A company already on the
ZEO Books chain is left alone.

    python manage.py adopt_zeo_migrations --dry-run
    python manage.py adopt_zeo_migrations [--schema <company schema>]
"""
import importlib

from django.apps import apps as django_apps
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django_tenants.utils import get_tenant_model, schema_context

APPS = ('ZeoMasters', 'ZeoLedger', 'ZeoSales', 'ZeoPurchase', 'ZeoMfg')
KNOWN_OLD = (('ZeoLedger', '0010_v1_100_0_gst_split'), ('ZeoPurchase', '0010_v1_94_0_job_costing'), ('ZeoInventory', '0019_v1_94_0_job_costing'))


def _tables():
    with connection.cursor() as c:
        return set(connection.introspection.table_names(c))


def _columns(table):
    with connection.cursor() as c:
        return {d.name for d in connection.introspection.get_table_description(c, table)}


def _not_null_extra(table, keep):
    """their columns ZEO Books does not have: NOT NULL without a default"""
    with connection.cursor() as c:
        c.execute("""select column_name from information_schema.columns where table_schema = current_schema() and table_name = %s
                     and is_nullable = 'NO' and column_default is null""", [table])
        return [r[0] for r in c.fetchall() if r[0] not in keep]


def _base(t):
    t = (t or '').lower().split('(')[0].strip()
    return {'varchar': 'character varying', 'serial': 'integer', 'bigserial': 'bigint'}.get(t, t)


def _types(table):
    with connection.cursor() as c:
        c.execute('select column_name, data_type from information_schema.columns where table_schema = current_schema() and table_name = %s', [table])
        return dict(c.fetchall())


def _targets_ok(f, have):
    rel = getattr(f, 'remote_field', None)
    if rel is None or not getattr(f, 'db_constraint', True) or f.many_to_many:
        return True
    return rel.model._meta.db_table in have


def plan(have, only_ready):
    """what the five apps still miss: (models to create, (model, field) to add, (table, column) to relax, (table, column) to rename –
    a column of the same name but another type in the other version keeps its data under <name>_other and ours is made)"""
    tables, cols, relax, rename = [], [], [], []
    for a in APPS:
        for m in django_apps.get_app_config(a).get_models():
            if m._meta.proxy or not m._meta.managed:
                continue
            t = m._meta.db_table
            if t not in have:
                if not only_ready or all(_targets_ok(f, have | {t}) for f in m._meta.local_fields):
                    tables.append(m)
                continue
            got = _columns(t)
            kinds = _types(t)
            for f in m._meta.local_fields:
                if f.column and f.column in got and f.db_type(connection) and _base(f.db_type(connection)) != kinds.get(f.column) and not f.is_relation:
                    rename.append((t, f.column))
                    got = got - {f.column}
                if f.column and f.column not in got and (not only_ready or _targets_ok(f, have)):
                    cols.append((m, f))
            keep = {f.column for f in m._meta.local_fields if f.column}
            relax += [(t, c) for c in _not_null_extra(t, keep)]
        for m in django_apps.get_app_config(a).get_models():
            for f in m._meta.local_many_to_many:
                th = f.remote_field.through
                if th._meta.auto_created and th._meta.db_table not in have and m._meta.db_table in have:
                    tables.append(th)
    return tables, cols, relax, rename


class Command(BaseCommand):
    help = "Move a database that ran the other team's 1.81 – 1.83.4.2 migrations onto the ZEO Books migration chain (then run migrate_schemas)."

    def add_arguments(self, parser):
        parser.add_argument('--schema', help='one schema (default: the public schema and every company)')
        parser.add_argument('--dry-run', action='store_true', help='list what would change; change nothing')

    def handle(self, *args, **o):
        T = get_tenant_model()
        schemas = [o['schema']] if o.get('schema') else ['public'] + list(T.objects.exclude(schema_name='public').values_list('schema_name', flat=True))
        loader = MigrationLoader(None, ignore_no_migrations=True)
        ours = {a: {n for (al, n) in loader.disk_migrations if al == a} for a in APPS}
        for a_, n_ in KNOWN_OLD:   # v1.101.0 the other team's 1.99.0 / 1.100.0 names of steps that 1.101.0 has under another number – not the other version
            ours.setdefault(a_, set()).add(n_)
        total, failed = 0, 0
        for s in schemas:
            with schema_context(s):
                try:
                    total += self.one(s, ours, o.get('dry_run'))
                except Exception as e:   # noqa: BLE001 – one company never stops the others; its own changes are undone
                    failed += 1
                    self.stderr.write(f'{s}: NOT moved (nothing changed there) – {type(e).__name__}: {e}')
        self.stdout.write(f'Done: {total} schema(s) moved onto the ZEO Books migrations' + (f'; {failed} NOT moved – see above' if failed else '') +
                          '. Now run migrate_schemas.')

    def make(self, tables, cols, relax, rename=()):
        with connection.cursor() as c:
            for t, col in rename:
                c.execute(f'ALTER TABLE "{t}" RENAME COLUMN "{col}" TO "{col}_other"')
                c.execute(f'ALTER TABLE "{t}" ALTER COLUMN "{col}_other" DROP NOT NULL')
        with connection.schema_editor() as ed:
            for m in tables:
                ed.create_model(m)
            for m, f in cols:
                ed.add_field(m, f)
        with connection.cursor() as c:
            for t, col in relax:
                c.execute(f'ALTER TABLE "{t}" ALTER COLUMN "{col}" DROP NOT NULL')

    def one(self, schema, ours, dry):
        if 'django_migrations' not in _tables():
            return 0
        R = MigrationRecorder.Migration
        foreign = {a: sorted(set(R.objects.filter(app=a).values_list('name', flat=True)) - ours[a]) for a in APPS}
        if not any(foreign.values()):
            self.stdout.write(f'{schema}: on the ZEO Books chain – nothing to do')
            return 0
        self.stdout.write(f'{schema}: their migrations ' + '; '.join(f'{a} {", ".join(v)}' for a, v in foreign.items() if v))
        if dry:
            t1, c1, r1, n1 = plan(_tables(), only_ready=False)
            for t, col in n1:
                self.stdout.write(f'  ~ {t}.{col}: another type in the other version – kept as {col}_other, ours made')
            for m in t1:
                self.stdout.write(f'  + table {m._meta.db_table}')
            for m, f in c1:
                self.stdout.write(f'  + column {m._meta.db_table}.{f.column}')
            for t, col in r1:
                self.stdout.write(f'  ~ {t}.{col}: no longer required (a column only the other version has)')
            self.stdout.write('  (dry run – nothing changed)')
            return 0
        made, added = set(), set()
        with transaction.atomic():
            for a, names in foreign.items():
                if names:
                    R.objects.filter(app=a, name__in=names).delete()
            pub = schema == 'public'   # the five apps have no tables there – only the records move (the router skips their steps)
            t1, c1, _r, n1 = ([], [], [], []) if pub else plan(_tables(), only_ready=True)   # 2. what can be made now
            self.make(t1, c1, [], n1)
            made |= {m._meta.db_table for m in t1}
            added |= {(m._meta.db_table, f.column) for m, f in c1}
            ex = MigrationExecutor(connection)   # 3. our order: the other apps applied, the five recorded
            targets = ex.loader.graph.leaf_nodes()
            n_real = n_fake = 0
            for (mig, _back) in ex.migration_plan(targets):
                key = (mig.app_label, mig.name)
                one = MigrationExecutor(connection)
                if mig.app_label in APPS:
                    one.recorder.record_applied(*key)
                    n_fake += 1
                else:
                    one.migrate([key])
                    n_real += 1
            t2, c2, r2, n2 = ([], [], [], []) if pub else plan(_tables(), only_ready=False)   # 4. the rest, and their own columns made optional
            self.make(t2, c2, r2, n2)
            made |= {m._meta.db_table for m in t2}
            added |= {(m._meta.db_table, f.column) for m, f in c2}
            if not pub:
                self.data_steps(made, added)   # 5.
        left = {a: sorted(set(R.objects.filter(app=a).values_list('name', flat=True)) - ours[a]) for a in APPS}   # checked after the commit
        if any(left.values()):
            raise RuntimeError('the move did not stay – ' + '; '.join(f'{a} {", ".join(v)}' for a, v in left.items() if v))
        self.stdout.write(f'  moved: {len(made)} table(s) and {len(added)} column(s) made, {len(r2)} column(s) made optional, {len(n1) + len(n2)} of another type kept as <name>_other; '
                          f'{n_real} migration(s) of the other apps applied, {n_fake} of the five recorded')
        return 1

    def data_steps(self, made_tables, added):
        """our data migrations, only where they apply (each is safe to run once more)"""
        from django.apps import apps as A

        def run(mod, fn):
            getattr(importlib.import_module(mod), fn)(A, None)
        if 'ZeoSales_salesperson' in made_tables:
            run('ZeoSales.migrations.0006_v1_89_0_commission', 'to_salespeople')
        for line, mod in (('ZeoSales_orderline', 'ZeoSales.migrations.0005_doc_rows'), ('ZeoLedger_documentline', 'ZeoLedger.migrations.0006_doc_rows'),
                          ('ZeoPurchase_orderline', 'ZeoPurchase.migrations.0003_doc_rows')):
            if (line, 'sequence') in added:
                run(mod, 'places')
        if 'ZeoMasters_paymentterm' in {t for t in _tables()}:
            run('ZeoMasters.migrations.0010_v1_89_0_payment_terms', 'seed_terms')
        if 'ZeoMasters_partneraddress' in made_tables:
            run('ZeoMasters.migrations.0012_v1_89_0_addresses', 'convert')
        run('ZeoLedger.migrations.0009_v1_91_0_erp', 'arabic_names')
        run('ZeoLedger.migrations.0009_v1_91_0_erp', 'currencies')
