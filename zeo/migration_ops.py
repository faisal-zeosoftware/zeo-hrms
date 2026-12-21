"""v1.107.10 (QA 10/16 repeat) – faster migrations of many field changes on a server with many companies.

Each `migrations.AlterField` changes Django's model state on its own: it looks through every model (about 1,300 in ZEO) for
references to the field and reloads the model and the models around it. In the "money with 3 decimals" migrations of 1.107.2
(148 field changes) that took 4–5 minutes for every company, so updating a server with 37 companies from 1.107.1 took about
4 hours, and a ZEO Cloud server with 300 companies more than a day.

`AlterFieldsState(ops)` applies the same field changes to the state at once and reloads each model once. It is for fields that are
not relations (numbers, text, choices) and changes the state only: the database change goes in a `RunSQL` beside it, in one
`SeparateDatabaseAndState`, one ALTER TABLE per table:

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunSQL(sql=[...], reverse_sql=[...])],
            state_operations=[AlterFieldsState([migrations.AlterField(...), ...])],
        ),
    ]

The SQL is what `manage.py tenant_command sqlmigrate <app> <migration> --schema=<company>` prints for the AlterFields (grouped per
table). The state and the database end exactly as with the AlterFields one by one.
"""
from django.db.migrations.operations.base import Operation
from django.db.models import NOT_PROVIDED


class AlterFieldsState(Operation):
    reduces_to_sql = False
    reversible = True

    def __init__(self, operations):
        self.operations = list(operations)
        for op in self.operations:
            if op.field.is_relation:
                raise ValueError(f'AlterFieldsState is for fields that are not relations: {op.model_name}.{op.name}')

    def deconstruct(self):
        return self.__class__.__name__, [self.operations], {}

    def state_forwards(self, app_label, state):
        touched = []
        for op in self.operations:
            field = op.field
            if not op.preserve_default:
                field = field.clone()
                field.default = NOT_PROVIDED
            key = (app_label, op.model_name_lower)
            state.models[key].fields[op.name] = field
            if key not in touched:
                touched.append(key)
        if 'apps' in state.__dict__:     # the models are rendered: reload them together (related models once, not per model)
            state.reload_models(touched, delay=True)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        pass

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        pass

    def describe(self):
        return f'Alter {len(self.operations)} fields (state only, at once)'

    @property
    def migration_name_fragment(self):
        return 'alter_fields'
