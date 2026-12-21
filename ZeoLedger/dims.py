"""v1.83.1 (#149) dimensions of the ledger and (#148) reporting hierarchies.

A ledger line keeps the natural account (6100 Salaries) and up to six dimensions (branch, department, cost centre, project …): ~200–400
accounts instead of thousands of combined codes. Each dimension type sits in a slot (EntryLine.d1 … d6) so the reports group by a column.

* Values come from another ZEO list (branches, HR departments, employees, projects, assets, cost centres – kept in step automatically)
  or are the type's own list. A value with values under it is a level total (Branch → Region, Department → Division): a line takes
  the values at the bottom, the reports add them up level by level.
* Per account and dimension: required / optional / blocked, and a default value.
* Cross-validation rules (DimCheck) are checked when a line is posted.
* The account can be shown with its dimensions in segments: 6100-DXB-SAL (Settings: segment display).
* A hierarchy is a reporting tree over the same accounts (IFRS, management, Arabic …); its bottom lines name accounts by codes and
  ranges. The unmapped-account check lists accounts in no line and accounts in two lines."""
from collections import defaultdict
from decimal import Decimal

from django.db import connection

SLOTS = ('d1', 'd2', 'd3', 'd4', 'd5', 'd6')
D0 = Decimal(0)


class DimError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def _m(name):
    from django.apps import apps
    return apps.get_model('ZeoLedger', name)


# ------------------------------------------------------------------ types and values
_CACHE = {}


def types(active=True):
    """the dimension types by slot (a short cache per company and request: 2 seconds)"""
    import time
    key = (connection.schema_name, active)
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < 2:
        return hit[1]
    qs = _m('DimensionType').objects.all()
    if active:
        qs = qs.filter(is_active=True)
    out = list(qs.order_by('slot'))
    _CACHE[key] = (time.monotonic(), out)
    return out


def forget():
    _CACHE.clear()


def type_of(code):
    return next((t for t in types(False) if t.code == code), None)


SOURCE_LISTS = {
    # source: (app label, model, code of a row, name of a row)
    'branch': ('OrganisationManager', 'brnch_mstr', lambda r: r.branch_code, lambda r: r.branch_name),
    'department': ('OrganisationManager', 'dept_master', lambda r: r.dept_code or f'DEP{r.pk}', lambda r: r.dept_name),
    'employee': ('EmpManagement', 'emp_master', lambda r: r.emp_code, lambda r: ' '.join(x for x in (r.emp_first_name, getattr(r, 'emp_last_name', '')) if x) or r.emp_code),
    'project': ('ProjectManagement', 'Project', lambda r: f'P{r.pk}', lambda r: r.title),
    'asset': ('ZeoAssets', 'AssetCard', lambda r: r.code or f'A{r.pk}', lambda r: str(r)),
    'cost_centre': ('ZeoLedger', 'CostCentre', lambda r: r.code, lambda r: r.name),
    'garage_job': ('ZeoGarage', 'Job', lambda r: r.number or f'JC{r.pk}', lambda r: f'{r.number} {r.vehicle.plate}'),   # v1.105.2
}


def source_model(t):
    from django.apps import apps
    x = SOURCE_LISTS.get(t.source)
    if not x:
        return None
    try:
        return apps.get_model(x[0], x[1])
    except LookupError:
        return None


def sync(t):
    """the values of a dimension fed by another list: new rows added, names kept up to date; nothing deleted (old lines keep their values)"""
    M = source_model(t)
    if M is None:
        return 0
    _, _, code_of, name_of = SOURCE_LISTS[t.source]
    DV = _m('DimensionValue')
    have = {v.source_id: v for v in DV.objects.filter(type=t, source_id__isnull=False)}
    codes = set(DV.objects.filter(type=t).values_list('code', flat=True))
    n = 0
    for r in M.objects.all():
        code, name = str(code_of(r))[:20], str(name_of(r) or '')[:120]
        v = have.get(r.pk)
        if v is None:
            c, i = code, 1
            while c in codes:
                i += 1
                c = f'{code[:17]}-{i}'
            DV.objects.create(type=t, code=c, name=name or c, source_id=r.pk)
            codes.add(c)
            n += 1
        elif v.name != name and name:
            v.name = name
            v.save(update_fields=['name'])
    return n


def sync_all():
    return sum(sync(t) for t in types() if t.source != 'own')


def value_for_source(t, source_id):
    """the value of a fed dimension for a record of its list (synced when new)"""
    if source_id in (None, ''):
        return None
    DV = _m('DimensionValue')
    v = DV.objects.filter(type=t, source_id=source_id).first()
    if v is None:
        sync(t)
        v = DV.objects.filter(type=t, source_id=source_id).first()
    return v


def find_value(t, code):
    if code in (None, ''):
        return None
    return _m('DimensionValue').objects.filter(type=t, code=str(code).strip()).first()


def is_level(v):
    return v.children.exists()


def ancestors(v):
    """the value and the values above it: [leaf, parent, grandparent …]"""
    out, seen = [], set()
    while v is not None and v.pk not in seen:
        out.append(v)
        seen.add(v.pk)
        v = v.parent
    return out


def at_level(v, level):
    """the value at a level (1 = the value itself, 2 = what it rolls up to …); None when the tree is not that deep"""
    chain = ancestors(v) if v else []
    return chain[level - 1] if 0 < level <= len(chain) else None


def codes_of(values):
    """the codes of a rule's value list – table rows {code} or plain codes"""
    return [str(c.get('code') if isinstance(c, dict) else c).strip() for c in (values or []) if str(c.get('code') if isinstance(c, dict) else c).strip()]


def under(v, codes, t):
    """is v one of the codes, or under one of them"""
    names = set(codes_of(codes))
    return bool(v) and any(a.code in names for a in ancestors(v))


def level_names(t):
    """the names of the levels from the bottom (the screen keeps them as a table of {name}; plain names are read too)"""
    lv = [str(x.get('name') if isinstance(x, dict) else x).strip() for x in (t.levels or [])]
    return [x for x in lv if x] or [t.name]


# ------------------------------------------------------------------ resolving a line
def _source_of_line(t, ln):
    """a fed dimension filled from what the line already has: its branch, its cost centre"""
    if t.source == 'branch' and getattr(ln, 'branch_id', None):
        return value_for_source(t, ln.branch_id)
    if t.source == 'cost_centre' and getattr(ln, 'cost_centre_id', None):
        return value_for_source(t, ln.cost_centre_id)
    return None


def resolve(ln, *, strict=True):
    """fill the slots of an entry line from its dims {type code: value code}, its branch / cost centre and the account defaults;
    check required / blocked and the cross-validation rules. Returns the list of problems (empty: fine). The line is not saved."""
    tps = types()
    if not tps:
        return []
    problems = []
    chosen = dict(ln.dims or {}) if isinstance(ln.dims, dict) else {}
    rules = {r.type_id: r for r in ln.account.dim_rules.select_related('default').all()} if ln.account_id else {}
    vals = {}
    for s in SLOTS:
        setattr(ln, s, None)
    for t in tps:
        v = None
        code = chosen.get(t.code)
        if code not in (None, ''):
            v = find_value(t, code)
            if v is None:
                problems.append(f'{t.name}: "{code}" is not a value of this dimension.')
            elif is_level(v):
                problems.append(f'{t.name}: {v} is a level total – choose a value under it.')
                v = None
            elif not v.is_active:
                problems.append(f'{t.name}: {v} is not active.')
        if v is None and code in (None, ''):
            v = _source_of_line(t, ln)
        r = rules.get(t.pk)
        if v is None and r and r.default_id and r.rule != 'blocked':
            v = r.default
        if r and r.rule == 'required' and v is None:
            problems.append(f'{ln.account}: {t.name} is required on this account.')
        if r and r.rule == 'blocked' and v is not None:
            if code in (None, ''):
                v = None      # filled from the line's branch / cost centre only: left out, not an error
            else:
                problems.append(f'{ln.account}: {t.name} is not used on this account.')
        vals[t] = v
        setattr(ln, f'd{t.slot}', v)
    if ln.account_id:
        problems += cross_check(ln.account, vals)
    if strict and problems:
        raise DimError(' '.join(problems))
    return problems


def cross_check(account, vals):
    """the cross-validation rules on one line: vals {type: value or None}"""
    out = []
    by_id = {t.pk: v for t, v in vals.items()}
    code = account.code or ''
    for c in _m('DimCheck').objects.filter(is_active=True).select_related('when_value', 'then_type'):
        if c.account_from and code < c.account_from:
            continue
        if c.account_to and code > c.account_to:
            continue
        if c.when_type_id:
            wv = by_id.get(c.when_type_id)
            if c.when_value_id:
                if not wv or not any(a.pk == c.when_value_id for a in ancestors(wv)):
                    continue
            elif wv is None:
                continue
        tv = by_id.get(c.then_type_id)
        ok = True
        if c.then_rule == 'filled':
            ok = tv is not None
        elif c.then_rule == 'empty':
            ok = tv is None
        elif c.then_rule == 'only':
            ok = tv is not None and under(tv, c.then_values, c.then_type)
        elif c.then_rule == 'not':
            ok = tv is None or not under(tv, c.then_values, c.then_type)
        if not ok:
            out.append(c.message or f'{account}: rule "{c.name}" – {c.then_type.name} {c.get_then_rule_display()} {", ".join(codes_of(c.then_values))}.')
    return out


def display(account, ln=None):
    """6100 or, with segment display on, 6100-DXB-SAL (the dimensions marked 'in the display', in their order)"""
    from . import services as S
    st = S.settings()
    if ln is None or not getattr(st, 'segment_display', False):
        return account.code
    sep = st.segment_separator or '-'
    parts = [account.code]
    for t in sorted([t for t in types() if t.in_display], key=lambda t: (t.seq, t.slot)):
        v = getattr(ln, f'd{t.slot}', None)
        if v is not None:
            parts.append(v.code)
    return sep.join(parts)


# ------------------------------------------------------------------ hierarchies
def parse_accounts(spec):
    """'4100-4199, 6100' → [('4100', '4199'), ('6100', '6100')]"""
    out = []
    for part in str(spec or '').replace(';', ',').split(','):
        p = part.strip()
        if not p:
            continue
        if '-' in p:
            a, b = (x.strip() for x in p.split('-', 1))
            out.append((a, b or a))
        elif '..' in p:
            a, b = (x.strip() for x in p.split('..', 1))
            out.append((a, b))
        else:
            out.append((p, p))
    return out


def in_spec(code, spec):
    """code in one of the ranges; a range compares codes of the same length as text (4100–4199), a shorter bound is a prefix range"""
    for a, b in spec:
        if a == b:
            if code == a:
                return True
            continue
        n = max(len(a), len(b))
        c = code[:n] if len(code) > n else code
        if a <= c <= b:
            return True
    return False


def tree(h):
    """the nodes of a hierarchy: {node id: (node, [children], depth)} and the roots, in order"""
    nodes = list(h.nodes.all().order_by('seq', 'code'))
    kids = defaultdict(list)
    for n in nodes:
        kids[n.parent_id].append(n)
    depth = {}

    def walk(n, dpt):
        depth[n.pk] = dpt
        for c in kids[n.pk]:
            walk(c, dpt + 1)
    for r in kids[None]:
        walk(r, 1)
    return nodes, kids, depth


def mapping(h):
    """account id → the bottom node that takes it, from the bottom lines' account specs; plus the problems: accounts in two lines"""
    nodes, kids, _ = tree(h)
    leaves = [n for n in nodes if not kids[n.pk] and n.accounts]
    specs = [(n, parse_accounts(n.accounts)) for n in leaves]
    out, twice = {}, []
    for a in _m('GLAccount').objects.filter(is_heading=False).only('id', 'code', 'name'):
        hits = [n for n, sp in specs if in_spec(a.code, sp)]
        if hits:
            out[a.pk] = hits[0]
            if len(hits) > 1:
                twice.append((a, hits))
    return out, twice


def unmapped(h, with_balance_only=False):
    """accounts in no line of the hierarchy (active, not headings) – and accounts in two lines"""
    m, twice = mapping(h)
    GL = _m('GLAccount')
    missing = [a for a in GL.objects.filter(is_heading=False, is_active=True).order_by('code') if a.pk not in m]
    if with_balance_only:
        EL = _m('EntryLine')
        used = set(EL.objects.filter(posted=True).values_list('account_id', flat=True).distinct())
        missing = [a for a in missing if a.pk in used]
    return missing, twice


def check_hierarchy(h):
    """problems of a hierarchy: a bottom line without accounts, a line with accounts that has lines under it, a loop"""
    nodes, kids, depth = tree(h)
    out = []
    for n in nodes:
        if n.pk not in depth:
            out.append(f'{n}: its "under" line makes a loop.')
        if kids[n.pk] and n.accounts:
            out.append(f'{n} has lines under it and accounts – accounts go on the bottom lines only.')
    return out


def backfill(t):
    """fill the slot of a fed dimension on lines posted before it existed (from the line's branch / cost centre); returns the lines filled"""
    EL = _m('EntryLine')
    slot = f'd{t.slot}'
    if t.source not in ('branch', 'cost_centre'):
        return 0
    sync(t)
    field = 'branch_id' if t.source == 'branch' else 'cost_centre_id'
    n = 0
    for v in _m('DimensionValue').objects.filter(type=t, source_id__isnull=False):
        n += EL.objects.filter(**{field: v.source_id, f'{slot}__isnull': True}).update(**{slot: v})
    return n


def dyn_fields(request=None):
    """the dimensions as fields of a journal / invoice line form: one pick list per active type (the values at the bottom)"""
    out = []
    for t in types():
        vals = list(_m('DimensionValue').objects.filter(type=t, is_active=True, children__isnull=True).order_by('code').values_list('code', 'name'))
        out.append({'code': t.code, 'label': t.name, 'type': 'choice', 'choices': [(c, f'{c} {n}') for c, n in vals],
                    'help': f'Empty: taken from the line\'s {"branch" if t.source == "branch" else "cost centre" if t.source == "cost_centre" else "account default"}'
                    if t.source in ('branch', 'cost_centre') else 'Empty: the account default, if any.', 'section': 'Dimensions'})
    return out


# ------------------------------------------------------------------ figures by account × dimension (the reports)
def leaf_ids(v):
    """the posting values under a value (itself when it has none)"""
    DV = _m('DimensionValue')
    out, todo = [], [v.pk]
    while todo:
        k = DV.objects.filter(parent_id__in=todo).values_list('pk', flat=True)
        k = list(k)
        if not k and not out:
            return [v.pk]
        nxt = []
        for x in k:
            if DV.objects.filter(parent_id=x).exists():
                nxt.append(x)
            else:
                out.append(x)
        todo = nxt
    return out or [v.pk]


def figures(date_from, date_to, kind='pl', by=None, where=None, branch=None):
    """{(account id, value id or None): amount Dr − Cr}.
    kind 'pl': income and expense accounts, movement of the period; 'bs': balance-sheet accounts, balance at date_to; 'tb': every account, closing
    balance at date_to (income / expense from the start of the financial year). by: a dimension type – split by its slot. where: {type: value} –
    only lines on that value or under it."""
    from datetime import timedelta
    from django.db.models import Sum
    from . import services as S
    qs_list = []
    if kind == 'pl':
        qs_list.append(S.lines(date_from, date_to, branch=branch).filter(account__type__in=('income', 'expense')))
    elif kind == 'bs':
        qs_list.append(S.lines(None, date_to, branch=branch).exclude(account__type__in=('income', 'expense')))
    else:
        y = S.fiscal_year_seen(date_to)   # v1.107.10 (QA 12) a report saves nothing
        qs_list.append(S.lines(None, date_to, branch=branch).exclude(account__type__in=('income', 'expense')))
        qs_list.append(S.lines(y.start if y else None, date_to, branch=branch).filter(account__type__in=('income', 'expense')))
    out = defaultdict(lambda: D0)
    for qs in qs_list:
        for t, v in (where or {}).items():
            qs = qs.filter(**{f'd{t.slot}_id__in': leaf_ids(v)})
        keys = ['account_id'] + ([f'd{by.slot}_id'] if by else [])
        for r in qs.values(*keys).annotate(d=Sum('debit'), c=Sum('credit')):
            out[(r['account_id'], r.get(f'd{by.slot}_id') if by else None)] += (r['d'] or D0) - (r['c'] or D0)
    return out


def column_values(t, level=1):
    """the values of a dimension shown as columns at a level (1 = posting values, 2 = what they roll up to …) and, per posting value id,
    its column"""
    DV = _m('DimensionValue')
    vals = list(DV.objects.filter(type=t).select_related('parent'))
    cols, of = {}, {}
    for v in vals:
        if v.children.exists():
            continue
        top = at_level(v, level)
        if top is None:
            continue
        cols[top.pk] = top
        of[v.pk] = top.pk
    return sorted(cols.values(), key=lambda x: x.code), of
