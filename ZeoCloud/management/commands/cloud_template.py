"""v1.23.0 – the template company that new cloud companies are copied from (seconds instead of about 2 minutes).

    cloud_template            create it when it does not exist
    cloud_template --rebuild  drop and create it again
It is an ordinary company (schema zeo_template), so migrate_schemas keeps it up to date. Nobody is a user of it.
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Create the ZEO Cloud template company'

    def add_arguments(self, p):
        p.add_argument('--rebuild', action='store_true')

    def handle(self, *args, **o):
        from django.db import connection
        from UserManagement.models import company as Company
        from ZeoCloud.services import TEMPLATE, default_country
        connection.set_schema_to_public()
        old = Company.objects.filter(schema_name=TEMPLATE).first()
        if old is not None and not o['rebuild']:
            self.stdout.write('The template exists.')
            return
        if old is not None:
            old.users.clear() if hasattr(old, 'users') else None
            old.delete(force_drop=True)
        try:   # v1.106.11 made from the models of this version (fast_install's way: seconds) instead of every migration (an hour on a
            # 2-core server – the demo maker remakes the template after each update, and new companies waited for it)
            from .fast_install import Command as _Fast
            f = _Fast()
            f.stdout, f.stderr = self.stdout, self.stderr
            f.template(TEMPLATE)
            connection.set_schema_to_public()
            c = Company.objects.get(schema_name=TEMPLATE)
        except Exception:   # noqa: BLE001 – the migrations then, as before
            import logging
            logging.getLogger(__name__).exception('template from the models')
            connection.set_schema_to_public()
            from django.db import connection as _cn
            Company.objects.filter(schema_name=TEMPLATE).delete()
            with _cn.cursor() as cur:
                cur.execute(f'DROP SCHEMA IF EXISTS "{TEMPLATE}" CASCADE')
            c = Company(name='ZEO template (do not open)', schema_name=TEMPLATE, country=default_country(), industry_type='OTH')
            c.save()
        # nobody is a user of the template (the company signal may have added administrators)
        from UserManagement.models import CustomUser
        for u in CustomUser.objects.filter(tenants=c):
            u.tenants.remove(c)
        # v1.106.9 the template is marked with this version, as the demo maker marks the one it makes: without the mark the first
        # demo-data job after "cloud_template" made the whole template again (about an hour on a 2-core server) and, while it did,
        # every new company was made without it (the migrations instead of a copy)
        try:
            from DataTools.demo_jobs import _set_template_version
            _set_template_version()
        except Exception:   # noqa: BLE001
            pass
        self.stdout.write(self.style.SUCCESS('Template company ready.'))
