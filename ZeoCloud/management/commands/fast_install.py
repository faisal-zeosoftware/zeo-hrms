"""v1.106.9 – first installation of an EMPTY database in minutes instead of more than an hour.

    python manage.py fast_install            public schema + the company template (zeo_template), then run setup_zeo
    python manage.py fast_install --check    only say whether the database can be installed this way

`migrate_schemas --shared` on an empty database replays every migration since 1.0 (more than 450): Django rebuilds its picture of
all models before each one, which took over an hour on a small server, and the first company another hour. This command makes the
same tables straight from the models of this version, records every migration as applied, and runs the data steps of the
migrations (rights, seeds, numbering …) in order, for the public schema and for the company template. New companies are then
copied from the template (seconds). Afterwards everything is as after the migrations: later updates use migrate_schemas as before.

It refuses a database that has any ZEO table already – an existing installation is always updated with migrate_schemas.
Every step runs in its own transaction, so it needs no change of max_locks_per_transaction.
"""
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, router, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.db.migrations.operations.special import RunPython, RunSQL


class _Fetched:
    """the app registry given to a data step: records the models it takes with apps.get_model(). In migrate those are the
    historical models, which write no change log (Chatter); models the step imports itself are the real ones and do. The rows
    the step wrote for the fetched models are removed afterwards, so the change log is the same as after the migrations."""
    def __init__(self, apps):
        self._apps, self.keys = apps, set()

    def get_model(self, *a, **k):
        m = self._apps.get_model(*a, **k)
        self.keys.add(f'{m._meta.app_label}.{m._meta.model_name}')
        return m

    def __getattr__(self, name):
        return getattr(self._apps, name)


def _last_log():
    try:
        from Chatter.models import RecordLog
        if connection.schema_name == 'public':
            return None
        return RecordLog.objects.order_by('-pk').values_list('pk', flat=True).first() or 0
    except Exception:   # noqa: BLE001
        return None


def _drop_logs(since, keys):
    if since is None or not keys:
        return
    from Chatter.models import RecordLog
    RecordLog.objects.filter(pk__gt=since, model__in=keys).delete()


def _tables_in(schema):
    """v1.106.13 tables only – not views and not what an extension made: a database prepared with an extension (pg_stat_statements,
    pg_trgm …) was taken as "not empty" because of the extension's views"""
    with connection.cursor() as cur:
        cur.execute("""SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
                         AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                                         AND d.deptype = 'e')""", [schema])
        return cur.fetchone()[0]


class Command(BaseCommand):
    help = 'First installation of an empty database without replaying every migration'

    def add_arguments(self, p):
        p.add_argument('--check', action='store_true', help='only check the database')

    def handle(self, *args, **o):
        from django_tenants.utils import get_public_schema_name
        from ZeoCloud.services import TEMPLATE
        pub = get_public_schema_name()
        connection.set_schema_to_public()
        n = _tables_in(pub)
        if n:
            raise CommandError(f'The database has {n} tables already – fast_install is only for an empty database. '
                               f'Update an existing installation with: python manage.py migrate_schemas')
        if o['check']:
            self.stdout.write(self.style.SUCCESS('The database is empty – fast_install can install it.'))
            self.lock_advice(None)
            return
        t0 = time.time()
        self.stdout.write('Public schema …')
        self.build(pub)
        self.stdout.write(f'  ready in {time.time() - t0:.0f} s')
        t1 = time.time()
        self.stdout.write('Company template …')
        self.template(TEMPLATE)
        self.stdout.write(f'  ready in {time.time() - t1:.0f} s')   # (template() marks it with this version – 1.106.10 hotfix)
        self.stdout.write(self.style.SUCCESS(f'Installed in {time.time() - t0:.0f} s. Next: python manage.py setup_zeo … (INSTALL.md)'))
        self.lock_advice(TEMPLATE)

    def lock_advice(self, template):
        """v1.106.11 (four teams fixed this the same way – this one kept in 1.106.12) setup_zeo copies the template in one transaction: with PostgreSQL's default max_locks_per_transaction (64) the copy
        failed with "out of shared memory" and setup_zeo quietly fell back to every migration (an hour or more). Say it here, before."""
        try:
            from ZeoApps.job_progress import lock_room, locks_needed, schema_info, LOCK_ROOM_FACTOR
            per, room, slots = lock_room()
            need = locks_needed(schema_info(template)) if template else 23000   # the template of this version: about 5,400 relations
            if need > room * LOCK_ROOM_FACTOR:
                advice = 1024
                while advice * slots < need:
                    advice *= 2
                self.stdout.write(self.style.WARNING(
                    f'PostgreSQL max_locks_per_transaction is {per}: too small to copy the company template (about {need:,} locks). '
                    f'Set max_locks_per_transaction = {advice} in postgresql.conf and restart PostgreSQL before setup_zeo – '
                    f'otherwise each new company is made with every migration (an hour or more) instead of seconds.'))
            else:
                self.stdout.write(f'PostgreSQL max_locks_per_transaction {per}: enough to copy the company template.')
        except Exception:   # noqa: BLE001
            pass

    # ------------------------------------------------------------------ one schema
    def build(self, schema):
        from django.apps import apps
        connection.set_schema(schema) if schema != 'public' else connection.set_schema_to_public()
        models = [m for m in apps.get_models(include_auto_created=False)
                  if m._meta.managed and not m._meta.proxy and not m._meta.swapped and router.allow_migrate_model(connection.alias, m)]
        # every table in autocommit (no single transaction holding a lock per table); the foreign keys and indexes
        # are added at the end of the editor, when every table exists
        with connection.schema_editor(atomic=False) as ed:
            for m in models:
                ed.create_model(m)
        # the link tables Django makes for a many-to-many field get the id of the app's default here, but migrations give them the
        # project's DEFAULT_AUTO_FIELD (BigAutoField): the same column type as after migrate_schemas
        from django.conf import settings
        from django.db import models as M
        if str(getattr(settings, 'DEFAULT_AUTO_FIELD', '')).endswith('BigAutoField'):
            with connection.cursor() as cur:
                for m in models:
                    for f in m._meta.local_many_to_many:
                        th = f.remote_field.through
                        if th._meta.auto_created and type(th._meta.pk) is M.AutoField:
                            cur.execute(f'ALTER TABLE "{th._meta.db_table}" ALTER COLUMN "{th._meta.pk.column}" TYPE bigint')
                            cur.execute(f"ALTER SEQUENCE IF EXISTS \"{th._meta.db_table}_{th._meta.pk.column}_seq\" AS bigint")
        loader = MigrationLoader(connection)
        rec = MigrationRecorder(connection)
        rec.ensure_schema()
        plan = []
        for leaf in loader.graph.leaf_nodes():
            for key in loader.graph.forwards_plan(leaf):
                if key not in plan:
                    plan.append(key)
        done = set(rec.applied_migrations())
        steps = 0
        self.skipped = []
        for app_label, name in plan:
            mig = loader.graph.nodes[(app_label, name)]
            if (app_label, name) not in done:
                for op in mig.operations:
                    if isinstance(op, (RunPython, RunSQL)) and router.allow_migrate(connection.alias, app_label, **(op.hints or {})):
                        self.data_step(op, app_label, name, loader)
                        steps += 1
                rec.record_applied(app_label, name)
        # as at the end of migrate: content types, permissions and what the apps do after a migration
        from django.apps import apps as global_apps
        from django.core.management.sql import emit_post_migrate_signal
        emit_post_migrate_signal(0, False, connection.alias, apps=global_apps, plan=[])
        self.stdout.write(f'  {len(models)} tables, {len(plan)} migrations recorded, {steps - len(self.skipped)} data steps run'
                          + (f', {len(self.skipped)} with nothing to change: ' + ', '.join(self.skipped) if self.skipped else ''))

    def data_step(self, op, app_label, name, loader=None):
        """the data step of a migration: with the models of this version; if it names a field that later changed, with the models as
        they were at that migration; a step that still fails while every table of its app is empty had nothing to change (a step
        that converts existing rows) and is skipped – any other failure stops the installation"""
        from django.apps import apps
        errs = []
        for which in ('now', 'then'):
            try:
                use = _Fetched(apps) if which == 'now' else loader.project_state((app_label, name), at_end=False).apps
                with transaction.atomic():
                    if isinstance(op, RunPython):
                        since = _last_log() if which == 'now' else None
                        with connection.schema_editor(atomic=False) as ed:
                            op.code(use, ed)
                        if which == 'now':
                            _drop_logs(since, use.keys)
                    else:
                        sql = op.sql if isinstance(op.sql, (list, tuple)) else [op.sql]
                        with connection.cursor() as cur:
                            for s in sql:
                                if isinstance(s, (list, tuple)):
                                    cur.execute(s[0], s[1] if len(s) > 1 else None)
                                elif s:
                                    cur.execute(s)
                return 'run'
            except Exception as e:   # noqa: BLE001
                errs.append(f'{type(e).__name__}: {e}')
                if not isinstance(op, RunPython):
                    break
        if self.app_empty(app_label):
            self.skipped.append(f'{app_label}.{name}')
            return 'skipped'
        raise CommandError(f'The data step of {app_label}.{name} failed ({errs[-1]}). Drop the database, create it empty and install '
                           f'with migrate_schemas --shared instead (INSTALL.md).')

    def app_empty(self, app_label):
        from django.apps import apps
        try:
            ms = [m for m in apps.get_app_config(app_label).get_models() if m._meta.managed and not m._meta.proxy
                  and router.allow_migrate_model(connection.alias, m)]
        except LookupError:
            return True
        return all(not m.objects.exists() for m in ms)

    # ------------------------------------------------------------------ the template company
    def template(self, schema):
        """as cloud_template: the company row first (its post_save handlers run, and the data steps of the migrations see a company
        made now – e.g. ZeoApps 0002 then leaves the shared groups alone), then its tables, then post_schema_sync (default branch,
        leave types, calendars, salary components, e-mail templates …) exactly as django-tenants sends it after create_schema"""
        from django_tenants.models import TenantMixin
        from django_tenants.signals import post_schema_sync
        from UserManagement.models import company as Company, CustomUser
        from ZeoCloud.services import default_country
        connection.set_schema_to_public()
        c = Company(name='ZEO template (do not open)', schema_name=schema, country=default_country(), industry_type='OTH')
        c.auto_create_schema = False   # its tables are made below, without the migrations
        c.save()
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        self.build(schema)
        connection.set_schema_to_public()
        post_schema_sync.send(sender=TenantMixin, tenant=c.serializable_fields())
        connection.set_schema_to_public()
        for u in CustomUser.objects.filter(tenants=c):   # nobody is a user of the template (as cloud_template)
            u.tenants.remove(c)
        # v1.106.10 hotfix: the template is marked with this version, as cloud_template marks it: without the mark the first demo / sample
        # data job found a template "of an unknown version" and made it again with every migration (more than an hour)
        try:
            from DataTools.demo_jobs import _set_template_version
            _set_template_version()
        except Exception:   # noqa: BLE001
            pass
