"""v1.93.0 (#165) projects across the ERP apps: a sales order makes the project (contract value, budget, milestones); the project rides on the
purchase orders, production orders and stock documents made for it; every journal line those make carries the project dimension (when a
"Projects" dimension is set up in Accounting); purchase orders are checked against the project's cost budget; one report gives the project's
revenue, costs by source, committed cost, budget and margin.

Sources of the report (no amount is counted twice):
  revenue      the sales orders of the project – what was invoiced, before VAT
  materials    stock issued to the project (Inventory documents of the project) and the cost of what was delivered on its sales orders
  purchases    the billed service lines of its purchase orders (stock lines are counted when the stock is issued / delivered)
  production   its production orders still in progress (work in progress: issued + absorbed, nothing delivered yet)
  labour       its approved timesheets at the cost rates (Projects › timesheets)
  expenses     its project expenses
  committed    what is ordered on its purchase orders and not billed yet
"""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

D0 = Decimal(0)


class LinkError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(c, m, f=None):
    if not c:
        raise LinkError(m, f)


def r2(x):
    return Decimal(x or 0).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')


def _M(label):
    from django.apps import apps
    return apps.get_model(*label.split('.'))


# ------------------------------------------------------------------ the ledger dimension
def dims_for(project_id):
    """{dimension type code: value code} for every Accounting dimension whose values are the projects – {} when there is none"""
    if not project_id:
        return {}
    try:
        from ZeoLedger import dims as DM
        out = {}
        for t in DM.types():
            if t.source == 'project':
                v = DM.value_for_source(t, project_id)
                if v is not None:
                    out[t.code] = v.code
        return out
    except Exception:   # noqa: BLE001 – Accounting not installed
        return {}


def with_dims(lines, project_id):
    """journal / document lines with the project dimension added (lines that have their own value keep it)"""
    d = dims_for(project_id)
    if not d:
        return lines
    for x in lines:
        x['dims'] = {**d, **(x.get('dims') or {})}
    return lines


# ------------------------------------------------------------------ sales order → project
@transaction.atomic
def make_project(order, user=None):
    """the project of a confirmed sales order: the contract value is the order (before VAT), the cost budget its planned cost; the milestones
    of a milestone order become the project's milestones; the order (and what is made for it later) carries the project"""
    must(order.status not in ('quote', 'sent', 'approval', 'cancelled'), 'Confirm the order first – the project is made from a confirmed order.')
    must(not order.project_id, f'The order belongs to a project already ({order.project}).')
    Project = _M('ProjectManagement.Project')
    title = f'{order.number} – {order.partner}'[:200]
    k = 2
    while Project.objects.filter(title=title).exists():
        title = f'{order.number} – {order.partner} ({k})'[:200]
        k += 1
    p = Project.objects.create(title=title, start_date=order.date or timezone.localdate(), end_date=order.delivery_date, status='new',
                               description=f'Made from sales order {order.number} of {order.partner}' + (f' (their reference {order.reference})' if order.reference else '') + '.')
    if order.branch_id:
        try:
            p.branches.add(order.branch_id)
        except Exception:   # noqa: BLE001
            pass
    cost = D0
    for ln in order.lines.filter(optional=False):
        cost += r2(Decimal(ln.qty or 0) * Decimal(ln.unit_cost or 0))
    try:
        PF = _M('ProjectControl.ProjectFinance')
        PF.objects.update_or_create(project_id=p.pk, defaults={'customer_name': str(order.partner)[:200], 'customer_partner_id': order.partner_id,
                                                                'contract_value': r2(order.net), 'budget_amount': cost, 'billing_type': 'fixed',
                                                                'currency': order.currency or 'AED'})
    except LookupError:
        pass
    try:
        Mi = _M('ZeoProjects.Milestone')
        SM = _M('ZeoSales.Milestone')
        for i, m in enumerate(SM.objects.filter(order=order).order_by('pk'), 1):
            amt = r2(m.amount) if m.amount else r2(order.net * Decimal(m.percent or 0) / 100)
            Mi.objects.create(project_id=p.pk, sequence=i, name=m.name[:200], amount=amt, planned_date=getattr(m, 'due_date', None))
    except LookupError:
        pass
    order.project = p
    order.save(update_fields=['project'])
    try:   # v1.106.5 the project is in Projects with its customer and the order as its reference
        from . import services as PS
        cust = PS.ensure_customer(order.partner_id, user)
        prof = PS.ensure_profile(p, customer=cust, billing_method='milestone' if _M('ZeoSales.Milestone').objects.filter(order=order).exists() else 'fixed')
        if not prof.contract_ref:
            prof.contract_ref = order.number
            prof.save(update_fields=['contract_ref'])
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('projects profile of a sales order project')
    return p


# ------------------------------------------------------------------ v1.106.5 a project made in Projects and its sales order
def link_order_by_ref(project_id, ref, partner_id=None, user=None):
    """the sales order whose number (or quotation number) is the project's contract / sales order reference, of the same customer and
    not on another project, now carries the project – its invoices count against the project and its costs are the project's.
    → the order, or None"""
    ref = (ref or '').strip()
    if not ref:
        return None
    try:
        SO = _M('ZeoSales.Order')
    except LookupError:
        return None
    from django.db.models import Q
    o = SO.objects.filter(Q(number__iexact=ref) | Q(quote_number__iexact=ref)).exclude(status='cancelled').order_by('-pk').first()
    if o is None or (partner_id and o.partner_id != partner_id) or (o.project_id and o.project_id != project_id):
        return None
    if o.project_id != project_id:
        o.project_id = project_id
        o.save(update_fields=['project'])
    return o


def sales_invoiced_net(project_id):
    """what Sales invoiced (before VAT, less credit notes) on the orders of the project → (amount, order numbers)"""
    try:
        SO, Inv = _M('ZeoSales.Order'), _M('ZeoSales.Invoice')
    except LookupError:
        return D0, []
    orders = list(SO.objects.filter(project_id=project_id).exclude(status='cancelled'))
    if not orders:
        return D0, []
    total = D0
    for inv in Inv.objects.filter(order__in=orders):
        net = None
        try:
            if inv.made_in == 'ledger' and inv.doc_id:
                d = _M('ZeoLedger.Document').objects.filter(pk=inv.doc_id).exclude(status='cancelled').first()
                net = Decimal(d.net or 0) if d is not None else D0
            elif inv.doc_id:
                t = _M('ZeoSales.TaxInvoice').objects.filter(pk=inv.doc_id).first()
                net = Decimal(t.net or 0) if t is not None else D0
        except LookupError:
            net = None
        if net is None:
            net = Decimal(inv.total or 0) / Decimal('1.05')
        total += -abs(net) if inv.kind == 'credit' else net
    return r2(total), [o.number for o in orders]


# ------------------------------------------------------------------ budget check on a purchase order
def budget_check(po, mode='warn'):
    """the project's cost so far + committed + this order against its cost budget: '' fine; a message (warn); LinkError (block)"""
    if not po.project_id or mode == 'off':
        return ''
    try:
        fin = _M('ProjectControl.ProjectFinance').objects.filter(project_id=po.project_id).first()
    except LookupError:
        return ''
    if fin is None or not fin.budget_amount:
        return ''
    pr = profit(po.project_id, exclude_po=po.pk)
    this = r2(sum((Decimal(x.qty or 0) * Decimal(x.price or 0) * (1 - Decimal(x.discount or 0) / 100) for x in po.lines.all()), D0))   # before VAT
    total = pr['cost'] + pr['committed'] + this
    if total <= fin.budget_amount:
        return ''
    msg = (f'Over the project budget: {pr["cost"]:,.2f} spent + {pr["committed"]:,.2f} committed + {this:,.2f} this order = {total:,.2f} '
           f'against a budget of {fin.budget_amount:,.2f}.')
    if mode == 'block':
        raise LinkError(msg + ' A manager can approve it anyway.')
    return msg


# ------------------------------------------------------------------ the project's figures
def profit(project_id, on=None, exclude_po=None):
    on = on or timezone.localdate()
    out = {k: D0 for k in ('revenue', 'invoiced_gross', 'materials', 'delivered_cost', 'purchases', 'production_wip', 'labour', 'expenses', 'committed')}
    out.update(project_id=project_id, orders=[], pos=[], production=[], budget=D0, contract=D0)
    try:
        SO, SL = _M('ZeoSales.Order'), _M('ZeoSales.OrderLine')
        for o in SO.objects.filter(project_id=project_id).exclude(status='cancelled'):
            out['orders'].append(o.number)
            out['invoiced_gross'] += Decimal(o.invoiced or 0)
            for ln in SL.objects.filter(order=o, optional=False):
                q = Decimal(ln.qty or 0)
                if q:
                    out['revenue'] += r2(Decimal(ln.net or 0) * Decimal(ln.invoiced_qty or 0) / q)
            Dv = _M('ZeoSales.Delivery')
            Doc = _M('ZeoInventory.StockDoc')
            ids = [d.stock_doc_id for d in Dv.objects.filter(order=o, stock_doc_id__isnull=False)]
            out['delivered_cost'] += sum((Decimal(x.total_value or 0) for x in Doc.objects.filter(pk__in=ids, status='posted').exclude(project_id=project_id)), D0)
    except LookupError:
        pass
    try:
        Doc = _M('ZeoInventory.StockDoc')
        for d in Doc.objects.filter(project_id=project_id, status='posted', date__lte=on, kind__in=('consumption', 'delivery', 'scrap', 'dropship', 'return_in')).exclude(origin_app='manufacturing'):   # production: in its WIP
            v = Decimal(d.total_value or 0)   # issued to the project / delivered for it; a return from the site takes it back
            out['materials'] += -v if d.kind == 'return_in' else v
    except LookupError:
        pass
    try:
        PO, POL = _M('ZeoPurchase.Order'), _M('ZeoPurchase.OrderLine')
        for po in PO.objects.filter(project_id=project_id).exclude(status__in=('cancelled', 'draft')).exclude(pk=exclude_po or 0):
            out['pos'].append(po.number)
            for ln in POL.items.filter(order=po) if hasattr(POL, 'items') else POL.objects.filter(order=po):
                q = Decimal(ln.qty or 0)
                pr = Decimal(ln.price or 0) * (1 - Decimal(ln.discount or 0) / 100)   # after the discount, before VAT
                billed = Decimal(getattr(ln, 'billed_qty', 0) or 0)
                if getattr(ln, 'is_service', False):
                    out['purchases'] += r2(billed * pr)
                out['committed'] += r2(max(D0, q - billed) * pr)
    except LookupError:
        pass
    try:
        MO = _M('ZeoMfg.ProductionOrder')
        for mo in MO.objects.filter(project_id=project_id).exclude(status__in=('draft', 'cancelled')):
            out['production'].append(mo.number)
            if mo.status not in ('closed', 'done'):
                out['production_wip'] += r2(Decimal(mo.material_cost or 0) + Decimal(mo.labour_cost or 0) + Decimal(mo.overhead_cost or 0) - Decimal(mo.output_value or 0))
    except LookupError:
        pass
    try:
        from ProjectControl import services as PC
        p = _M('ProjectManagement.Project').objects.get(pk=project_id)
        s = PC.project_summary(p, None, on)
        out['labour'] = r2(s.get('cost'))
        fin = _M('ProjectControl.ProjectFinance').objects.filter(project_id=project_id).first()
        if fin:
            out['budget'], out['contract'] = r2(fin.budget_amount), r2(fin.contract_value)
    except Exception:   # noqa: BLE001
        pass
    try:
        out['expenses'] = r2(sum((Decimal(x.amount or 0) for x in _M('ZeoProjects.ProjectExpense').objects.filter(project_id=project_id, date__lte=on)), D0))
    except LookupError:
        pass
    out['cost'] = r2(out['materials'] + out['delivered_cost'] + out['purchases'] + out['production_wip'] + out['labour'] + out['expenses'])
    out['margin'] = r2(out['revenue'] - out['cost'])
    out['margin_pct'] = r2(out['margin'] * 100 / out['revenue']) if out['revenue'] else D0
    out['forecast_cost'] = r2(out['cost'] + out['committed'])
    out['budget_left'] = r2(out['budget'] - out['forecast_cost']) if out['budget'] else D0
    out['billed_pct'] = r2(out['revenue'] * 100 / out['contract']) if out['contract'] else D0
    return out
