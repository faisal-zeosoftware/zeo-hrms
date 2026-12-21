"""v1.22.0 – the reports of CRM, Property, Maintenance, HSE and Projects in the HRMS report centre (Reports, z-report).

Every report has the HRMS structure: title, section, description, period picker, the user's branches (and the branches picked in
the top bar), Excel / CSV / PDF, group by, filters, favourites, e-mail and drill-down to the record (`_url`).
Rights: the app's roles (permission groups "<App> – <role>"); company administrators see everything.
A report of an app that is not active in the company is hidden (Settings → Apps).

    REPORTS spec: key → (title, section, description, fn(run), period, permission codes)
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Avg, Count, Max, Q, Sum

log = logging.getLogger(__name__)

# report key prefix → the app (Settings → Apps) it belongs to
PREFIX_APP = {'crm-': 'crm', 'prop-': 'property', 'mnt-': 'maintenance', 'ast-': 'assets', 'ppl-': 'people', 'hse-': 'hse', 'pj-': 'projects', 'inv-': 'inventory',
              # v1.79.3 the reports of Accounting, Sales, Purchase and Manufacturing follow their own app (they were taken as HR reports and refused
              # in a company without HR: "This app is not active in the company")
              'gl-': 'accounting', 'sal-': 'sales', 'pur-': 'purchase', 'mfg-': 'manufacturing', 'gar-': 'garage', 'pos-': 'pos', 'jc-': 'jobcosting'}
SLUG_PAGE = {'crm': '/main-sidebar/zeo-crm/', 'property': '/main-sidebar/zeo-property/', 'maintenance': '/main-sidebar/zeo-maintenance/', 'assets': '/main-sidebar/zeo-assets/', 'people': '/main-sidebar/zeo-people/', 'hr': '/main-sidebar/zeo-hr/',
             'hse': '/main-sidebar/zeo-hse/', 'projects': '/main-sidebar/zeo-projects/', 'inventory': '/main-sidebar/zeo-inventory/', 'accounting': '/main-sidebar/zeo-ledger/', 'sales': '/main-sidebar/zeo-sales/', 'purchase': '/main-sidebar/zeo-purchase/', 'manufacturing': '/main-sidebar/zeo-manufacturing/', 'garage': '/main-sidebar/zeo-garage/', 'pos': '/main-sidebar/zeo-pos/', 'jobcosting': '/main-sidebar/zeo-job-costing/'}
DATE_FIELDS = ('date', 'occurred_at', 'reported_at', 'scheduled_at', 'due_date', 'start', 'start_date', 'cheque_date', 'created_at', 'requested_at')


def app_of(key):
    return next((a for p, a in PREFIX_APP.items() if key.startswith(p)), None)


PAYROLL_EXTRA = {'final-settlements', 'leave-encashment'}   # v1.23.0 payroll reports outside the Payroll section
# v1.67.3 (apps) the timesheet and project cost reports of the Projects menu: shown with Projects or with HR
PROJECTS_EXTRA = {'timesheets', 'project-entries', 'project-hours', 'project-cost', 'employee-cost', 'project-profitability',
                  'timesheet-approvals', 'billable-hours'}


def hidden_keys(keys, specs=None):
    """Report keys of apps that are not active in the company."""
    try:
        from .services import is_active
    except Exception:
        return set()
    state = {}
    out = set()
    for k in keys:
        if k in PROJECTS_EXTRA:   # v1.67.3 (apps)
            try:
                if not (is_active('projects') or is_active('hrms')):
                    out.add(k)
            except Exception:
                pass
            continue
        a = app_of(k) or 'hrms'   # v1.22.0: reports without an app prefix are HRMS reports
        if a == 'hrms' and (k in PAYROLL_EXTRA or (specs and len(specs.get(k) or ()) > 1 and specs[k][1] == 'Payroll')):
            a = 'payroll'   # v1.23.0
        if a not in state:
            try:
                state[a] = is_active(a)
            except Exception:
                state[a] = False
        if not state[a]:
            out.add(k)
    return out


def _num(v):
    if isinstance(v, Decimal):
        return float(v)
    return v


def _branch_pick(run, qs, path):
    """Branches picked in the top bar (already limited to the user's branches by the report centre)."""
    if not path:   # v1.106.13 (B12-06) a register without a branch: the run's branches are not read (the report says the branch does not apply)
        return qs
    try:   # v1.106.13 (B12-06) set-up records shared by every branch (signatories, cheque books, bank rules …) with branches picked by a user who
        # sees every branch: every record, and the report says the branch does not apply (read without marking the run's branches as used)
        from zeo.appkit.engine import is_shared_master
        if is_shared_master(qs.model) and run.__dict__.get('branch_strict'):
            return qs
    except Exception:   # noqa: BLE001
        pass
    b = getattr(run, 'branches', None)
    if b is None:
        return qs
    # v1.62.0 (pending item 11): a record with no branch of its own (People enrolments, claims, recognitions, 360°
    # reviews …) belongs to its employee's branch – a branch user saw those of every branch
    try:
        emp = qs.model._meta.get_field('employee')
        emp_ok = getattr(emp, 'related_model', None) is not None and emp.related_model._meta.label == 'EmpManagement.emp_master'
    except Exception:
        emp_ok = False
    strict = getattr(run, 'branch_strict', False)   # v1.106.9 (test 11, F4) a picked branch: no rows of other branches or of no branch
    if path == 'branch' and emp_ok:
        q = Q(branch__in=b) | Q(branch__isnull=True, employee__emp_branch_id__in=b)
        if not strict:
            q |= Q(branch__isnull=True, employee__isnull=True)
        elif 0 in b:
            q |= Q(branch__isnull=True, employee__isnull=True)
        return qs.filter(q)
    from zeo.appkit.engine import branch_q
    return qs.filter(branch_q(qs.model, list(b), path, strict=strict))


def _period(run, qs, model):
    names = {f.name: f for f in model._meta.fields}
    for n in DATE_FIELDS:
        if n in names:
            from django.db import models as M
            suffix = '__date' if isinstance(names[n], M.DateTimeField) else ''
            q = Q()
            if run.date_from and run.date_from.year > 1900:
                q &= Q(**{f'{n}{suffix}__gte': run.date_from})
            if run.date_to and run.date_to.year < 2999:
                q &= Q(**{f'{n}{suffix}__lte': run.date_to})
            return qs.filter(q), n
    return qs, None


def _coltype(t):
    return {'decimal': 'number', 'int': 'number', 'date': 'date', 'datetime': 'date'}.get(t, 'text')


# ------------------------------------------------------------------ one report per register (kit apps and HSE)
def register_report(app_key, page_slug, reg, value_fn, ftype_fn, field_of, branch_path, extra_cols=None):
    """A list report of one register: its list columns plus Branch, rows the user may see, period on its main date."""
    def fn(run):
        if not branch_path:
            return fn_(run)
        # v1.106.13 (QA 12, B12-17) the branches are applied by _branch_pick (with the employee's branch for a record without one); the
        # report's own branch scope is off – it dropped those records first (a case of a Sharjah employee with no branch of its own was under
        # no branch: 20 cases for the company, 19 for the branches). The user's own branch limits stay (reg.scope)
        from zeo.appkit.engine import SCOPE_BRANCHES as _SB
        tok = _SB.set(None)
        try:
            return fn_(run)
        finally:
            _SB.reset(tok)

    def fn_(run):
        request = run.request
        qs = reg.scope(request)
        qs = _branch_pick(run, qs, branch_path)
        qs, dfield = _period(run, qs, reg.model)
        cols = [c for c in reg.cols if c != 'branch']
        out_cols = []
        for c in cols:
            try:
                f = field_of(reg.model, c)
                out_cols.append((c, (str(f.verbose_name)[:1].upper() + str(f.verbose_name)[1:]), _coltype(ftype_fn(f))))
            except Exception:
                continue
        if branch_path:
            out_cols.insert(1, ('branch', 'Branch', 'text'))
        rows = []
        # v1.79.3 every record (before: the first 5,000 only, without saying so); the linked records read with the list
        fks = []
        for c in [c for c, _, _t in out_cols] + ([branch_path] if branch_path and '__' not in branch_path else []):
            try:
                f = reg.model._meta.get_field(c)
            except Exception:   # noqa: BLE001
                continue
            if getattr(f, 'many_to_one', False) or getattr(f, 'one_to_one', False):
                fks.append(c)
                # v1.105.2 (20,000 deliveries): a linked record named with its partner / employee / item ("SO-00012 – Ironpeak …") read that
                # one row by row – 20,000 extra queries; they are read with the list now
                try:
                    subs = {x.name for x in f.related_model._meta.concrete_fields if x.is_relation}
                    fks += [f'{c}__{x}' for x in ('partner', 'customer', 'supplier', 'employee', 'product') if x in subs]
                except Exception:   # noqa: BLE001
                    pass
        qs = qs.select_related(*dict.fromkeys(fks)) if fks else qs
        # v1.106.17 (move test) a fixed order: the register's own order, then the record number. Without it the rows came in the
        # order PostgreSQL keeps them on disk (and records with the same date or status in any order), which changes after an
        # update, a restore or a move to another database
        ords = list(qs.query.order_by) or list(qs.model._meta.ordering or [])
        if not any(str(o).lstrip('-') in ('pk', 'id') for o in ords):
            qs = qs.order_by(*ords, 'pk')
        # v1.106.16 (QA 2/16) a text field with a pick list (CRM industry) shows its name, not the stored code ("power" → "Power and utilities")
        from zeo.appkit.engine import choices_of as _choices_of
        picks = {}
        for c, _, _t in out_cols:
            ch = _choices_of(reg, c, request) if getattr(reg, 'choices_fn', None) else None
            lf = (getattr(reg, 'cell_label', None) or {}).get(c)
            if ch is not None or lf:
                picks[c] = (dict(ch or []), lf)
        for obj in qs.iterator(chunk_size=2000):
            r = {'_url': f'{page_slug}r/{reg.kind}/{obj.pk}', '_m': obj._meta.label, '_id': obj.pk}
            for c, _, t in out_cols:
                if c == 'branch':
                    x = obj
                    for part in branch_path.split('__'):
                        x = getattr(x, part, None) if x is not None else None
                    r['branch'] = getattr(x, 'branch_name', '') if x is not None else ''
                    if not r['branch']:   # v1.62.0 reports: the employee's branch when the record has none of its own
                        e = getattr(obj, 'employee', None)
                        r['branch'] = getattr(getattr(e, 'emp_branch_id', None), 'branch_name', '') or ''
                    continue
                try:
                    v, lbl = value_fn(reg, obj, c, not reg.show_restricted(request, obj) if hasattr(reg, 'show_restricted') else False)
                except Exception:
                    v, lbl = getattr(obj, c, None), None
                r[c] = lbl if lbl not in (None, '') else _num(v)
                if c in picks and r[c] not in (None, ''):
                    pm, lf = picks[c]
                    r[c] = pm.get(str(r[c])) or (lf(r[c]) if lf else None) or r[c]
            rows.append(r)
        notes = [f'Period on: {field_of(reg.model, dfield).verbose_name}.'] if dfield else []
        return out_cols, rows, {'notes': notes, 'filters': [c for c, _, t in out_cols if t == 'text'][:4]}
    return fn


def kit_reports():
    out = {}
    try:
        from zeo.appkit.engine import REGISTRY, field_of, ftype, value
    except Exception:
        return out
    import importlib
    for label, key, prefix, section in (('ZeoCRM', 'crm', 'crm-', 'CRM'), ('ZeoProperty', 'property', 'prop-', 'Property'),
                                        ('ZeoMaintenance', 'maintenance', 'mnt-', 'Maintenance'),
                                        ('ZeoAssets', 'assets', 'ast-', 'Asset Management'), ('ZeoPeople', 'people', 'ppl-', 'People'),
                                        ('ZeoHR', 'hr', 'hro-', 'HR operations'),   # v1.48.0
                                        ('ZeoInventory', 'inventory', 'inv-', 'Inventory'),   # v1.75.0
                                        ('ZeoLedger', 'accounting', 'gl-', 'Accounting'),   # v1.76.0
                                        ('ZeoSales', 'sales', 'sal-', 'Sales'),   # v1.77.0
                                        ('ZeoPurchase', 'purchase', 'pur-', 'Purchase'),   # v1.78.0
                                        ('ZeoMfg', 'manufacturing', 'mfg-', 'Manufacturing'),   # v1.79.0
                                        ('ZeoGarage', 'garage', 'gar-', 'Garage'),   # v1.83.0
                                        ('ZeoPOS', 'pos', 'pos-', 'POS'),   # v1.94.0 (the other team's 1.99.0)
                                        ('ZeoJobCost', 'jobcosting', 'jc-', 'Job Costing')):   # v1.94.0 (the other team's 1.100.0)
        try:
            importlib.import_module(f'{label}.app')
        except Exception:
            continue
        a = REGISTRY.get(label)
        if a is None:
            continue
        page = SLUG_PAGE[key]
        all_roles = [a.code(r) for r, _ in a.roles]
        for reg in a.regs.values():
            # v1.38.0: child registers with records of their own (units, cheques, activities, viewings, offers, movements…)
            # get a report too; only line items (quotation lines, count lines, depreciation lines) stay out
            if reg.group == 'Setup' or (reg.child_of and (reg.kind.endswith('_line') or reg.kind.endswith('line') or reg.kind in ('reviewer', 'dep_line'))):
                continue
            codes = list(dict.fromkeys(a.code(r) for r in tuple(reg.manage) + tuple(reg.view))) or all_roles
            if label == 'ZeoHR':   # v1.48.0: the HR team works here with its employee rights
                codes += ['change_emp_master', 'view_emp_master']
            from zeo.appkit.engine import branch_link   # v1.105.1 a child register (invoices of orders, lines …): its parent's branch
            bp = branch_link(reg.model)
            out[f'{prefix}{reg.kind.replace("_", "-")}'] = (
                f'{reg.plural}', section, f'Every {reg.label.lower()} you may see, with its status and branch. Opens the record.',
                register_report(key, page, reg, value, ftype, field_of, bp), 'year' if _has_date(reg.model) else None, codes)
        out.update(KIT_EXTRA.get(key, lambda a: {})(a))
    return out


def _has_date(model):
    names = {f.name for f in model._meta.fields}
    return any(n in names for n in DATE_FIELDS)


# ------------------------------------------------------------------ analysis reports of the kit apps
def _crm(a):
    from ZeoCRM.models import Opportunity
    codes = [a.code(r) for r, _ in a.roles]
    page = SLUG_PAGE['crm']

    def pipeline(run):
        qs = _branch_pick(run, a.regs['opportunity'].scope(run.request), 'branch')
        rows = []
        for x in qs.filter(status='open').values('pipeline__name', 'stage__name', 'stage_id').annotate(n=Count('id'), v=Sum('value')).order_by('pipeline__name', 'stage__name'):
            rows.append({'pipeline': x['pipeline__name'] or '', 'stage': x['stage__name'] or '', 'open': x['n'], 'value': float(x['v'] or 0),
                         '_url': f"{page}r/opportunity?status=open" + (f"&stage={x['stage_id']}" if x['stage_id'] else '')})
        return [('pipeline', 'Pipeline', 'text'), ('stage', 'Stage', 'text'), ('open', 'Open opportunities', 'number'), ('value', 'Value', 'number')], rows

    def by_agent(run):
        qs = _branch_pick(run, a.regs['opportunity'].scope(run.request), 'branch').filter(
            closed_at__date__gte=run.date_from, closed_at__date__lte=run.date_to)
        data = defaultdict(lambda: {'won': 0, 'lost': 0, 'won_value': 0.0})
        for o in qs.select_related('owner'):
            k = ' '.join(x for x in (getattr(o.owner, 'emp_first_name', ''), getattr(o.owner, 'emp_last_name', '')) if x) or 'Unassigned'
            if o.status == 'won':
                data[k]['won'] += 1
                data[k]['won_value'] += float(o.value or 0)
            elif o.status == 'lost':
                data[k]['lost'] += 1
        rows = [{'agent': k, **v, 'win_rate': round(100 * v['won'] / (v['won'] + v['lost']), 1) if (v['won'] + v['lost']) else 0} for k, v in data.items()]
        rows.sort(key=lambda r: -r['won_value'])
        return [('agent', 'Agent', 'text'), ('won', 'Won', 'number'), ('lost', 'Lost', 'number'), ('win_rate', 'Win rate %', 'number'),
                ('won_value', 'Won value', 'number')], rows

    def sources(run):
        qs = _branch_pick(run, a.regs['opportunity'].scope(run.request), 'branch').filter(
            created_at__date__gte=run.date_from, created_at__date__lte=run.date_to)
        rows = []
        for x in qs.values('source__name').annotate(n=Count('id'), won=Count('id', filter=Q(status='won')), v=Sum('value', filter=Q(status='won'))).order_by('-n'):
            rows.append({'source': x['source__name'] or 'No source', 'enquiries': x['n'], 'won': x['won'],
                         'conversion': round(100 * x['won'] / x['n'], 1) if x['n'] else 0, 'won_value': float(x['v'] or 0)})
        return [('source', 'Lead source', 'text'), ('enquiries', 'Enquiries', 'number'), ('won', 'Won', 'number'),
                ('conversion', 'Conversion %', 'number'), ('won_value', 'Won value', 'number')], rows

    # ---------------------------------------------------------------- v1.33.0 sales management
    from ZeoCRM.models import Lead, Quotation, QuotationLine, SalesOrderLine, SalesTarget
    from ZeoCRM.app import SALES

    def forecast(run):
        qs = _branch_pick(run, a.regs['opportunity'].scope(run.request), 'branch').filter(status='open').select_related('stage', 'owner', 'pipeline')
        data = defaultdict(lambda: {'open': 0, 'value': 0.0, 'weighted': 0.0, 'best': 0.0})
        for o in qs:
            m = o.expected_close.strftime('%Y-%m') if o.expected_close else 'No close date'
            owner = ' '.join(x for x in (getattr(o.owner, 'emp_first_name', ''), getattr(o.owner, 'emp_last_name', '')) if x) or 'Unassigned'
            k = (m, owner)
            p = o.stage.probability if o.stage_id else 0
            v = float(o.value or 0)
            data[k]['open'] += 1
            data[k]['value'] += v
            data[k]['weighted'] += v * p / 100
            if p >= 50:
                data[k]['best'] += v
        rows = [{'month': k[0], 'agent': k[1], **{x: round(y, 2) for x, y in v.items()}} for k, v in sorted(data.items())]
        return [('month', 'Expected close', 'text'), ('agent', 'Agent', 'text'), ('open', 'Open opportunities', 'number'), ('value', 'Pipeline value', 'number'),
                ('weighted', 'Weighted (× probability)', 'number'), ('best', 'Likely (≥ 50%)', 'number')], rows

    def targets(run):
        qs = _branch_pick(run, a.regs['target'].scope(run.request), 'branch').filter(is_active=True, period_end__gte=run.date_from, period_start__lte=run.date_to).select_related('owner', 'territory')
        rows = []
        for t in qs:
            act = float(SALES['attainment'](t))
            tgt = float(t.target or 0)
            rows.append({'target': t.name, 'agent': ' '.join(x for x in (getattr(t.owner, 'emp_first_name', ''), getattr(t.owner, 'emp_last_name', '')) if x) or (t.territory.name if t.territory_id else 'Team'),
                         'period': f'{t.period_start} – {t.period_end}', 'measure': t.get_measure_display(), 'target_value': tgt, 'actual': act,
                         'gap': round(tgt - act, 2), 'attainment': round(100 * act / tgt, 1) if tgt else 0, '_url': f'{page}r/target/{t.pk}', '_m': t._meta.label, '_id': t.pk})
        rows.sort(key=lambda r: -r['attainment'])
        return [('target', 'Target', 'text'), ('agent', 'Agent / territory', 'text'), ('period', 'Period', 'text'), ('measure', 'Measure', 'text'),
                ('target_value', 'Target', 'number'), ('actual', 'Actual', 'number'), ('gap', 'Gap', 'number'), ('attainment', 'Attainment %', 'number')], rows

    def products(run):
        ql = QuotationLine.objects.filter(quotation__in=_branch_pick(run, a.regs['quotation'].scope(run.request), 'branch').filter(date__gte=run.date_from, date__lte=run.date_to))
        sl = SalesOrderLine.objects.filter(sales_order__in=_branch_pick(run, a.regs['sales_order'].scope(run.request), 'branch').filter(date__gte=run.date_from, date__lte=run.date_to).exclude(status='cancelled'))
        data = defaultdict(lambda: {'quoted_qty': 0.0, 'quoted': 0.0, 'quotes': 0, 'ordered_qty': 0.0, 'ordered': 0.0, 'orders': 0})
        for x in ql.values('product__name', 'description').annotate(q=Sum('qty'), v=Sum('net'), n=Count('quotation_id', distinct=True)):
            k = x['product__name'] or x['description'] or 'No product'
            data[k]['quoted_qty'] += float(x['q'] or 0); data[k]['quoted'] += float(x['v'] or 0); data[k]['quotes'] += x['n']
        for x in sl.values('product__name', 'description').annotate(q=Sum('qty'), v=Sum('net'), n=Count('sales_order_id', distinct=True)):
            k = x['product__name'] or x['description'] or 'No product'
            data[k]['ordered_qty'] += float(x['q'] or 0); data[k]['ordered'] += float(x['v'] or 0); data[k]['orders'] += x['n']
        rows = sorted(({'product': k, **{x: round(y, 2) for x, y in v.items()}} for k, v in data.items()), key=lambda r: -r['ordered'])
        return [('product', 'Product', 'text'), ('quotes', 'Quotations', 'number'), ('quoted_qty', 'Quoted qty', 'number'), ('quoted', 'Quoted value', 'number'),
                ('orders', 'Orders', 'number'), ('ordered_qty', 'Ordered qty', 'number'), ('ordered', 'Ordered value', 'number')], rows

    def competitors(run):
        qs = _branch_pick(run, a.regs['opportunity'].scope(run.request), 'branch').filter(created_at__date__gte=run.date_from, created_at__date__lte=run.date_to).prefetch_related('competitors')
        data = defaultdict(lambda: {'faced': 0, 'won': 0, 'lost': 0, 'open': 0, 'lost_value': 0.0})
        for o in qs:
            for c in o.competitors.all():
                d_ = data[c.name]
                d_['faced'] += 1
                d_[o.status] += 1
                if o.status == 'lost':
                    d_['lost_value'] += float(o.value or 0)
        rows = [{'competitor': k, **v, 'win_rate': round(100 * v['won'] / (v['won'] + v['lost']), 1) if (v['won'] + v['lost']) else 0} for k, v in data.items()]
        rows.sort(key=lambda r: -r['faced'])
        return [('competitor', 'Competitor', 'text'), ('faced', 'Opportunities faced', 'number'), ('won', 'Won', 'number'), ('lost', 'Lost', 'number'),
                ('open', 'Open', 'number'), ('win_rate', 'Win rate %', 'number'), ('lost_value', 'Lost value', 'number')], rows

    def leads(run):
        qs = _branch_pick(run, a.regs['lead'].scope(run.request), 'branch').filter(created_at__date__gte=run.date_from, created_at__date__lte=run.date_to)
        rows = []
        for x in qs.values('source__name', 'campaign__name').annotate(n=Count('id'), q=Count('id', filter=Q(status__in=('qualified', 'converted'))),
                                                                     c=Count('id', filter=Q(status='converted')), dq=Count('id', filter=Q(status='disqualified')), sc=Avg('score')).order_by('-n'):
            rows.append({'source': x['source__name'] or 'No source', 'campaign': x['campaign__name'] or '', 'leads': x['n'], 'qualified': x['q'], 'converted': x['c'],
                         'disqualified': x['dq'], 'conversion': round(100 * x['c'] / x['n'], 1) if x['n'] else 0, 'avg_score': round(float(x['sc'] or 0), 1)})
        return [('source', 'Lead source', 'text'), ('campaign', 'Campaign', 'text'), ('leads', 'Leads', 'number'), ('qualified', 'Qualified', 'number'),
                ('converted', 'Converted', 'number'), ('disqualified', 'Disqualified', 'number'), ('conversion', 'Conversion %', 'number'), ('avg_score', 'Average score', 'number')], rows

    def quotes(run):
        qs = _branch_pick(run, a.regs['quotation'].scope(run.request), 'branch').filter(date__gte=run.date_from, date__lte=run.date_to).select_related('owner')
        data = defaultdict(lambda: {'quotations': 0, 'value': 0.0, 'accepted': 0, 'accepted_value': 0.0, 'rejected': 0, 'open': 0, 'discount': 0.0})
        for q in qs:
            k = ' '.join(x for x in (getattr(q.owner, 'emp_first_name', ''), getattr(q.owner, 'emp_last_name', '')) if x) or 'Unassigned'
            d_ = data[k]
            d_['quotations'] += 1
            d_['value'] += float(q.total or 0)
            d_['discount'] += float(q.discount_total or 0)
            if q.status == 'accepted':
                d_['accepted'] += 1
                d_['accepted_value'] += float(q.total or 0)
            elif q.status in ('rejected', 'expired', 'cancelled'):
                d_['rejected'] += 1
            else:
                d_['open'] += 1
        rows = [{'agent': k, **{x: round(y, 2) for x, y in v.items()}, 'hit_rate': round(100 * v['accepted'] / (v['accepted'] + v['rejected']), 1) if (v['accepted'] + v['rejected']) else 0} for k, v in data.items()]
        rows.sort(key=lambda r: -r['accepted_value'])
        return [('agent', 'Agent', 'text'), ('quotations', 'Quotations', 'number'), ('value', 'Quoted value', 'number'), ('discount', 'Discount given', 'number'),
                ('accepted', 'Accepted', 'number'), ('accepted_value', 'Accepted value', 'number'), ('rejected', 'Rejected / expired', 'number'), ('open', 'Open', 'number'), ('hit_rate', 'Hit rate %', 'number')], rows

    return {'crm-pipeline': ('Sales pipeline by stage', 'CRM', 'Open opportunities and their value per pipeline stage.', pipeline, None, codes),
            'crm-agents': ('Won and lost by agent', 'CRM', 'Deals closed in the period per agent: won, lost, win rate and won value.', by_agent, 'year', codes),
            'crm-sources': ('Lead source effectiveness', 'CRM', 'Enquiries in the period per lead source with conversion to won deals.', sources, 'year', codes),
            'crm-forecast': ('Sales forecast', 'CRM', 'Open opportunities by expected close month and agent: pipeline value, weighted by stage probability, and likely (≥ 50%).', forecast, None, codes),
            'crm-targets': ('Targets vs actual', 'CRM', 'Sales targets active in the period with the actual figure, gap and attainment %.', targets, 'year', codes),
            'crm-products': ('Sales by product', 'CRM', 'Quoted and ordered quantity and value per product in the period (quotation and sales order lines).', products, 'year', codes),
            'crm-competitors': ('Lost to competitors', 'CRM', 'Opportunities in the period where a competitor was noted: won, lost, win rate and value lost.', competitors, 'year', codes),
            'crm-leads-funnel': ('Lead funnel by source and campaign', 'CRM', 'Leads in the period: qualified, converted, disqualified, conversion % and average score.', leads, 'year', codes),
            'crm-quotations-agent': ('Quotations by agent', 'CRM', 'Quotations in the period per agent: value, discount given, accepted, hit rate.', quotes, 'year', codes)}


def _property(a):
    from ZeoProperty.models import Bill, Lease, Unit
    codes = [a.code(r) for r, _ in a.roles]
    page = SLUG_PAGE['property']

    def occupancy(run):
        qs = _branch_pick(run, a.regs['unit'].scope(run.request), 'branch')
        data = defaultdict(lambda: defaultdict(int))
        for x in qs.values('building__name', 'status').annotate(n=Count('id')):
            data[x['building__name'] or 'No building'][x['status']] += x['n']
        rows = []
        for b, st in sorted(data.items()):
            total = sum(st.values())
            let_ = st.get('let', 0) + st.get('notice', 0)
            rows.append({'building': b, 'units': total, 'let': let_, 'available': st.get('available', 0), 'reserved': st.get('reserved', 0),
                         'sold': st.get('sold', 0), 'occupancy': round(100 * let_ / total, 1) if total else 0})
        return [('building', 'Building', 'text'), ('units', 'Units', 'number'), ('let', 'Let', 'number'), ('available', 'Available', 'number'),
                ('reserved', 'Reserved', 'number'), ('sold', 'Sold', 'number'), ('occupancy', 'Occupancy %', 'number')], rows

    def rent_roll(run):
        qs = _branch_pick(run, a.regs['lease'].scope(run.request), 'branch').filter(status='active').select_related('unit__building', 'party')
        rows = [{'lease': l.number, 'unit': l.unit.label if l.unit_id else '', 'building': l.unit.building.name if l.unit_id and l.unit.building_id else '',
                 'tenant': l.party.name if l.party_id else '', 'start': l.start, 'end': l.end, 'annual_rent': float(getattr(l, 'annual_rent', 0) or getattr(l, 'rent', 0) or 0),
                 'branch': l.branch.branch_name if l.branch_id else '', '_url': f'{page}r/lease/{l.pk}', '_m': l._meta.label, '_id': l.pk} for l in qs]
        return [('lease', 'Lease', 'text'), ('branch', 'Branch', 'text'), ('building', 'Building', 'text'), ('unit', 'Unit', 'text'),
                ('tenant', 'Tenant', 'text'), ('start', 'Start', 'date'), ('end', 'End', 'date'), ('annual_rent', 'Annual rent', 'number')], rows

    def aged(run):
        t = _zt_today()
        qs = _branch_pick(run, a.regs['bill'].scope(run.request), 'branch').filter(status__in=('issued', 'part_paid')).select_related('party', 'owner')
        data = defaultdict(lambda: {'current': 0.0, 'd30': 0.0, 'd60': 0.0, 'd90': 0.0, 'over90': 0.0})
        for b in qs:
            bal = float(getattr(b, 'balance', 0) or (float(b.total or 0) - float(b.paid or 0)))
            days = (t - b.due_date).days if b.due_date else 0
            # v1.106.5 an owner's bill (leasing fee, maintenance) shows the owner (was "No tenant / buyer")
            k = b.party.name if b.party_id else (f'{b.owner.name} (owner)' if b.owner_id else 'No tenant / buyer')
            bucket = 'current' if days <= 0 else 'd30' if days <= 30 else 'd60' if days <= 60 else 'd90' if days <= 90 else 'over90'
            data[k][bucket] += bal
        rows = [{'party': k, **v, 'total': round(sum(v.values()), 2)} for k, v in data.items()]
        rows.sort(key=lambda r: -r['total'])
        return [('party', 'Tenant / buyer', 'text'), ('current', 'Not due', 'number'), ('d30', '1–30 days', 'number'), ('d60', '31–60 days', 'number'),
                ('d90', '61–90 days', 'number'), ('over90', 'Over 90 days', 'number'), ('total', 'Total due', 'number')], rows

    # ---------------------------------------------------------------- v1.40.0 property analytics (SRS 24)
    from ZeoProperty.models import Allocation, Booking, Commission, Listing, Meter, MeterReading, MoveOut, PurchaseOrder, Receipt, Refund
    fin = [a.code(r) for r in ('prop_manager', 'prop_finance', 'prop_viewer')]
    LIVE = ('active', 'notice')                    # leases occupying the unit now
    OCC = ('active', 'notice', 'ended', 'renewed', 'terminated', 'amended')   # leases that occupied the unit at some time
    VACANT = ('available', 'maintenance', 'unavailable')
    SOLD = ('sold', 'sold_pending')

    def nm(e):
        return ' '.join(x for x in (getattr(e, 'emp_first_name', ''), getattr(e, 'emp_last_name', '')) if x)

    def scope(run, kind, model):
        """The register's rows the user may see (or every row when the register is not there), limited to the branches picked."""
        return _branch_pick(run, a.regs[kind].scope(run.request) if kind in a.regs else model.objects.all(), 'branch')

    def overlap(a1, b1, a2, b2):
        lo, hi = max(a1, a2), min(b1, b2)
        return max((hi - lo).days + 1, 0)

    def vacancy(run, units):
        """Per unit: (vacant unit-days, vacancy loss, period days) for the run period – leases give the occupied days; a unit without
        a lease record counts by its status (let / notice occupied until `next_available`, sold not counted, the rest vacant)."""
        f, t = run.date_from, run.date_to
        days = (t - f).days + 1
        occ = defaultdict(int)
        for l in Lease.objects.filter(unit__in=units, status__in=OCC, start__lte=t, end__gte=f).values('unit_id', 'start', 'end'):
            occ[l['unit_id']] += overlap(l['start'], l['end'], f, t)
        out = {}
        for u in units:
            if u.status in SOLD:
                out[u.pk] = (0, 0.0, days)
                continue
            o = occ.get(u.pk, 0)
            if not o and u.status in ('let', 'notice', 'reserved'):
                o = days - (overlap(u.next_available, t, f, t) if u.next_available and u.next_available <= t else 0)
            v = max(days - min(o, days), 0)
            out[u.pk] = (v, round(v * float(u.rent or 0) / 365, 2), days)
        return out

    def collected(run, bills, f=None, t=None):
        """Allocation amounts of posted receipts (no credit notes) received in the period, per bill id."""
        qs = Allocation.objects.filter(bill__in=bills, receipt__status='posted', receipt__received_on__gte=f or run.date_from,
                                       receipt__received_on__lte=t or run.date_to).exclude(receipt__method='credit')
        return {x['bill_id']: float(x['v'] or 0) for x in qs.values('bill_id').annotate(v=Sum('amount'))}

    def live_bills(run):
        return scope(run, 'bill', Bill).exclude(status__in=('draft', 'void')).filter(is_credit=False)

    def unit_bills(units):
        """v1.106.13 (QA 12, B12-14) the bills of these units, whatever branch a bill carries – the unit decides (the units were chosen by
        the branches picked); read with the report's branch scope off"""
        return Bill.objects.exclude(status__in=('draft', 'void')).filter(is_credit=False, unit__in=units)

    def unit_wise(fn):
        """v1.106.13 (B12-14) fn run without the branch scope of the run (its units / leases are chosen explicitly by the branches)"""
        def run_(*a_, **k_):
            from zeo.appkit.engine import SCOPE_BRANCHES as _SB
            tok = _SB.set(None)
            try:
                return fn(*a_, **k_)
            finally:
                _SB.reset(tok)
        return run_

    def sqft(l):
        area = float(l.unit.rentable_area or l.unit.area or 0) if l.unit_id else 0
        return round(float(l.annual_rent or 0) / area, 2) if area > 0 else None

    def vacancy_loss(run):
        units = list(scope(run, 'unit', Unit).select_related('building'))
        vac = vacancy(run, units)
        data = defaultdict(lambda: {'units': 0, 'vacant_now': 0, 'unit_days': 0, 'vacant_days': 0, 'loss': 0.0, '_id': None})
        for u in units:
            d_ = data[u.building.name if u.building_id else 'No building']
            v, loss, days = vac[u.pk]
            d_['_id'] = u.building_id
            d_['units'] += 1
            d_['vacant_now'] += u.status in VACANT
            d_['unit_days'] += days
            d_['vacant_days'] += v
            d_['loss'] += loss
        rows = [{'building': b, 'units': v['units'], 'vacant_now': v['vacant_now'], 'unit_days': v['unit_days'], 'vacant_days': v['vacant_days'],
                 'occupancy': round(100 * (1 - v['vacant_days'] / v['unit_days']), 1) if v['unit_days'] else 0, 'loss': round(v['loss'], 2),
                 '_url': f"{page}r/unit?building={v['_id']}&status=available"} for b, v in sorted(data.items())]
        return [('building', 'Building', 'text'), ('units', 'Units', 'number'), ('vacant_now', 'Vacant now', 'number'), ('unit_days', 'Unit-days in period', 'number'),
                ('vacant_days', 'Vacant unit-days', 'number'), ('occupancy', 'Occupancy %', 'number'), ('loss', 'Vacancy loss (asking rent)', 'number')], rows

    def rent_sqft(run):
        leases = scope(run, 'lease', Lease).filter(status__in=LIVE).select_related('unit__building', 'unit__unit_type')
        units = scope(run, 'unit', Unit).filter(status__in=VACANT).select_related('building', 'unit_type')
        data = defaultdict(lambda: {'let': [], 'ask': []})
        for l in leases:
            r = sqft(l)
            if r is not None and l.unit_id:
                for t in (l.unit.unit_type.name if l.unit.unit_type_id else 'No type', 'All types'):
                    data[(l.unit.building.name, t)]['let'].append(r)
        for u in units:
            area = float(u.rentable_area or u.area or 0)
            if area > 0 and u.rent:
                for t in (u.unit_type.name if u.unit_type_id else 'No type', 'All types'):
                    data[(u.building.name, t)]['ask'].append(float(u.rent) / area)
        rows = [{'building': b, 'unit_type': t, 'leases': len(v['let']), 'avg': round(sum(v['let']) / len(v['let']), 2) if v['let'] else None,
                 'min': round(min(v['let']), 2) if v['let'] else None, 'max': round(max(v['let']), 2) if v['let'] else None,
                 'vacant': len(v['ask']), 'asking': round(sum(v['ask']) / len(v['ask']), 2) if v['ask'] else None}
                for (b, t), v in sorted(data.items(), key=lambda x: (x[0][0], x[0][1] != 'All types', x[0][1]))]
        return ([('building', 'Building', 'text'), ('unit_type', 'Unit type', 'text'), ('leases', 'Active leases', 'number'), ('avg', 'Rent / sq ft (average)', 'number'),
                 ('min', 'Rent / sq ft (min)', 'number'), ('max', 'Rent / sq ft (max)', 'number'), ('vacant', 'Vacant units', 'number'), ('asking', 'Asking rent / sq ft (vacant)', 'number')],
                rows, {'no_totals': ('leases', 'avg', 'min', 'max', 'vacant', 'asking')})

    def renewal(run):
        f, t = run.date_from, run.date_to
        qs = scope(run, 'lease', Lease).select_related('unit__building')
        ended = {l.pk: l for l in qs.filter(status__in=('renewed', 'ended', 'terminated', 'amended'), end__gte=f, end__lte=t)}
        renewals = {l.previous_id: l for l in qs.filter(change='renewal', previous__isnull=False, start__gte=f, start__lte=t).exclude(status='cancelled')}
        for l in qs.filter(pk__in=[k for k in renewals if k not in ended]):
            ended[l.pk] = l
        renewals.update({l.previous_id: l for l in Lease.objects.filter(previous_id__in=list(ended), change='renewal').exclude(status='cancelled') if l.previous_id not in renewals})
        data = defaultdict(lambda: {'expired': 0, 'renewed': 0, 'left': 0, 'changes': [], 'renewed_rent': 0.0, 'lost_rent': 0.0, '_id': None})
        for l in ended.values():
            d_ = data[l.unit.building.name if l.unit_id else 'No building']
            d_['_id'] = l.unit.building_id if l.unit_id else None
            d_['expired'] += 1
            n = renewals.get(l.pk)
            if n is not None or l.status == 'renewed':
                d_['renewed'] += 1
                if n is not None:
                    d_['renewed_rent'] += float(n.annual_rent or 0)
                    if l.annual_rent:
                        d_['changes'].append(100 * (float(n.annual_rent or 0) - float(l.annual_rent)) / float(l.annual_rent))
            else:
                d_['left'] += 1
                d_['lost_rent'] += float(l.annual_rent or 0)
        rows = [{'building': b, 'expired': v['expired'], 'renewed': v['renewed'], 'left': v['left'], 'rate': round(100 * v['renewed'] / v['expired'], 1) if v['expired'] else 0,
                 'change': round(sum(v['changes']) / len(v['changes']), 1) if v['changes'] else None, 'renewed_rent': round(v['renewed_rent'], 2), 'lost_rent': round(v['lost_rent'], 2),
                 '_url': f"{page}r/lease?status=renewed"} for b, v in sorted(data.items())]
        return [('building', 'Building', 'text'), ('expired', 'Leases ended', 'number'), ('renewed', 'Renewed', 'number'), ('left', 'Left', 'number'), ('rate', 'Renewal %', 'number'),
                ('change', 'Rent change on renewal %', 'number'), ('renewed_rent', 'Renewed annual rent', 'number'), ('lost_rent', 'Annual rent lost', 'number')], rows

    def months(f, t):
        d = f.replace(day=1)
        while d <= t:
            nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
            yield d, min(nxt - timedelta(days=1), t)
            d = nxt

    def collection(run):
        f, t = run.date_from, run.date_to
        bills = list(live_bills(run).filter(due_date__lte=t).values('id', 'due_date', 'total'))
        allocs = defaultdict(list)
        # v1.106.16 (QA 12, B15-05) what was received against the chosen bills, whatever branch the receipt carries – the bill decides.
        # Before, a receipt of another branch than its bill was in neither (collected 10,387.39 for the company, 6,022.39 for the branches)
        from zeo.appkit.engine import unscoped as _uns
        for x in _uns(lambda: list(Allocation.objects.filter(bill_id__in=[b['id'] for b in bills], receipt__status='posted')
                                   .values('bill_id', 'amount', 'receipt__received_on', 'receipt__method')))():
            allocs[x['bill_id']].append((x['receipt__received_on'], float(x['amount'] or 0), x['receipt__method']))
        rows = []
        for ms, me in months(f, t):
            billed = sum(float(b['total'] or 0) for b in bills if ms <= b['due_date'] <= me)
            got = sum(v for al in allocs.values() for d, v, m in al if ms <= d <= me and m != 'credit')
            overdue = sum(max(float(b['total'] or 0) - sum(v for d, v, m in allocs.get(b['id'], ()) if d <= me), 0) for b in bills if b['due_date'] <= me)
            rows.append({'month': ms.strftime('%Y-%m'), 'billed': round(billed, 2), 'collected': round(got, 2), 'efficiency': round(100 * got / billed, 1) if billed else None,
                         'overdue': round(overdue, 2), '_url': f'{page}r/bill?status=issued'})
        return ([('month', 'Month', 'text'), ('billed', 'Billed (due in month)', 'number'), ('collected', 'Collected', 'number'), ('efficiency', 'Collection efficiency %', 'number'),
                 ('overdue', 'Overdue at month end', 'number')], rows, {'no_totals': ('overdue',)})

    def deposits(run):
        qs = list(scope(run, 'lease', Lease).filter(status__in=('active', 'notice', 'ended', 'terminated')).select_related('unit__building', 'party'))
        return _deposits_rest(run, qs)

    @unit_wise
    def _deposits_rest(run, qs):
        # v1.106.13 (B12-14) the deposit bills, move-outs, refunds and receipts of the chosen leases whatever their branch (billed 49,500.00
        # for the company, 44,100.00 for the branches)
        ids = [l.pk for l in qs]
        dep = defaultdict(lambda: [0.0, 0.0])
        for x in Bill.objects.filter(lease_id__in=ids, charge__kind='deposit', is_credit=False).exclude(status__in=('draft', 'void')).values('lease_id').annotate(b=Sum('total'), p=Sum('paid')):
            dep[x['lease_id']] = [float(x['b'] or 0), float(x['p'] or 0)]
        mo = {}
        for m in MoveOut.objects.filter(lease_id__in=ids).exclude(status='cancelled').order_by('move_out_on'):
            mo[m.lease_id] = m
        rf = defaultdict(lambda: {'paid': 0.0, 'status': ''})
        for r in Refund.objects.filter(lease_id__in=ids, kind='deposit').exclude(status='rejected').order_by('id'):
            rf[r.lease_id]['status'] = r.get_status_display()
            if r.status == 'paid':
                rf[r.lease_id]['paid'] += float(r.amount or 0)
        rows = []
        for l in qs:
            billed, paid = dep[l.pk]
            m = mo.get(l.pk)
            ded = float(m.deductions or 0) if m else 0.0
            refund_due = float(m.refund or 0) if m else 0.0
            # v1.106.5 the deposit held = paid − applied to the bills at move-out − refunded, never below zero (deductions on an unpaid
            # deposit showed a negative liability)
            applied = float(Receipt.objects.filter(method='deposit', status='posted', allocations__bill__lease_id=l.pk).distinct().aggregate(s=Sum('amount'))['s'] or 0)
            held = round(max(0.0, paid - applied - rf[l.pk]['paid']), 2)
            rows.append({'lease': l.number, 'building': l.unit.building.name if l.unit_id else '', 'unit': l.unit.unit_no if l.unit_id else '', 'tenant': l.party.name if l.party_id else '',
                         'status': l.get_status_display(), 'deposit': float(l.deposit or 0), 'billed': billed, 'paid': paid, 'deductions': ded, 'refund_due': refund_due,
                         'refunded': rf[l.pk]['paid'], 'refund_status': rf[l.pk]['status'] or (m.get_status_display() if m else ''), 'held': held,
                         '_url': f'{page}r/lease/{l.pk}', '_m': l._meta.label, '_id': l.pk})
        if rows:
            rows.append({'lease': 'Total', **{k: round(sum(r[k] for r in rows), 2) for k in ('deposit', 'billed', 'paid', 'deductions', 'refund_due', 'refunded', 'held')}})
        return ([('lease', 'Lease', 'text'), ('building', 'Building', 'text'), ('unit', 'Unit', 'text'), ('tenant', 'Tenant', 'text'), ('status', 'Lease status', 'text'),
                 ('deposit', 'Deposit (lease)', 'number'), ('billed', 'Deposit billed', 'number'), ('paid', 'Deposit paid', 'number'), ('deductions', 'Deductions', 'number'),
                 ('refund_due', 'Refund due (move-out)', 'number'), ('refunded', 'Refunded', 'number'), ('refund_status', 'Refund status', 'text'), ('held', 'Liability held', 'number')],
                rows, {'no_totals': ('deposit', 'billed', 'paid', 'deductions', 'refund_due', 'refunded', 'held'), 'filters': ['building', 'status', 'refund_status']})

    def commissions(run):
        qs = scope(run, 'commission', Commission).filter(Q(created_at__date__gte=run.date_from, created_at__date__lte=run.date_to) | Q(created_at__isnull=True)).select_related('agent', 'broker')
        data = defaultdict(lambda: {'deals': 0, 'pending': 0.0, 'approved': 0.0, 'paid': 0.0, 'rejected': 0.0, 'reversed': 0.0, '_url': ''})
        for c in qs:
            if c.broker_id:
                k, kind, url = c.broker.name, 'Broker', f'{page}r/commission?broker={c.broker_id}'
            else:
                k, kind, url = nm(c.agent) or 'Unassigned', 'Agent', f'{page}r/commission?agent={c.agent_id}' if c.agent_id else f'{page}r/commission'
            d_ = data[(k, kind)]
            d_['deals'] += 1
            d_['_url'] = url
            d_['pending' if c.status in ('waiting', 'pending') else c.status] += float(c.amount or 0)
        rows = [{'name': k, 'kind': kind, **{x: (round(y, 2) if isinstance(y, float) else y) for x, y in v.items()}, 'total': round(v['pending'] + v['approved'] + v['paid'], 2)}
                for (k, kind), v in data.items()]
        rows.sort(key=lambda r: -r['total'])
        return [('name', 'Agent / broker', 'text'), ('kind', 'Kind', 'text'), ('deals', 'Deals', 'number'), ('pending', 'Pending', 'number'), ('approved', 'Approved', 'number'),
                ('paid', 'Paid', 'number'), ('reversed', 'Reversed', 'number'), ('rejected', 'Rejected', 'number'), ('total', 'Earned (pending + approved + paid)', 'number')], rows

    @unit_wise
    def noi_rows(run, groups):
        """groups: {name: (units, valuation, url)} → NOI rows for the period. v1.106.13 (B12-14) the bills of the units, whatever their branch
        (before: NOI by building lost the rent and expenses billed under another branch – rent 4,825.89 for the company, 2,989.60 for the
        branches; expenses 10,587.00 against 0.00)"""
        f, t = run.date_from, run.date_to
        days = (t - f).days + 1
        bills = unit_bills([u for g in groups.values() for u in g[0]])
        rows = []
        for name, (units, valuation, url) in sorted(groups.items()):
            ub = bills.filter(unit__in=units)
            rent = sum(collected(run, ub.filter(party__isnull=False, charge__kind__in=('rent', 'service', 'utility'))).values())
            exp = float(ub.filter(owner__isnull=False, charge__kind__in=('maintenance', 'service'), due_date__gte=f, due_date__lte=t).aggregate(v=Sum('total'))['v'] or 0)
            po = 0.0
            for p in PurchaseOrder.objects.filter(status__in=('received', 'invoiced', 'paid'), charge_to='company').filter(Q(unit__in=units) | Q(building__units__in=units)).distinct():
                d = p.ordered_on or (p.created_at.date() if p.created_at else None)
                if d is None or f <= d <= t:
                    po += float(p.invoice_amount if p.invoice_amount is not None else p.total or 0)
            noi = rent - exp - po
            annual = noi * 365 / days if days else noi
            rows.append({'name': name, 'units': len(units), 'rent': round(rent, 2), 'expenses': round(exp, 2), 'purchases': round(po, 2), 'noi': round(noi, 2),
                         'annualised': round(annual, 2), 'valuation': round(valuation, 2) if valuation else None,
                         'yield': round(100 * annual / valuation, 2) if valuation else None, '_url': url})
        return rows

    def noi(run):
        units = list(scope(run, 'unit', Unit).select_related('building'))
        groups = {}
        for u in units:
            b = u.building
            g = groups.setdefault(b.name, [[], 0.0, f'{page}r/building/{b.pk}', b])
            g[0].append(u)
            g[1] += float(u.valuation or 0)
        rows = noi_rows(run, {k: (g[0], g[1] or float(g[3].valuation or 0), g[2]) for k, g in groups.items()})
        for r in rows:
            r['building'] = r.pop('name')
        return ([('building', 'Building', 'text'), ('units', 'Units', 'number'), ('rent', 'Rent collected', 'number'), ('expenses', 'Owner-side expenses', 'number'),
                 ('purchases', 'Vendor purchases (company)', 'number'), ('noi', 'NOI', 'number'), ('annualised', 'NOI annualised', 'number'), ('valuation', 'Valuation', 'number'),
                 ('yield', 'Yield %', 'number')], rows, {'no_totals': ('yield',)})

    def portfolio(run):
        units = list(scope(run, 'unit', Unit).select_related('building__project'))
        vac = vacancy(run, units)
        return _portfolio_rest(run, units, vac, None)

    @unit_wise
    def _portfolio_rest(run, units, vac, leases):
        # v1.106.13 (B12-14) the leases and bills of the chosen units whatever their branch (rent roll 25,548.00 for the company, 8,400.00 for
        # the branches: a lease of another branch than its unit was in neither)
        leases = Lease.objects.filter(status__in=LIVE, unit__in=units).select_related('unit')
        bills = unit_bills(units)
        got = collected(run, bills)
        today = _zt_today()
        over = {x['unit_id']: float(x['v'] or 0) for x in bills.filter(status__in=('issued', 'part_paid'), due_date__lt=today).values('unit_id').annotate(v=Sum('total') - Sum('paid'))}
        bill_unit = {x['id']: x['unit_id'] for x in bills.filter(id__in=got).values('id', 'unit_id')}
        groups = defaultdict(lambda: {'units': [], 'let': 0, 'rent_roll': 0.0, 'collected': 0.0, 'overdue': 0.0, 'loss': 0.0, 'sqft': [], 'valuation': 0.0, '_url': ''})
        by_unit = {}
        for u in units:
            b = u.building
            k = b.project.name if b.project_id else b.name
            g = groups[k]
            g['_url'] = f'{page}r/project/{b.project_id}' if b.project_id else f'{page}r/building/{b.pk}'
            g['units'].append(u)
            g['let'] += u.status in ('let', 'notice')
            g['overdue'] += over.get(u.pk, 0)
            g['loss'] += vac[u.pk][1]
            by_unit[u.pk] = k
        for bid, v in got.items():
            k = by_unit.get(bill_unit.get(bid))
            if k:
                groups[k]['collected'] += v
        for l in leases:
            k = by_unit.get(l.unit_id)
            if k:
                groups[k]['rent_roll'] += float(l.annual_rent or 0)
                r = sqft(l)
                if r is not None:
                    groups[k]['sqft'].append(r)
        rows = [{'project': k, 'units': len(g['units']), 'occupancy': round(100 * g['let'] / len(g['units']), 1) if g['units'] else 0, 'rent_roll': round(g['rent_roll'], 2),
                 'collected': round(g['collected'], 2), 'overdue': round(g['overdue'], 2), 'loss': round(g['loss'], 2),
                 'sqft': round(sum(g['sqft']) / len(g['sqft']), 2) if g['sqft'] else None, '_url': g['_url']} for k, g in sorted(groups.items())]
        return ([('project', 'Project / building', 'text'), ('units', 'Units', 'number'), ('occupancy', 'Occupancy %', 'number'), ('rent_roll', 'Annual rent roll', 'number'),
                 ('collected', 'Collected in period', 'number'), ('overdue', 'Overdue', 'number'), ('loss', 'Vacancy loss', 'number'), ('sqft', 'Average rent / sq ft', 'number')],
                rows, {'no_totals': ('sqft',)})

    def consumption(run):
        meters = list(scope(run, 'meter', Meter).select_related('building', 'unit__building'))
        # v1.106.13 (QA 12, B12-08): the readings of the chosen meters, whatever branch a reading carries – the meter decides the branch.
        # Before, under a branch the readings of another branch were dropped (20 readings for the company, 8 for the three branches)
        from zeo.appkit.engine import unscoped as _uns
        rd = _uns(lambda: {x['meter_id']: x for x in MeterReading.objects.filter(meter_id__in=[m.pk for m in meters], read_on__gte=run.date_from, read_on__lte=run.date_to)
                           .values('meter_id').annotate(n=Count('id'), c=Sum('consumption'), v=Sum('amount', filter=Q(status='billed')),
                                                        u=Count('id', filter=Q(unusual=True)), last=Max('read_on'))})()
        rows = []
        for m in meters:
            x = rd.get(m.pk)
            if x is None:
                continue
            b = m.building or (m.unit.building if m.unit_id else None)
            rows.append({'building': b.name if b else '', 'unit': m.unit.unit_no if m.unit_id else ('Shared' if m.shared else 'Common area'), 'kind': m.get_kind_display(), 'meter': m.meter_no,
                         'readings': x['n'], 'consumption': float(x['c'] or 0), 'unit_name': m.unit_name, 'amount': float(x['v'] or 0), 'unusual': x['u'], 'last_read': x['last'],
                         '_url': f'{page}r/meter/{m.pk}', '_m': m._meta.label, '_id': m.pk})
        rows.sort(key=lambda r: (r['building'], r['unit'], r['kind']))
        return ([('building', 'Building', 'text'), ('unit', 'Unit', 'text'), ('kind', 'Kind', 'text'), ('meter', 'Meter no.', 'text'), ('readings', 'Readings', 'number'),
                 ('consumption', 'Consumption', 'number'), ('unit_name', 'Unit', 'text'), ('amount', 'Amount billed', 'number'), ('unusual', 'Unusual readings', 'number'),
                 ('last_read', 'Last reading', 'date')], rows, {'filters': ['building', 'kind']})

    def listings(run):
        today = _zt_today()
        rows = []
        for l in scope(run, 'listing', Listing).exclude(status='draft').select_related('unit__building', 'agent'):
            days = None
            if l.publish_from and l.status in ('published', 'withdrawn'):
                days = max((min(l.publish_to or today, today) - l.publish_from).days + 1, 0)
            rows.append({'listing': l.number, 'title': l.title, 'unit': l.unit.label if l.unit_id else '', 'kind': l.get_kind_display(), 'status': l.get_status_display(),
                         'price': float(l.price or 0), 'published_on': l.publish_from, 'days': days, 'views': l.views, 'enquiries': l.enquiries,
                         'enquiry_rate': round(100 * l.enquiries / l.views, 1) if l.views else None, 'price_changes': len(l.price_history or []),
                         'unit_status': l.unit.get_status_display() if l.unit_id else '', 'agent': nm(l.agent), 'channels': ', '.join(l.channels or []),
                         '_url': f'{page}r/listing/{l.pk}', '_m': l._meta.label, '_id': l.pk})
        rows.sort(key=lambda r: -(r['enquiries'] or 0))
        return ([('listing', 'Listing', 'text'), ('title', 'Title', 'text'), ('unit', 'Unit', 'text'), ('kind', 'For', 'text'), ('status', 'Status', 'text'), ('price', 'Price', 'number'),
                 ('published_on', 'Published on', 'date'), ('days', 'Days published', 'number'), ('views', 'Views', 'number'), ('enquiries', 'Enquiries', 'number'),
                 ('enquiry_rate', 'Enquiries per 100 views', 'number'), ('price_changes', 'Price changes', 'number'), ('unit_status', 'Unit status', 'text'), ('agent', 'Agent', 'text'),
                 ('channels', 'Channels', 'text')], rows, {'no_totals': ('price', 'days', 'enquiry_rate'), 'filters': ['status', 'kind', 'unit_status', 'agent']})

    def tourism(run):
        """v1.106.5 holiday homes: the Tourism Dirham per stay of the period (nights × bedrooms × the rate), the guests' registration and the channel commission"""
        rows = []
        qs = scope(run, 'booking', Booking).filter(check_in__gte=run.date_from, check_in__lte=run.date_to).exclude(status='cancelled').select_related('unit__building', 'party')
        for b in qs.order_by('check_in'):
            rows.append({'booking': b.number, 'unit': b.unit.label if b.unit_id else '', 'building': b.unit.building.name if b.unit_id and b.unit.building_id else '',
                         'guest': b.party.name if b.party_id else '', 'channel': b.get_channel_display(), 'check_in': b.check_in, 'nights': b.nights, 'rooms': b.rooms,
                         'room_nights': (b.nights or 0) * (b.rooms or 0), 'tourism_fee': float(b.tourism_fee or 0), 'stay': float(b.total or 0),
                         'commission': float(b.channel_commission or 0), 'registered': 'Yes' if b.guests_registered_on else 'No', 'status': b.get_status_display(),
                         '_url': f'{page}r/booking/{b.pk}', '_m': b._meta.label, '_id': b.pk})
        return ([('booking', 'Booking', 'text'), ('unit', 'Unit', 'text'), ('building', 'Building', 'text'), ('guest', 'Guest', 'text'), ('channel', 'Channel', 'text'),
                 ('check_in', 'Check-in', 'date'), ('nights', 'Nights', 'number'), ('rooms', 'Bedrooms', 'number'), ('room_nights', 'Bedroom-nights', 'number'),
                 ('tourism_fee', 'Tourism Dirham', 'number'), ('stay', 'Stay (before VAT)', 'number'), ('commission', 'Channel commission', 'number'),
                 ('registered', 'Guests registered', 'text'), ('status', 'Status', 'text')], rows, {'filters': ['building', 'channel', 'registered', 'status']})

    return {'prop-occupancy': ('Occupancy by building', 'Property', 'Units per building by status and occupancy %.', occupancy, None, codes),
            'prop-rent-roll': ('Rent roll', 'Property', 'Every active lease with tenant, dates and annual rent.', rent_roll, None, codes),
            'prop-aged': ('Aged receivables', 'Property', 'Unpaid billing records per tenant / buyer by days overdue.', aged, None, codes),
            # v1.40.0 analytics
            'prop-vacancy': ('Vacancy loss', 'Property', 'Vacant unit-days per building in the period, occupancy % and the rent lost at the asking rent.', vacancy_loss, 'year', codes),
            'prop-rent-sqft': ('Rent per sq ft', 'Property', 'Annual rent per rentable sq ft of the active leases per building and unit type (average, min, max) and the asking rent of the vacant units.', rent_sqft, None, codes),
            'prop-renewal': ('Renewal rate', 'Property', 'Leases that ended in the period per building: renewed vs left, renewal % and the average rent change on renewal.', renewal, 'year', codes),
            'prop-collection': ('Collection efficiency', 'Property', 'Per month: billed (due in the month) vs collected, efficiency % and the overdue amount at month end.', collection, 'year', fin),
            'prop-deposits': ('Deposit register', 'Property', 'Security deposit per lease: billed, paid, move-out deductions, refund and the liability held.', deposits, None, fin),
            'prop-commissions': ('Commission report', 'Property', 'Commissions raised in the period per agent and external broker: pending, approved, paid, reversed.', commissions, 'year',
                                 [a.code(r) for r in ('prop_manager', 'prop_commission', 'prop_finance', 'prop_viewer')]),
            'prop-noi': ('NOI and yield', 'Property', 'Per building: rent collected less owner-side expenses and company purchases = net operating income; annualised and as yield % on the valuation.', noi, 'year', fin),
            'prop-tourism': ('Tourism Dirham', 'Property', 'Holiday home stays of the period: nights, bedrooms, the Tourism Dirham to pay over, the guests\' registration and the channel commission.', tourism, 'month', fin),   # v1.106.5
            'prop-portfolio': ('Portfolio comparison', 'Property', 'One row per project (or building): units, occupancy, rent roll, collected, overdue, vacancy loss and rent per sq ft.', portfolio, 'year', codes),
            'prop-consumption': ('Utility consumption', 'Property', 'Per meter: readings in the period, consumption, amount billed and unusual readings.', consumption, 'year', codes),
            'prop-listings': ('Listings performance', 'Property', 'Every listing: days published, views, enquiries, price changes and the unit status.', listings, None, codes)}


def _maintenance(a):
    codes = [a.code(r) for r, _ in a.roles]

    def sla(run):
        qs = _branch_pick(run, a.regs['work_order'].scope(run.request), 'branch').filter(created_at__date__gte=run.date_from, created_at__date__lte=run.date_to)
        data = defaultdict(lambda: {'orders': 0, 'closed': 0, 'on_time': 0, 'cost': 0.0})
        for w in qs.select_related('category'):
            k = w.category.name if w.category_id else 'No category'
            d = data[k]
            d['orders'] += 1
            if w.status in ('done', 'closed'):
                d['closed'] += 1
                if getattr(w, 'done_at', None) and w.resolve_due and w.done_at <= w.resolve_due:
                    d['on_time'] += 1
            d['cost'] += float(getattr(w, 'cost', 0) or 0)
        rows = [{'category': k, **v, 'on_time_pct': round(100 * v['on_time'] / v['closed'], 1) if v['closed'] else 0} for k, v in data.items()]
        rows.sort(key=lambda r: -r['orders'])
        return [('category', 'Category', 'text'), ('orders', 'Work orders', 'number'), ('closed', 'Closed', 'number'),
                ('on_time_pct', 'Fixed on time %', 'number'), ('cost', 'Cost', 'number')], rows

    def technicians(run):
        qs = _branch_pick(run, a.regs['work_order'].scope(run.request), 'branch').filter(created_at__date__gte=run.date_from, created_at__date__lte=run.date_to)
        data = defaultdict(lambda: {'assigned': 0, 'closed': 0, 'open': 0})
        for w in qs.select_related('technician'):
            t = w.technician
            k = ' '.join(x for x in (getattr(t, 'emp_first_name', ''), getattr(t, 'emp_last_name', '')) if x) or (w.vendor.name if getattr(w, 'vendor_id', None) else 'Not assigned')
            data[k]['assigned'] += 1
            data[k]['closed' if w.status in ('done', 'closed') else 'open'] += 1
        rows = sorted(({'technician': k, **v} for k, v in data.items()), key=lambda r: -r['assigned'])
        return [('technician', 'Technician / vendor', 'text'), ('assigned', 'Work orders', 'number'), ('closed', 'Closed', 'number'), ('open', 'Open', 'number')], rows

    return {'mnt-sla': ('Work orders by category and SLA', 'Maintenance', 'Work orders raised in the period per category: closed, fixed on time and cost.', sla, 'year', codes),
            'mnt-technicians': ('Technician workload', 'Maintenance', 'Work orders raised in the period per technician or vendor.', technicians, 'year', codes)}


def _people(a):
    from ZeoPeople.models import Enrolment, Recognition, Survey, SurveyResponse, Review360
    codes = [a.code(r) for r, _ in a.roles]
    page = SLUG_PAGE['people']

    def benefits_cost(run):
        qs = _branch_pick(run, a.regs['enrolment'].scope(run.request), 'branch').filter(status='active').select_related('plan')
        data = defaultdict(lambda: {'enrolled': 0, 'employee_share': 0.0, 'employer_cost': 0.0})
        for e in qs:
            d_ = data[e.plan.name]
            d_['enrolled'] += 1
            d_['employee_share'] += float(e.employee_cost or 0)
            d_['employer_cost'] += float(e.plan.employer_cost or 0)
        rows = [{'plan': k, **{x: round(y, 2) for x, y in v.items()}, 'total_month': round(v['employee_share'] + v['employer_cost'], 2), 'total_year': round(12 * (v['employee_share'] + v['employer_cost']), 2)} for k, v in data.items()]
        return [('plan', 'Plan', 'text'), ('enrolled', 'Enrolled', 'number'), ('employee_share', 'Employee share / month', 'number'), ('employer_cost', 'Employer cost / month', 'number'),
                ('total_month', 'Total / month', 'number'), ('total_year', 'Total / year', 'number')], rows

    def engagement(run):
        rows = []
        for s in _branch_pick(run, a.regs['survey'].scope(run.request), 'branch').exclude(status='draft'):
            rs = list(s.responses.all())
            favs = []
            for i, q in enumerate(s.questions or []):
                if q.get('type') == 'rating':
                    nums = [float(r.answers[i]) for r in rs if i < len(r.answers or []) and str(r.answers[i]).replace('.', '').isdigit()]
                    if nums:
                        favs.append(100 * sum(1 for n in nums if n >= 4) / len(nums))
            from ZeoPeople.app import audience
            tot = audience(s).count()
            rows.append({'survey': s.title, 'kind': s.get_kind_display(), 'status': s.get_status_display(), 'responses': len(rs), 'invited': tot,
                         'rate': round(100 * len(rs) / tot, 1) if tot else 0, 'engagement': round(sum(favs) / len(favs)) if favs else None,
                         '_url': f'{page}survey/{s.pk}/results', '_m': s._meta.label, '_id': s.pk})
        return [('survey', 'Survey', 'text'), ('kind', 'Kind', 'text'), ('status', 'Status', 'text'), ('responses', 'Responses', 'number'), ('invited', 'Invited', 'number'),
                ('rate', 'Response %', 'number'), ('engagement', 'Favourable %', 'number')], rows

    def leaders(run):
        qs = _branch_pick(run, a.regs['recognition'].scope(run.request), 'branch').filter(status='published', created_at__date__gte=run.date_from, created_at__date__lte=run.date_to)
        data = defaultdict(lambda: {'received': 0, 'points': 0, 'given': 0})
        for r in qs.select_related('employee', 'given_by'):
            k = ' '.join(x for x in (getattr(r.employee, 'emp_first_name', ''), getattr(r.employee, 'emp_last_name', '')) if x)
            data[k]['received'] += 1
            data[k]['points'] += r.points
            if r.given_by_id:
                g = ' '.join(x for x in (getattr(r.given_by, 'emp_first_name', ''), getattr(r.given_by, 'emp_last_name', '')) if x)
                data[g]['given'] += 1
        rows = sorted(({'employee': k, **v} for k, v in data.items()), key=lambda r: -r['points'])
        return [('employee', 'Employee', 'text'), ('received', 'Recognitions received', 'number'), ('points', 'Points', 'number'), ('given', 'Given to others', 'number')], rows

    def reviews(run):
        qs = _branch_pick(run, a.regs['review_360'].scope(run.request), 'branch').filter(status__in=('closed', 'shared')).select_related('employee')
        rows = []
        for r in qs:
            comps = (r.summary or {}).get('competencies', [])
            low = sorted([c for c in comps if c.get('avg')], key=lambda c: c['avg'])[:2]
            high = sorted([c for c in comps if c.get('avg')], key=lambda c: -c['avg'])[:2]
            rows.append({'employee': ' '.join(x for x in (r.employee.emp_first_name, r.employee.emp_last_name) if x), 'cycle': r.cycle_name, 'overall': float(r.overall or 0),
                         'strengths': ', '.join(c['name'] for c in high), 'to_develop': ', '.join(c['name'] for c in low), 'reviewers': r.reviewers.filter(status='done').count(),
                         '_url': f'{page}r/review_360/{r.pk}', '_m': r._meta.label, '_id': r.pk})
        rows.sort(key=lambda x: -x['overall'])
        return [('employee', 'Employee', 'text'), ('cycle', 'Cycle', 'text'), ('overall', 'Overall (1–5)', 'number'), ('strengths', 'Strengths', 'text'), ('to_develop', 'To develop', 'text'), ('reviewers', 'Reviewers', 'number')], rows

    return {'ppl-benefits-cost': ('Benefits cost by plan', 'People', 'Active enrolments per plan with the employee share and employer cost per month and year.', benefits_cost, None, codes),
            'ppl-engagement': ('Survey engagement', 'People', 'Every survey with response rate and favourable % (ratings of 4 and 5).', engagement, None, codes),
            'ppl-recognition-leaders': ('Recognition leaders', 'People', 'Recognitions and points per employee in the period, and how many each person gave.', leaders, 'year', codes),
            'ppl-360-summary': ('360° review summary', 'People', 'Closed reviews with the overall score, strongest and weakest competencies.', reviews, None, codes)}


def _crm_more(a):
    """v1.67.28 CRM release 2: ageing, win / loss, conversion, acquisition, retention, churn, lifetime value, follow-ups, forecasts,
    complaints, contracts, commissions, onboarding, enquiries, campaign ROI (ZeoCRM/general.py)."""
    out = _crm(a)
    try:
        from ZeoCRM.app import AI, GENERAL, MARKETING
        out.update(GENERAL['reports'](a))
        out.update(MARKETING['reports'](a))   # v1.67.29
        out.update(AI['reports'](a))          # v1.67.30
    except Exception:
        log.exception('CRM release 2 reports')
    return out


def _inventory(a):
    """v1.75.0 Inventory: stock and value at a date, ageing, stock ledger, Inventory ↔ GL reconciliation, reorder list, lots and expiry."""
    from ZeoInventory import services as S
    from ZeoInventory.models import ItemSetting, StockMove, Warehouse
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('inv_manager'), a.code('inv_accountant')]
    page = SLUG_PAGE['inventory']

    def whs(run):
        qs = Warehouse.objects.all()
        if run.branches is not None:   # v1.106.9 (F4) branches picked: their warehouses (one without a branch under "No branch")
            from zeo.appkit.engine import branch_q
            qs = qs.filter(branch_q(None, list(run.branches), 'branch', strict=getattr(run, 'branch_strict', False)))
        return list(qs)

    def _stock_cells(item, on, n_wh):
        """v1.107.15 (QA 12) the quantity and the value open the item's stock ledger for the year up to the day (its Closing line is the
        figure) – the click opened the warehouse. With more than one warehouse the ledger is of every warehouse, so the warehouse stays."""
        if n_wh != 1:
            return {}
        from DashboardManagement.reports import drill
        d = drill('inv-ledger', {'item': item}, **{'from': on.replace(month=1, day=1), 'to': on})
        return {'_cell': {'qty': d, 'value': d}}

    def valuation(run):
        on = run.date_to or _zt_today()
        ws = {w.pk: w for w in whs(run)}
        rows = []
        for r in S.valuation(on, group='item_warehouse'):
            w = ws.get(r.get('warehouse_id'))
            if w is None:
                continue
            rows.append({'warehouse': str(w), 'item': r['item'], 'qty': r['qty'], 'unit_cost': round(r['unit_cost'], 4), 'value': r['value'],
                         '_url': f'{page}r/warehouse/{w.pk}', **_stock_cells(r['item'], on, len(ws))})
        lvl = S.settings().costing_level
        notes = [f'Stock and value at {on:%d/%m/%Y} (valuation date up to it) – later postings do not change it; the total is the stock ledger closing and the ageing total.']
        if lvl != 'warehouse':
            notes.append(f'Costing per {lvl}: a warehouse holds its quantity at the item\'s {lvl} cost at that date.')
        return ([('warehouse', 'Warehouse', 'text'), ('item', 'Item', 'text'), ('qty', 'On hand', 'number'), ('unit_cost', 'Unit cost', 'number'),
                 ('value', 'Value', 'number')], rows, {'notes': notes, 'filters': ['warehouse', 'item'], 'no_totals': ('unit_cost',)})

    def company_only(run):
        """v1.106.9 (test 11, F4) a report of the company's stock as a whole (ageing by item, the GL tie, the clearing accounts): with
        branches picked it said the whole company's figures under each branch – now it says so and shows nothing"""
        if getattr(run, 'branch_strict', False):
            msg = ('This report is of the whole company – it is shown when every branch is chosen (the top bar). For a branch, use Stock on '
                   'hand and value or the Stock ledger.')
            return [('note', 'Note', 'text')], [{'note': msg}], {'notes': [msg]}
        return None

    def ageing(run):
        on = run.date_to or _zt_today()
        if company_only(run):
            return company_only(run)
        ag = S.ageing(on)
        cols = [('item', 'Item', 'text')] + [(f'b{i}', f'{lb} days', 'number') for i, lb in enumerate(ag['labels'])] + [('qty', 'On hand', 'number'), ('value', 'Value', 'number')]
        rows = []
        for r in ag['rows']:
            x = {'item': r['item'], 'qty': r['qty'], 'value': r['value']}
            for i, b in enumerate(r['buckets']):
                x[f'b{i}'] = b['value']
            rows.append(x)
        return cols, rows, {'notes': [f'Value of the stock held at {on:%d/%m/%Y} by the age of its first receipt (a transfer keeps the receipt date); '
                                      f'the total is the stock value at that date.']}

    def ledger(run):
        if run.branches is not None:
            return ledger_by_warehouse(run)
        w = None
        led = S.stock_ledger(run.date_from, run.date_to)
        allowed = {x.code for x in whs(run)}
        rows = []
        for it in led['items']:
            rows.append({'date': run.date_from, 'document': '', 'kind': 'Opening', 'warehouse': '', 'item': it['item'], 'lot': '', 'qty': float(it['opening_qty']),
                         'value': float(it['opening_value']), 'balance_qty': float(it['opening_qty']), 'balance_value': float(it['opening_value'])})
            for r in it['rows']:
                if r['warehouse'] and run.branches is not None and r['warehouse'] not in allowed:
                    continue
                rows.append({'date': r['date'], 'document': r['document'], 'kind': r['kind'], 'warehouse': r['warehouse'], 'item': r['item'], 'lot': r['lot'],
                             'qty': float(r['qty']), 'value': float(r['value']), 'balance_qty': float(r['balance_qty']), 'balance_value': float(r['balance_value']),
                             '_url': f'{page}r/doc/{r["doc_id"]}' if r.get('doc_id') else (f'{page}r/landed/{r["landed_id"]}' if r.get('landed_id') else '')})
            rows.append({'date': run.date_to, 'document': '', 'kind': 'Closing', 'warehouse': '', 'item': it['item'], 'lot': '', 'qty': float(it['closing_qty']),
                         'value': float(it['closing_value']), 'balance_qty': float(it['closing_qty']), 'balance_value': float(it['closing_value'])})
        return ([('date', 'Date', 'date'), ('document', 'Document', 'text'), ('kind', 'Movement', 'text'), ('warehouse', 'Warehouse', 'text'), ('item', 'Item', 'text'),
                 ('lot', 'Lot / serial', 'text'), ('qty', 'Quantity', 'number'), ('value', 'Value', 'number'), ('balance_qty', 'Balance quantity', 'number'),
                 ('balance_value', 'Balance value', 'number')], rows,   # v1.79.3 every row (before: the first 30,000)
                {'filters': ['kind', 'warehouse', 'item'], 'no_totals': ('qty', 'value', 'balance_qty', 'balance_value'),
                 'notes': [f'Opening at {run.date_from:%d/%m/%Y}, every movement and every cost-only entry (landed cost, revaluation, cost adjustment) on its valuation date; '
                           f'the closing ({led["closing_value"]:,.2f} in all) is the stock value at {run.date_to:%d/%m/%Y}.']})

    def ledger_by_warehouse(run):
        """v1.106.13 (QA 12, B12-16) the stock ledger of the branches picked: each warehouse of them with its own opening, moves, cost amounts
        booked on it (the service leaves the warehouse blank on those), running balance and closing. Before, a branch showed
        the company's opening, closing and running balances and every cost-only entry (a 6,451,200.00 revaluation under each branch)"""
        rows, closing = [], 0.0
        for w in sorted(whs(run), key=lambda x: x.code):
            led = S.stock_ledger(run.date_from, run.date_to, warehouse=w)
            closing += float(led['closing_value'])
            for it in led['items']:
                if not (it['opening_qty'] or it['opening_value'] or it['rows'] or it['closing_qty'] or it['closing_value']):
                    continue
                rows.append({'date': run.date_from, 'document': '', 'kind': 'Opening', 'warehouse': w.code, 'item': it['item'], 'lot': '', 'qty': float(it['opening_qty']),
                             'value': float(it['opening_value']), 'balance_qty': float(it['opening_qty']), 'balance_value': float(it['opening_value'])})
                for r in it['rows']:
                    rows.append({'date': r['date'], 'document': r['document'], 'kind': r['kind'], 'warehouse': r['warehouse'] or w.code, 'item': r['item'], 'lot': r['lot'],
                                 'qty': float(r['qty']), 'value': float(r['value']), 'balance_qty': float(r['balance_qty']), 'balance_value': float(r['balance_value']),
                                 '_url': f'{page}r/doc/{r["doc_id"]}' if r.get('doc_id') else (f'{page}r/landed/{r["landed_id"]}' if r.get('landed_id') else '')})
                rows.append({'date': run.date_to, 'document': '', 'kind': 'Closing', 'warehouse': w.code, 'item': it['item'], 'lot': '', 'qty': float(it['closing_qty']),
                             'value': float(it['closing_value']), 'balance_qty': float(it['closing_qty']), 'balance_value': float(it['closing_value'])})
        return ([('date', 'Date', 'date'), ('document', 'Document', 'text'), ('kind', 'Movement', 'text'), ('warehouse', 'Warehouse', 'text'), ('item', 'Item', 'text'),
                 ('lot', 'Lot / serial', 'text'), ('qty', 'Quantity', 'number'), ('value', 'Value', 'number'), ('balance_qty', 'Balance quantity', 'number'),
                 ('balance_value', 'Balance value', 'number')], rows,
                {'filters': ['kind', 'warehouse', 'item'], 'no_totals': ('qty', 'value', 'balance_qty', 'balance_value'),
                 'notes': [f'Each warehouse of the branches chosen: opening at {run.date_from:%d/%m/%Y}, its movements and the cost amounts booked on it, and its '
                           f'closing ({closing:,.2f} in all) at {run.date_to:%d/%m/%Y}.']})

    def reconciliation(run):
        on = run.date_to or _zt_today()
        if company_only(run):
            return company_only(run)
        rec = S.reconciliation(on)
        # v1.106.13 (B12-11) GL balance = the ledger; the stock journals waiting in the outbox are "Not yet in the GL"
        rows = [{'account': r['account'], 'valuation': r['valuation'], 'gl': r.get('ledger', r['gl']), 'unposted': round(r['unposted'] + r.get('waiting', 0), 2),
                 'difference': r['difference'], 'note': r['note']} for r in rec['rows']]
        return ([('account', 'Inventory account', 'text'), ('valuation', 'Stock valuation', 'number'), ('gl', 'GL balance', 'number'),
                 ('unposted', 'Not yet in the GL', 'number'), ('difference', 'Difference', 'number'), ('note', 'Note', 'text')], rows,
                {'notes': [f'At {on:%d/%m/%Y}; {"perpetual" if rec["mode"] == "perpetual" else "periodic"} accounting. GRNI {rec["grni"]["account"]}: {rec["grni"]["gl"]:,.2f}.']})

    def movement(run):
        rows = [{'item': r['item'], 'opening_qty': float(r['opening_qty']), 'opening_value': float(r['opening_value']), 'in_qty': float(r['in_qty']),
                 'in_value': float(r['in_value']), 'out_qty': float(r['out_qty']), 'out_value': float(r['out_value']), 'closing_qty': float(r['closing_qty']),
                 'closing_value': float(r['closing_value'])} for r in S.movement_summary(run.date_from, run.date_to)]
        return ([('item', 'Item', 'text'), ('opening_qty', 'Opening quantity', 'number'), ('opening_value', 'Opening value', 'number'), ('in_qty', 'In', 'number'),
                 ('in_value', 'In value', 'number'), ('out_qty', 'Out', 'number'), ('out_value', 'Out value', 'number'), ('closing_qty', 'Closing quantity', 'number'),
                 ('closing_value', 'Closing value', 'number')], rows,
                {'notes': [f'{run.date_from:%d/%m/%Y} – {run.date_to:%d/%m/%Y}: opening + in − out = closing; it ties to the stock ledger and the stock value at the end.']})

    def valuation_doc(run):
        on = run.date_to or _zt_today()
        ws = {w.pk for w in whs(run)}
        rows = [{'where': r['where'], 'warehouse': r['warehouse'], 'item': r['item'], 'qty': r['qty'], 'unit_cost': round(r['unit_cost'], 4), 'value': r['value']}
                for r in S.valuation_by_document(on) if r['warehouse_id'] in ws]
        return ([('where', 'Where', 'text'), ('warehouse', 'Warehouse', 'text'), ('item', 'Item', 'text'), ('qty', 'On hand', 'number'),
                 ('unit_cost', 'Unit cost', 'number'), ('value', 'Value', 'number')], rows,
                {'notes': [f'Operations view at {on:%d/%m/%Y}: by the date on the documents (the books use the posting date – Stock on hand and value). '
                           'Stock in transit and at customers shown apart.'], 'filters': ['where', 'warehouse'], 'no_totals': ('unit_cost',)})   # v1.79.3 no total of unit costs

    def backdated(run):
        from ZeoInventory.models import StockDoc
        rows = []
        for x in StockDoc.objects.filter(status__in=('posted', 'reversed'), posted_at__date__gte=run.date_from, posted_at__date__lte=run.date_to).select_related('posted_by', 'warehouse'):
            days = (x.posted_at.date() - x.date).days if x.posted_at else 0
            if days > 0:
                rows.append({'number': x.number, 'kind': x.get_kind_display(), 'date': x.date, 'posted': x.posted_at.date(), 'days': days,
                             'by': str(x.posted_by or ''), 'warehouse': x.warehouse.code, 'value': float(x.total_value), '_url': f'{page}r/doc/{x.pk}'})
        rows.sort(key=lambda r: -r['days'])
        return ([('number', 'Document', 'text'), ('kind', 'Kind', 'text'), ('date', 'Dated', 'date'), ('posted', 'Posted on', 'date'), ('days', 'Days back', 'number'),
                 ('by', 'Posted by', 'text'), ('warehouse', 'Warehouse', 'text'), ('value', 'Value', 'number')], rows,
                {'notes': ['Documents posted with an earlier date (audit) – the cost adjustment corrected the later documents they changed.']})

    def negative(run):
        on = run.date_to or _zt_today()
        rows = [{'what': 'Negative now', 'item': r['item'], 'warehouse': r['warehouse'], 'qty': r['qty'], 'value': r['value'], 'document': '', 'date': on}
                for r in S.valuation(on, group='item_warehouse') if r['qty'] < 0]
        from ZeoInventory.models import StockValue
        for v in StockValue.objects.filter(kind='adjustment', valuation_date__gte=run.date_from, valuation_date__lte=on).select_related('doc', 'product', 'warehouse'):
            rows.append({'what': 'Cost correction', 'item': str(v.product), 'warehouse': v.warehouse.code if v.warehouse_id else '', 'qty': None, 'value': float(v.amount),
                         'document': v.doc.number if v.doc_id else '', 'date': v.valuation_date, '_url': f'{page}r/doc/{v.doc_id}' if v.doc_id else ''})
        return ([('what', 'What', 'text'), ('date', 'Date', 'date'), ('document', 'Document', 'text'), ('item', 'Item', 'text'), ('warehouse', 'Warehouse', 'text'),
                 ('qty', 'Quantity', 'number'), ('value', 'Value / correction', 'number')], rows,
                {'notes': ['Stock below zero at the date, and the cost corrections the cost adjustment made to earlier issues (negative stock costed at the last '
                           'cost, back-dated receipts) in the period.'], 'filters': ['what', 'warehouse'],
                 'empty_ok': 'No stock below zero and no cost corrections.'})   # v1.107.14

    def returnable(run):
        from ZeoInventory.models import ItemSetting as IS
        on = run.date_to or _zt_today()
        items = {x.product_id: x for x in IS.objects.filter(returnable=True)}
        bal = defaultdict(lambda: Decimal(0))
        for m in StockMove.objects.filter(product_id__in=items, date__lte=on, doc__partner__isnull=False, kind__in=('delivery', 'return_in', 'receipt', 'return_out')) \
                .values('doc__partner_id', 'doc__partner__name', 'product_id', 'kind').annotate(s=Sum('qty')):
            side = 'customer' if m['kind'] in ('delivery', 'return_in') else 'supplier'
            bal[(m['doc__partner_id'], m['doc__partner__name'], m['product_id'], side)] += -Decimal(m['s'] or 0) if side == 'customer' else Decimal(m['s'] or 0)
        rows = []
        for (pid_, pname, prod, side), q in sorted(bal.items(), key=lambda kv: (kv[0][1] or '', kv[0][2])):
            if not q:
                continue
            dep = Decimal(items[prod].deposit or 0)
            rows.append({'partner': pname, 'side': 'Held by the customer' if side == 'customer' else 'Owed to the supplier', 'item': str(items[prod].product),
                         'qty': float(q), 'deposit': float(q * dep)})
        return ([('partner', 'Partner', 'text'), ('side', 'Balance', 'text'), ('item', 'Packaging', 'text'), ('qty', 'Quantity', 'number'),
                 ('deposit', 'Deposit value', 'number')], rows,
                {'notes': [f'Returnable packaging (pallets, crates, cylinders) at {on:%d/%m/%Y}: given to customers less returned; received from suppliers less returned.'],
                 'filters': ['partner', 'side', 'item']})

    def deliveries(run):
        from ZeoInventory.models import StockDoc as SD
        rows = []
        for x in SD.objects.filter(kind__in=('delivery', 'dropship'), status='posted').filter(
                Q(requested_date__gte=run.date_from, requested_date__lte=run.date_to) | Q(requested_date__isnull=True, date__gte=run.date_from, date__lte=run.date_to)) \
                .select_related('partner').order_by('requested_date', 'date'):
            rows.append({'date': x.requested_date or x.date, 'number': x.number, 'customer': str(x.partner or ''), 'ship_to': x.ship_to[:80], 'contact': f'{x.site_contact} {x.site_phone}'.strip(),
                         'method': x.get_ship_method_display() if x.ship_method else '', 'driver': f'{x.driver} {x.vehicle}'.strip(),
                         'status': x.get_delivery_status_display() if x.delivery_status else 'Ready', 'received_by': x.pod_name, '_url': f'{page}r/doc/{x.pk}'})
        return ([('date', 'Delivery date', 'date'), ('number', 'Delivery', 'text'), ('customer', 'Customer', 'text'), ('ship_to', 'Ship to', 'text'),
                 ('contact', 'Site contact', 'text'), ('method', 'Method', 'text'), ('driver', 'Driver / vehicle', 'text'), ('status', 'Status', 'text'),
                 ('received_by', 'Received by', 'text')], rows, {'filters': ['date', 'status', 'driver', 'method'],
                                                                  'notes': ['The delivery route list: deliveries by requested date with their status and proof of delivery.']})

    def count_var(run):
        from ZeoInventory.models import StockDoc as SD
        rows = []
        for x in SD.objects.filter(kind='count', status='posted', date__gte=run.date_from, date__lte=run.date_to).select_related('warehouse'):
            for ln in x.lines.select_related('product'):
                if ln.qty:
                    rows.append({'date': x.date, 'number': x.number, 'warehouse': x.warehouse.code, 'item': str(ln.product), 'lot': ln.lot or ln.serial,
                                 'expected': float(ln.expected_qty or 0), 'counted': float(ln.counted_qty or 0), 'difference': float(ln.qty), 'value': float(ln.value),
                                 '_url': f'{page}r/doc/{x.pk}'})
        return ([('date', 'Date', 'date'), ('number', 'Count', 'text'), ('warehouse', 'Warehouse', 'text'), ('item', 'Item', 'text'), ('lot', 'Lot / serial', 'text'),
                 ('expected', 'Expected', 'number'), ('counted', 'Counted', 'number'), ('difference', 'Difference', 'number'), ('value', 'Value', 'number')], rows,
                {'filters': ['warehouse', 'item']})

    def consignment(run):
        on = run.date_to or _zt_today()
        rows = [{'what': 'Supplier consignment', 'partner': r['supplier'], 'item': r['item'], 'warehouse': r['warehouse'], 'qty': r['qty'], 'value': r['value'], 'age': r['age'],
                 'old': 'Old' if r['old'] else ''} for r in S.consignment_stock(on)]
        for r in S.valuation(on, group='item_warehouse'):
            w = Warehouse.objects.filter(pk=r.get('warehouse_id')).first()
            if w is not None and w.kind == 'customer':
                rows.append({'what': 'At customers (ours)', 'partner': str(w.partner or w.name), 'item': r['item'], 'warehouse': w.code, 'qty': r['qty'], 'value': r['value'],
                             'age': None, 'old': ''})
        return ([('what', 'Stock', 'text'), ('partner', 'Supplier / customer', 'text'), ('item', 'Item', 'text'), ('warehouse', 'Warehouse', 'text'),
                 ('qty', 'Quantity', 'number'), ('value', 'Value (agreed price / our cost)', 'number'), ('age', 'Days held', 'number'), ('old', 'Old', 'text')], rows,
                {'notes': [f'At {on:%d/%m/%Y}: supplier consignment stock in our warehouses (not ours – not in the stock value) and our stock at customers.'],
                 'filters': ['what', 'partner', 'old']})

    def transit(run):
        rows = [{**r, '_url': f'{page}r/doc/{r["id"]}'} for r in S.transit_list(run.date_to or _zt_today())]
        return ([('number', 'Transfer', 'text'), ('from', 'From', 'text'), ('to', 'To', 'text'), ('shipped_on', 'Shipped', 'date'), ('expected', 'Expected', 'date'),
                 ('days', 'Days in transit', 'number'), ('left', 'Still in transit', 'number'), ('status', 'Status', 'text')], rows,
                {'notes': ['Two-step transfers not fully received (overdue when past the expected date).'], 'filters': ['from', 'to', 'status'], 'no_totals': ('days',)})

    def kpi(run):
        rows = S.kpis(run.date_from, run.date_to)
        return ([('kpi', 'KPI', 'text'), ('value', 'Value', 'number'), ('note', 'How', 'text')], rows,
                {'no_totals': ('value',), 'notes': [f'{run.date_from:%d/%m/%Y} – {run.date_to:%d/%m/%Y}.']})

    def integrity_(run):
        on = run.date_to or _zt_today()
        rows = S.integrity(on)
        return ([('check', 'Check', 'text'), ('what', 'What', 'text'), ('expected', 'Expected', 'number'), ('found', 'Found', 'number')], rows,
                {'no_totals': ('expected', 'found'), 'notes': [f'At {on:%d/%m/%Y}: ' + ('everything ties – move values, cost layers, stock ledger, ageing and the GL.' if not rows else
                                                    f'{len(rows)} findings – run the cost adjustment (Period close) and post the journals, then check again.')],
                 # v1.107.14 (manual test on 1.107.13): with nothing to report the page said "Nothing in 01/06/2026 – 30/11/2026 – pick another
                 # period", as if the check had not run; now it says that everything ties
                 'empty_ok': 'Everything ties – the stock ledger, cost layers, valuation, ageing and the GL agree.'})

    def provision(run):
        on = run.date_to or _zt_today()
        rows = [{'item': r['item'], 'value': float(r['value']), 'provision': float(r['provision'])} for r in S.provision_needed(on)]
        return ([('item', 'Item', 'text'), ('value', 'Stock value', 'number'), ('provision', 'Provision needed', 'number')], rows,
                {'notes': [f'At {on:%d/%m/%Y}, by the provision matrix of the set-up (age bands × %; expired lots 100 %).']})

    def clearing(run):
        on = run.date_to or _zt_today()
        if company_only(run):
            return company_only(run)
        rows = []
        for r in S.clearing(on)['rows']:
            rows.append({'account': r['account'], 'what': r['label'], 'document': '', 'date': None, 'partner': '', 'stock': float(r['stock_side']), 'gl': float(r['gl']),
                         'cleared': float(r['cleared']), 'open': float(r['open'])})
            for d in r['docs']:
                rows.append({'account': r['account'], 'what': '', 'document': d['number'], 'date': d['date'], 'partner': d['partner'], 'stock': float(d['amount']),
                             'gl': None, 'cleared': None, 'open': None, '_url': f'{page}r/{"doc" if d["kind"] == "doc" else "landed"}/{d["id"]}'})
        return ([('account', 'Account', 'text'), ('what', 'Clearing account', 'text'), ('document', 'Document', 'text'), ('date', 'Date', 'date'),
                 ('partner', 'Partner', 'text'), ('stock', 'Booked by stock', 'number'), ('gl', 'GL balance', 'number'), ('cleared', 'Cleared by other journals', 'number'),
                 ('open', 'Open balance', 'number')], rows,
                {'notes': [f'At {on:%d/%m/%Y}: what the stock journals booked to each clearing account (credit negative), the GL balance and what supplier invoices '
                           f'and other journals have cleared. The open balance should be the goods received and not yet invoiced, goods in transit and charges not yet billed.']})

    def reorder(run):
        rows = []
        allowed_wh = {str(w) for w in whs(run)} | {w.code for w in whs(run)} if getattr(run, 'branch_strict', False) else None   # v1.106.9 (F4)
        for x in S.suggestions():
            if allowed_wh is not None and str(x.get('warehouse')) not in allowed_wh:
                continue
            rows.append({'item': x['item'], 'warehouse': x['warehouse'], 'on_hand': float(x['on_hand']), 'reserved': float(x['reserved']), 'incoming': float(x['incoming']),
                         'projected': float(x['projected']), 'reorder_point': float(x['min']), 'order_qty': float(x['order_qty']),
                         'source': 'Transfer' if x['source'] == 'transfer' else 'Buy', 'from': x['from'], 'daily_use': float(x['daily_use']),
                         'days_cover': float(x['days_cover']) if x['days_cover'] is not None else None, 'stockout': x['stockout'],
                         '_url': f'{page}r/reorder/{x["rule"]}'})
        for s_ in (ItemSetting.objects.filter(min_qty__gt=0).select_related('product')
                   if allowed_wh is None or 0 in (run.branches or []) else []):   # items with only the item-level point (no rule) – company-wide
            from ZeoInventory.models import ReorderRule
            if ReorderRule.objects.filter(product=s_.product).exists():
                continue
            from zeo.appkit.engine import unscoped as _unscoped
            q = _unscoped(S.on_hand)(s_.product)   # v1.106.9 the item-level point is of the company's whole stock (also under "No branch")
            if q < s_.min_qty:
                rows.append({'item': str(s_.product), 'warehouse': 'all', 'on_hand': float(q), 'reserved': None, 'incoming': None, 'projected': float(q),
                             'reorder_point': float(s_.min_qty), 'order_qty': float(s_.reorder_qty), 'source': 'Buy', 'from': str(s_.product.preferred_supplier or ''),
                             '_url': f'{page}r/item/{s_.pk}'})
        return ([('item', 'Item', 'text'), ('warehouse', 'Warehouse', 'text'), ('on_hand', 'On hand', 'number'), ('reserved', 'Reserved', 'number'),
                 ('incoming', 'Incoming', 'number'), ('projected', 'Projected', 'number'), ('reorder_point', 'Reorder point', 'number'),
                 ('order_qty', 'Order', 'number'), ('source', 'How', 'text'), ('from', 'From', 'text'), ('daily_use', 'Use a day', 'number'),
                 ('days_cover', 'Days of cover', 'number'), ('stockout', 'Runs out', 'date')], rows,
                {'no_totals': ('daily_use', 'days_cover', 'reorder_point', 'projected'), 'notes': ['Projected = on hand − reserved + incoming drafts; at or below the reorder point. Inventory › Reorder rules: select and "Order now".']})

    def abc(run):
        rows = [{'class': r['class'], 'item': r['item'], 'used': float(r['used']), 'share': float(r['share']), 'cumulative': float(r['cumulative'])}
                for r in S.abc(365, run.date_to)]
        return ([('class', 'Class', 'text'), ('item', 'Item', 'text'), ('used', 'Value used (12 months)', 'number'), ('share', '% of all', 'number'),
                 ('cumulative', 'Cumulative %', 'number')], rows, {'no_totals': ('share', 'cumulative'), 'notes': ['A: the items making 80 % of the value used, B: the next 15 %, C: the rest.'],
                                                                    'filters': ['class']})

    def lots(run):
        on = run.date_to or _zt_today()
        from ZeoInventory.models import LotRecord
        st_ = {(x.product_id, x.lot): x for x in LotRecord.objects.filter(serial='')}
        rows = []
        for r in S.valuation(on, group='lot'):
            if not r.get('lot') or r['qty'] <= 0:
                continue
            lr = st_.get((r['item_id'], r['lot']))
            m = StockMove.objects.filter(product_id=r['item_id'], lot=r['lot'], expiry__isnull=False).order_by('expiry').first()
            exp = (lr.expiry if lr and lr.expiry else None) or (m.expiry if m else None)
            rows.append({'item': r['item'], 'lot': r['lot'], 'qty': r['qty'], 'value': r['value'], 'expiry': exp, 'days': (exp - on).days if exp else None,
                         'status': lr.get_status_display() if lr else 'Available', '_url': f'{page}r/lot/{lr.pk}' if lr else ''})
        rows.sort(key=lambda x: (x['expiry'] is None, x['expiry'] or on))
        return ([('item', 'Item', 'text'), ('lot', 'Lot', 'text'), ('qty', 'On hand', 'number'), ('value', 'Value', 'number'), ('expiry', 'Expiry', 'date'),
                 ('days', 'Days to expiry', 'number'), ('status', 'Status', 'text')], rows, {'filters': ['status', 'item'], 'no_totals': ('days',)})

    def group_stock(run):   # v1.84.0 (#142)
        from ZeoInventory import group as GR
        on = run.date_to or _zt_today()
        cols, rows, notes = GR.group_stock(on, getattr(run.request, 'user', None))
        c = [('code', 'Item code', 'text'), ('item', 'Item', 'text')]
        for schema, name in cols:
            from Translations.i18n import tr as _t
            c += [(f'q_{schema}', _t('{0} – quantity', name), 'number'), (f'v_{schema}', _t('{0} – value', name), 'number')]
        c += [('qty', 'Group quantity', 'number'), ('value', 'Group value', 'number'), ('unrealised', 'Unrealised inter-company profit', 'number'),
              ('group_value', 'Consolidated value (group cost)', 'number')]
        return (c, rows, {'notes': [f'At {on:%d/%m/%Y}, in {S.settings().currency}: the companies of the group linked both ways that you may see ({len(cols)}). '
                                    'The consolidated value takes out the inter-company profit on stock still held.'] + notes, 'filters': ['item']})

    def intercompany(run):
        from ZeoInventory import group as GR
        rows = [{**r, '_url': f'{page}r/doc/{r["id"]}'} for r in GR.ic_transfers(run.date_from, run.date_to)]
        return ([('number', 'Document', 'text'), ('date', 'Date', 'date'), ('kind', 'Kind', 'text'), ('company', 'Group company', 'text'),
                 ('other_doc', 'Its document', 'text'), ('status', 'Status', 'text'), ('cost', 'Group cost', 'number'), ('transfer', 'Transfer price', 'number'),
                 ('markup', 'Inter-company profit', 'number')], rows, {'filters': ['kind', 'company', 'status']})

    def archived(run):
        from ZeoInventory import group as GR
        rows = []
        for r in GR.archived_rows(run.date_from, run.date_to):
            d_ = r.data
            rows.append({'archive': r.archive.number, 'date': r.date, 'kind': d_.get('kind'), 'item_id': r.product_id, 'warehouse_id': r.warehouse_id,
                         'qty': float(d_.get('qty') or 0), 'value': float(d_.get('value') or 0), 'lot': d_.get('lot') or d_.get('serial') or ''})
        from ZeoMasters.models import Product
        from ZeoInventory.models import Warehouse
        pn = dict(Product.objects.filter(pk__in={x['item_id'] for x in rows}).values_list('pk', 'name'))
        wn = dict(Warehouse.objects.values_list('pk', 'code'))
        for x in rows:
            x['item'] = pn.get(x.pop('item_id'), '')
            x['warehouse'] = wn.get(x.pop('warehouse_id'), '')
        return ([('archive', 'Archive', 'text'), ('date', 'Date', 'date'), ('kind', 'Movement', 'text'), ('item', 'Item', 'text'), ('warehouse', 'Warehouse', 'text'),
                 ('lot', 'Lot / serial', 'text'), ('qty', 'Quantity', 'number'), ('value', 'Value', 'number')], rows, {'filters': ['item', 'warehouse', 'kind']})

    _r = {'inv-valuation': ('Stock on hand and value', 'Inventory', 'Quantity, unit cost and value per warehouse and item at the end of the period.', valuation, 'month', codes),
            'inv-ageing': ('Stock ageing', 'Inventory', 'Value of the stock held by the age of its receipt.', ageing, 'month', codes),
            'inv-ledger': ('Stock ledger', 'Inventory', 'Every stock movement in the period with its value.', ledger, 'month', codes),
            'inv-reconciliation': ('Inventory ↔ GL reconciliation', 'Inventory', 'The stock valuation against the inventory accounts in the GL at a date.', reconciliation, 'month', acc),
            'inv-movement': ('Stock movement summary', 'Inventory', 'Opening, in, out and closing quantity and value per item between two dates.', movement, 'month', codes),
            'inv-valuation-doc': ('Stock value by document date', 'Inventory', 'The operations view: by document date, with stock in transit and at customers apart.', valuation_doc, 'month', codes),
            'inv-backdated': ('Back-dated postings', 'Inventory', 'Documents posted with an earlier date – who, when, how many days back.', backdated, 'month', acc),
            'inv-negative': ('Negative stock and cost corrections', 'Inventory', 'Stock below zero and the cost corrections of earlier issues.', negative, 'month', codes),
            'inv-returnable': ('Returnable packaging', 'Inventory', 'Pallets, crates and cylinders held by customers and owed to suppliers, with deposits.', returnable, 'month', codes),
            'inv-deliveries': ('Delivery route list', 'Inventory', 'Deliveries by requested date with their status and proof of delivery.', deliveries, 'month', codes),
            'inv-count': ('Count variances', 'Inventory', 'Posted stock counts: expected, counted, difference and value.', count_var, 'month', codes),
            'inv-consignment': ('Consignment stock', 'Inventory', 'Supplier consignment stock (quantity, agreed value, age) and our stock at customers.', consignment, 'month', codes),
            'inv-transit': ('Goods in transit', 'Inventory', 'Two-step transfers not fully received, with the expected date and days in transit.', transit, None, codes),
            'inv-kpi': ('Inventory KPIs', 'Inventory', 'Stock turnover, days of inventory, dead stock, stock accuracy and fill rate.', kpi, 'month', codes),
            'inv-integrity': ('Integrity check', 'Inventory', 'Recalculates and compares the ledger, cost layers, valuation, ageing and the GL.', integrity_, 'month', acc),
            'inv-provision': ('Inventory provision (matrix)', 'Inventory', 'The provision the ageing matrix asks for, per item.', provision, 'month', acc),
            'inv-clearing': ('Clearing accounts', 'Inventory', 'Goods received not invoiced, goods in transit, landed cost clearing and accrual, consignment payable: booked by stock, cleared, open.', clearing, 'month', acc),
            'inv-reorder': ('Reorder list', 'Inventory', 'Items at or below their reorder point with the quantity to order, from where, days of cover.', reorder, None, codes),
            'inv-abc': ('ABC analysis', 'Inventory', 'Items by the value used in the last 12 months.', abc, 'month', codes),
            'inv-lots': ('Lots and expiry', 'Inventory', 'Lots in stock with their expiry date.', lots, 'month', codes),
            'inv-group-stock': ('Group stock (consolidated)', 'Inventory', 'Stock and value in every company of the group, the unrealised inter-company profit and the consolidated value.', group_stock, 'month', codes),
            'inv-intercompany': ('Inter-company transfers', 'Inventory', 'Deliveries to and receipts from the companies of the group: group cost, transfer price, profit.', intercompany, 'month', codes),
            'inv-archived': ('Archived movements', 'Inventory', 'The movements moved to the archive, as they were.', archived, 'month', codes)}
    from ZeoInventory import wms as _W   # v1.105.3 projected stock / ATP, near expiry, slow and dead stock, pallets, quality checks, customer consignment
    _r.update(_W.reports(page, codes, acc))
    from ZeoInventory.wh_scope import scoped as _wh   # v1.107.10 (QA 6/16) a storekeeper limited to some warehouses: their stock only
    for _k, _v in list(_r.items()):
        if isinstance(_v, tuple) and len(_v) > 3 and callable(_v[3]):
            _r[_k] = _v[:3] + (_wh(_v[3]),) + _v[4:]
    return _r


def _mfg(a):
    """v1.79.0 Manufacturing: production by item, order costs, variances, WIP, work centre load, material usage."""
    from ZeoMfg.reports import mfg_reports
    return mfg_reports(a, SLUG_PAGE['manufacturing'])


def _purchase(a):
    """v1.78.0 Purchase: by supplier, item, month; to receive; received not billed; mismatches; supplier performance."""
    from ZeoPurchase.reports import purchase_reports
    from ZeoPurchase import gaps as _PG   # v1.105.4 late orders, advances, e-invoices received, letters of credit
    _r = purchase_reports(a, SLUG_PAGE['purchase'])
    _r.update(_PG.reports(a, SLUG_PAGE['purchase']))
    return _r


def _sales(a):
    """v1.77.0 Sales: by customer, item, salesperson, month; backorders; to invoice; conversion; commissions."""
    from ZeoSales.reports import sales_reports
    from ZeoSales import gaps as _SG   # v1.105.4 quotations about to expire, revisions, samples and gifts
    _r = sales_reports(a, SLUG_PAGE['sales'])
    _r.update(_SG.reports(a, SLUG_PAGE['sales']))
    from ZeoSales.reports import own_scoped as _own   # v1.107.10 (QA 6/16) "own orders" users: their own orders only
    for _k, _v in list(_r.items()):
        if isinstance(_v, tuple) and len(_v) > 3 and callable(_v[3]):
            _r[_k] = _v[:3] + (_own(a, _v[3]),) + _v[4:]
    return _r


def _garage(a):
    """v1.83.0 Garage: job queue, profitability, technician productivity, insurance claims, revenue by service, reminders, parts used."""
    from ZeoGarage.reports import garage_reports
    return garage_reports(a, SLUG_PAGE['garage'])


def _jobcost(a):
    """v1.94.0 Job Costing: job cost and profit, by category, budget against actual, work packages, estimated against actual, detail, GL check."""
    from ZeoJobCost.reports import jc_reports
    return jc_reports(a, SLUG_PAGE['jobcosting'])


def _pos(a):
    """v1.94.0 POS: sales by day, hour, store, cashier, item and category; payment mix; exceptions; F&B; stores combined."""
    from ZeoPOS.reports import pos_reports
    return pos_reports(a, SLUG_PAGE['pos'])


def _assets(a):
    """v1.105.6 Asset Management: the fixed-asset schedule and the depreciation forecast (also in HR's report list)"""
    from AssetPlus.reports import r_asset_forecast, r_asset_schedule
    fin = [a.code(r) for r in ('ast_manager', 'ast_finance', 'ast_auditor', 'ast_viewer') if r in dict(a.roles)] or [a.code(r) for r, _ in a.roles]
    return {'ast-schedule': ('Fixed-asset schedule', 'Asset Management', 'Per category for the period: cost (opening, additions, revaluations, impairments, '
                             'disposals, closing), accumulated depreciation (opening, charge, disposals, closing) and book value – the note to the '
                             'financial statements (IAS 16).', r_asset_schedule, 'year', fin),
            'ast-forecast': ('Depreciation forecast', 'Asset Management', 'Each asset\'s depreciation month by month for the period ahead, on the rules '
                             'of the runs (book value over the life left), with the book value at the end.', r_asset_forecast, 'year', fin)}


def _ledger(a):
    """v1.76.0 Accounting: financial statements, ageing, VAT 201, corporate tax, bank reconciliation, integrity."""
    from ZeoLedger.reports import ledger_reports
    return ledger_reports(a, SLUG_PAGE['accounting'])


KIT_EXTRA = {'assets': _assets, 'crm': _crm_more, 'property': _property, 'maintenance': _maintenance, 'people': _people, 'inventory': _inventory, 'accounting': _ledger, 'sales': _sales, 'purchase': _purchase, 'manufacturing': _mfg, 'garage': _garage, 'pos': _pos, 'jobcosting': _jobcost}


# ------------------------------------------------------------------ HSE
def hse_reports():
    out = {}
    try:
        from ZeoHSE import access as A
        from ZeoHSE import views as V
        from ZeoHSE.registers import REGS, field_of, ftype, value
        from ZeoHSE import rows as RW
        from ZeoHSE.models import Incident
    except Exception:
        return out
    codes = sorted(A.STAFF_CODES | {'hse_senior_mgmt'})
    page = SLUG_PAGE['hse']

    def main(kind, scope, fields, label_fn, link, date_field):
        def fn(run):
            qs = _branch_pick(run, scope(run.request), A.bpath(scope(run.request).model))
            qs, _ = _period(run, qs, qs.model)
            rows = []
            for o in qs.iterator(chunk_size=2000):   # v1.79.3 every record (before: the first 5,000, without saying so)
                r = label_fn(o)
                r.update({'_url': page + link.format(id=o.pk), '_m': o._meta.label, '_id': o.pk})
                rows.append(r)
            return fields, rows
        return fn

    def site(o):
        return o.site.name if getattr(o, 'site_id', None) else ''

    def branch(o):
        return o.site.branch.branch_name if getattr(o, 'site_id', None) and o.site.branch_id else ''

    out['hse-incidents'] = ('Incident register', 'HSE', 'Incidents and near misses in the period with category, severity, treatment and status.',
                            main('incidents', V.incident_scope, [('number', 'Incident', 'text'), ('title', 'Title', 'text'), ('branch', 'Branch', 'text'),
                                 ('site', 'Site', 'text'), ('occurred', 'Occurred', 'date'), ('category', 'Category', 'text'), ('treatment', 'Treatment', 'text'),
                                 ('lost_days', 'Lost days', 'number'), ('high_potential', 'High potential', 'text'), ('status', 'Status', 'text')],
                                 lambda o: {'number': o.number, 'title': o.title, 'branch': branch(o), 'site': site(o), 'occurred': o.occurred_at.date() if o.occurred_at else None,
                                            'category': o.category.name if o.category_id else 'Not classified', 'treatment': o.get_treatment_display(),
                                            'lost_days': o.lost_days or 0, 'high_potential': 'Yes' if o.high_potential else 'No', 'status': o.get_status_display()},
                                 'incidents/{id}', 'occurred_at'), 'year', codes)
    out['hse-permits'] = ('Permit register', 'HSE', 'Permits to work in the period with type, site, validity and status.',
                          main('permits', V.permit_scope, [('number', 'Permit', 'text'), ('type', 'Type', 'text'), ('branch', 'Branch', 'text'), ('site', 'Site', 'text'),
                               ('valid_from', 'Valid from', 'date'), ('valid_to', 'Valid to', 'date'), ('status', 'Status', 'text')],
                               lambda o: {'number': o.number, 'type': o.permit_type.name if o.permit_type_id else '', 'branch': branch(o), 'site': site(o),
                                          'valid_from': o.valid_from.date() if o.valid_from else None, 'valid_to': o.valid_to.date() if o.valid_to else None,
                                          'status': o.get_status_display()}, 'permits/{id}', 'created_at'), 'year', codes)
    out['hse-actions'] = ('Corrective actions (CAPA)', 'HSE', 'Actions with owner, due date, days late and status.',
                          main('actions', V.action_scope, [('number', 'Action', 'text'), ('title', 'Title', 'text'), ('branch', 'Branch', 'text'),
                               ('owner', 'Owner', 'text'), ('due', 'Due', 'date'), ('priority', 'Priority', 'text'), ('status', 'Status', 'text')],
                               lambda o: {'number': o.number, 'title': o.title, 'branch': branch(o),
                                          'owner': ' '.join(x for x in (getattr(o.owner, 'emp_first_name', ''), getattr(o.owner, 'emp_last_name', '')) if x),
                                          'due': o.due_date, 'priority': o.get_priority_display(), 'status': o.get_status_display()},
                               'actions?open={id}', 'due_date'), 'year', codes)

    def monthly(run):
        qs = _branch_pick(run, V.incident_scope(run.request), 'site__branch').filter(occurred_at__date__gte=run.date_from, occurred_at__date__lte=run.date_to)
        data = defaultdict(lambda: {'incidents': 0, 'near_misses': 0, 'recordable': 0, 'lti': 0, 'lost_days': 0})
        for i in qs.select_related('category'):
            m = i.occurred_at.strftime('%Y-%m')
            d = data[m]
            d['incidents'] += 1
            d['near_misses'] += 1 if i.category_id and i.category.kind == 'near_miss' else 0
            d['recordable'] += 1 if i.treatment in ('medical', 'restricted', 'lost_time', 'fatality') else 0
            d['lti'] += 1 if i.treatment in ('lost_time', 'fatality') else 0
            d['lost_days'] += i.lost_days or 0
        rows = [{'month': k, **v} for k, v in sorted(data.items())]
        return [('month', 'Month', 'text'), ('incidents', 'Incidents', 'number'), ('near_misses', 'Near misses', 'number'),
                ('recordable', 'Recordable', 'number'), ('lti', 'Lost-time injuries', 'number'), ('lost_days', 'Lost days', 'number')], rows
    out['hse-monthly'] = ('HSE performance by month', 'HSE', 'Incidents, near misses, recordable cases, lost-time injuries and lost days per month.', monthly, 'year', codes)

    for r in REGS.values():
        if r.group == 'Setup' or r.child_of:
            continue
        bp = A.bpath(r.model)
        out[f'hse-r-{r.kind}'] = (r.plural, 'HSE', f'Every {r.label.lower()} you may see, with its status and branch. Opens the record.',
                                  register_report('hse', page, r, value, ftype, field_of, bp), 'year' if _has_date(r.model) else None, codes)
    return out


# ------------------------------------------------------------------ Projects (its 14 reports, in the report centre)
def projects_reports():
    out = {}
    try:
        from ZeoProjects import access as A
        from ZeoProjects import reports as REP
    except Exception:
        return out
    page = SLUG_PAGE['projects']

    def adapter(key):
        def fn(run):
            req = run.request
            if getattr(run, 'branches', None) and len(run.branches) == 1:
                req._zeo_dash_branch = run.branches[0]
            req._zeo_report_branches = getattr(run, 'branches', None)   # v1.106.16 (B15-03) the projects of the branches chosen
            req._zeo_report_strict = getattr(run, 'branch_strict', False)
            res = REP.run(req, key)
            cols = [(c['key'], c['label'], {'number': 'number', 'money': 'number', 'hours': 'number', 'date': 'date', 'datetime': 'date'}.get(c.get('type'), 'text'))
                    for c in res.get('columns', [])]
            rows = []
            for r in res.get('rows', []):
                x = {k: (_num(v) if not isinstance(v, (dict, list)) else str(v)) for k, v in r.items() if k != 'link_to'}
                lt = r.get('link_to')
                if isinstance(lt, dict) and lt.get('page'):
                    q = '&'.join(f'{k}={v}' for k, v in (lt.get('query') or {}).items() if v not in (None, ''))
                    x['_url'] = f"{page}{lt['page']}" + (f'?{q}' if q else '')
                rows.append(x)
            return cols, rows
        return fn

    for k, g, title, desc, fl, right, _ in REP.REPORTS:
        rights = (right,) if isinstance(right, str) else (right or ('ticket_all', 'ticket_work', 'project_view', 'project_edit', 'dashboard'))
        codes = sorted({c for r in rights for c in A.R.get(r, ())})
        out[f'pj-{k}'] = (title, 'Projects', desc, adapter(k), 'month' if 'period' in fl else None, codes)
    return out


COMPANY_WIDE_REPORTS = ('gl-ratios', 'gl-facilities', 'inv-kpi', 'inv-group-stock', 'crm-campaign-roi', 'mfg-mps', 'mfg-sop', 'mfg-capacity',
                        'mfg-bom-tree', 'mfg-coproducts', 'mfg-oee', 'mfg-reliability', 'mfg-forecast-accuracy')
WHOLE_COMPANY_NOTE = ('This report is of the whole company – it is shown when every branch is chosen (the top bar), by a user who sees every '
                      'branch.')


# v1.106.16 (QA 12, B15-07, decision of 4 Dec 2026) records of the whole company with no branch to follow – dunning letters, gift cards,
# loyalty, vouchers, supplier payment runs, tenders, shipments, foreign-currency entries, Job Costing pay rates … Their reports are for a
# user who sees every branch: a user limited to some branches gets the note instead of every branch's records. An administrator who picks
# branches still sees them (with the "branch does not apply" note); the screens are unchanged (the till and the counter need them)
BRANCH_USER_COMPANY_ONLY = ('sal-dunning', 'sal-giftcard', 'sal-loyaltyacc', 'pur-payrun', 'pur-tender', 'pur-shipment', 'pur-shipments',
                            'gl-fcentry', 'gl-cashforecast', 'gl-ecl', 'pos-commission', 'pos-member', 'pos-voucher', 'pos-loyalty', 'pos-giftcard',
                            'pos-ticketevent', 'pos-exceptions', 'pos-royalty', 'jc-empcost', 'jc-labourrate', 'jc-agency')


def _every_branch_user(fn):
    def run_(run, *a, **k):
        d = run.__dict__   # read without marking the branches as used: the report itself is not by branch (the notice stays)
        if d.get('branches') is not None and not d.get('branch_strict'):   # a user limited to some branches
            return [('note', 'Note', 'text')], [{'note': WHOLE_COMPANY_NOTE}], {'notes': [WHOLE_COMPANY_NOTE], 'by_branch': True}
        return fn(run, *a, **k)
    run_.__name__ = getattr(fn, '__name__', 'report')
    return run_


def _whole_company(fn):
    def run_(run, *a, **k):
        if getattr(run, 'branches', None) is not None:
            return [('note', 'Note', 'text')], [{'note': WHOLE_COMPANY_NOTE}], {'notes': [WHOLE_COMPANY_NOTE], 'by_branch': True}
        return fn(run, *a, **k)
    run_.__name__ = getattr(fn, '__name__', 'report')
    return run_


def all_reports():
    out = {}
    for fn in (kit_reports, hse_reports, projects_reports):
        try:
            out.update(fn())
        except Exception:
            log.exception('add-on reports %s', fn.__name__)
    # v1.106.16 (QA 12, B15-03) reports of the whole company by nature – plans, structures, ratios, group and campaign figures: with branches
    # chosen they show the same note as the company-only ledger reports (shown when every branch is chosen, by a user who sees every
    # branch). Before, they showed the same company figures under every branch – also to a user limited to some branches
    for k in COMPANY_WIDE_REPORTS:
        spec = out.get(k)
        if isinstance(spec, tuple) and len(spec) >= 4 and callable(spec[3]):
            out[k] = spec[:3] + (_whole_company(spec[3]),) + spec[4:]
    for k in BRANCH_USER_COMPANY_ONLY:
        spec = out.get(k)
        if isinstance(spec, tuple) and len(spec) >= 4 and callable(spec[3]):
            out[k] = spec[:3] + (_every_branch_user(spec[3]),) + spec[4:]
    # v1.105.1 every report of the apps keeps to the branches of a branch user (most of them read the whole company before)
    try:
        from zeo.appkit.engine import REGISTRY, install_branch_scope, scoped
        for label in list(REGISTRY):
            install_branch_scope(label)
        for k, spec in list(out.items()):
            if isinstance(spec, tuple) and len(spec) >= 4 and callable(spec[3]) and not getattr(spec[3], '__wrapped__', None):
                out[k] = spec[:3] + (scoped(spec[3], lambda run: getattr(run, 'branches', None), lambda run: getattr(run, 'branch_strict', False)),) + spec[4:]
    except Exception:
        log.exception('report branch scope')
    return out
