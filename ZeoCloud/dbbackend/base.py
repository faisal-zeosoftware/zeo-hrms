"""v1.24.0 – django_tenants backend that follows the company to its database.

set_tenant / set_schema only record which database is wanted; the switch happens when the next cursor is opened
(close, change NAME / HOST …, connect). With ZEO_CLOUD off, or while no company lives in an own database, it behaves
exactly like django_tenants.postgresql_backend.
"""
from django.conf import settings
from django.db.utils import ProgrammingError

from django_tenants.postgresql_backend.base import DatabaseWrapper as TenantWrapper

CONTROL = 'control'


class DatabaseWrapper(TenantWrapper):

    def __init__(self, settings_dict, *args, **kwargs):
        # own copy: Django gives every thread's connection the same dict, and the switch changes NAME / HOST …
        settings_dict = dict(settings_dict)
        self._zeo_db = CONTROL      # database the open connection points to
        self._zeo_want = CONTROL    # database the chosen company lives in
        self._zeo_pin = None        # dbrouting.pin(): this database for the public schema too (migrations, copies)
        super().__init__(settings_dict, *args, **kwargs)
        self._zeo_main = {k: self.settings_dict.get(k) for k in ('NAME', 'HOST', 'PORT', 'USER', 'PASSWORD')}

    # ------------------------------------------------------------ choosing
    def _zeo_target(self, schema_name):
        if self._zeo_pin:
            return self._zeo_pin
        if not getattr(settings, 'ZEO_CLOUD', False) or self.alias != 'default':
            return CONTROL
        if not schema_name or schema_name == 'public':
            return CONTROL
        from ZeoCloud import dbrouting
        return dbrouting.db_of_schema(schema_name) or CONTROL

    def set_tenant(self, tenant, include_public=True):
        want = self._zeo_target(getattr(tenant, 'schema_name', None))
        if want == CONTROL and self._zeo_db != CONTROL and self.connection is not None and self.in_atomic_block:
            want = self._zeo_db     # v1.27.0: see _zeo_switch – shared models still go to the main database (router)
        self._zeo_want = want
        return super().set_tenant(tenant, include_public)

    # set_schema and set_schema_to_public go through set_tenant (FakeTenant)

    # ------------------------------------------------------------ switching
    def _zeo_switch(self):
        want = self._zeo_want
        if want == self._zeo_db:
            return
        if self.connection is not None:
            if self.in_atomic_block and want == CONTROL and self._zeo_db != CONTROL:
                # v1.27.0: `schema_context('public')` inside a transaction of an own-database company (e.g. the
                # notification inbox written while a leave request is saved) – stay in this database: its public schema
                # holds the copy of the shared tables, and the router still sends shared models to the main database.
                # Before, the save failed with "TransactionManagementError".
                self._zeo_want = self._zeo_db
                return
            if self.in_atomic_block:
                raise ProgrammingError(f'Company data is in database "{want}" but a transaction is open on "{self._zeo_db}" '
                                       '– open the company outside the transaction.')
            self.close()
        if want == CONTROL:
            params = self._zeo_main
        else:
            from ZeoCloud import dbrouting
            params = dbrouting.params_of(want, self._zeo_main)
            if params is None:
                raise ProgrammingError(f'Database "{want}" is not registered.')
        self.settings_dict.update(params)
        self._zeo_db = want

    def ensure_connection(self):
        self._zeo_switch()
        return super().ensure_connection()

    def _cursor(self, name=None):
        self._zeo_switch()
        return super()._cursor(name)

    def savepoint_rollback(self, sid):
        # v1.106.16 (QA 10/16): with TENANT_LIMIT_SET_CALLS the company's `SET search_path` is sent once per connection, not before
        # every query (a quarter of a payroll run's time went into repeating it). PostgreSQL undoes a SET when the transaction or the
        # savepoint that sent it is rolled back: django_tenants forgets it on rollback(); here it is forgotten on a savepoint
        # rollback too, so the next query sends it again instead of running in the schema the database went back to.
        # cleared after the ROLLBACK TO SAVEPOINT: running it opens a cursor, which would send the SET again before the rollback undoes it
        try:
            return super().savepoint_rollback(sid)
        finally:
            self.search_path_set_schemas = None

    @property
    def zeo_database(self):
        """Where the next query goes: 'control' or an own database key."""
        return self._zeo_want
