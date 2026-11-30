"""v1.101.0 – migration steps that tolerate a database where the column is already there.

The other team's 1.99.0 / 1.100.0 added the same Job Costing and GST columns under other migration numbers (ZeoInventory 0019, ZeoPurchase 0010,
ZeoLedger 0010). In 1.101.0 these steps come after ours (ZeoInventory 0021, ZeoPurchase 0013, ZeoLedger 0013); on a server that ran their
version the column exists already, so the step only records itself."""
from django.db import migrations


class AddFieldIfMissing(migrations.AddField):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        model = to_state.apps.get_model(app_label, self.model_name)
        conn = schema_editor.connection
        if not self.allow_migrate_model(conn.alias, model):   # e.g. the public schema of a company app: nothing there (as AddField)
            return
        table = model._meta.db_table
        column = model._meta.get_field(self.name).column
        with conn.cursor() as c:
            if table in conn.introspection.table_names(c):
                cols = {d.name for d in conn.introspection.get_table_description(c, table)}
                if column in cols:
                    return
        super().database_forwards(app_label, schema_editor, from_state, to_state)
