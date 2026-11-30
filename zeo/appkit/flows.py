"""v1.105.3 – guided status workflows for the registers whose status could only be typed in the form (or not changed at all).

    steps(app, 'repair', [
        step('check', 'Start checking', 'checking', ('received',), ROLES),
        step('ready', 'Ready for collection', 'ready', ('checking', 'waiting'), ROLES, fields=(('charge', 'Charge', 'decimal', False),)),
    ])

Each step is a workflow action: offered only in its "from" states and to its roles (empty: the register's managers); it moves the status, fills the fields it asks
for (a field of the record with the same name), stamps a date / time field when given, writes the history line and can run a check
before and a function after. `steps(..., lock=True)` takes the status out of the form: it moves only by the workflow from then on.
"""
from django.utils import timezone

from .engine import Act, AppError


def _value(f, name, kind):
    if kind == 'date':
        return f.dt(name)
    if kind == 'datetime':
        return f.dtm(name)
    if kind in ('decimal', 'number', 'int'):
        return f.n(name)
    if kind == 'bool':
        return f.b(name)
    return f.s(name)


def step(name, label, to, frm, roles=(), *, fields=(), stamp=None, style='', check=None, after=None, note='', confirm=''):
    """one workflow action: frm = the states it starts from, to = the state it gives"""
    return {'name': name, 'label': label, 'to': to, 'frm': tuple(frm), 'roles': tuple(roles), 'fields': tuple(fields), 'stamp': stamp,
            'style': style, 'check': check, 'after': after, 'note': note, 'confirm': confirm}


def steps(app, kind, defs, lock=True):
    reg = app.regs[kind]
    have = {a.name for a in reg.actions}
    for sd in defs:
        if sd['name'] in have:
            continue
        reg.actions.append(_act(app, kind, sd))
    if lock and 'status' in (reg.form or ()):
        reg.form = tuple(x for x in reg.form if x != 'status')
        if 'status' not in (reg.cols or ()):
            reg.info = tuple(reg.info or ()) + ('status',)
    return reg


def _act(app, kind, sd):
    model = app.regs[kind].model
    roles = sd['roles'] or tuple(app.regs[kind].manage or ())
    names = {f.name for f in model._meta.concrete_fields}

    def run(o, request, f):
        if o.status not in sd['frm']:
            raise AppError(f'{getattr(o, "number", "") or o} is {o.get_status_display().lower()} – "{sd["label"]}" is not possible now.')
        if sd['check']:
            sd['check'](o, request, f)
        upd = ['status']
        for fname, flabel, ftype, req in sd['fields']:
            v = _value(f, fname, ftype)
            if req and v in (None, ''):
                raise AppError(f'Enter {flabel[:1].lower() + flabel[1:]}.', fname)
            if fname in names and v not in (None, ''):
                setattr(o, fname, v)
                upd.append(fname)
        if sd['stamp'] and sd['stamp'] in names and not getattr(o, sd['stamp'], None):
            fld = model._meta.get_field(sd['stamp'])
            setattr(o, sd['stamp'], timezone.now() if fld.get_internal_type() == 'DateTimeField' else timezone.localdate())
            upd.append(sd['stamp'])
        old = o.get_status_display()
        o.status = sd['to']
        o.save(update_fields=list(dict.fromkeys(upd)))
        extra = ' – '.join(str(_value(f, x[0], x[2])) for x in sd['fields'] if x[2] in ('text', 'textarea') and _value(f, x[0], x[2]))
        app.event(kind, o.pk, f'{old} → {o.get_status_display()}' + (f' – {extra}' if extra else ''), request.user)
        out = sd['after'](o, request, f) if sd['after'] else None
        return out if out is not None else o

    return Act(sd['name'], sd['label'], run, lambda o, r: o.status in sd['frm'] and app.any(r, *roles), fields=sd['fields'], style=sd['style'],
               confirm=sd['confirm'])
