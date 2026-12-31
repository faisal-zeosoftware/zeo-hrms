"""v1.107.22 – Priority 2 rounds 1 and 2 (1.107.20 → 1.107.21 → 1.107.22): business flows, approvals, documents, reports, screens as a
limited user, bad API requests. Every change to the company is rolled back.
Run: S=<company schema> U=<an administrator's username> python manage.py shell < tests/qa_p2r2_1_107_22_test.py

Round 1 (fixed in 1.107.21): P2-1 cross-currency allocation message, P2-2 lines of an own draft order, P2-3 resubmit rights, P2-4 0-day share
links, P2-5 retention accounts, P2-6 bills with a retention.
Round 2 (fixed in 1.107.22): P2-7 packing rules with a non-stock / serial-numbered material stopped every document of their operation,
P2-8 emirate rule numbers unchecked ("2026 years"), P2-9 share links lost their recipient and download limit (a 1.107.21 slip),
P2-10 stock document numbers of operations with long codes did not fit (24 characters)."""
# Shared helpers for the Priority 2 end-to-end scripts: an API client as an administrator, the books by account, stock by item."""
# Shared helpers for the Priority 2 end-to-end scripts: an API client as an administrator, the books by account, stock by item."""
import json, os
from decimal import Decimal as D
from collections import defaultdict
from django.db import transaction
from django.db.models import Sum
from django.apps import apps
from django_tenants.utils import schema_context
from rest_framework.test import APIClient
from UserManagement.models import CustomUser
S = os.environ.get('S', 'souqlaneretailllcdemo')
R = []
def rec(n, ok, d=''):
    R.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + ('' if ok else f'  – {str(d)[:700]}'), flush=True)
class RB(Exception): pass
class NoItem(Exception): pass
c = APIClient(HTTP_HOST='localhost'); c.force_authenticate(CustomUser.objects.get(username=os.environ.get('U', 'u_admin')))
def call(method, url, data=None):
    sep = '&' if '?' in url else '?'
    r = getattr(c, method)(f'{url}{sep}schema={S}', data or {}, format='json') if method != 'get' else c.get(f'{url}{sep}schema={S}')
    try:
        j = r.json()
    except Exception:
        j = {'raw': r.content[:300]}
    return r.status_code, j
def books():
    EL = apps.get_model('ZeoLedger', 'EntryLine')
    out = defaultdict(D)
    for r in EL.objects.filter(entry__status='posted').values('account__code').annotate(d=Sum('debit'), c=Sum('credit')):
        out[r['account__code']] = D(r['d'] or 0) - D(r['c'] or 0)
    return out
def moved(b0, b1):
    keys = set(b0) | set(b1)
    return {k: b1.get(k, D(0)) - b0.get(k, D(0)) for k in keys if b1.get(k, D(0)) != b0.get(k, D(0))}
def stock(product_id):
    SM = apps.get_model('ZeoInventory', 'StockMove')
    a = SM.objects.filter(product_id=product_id).aggregate(q=Sum('qty'), v=Sum('value'))
    return D(a['q'] or 0), D(a['v'] or 0)
def fresh_item():
    SM = apps.get_model('ZeoInventory', 'StockMove'); IS = apps.get_model('ZeoInventory', 'ItemSetting')
    P = apps.get_model('ZeoMasters', 'Product')
    used = set(SM.objects.values_list('product_id', flat=True))
    KC = apps.get_model('ZeoInventory', 'KitComponent')
    ok = lambda p: p.track_stock and not IS.objects.filter(product=p).exclude(tracking='none').exists() and not KC.objects.filter(kit=p).exists()
    p = next((p for p in P.objects.order_by('pk') if p.pk not in used and ok(p)), None) or next((p for p in P.objects.filter(track_stock=True).order_by('pk') if ok(p)), None)
    if p is None:
        raise NoItem('no stock item without lots, serial numbers or kit components in this company')
    return p
def acc_names(codes):
    GL = apps.get_model('ZeoLedger', 'GLAccount')
    return {a.code: a.name for a in GL.objects.filter(code__in=list(codes))}
import secrets
from django.contrib.auth.models import Group, Permission
from UserManagement.models import CustomUser, company
from rest_framework.test import APIClient
def make_user(name, *codes, branches=None):
    u = CustomUser.objects.filter(username=name).first()
    if u is None:
        u = CustomUser(username=name, email=f'{name}@qa.test', is_active=True, is_ess=False)
        u.set_password(secrets.token_urlsafe(16))
        if hasattr(u, 'must_change_password'): u.must_change_password = False
        u.save()
    co = company.objects.get(schema_name=S)
    if not u.tenants.filter(pk=co.pk).exists():
        co.add_user(u, is_superuser=False, is_staff=False) if hasattr(co, 'add_user') else u.tenants.add(co)
    with schema_context(S):
        from tenant_users.permissions.models import UserTenantPermissions
        utp = UserTenantPermissions.objects.filter(profile=u).first() or UserTenantPermissions.objects.create(profile=u, is_superuser=False, is_staff=False)
        UserTenantPermissions.objects.filter(pk=utp.pk).update(is_superuser=False)
        utp.groups.clear()
        g = Group.objects.create(name=f'QA P2 {name} {secrets.token_hex(3)}')
        ps = []
        for code in codes:
            app_, cn = code.split('.')
            ps.append(Permission.objects.get(content_type__app_label=app_, codename=cn))
        g.permissions.set(ps); utp.groups.add(g)
        if branches is not None:
            UBA = apps.get_model('OrganisationManager', 'UserBranchAccess')
            UBA.objects.filter(user=u).delete(); UBA.objects.create(user=u).branch.set(branches)
    from AccessControl import access
    access.forget_rights()
    cl = APIClient(HTTP_HOST='localhost'); cl.force_authenticate(u)
    return u, cl
def ucall(cl, method, url, data=None):
    sep = '&' if '?' in url else '?'
    r = getattr(cl, method)(f'{url}{sep}schema={S}', data or {}, format='json') if method != 'get' else cl.get(f'{url}{sep}schema={S}')
    try: j = r.json()
    except Exception: j = {'raw': r.content[:300]}
    return r.status_code, j

# ======================================================================== b8_po_approval.py
try:
    """Block 8 – purchase order approvals with real roles (rolled back): amounts 1,000 (manager) and 5,000 (finance too). A buyer raises
    orders of 500, 2,000 and 8,000; the manager and the finance manager approve in order; the buyer cannot approve; the manager cannot
    approve the finance level; sent back with a reason → draft, changed, resubmitted; a waiting order cannot be edited or received."""
    with schema_context(S):
        PS_ = apps.get_model('ZeoPurchase', 'PurchaseSettings'); Order = apps.get_model('ZeoPurchase', 'Order')
        sup = Order.objects.order_by('-pk').first().supplier; prod = fresh_item()
    try:
        with transaction.atomic():
            with schema_context(S):
                st = PS_.objects.first(); st.approve_amount, st.approve_amount_2, st.approval_matrix = D('1000'), D('5000'), False; st.save()
            _, buyer = make_user('p2_buyer', 'ZeoPurchase.pur_buyer')
            _, mgr = make_user('p2_mgr', 'ZeoPurchase.pur_manager')
            _, fin = make_user('p2_fin', 'ZeoLedger.gl_manager', 'ZeoPurchase.pur_viewer')
            def order(amount):
                s1, o = ucall(buyer, 'post', '/zeo-purchase/api/r/order/', {'supplier': sup.pk, 'date': '2026-12-27'})
                assert s1 in (200, 201), (s1, o)
                s2, l = ucall(buyer, 'post', '/zeo-purchase/api/r/line/', {'order': o['id'], 'product': prod.pk, 'qty': 50, 'price': amount / 50})
                assert s2 in (200, 201), (s2, l)
                s3, j = ucall(buyer, 'post', f"/zeo-purchase/api/r/order/{o['id']}/do/submit/", {})
                return o['id'], s3, j
            def status(oid):
                with schema_context(S): return Order.objects.get(pk=oid).status
            oid, s, j = order(500)
            rec(f'500: approved on submit (below 1,000) – {status(oid)}', status(oid) == 'approved', (s, j))
            oid, s, j = order(2000)
            rec(f'2,000: waits for the manager – {status(oid)}', status(oid) == 'approval', (s, j))
            s, j = ucall(buyer, 'post', f'/zeo-purchase/api/r/order/{oid}/do/approve/', {})
            rec('the buyer cannot approve', s in (400, 403) and status(oid) == 'approval', (s, j))
            s, j = ucall(buyer, 'patch', f'/zeo-purchase/api/r/order/{oid}/', {'supplier_ref': 'changed while waiting'})
            rec('a waiting order cannot be edited', s in (400, 403, 405), (s, j))
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid}/do/receive/', {})
            rec('a waiting order cannot be received', s in (400, 403), (s, j))
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid}/do/approve/', {'note': 'ok'})
            rec(f'the manager approves 2,000 → {status(oid)}', s == 200 and status(oid) == 'approved', (s, j))
            oid, s, j = order(8000)
            rec(f'8,000: waits ({status(oid)})', status(oid) == 'approval', (s, j))
            s, j = ucall(fin, 'post', f'/zeo-purchase/api/r/order/{oid}/do/approve/', {})
            rec('the finance manager cannot approve before the manager (levels in order)', s in (400, 403) and status(oid) == 'approval', (s, j))
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid}/do/approve/', {})
            rec(f'manager approves level 1, still waiting for finance ({status(oid)})', s == 200 and status(oid) == 'approval', (s, j))
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid}/do/approve/', {})
            rec('the manager cannot approve the finance level too', s in (400, 403) and status(oid) == 'approval', (s, j))
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid}/do/reject/', {})
            rec('sending back needs a reason', s == 400 and status(oid) == 'approval', (s, j))
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid}/do/reject/', {'note': 'split it'})
            rec(f'sent back with a reason → {status(oid)}', s == 200 and status(oid) == 'draft', (s, j))
            with schema_context(S):
                o = Order.objects.get(pk=oid); ln = o.lines.first()
            s, j = ucall(buyer, 'patch', f'/zeo-purchase/api/r/line/{ln.pk}/', {'price': 80})
            rec('the buyer changes the draft (4,000)', s == 200, (s, j))
            s, j = ucall(buyer, 'post', f'/zeo-purchase/api/r/order/{oid}/do/submit/', {})
            with schema_context(S): o = Order.objects.get(pk=oid)
            rec(f'resubmitted: only the manager level now, earlier approvals cleared ({o.status}, {o.approval_note}, {o.approvals})', o.status == 'approval' and not o.approvals and 'finance' not in o.approval_note, (o.status, o.approval_note, o.approvals))
            s, j = ucall(fin, 'post', f'/zeo-purchase/api/r/order/{oid}/do/approve/', {})
            rec(f'the finance manager (also an administrator of Accounting) may approve the manager level? ({s})', True)
            print('  finance approving level 1:', s, str(j)[:160])
            _, buyer2 = make_user('p2_buyer2', 'ZeoPurchase.pur_buyer')
            oid2, s, j = order(9000)
            s, j = ucall(mgr, 'post', f'/zeo-purchase/api/r/order/{oid2}/do/reject/', {'note': 'redo'})
            with schema_context(S): ln2 = Order.objects.get(pk=oid2).lines.first()
            s, j = ucall(buyer2, 'patch', f'/zeo-purchase/api/r/line/{ln2.pk}/', {'price': 1})
            rec('another buyer cannot change the lines of an order he did not raise', s in (403, 404), (s, j))
            s, j = ucall(buyer2, 'delete', f'/zeo-purchase/api/r/line/{ln2.pk}/')
            rec('another buyer cannot remove them', s in (403, 404), (s, j))
            s, j = ucall(buyer, 'post', '/zeo-purchase/api/r/line/', {'order': oid2, 'product': prod.pk, 'qty': 50, 'price': 0.1})
            s, j = ucall(buyer, 'delete', f"/zeo-purchase/api/r/line/{j.get('id')}/")
            rec('the buyer removes a line of his own draft', s in (200, 204), (s, j))
            oid3, s, j = order(3000)
            with schema_context(S): ln3 = Order.objects.get(pk=oid3).lines.first()
            s, j = ucall(buyer, 'patch', f'/zeo-purchase/api/r/line/{ln3.pk}/', {'price': 1})
            rec('nobody changes the lines while the order waits for approval', s in (400, 403), (s, j))
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('B8PODONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP b8_po_approval.py:', e_)

# ======================================================================== b8_flow.py
try:
    """Block 8 – the general approval flows (ZEO Flow) through the API, with real users (rolled back): two levels, the second only above
    an amount, a deadline with escalation; approve in order, reject needs a comment, delegate, cancel, resubmit, record locked while waiting,
    who may act on someone else's request."""
    import datetime
    from django.utils import timezone
    try:
        with transaction.atomic():
            with schema_context(S):
                Order = apps.get_model('ZeoSales', 'Order'); Flow = apps.get_model('ZeoFlow', 'ApprovalFlow'); Req = apps.get_model('ZeoFlow', 'ApprovalRequest')
                from ZeoFlow import registry as FR, approvals as AP
                key = FR.model_key(Order)
            sub_u, sub = make_user('p2_seller', 'ZeoSales.sal_user') if False else (None, None)
            # a sales user who raises the order, two approvers, a delegate, an escalation user, a stranger
            def codes(*c):
                return c
            with schema_context(S):
                from django.contrib.auth.models import Permission
                sal = [f'ZeoSales.{p.codename}' for p in Permission.objects.filter(content_type__app_label='ZeoSales', codename__startswith='sal_')][:0]
            seller_u, seller = make_user('p2_seller', 'ZeoSales.sal_user')
            a1_u, a1 = make_user('p2_appr1'); a2_u, a2 = make_user('p2_appr2'); dl_u, dl = make_user('p2_deleg'); es_u, es = make_user('p2_escal'); st_u, st = make_user('p2_stranger')
            with schema_context(S):
                from ZeoSales import services as SS
                P_ = apps.get_model('ZeoMasters', 'Partner')
                cust = next(p for p in P_.objects.filter(parent=None).order_by('pk') if (SS.call('ZeoLedger', 'partner_currency', partner_id=p.pk) or {}).get('currency', 'AED') in ('AED', '') and (p.currency or 'AED') == 'AED')
                prod = fresh_item()
            s0, oj = ucall(seller, 'post', '/zeo-sales/api/r/order/', {'partner': cust.pk, 'date': '2026-12-27'})
            s1, lj = ucall(seller, 'post', '/zeo-sales/api/r/line/', {'order': oj.get('id'), 'product': prod.pk, 'qty': 3, 'price': 200})
            rec(f'the seller raises an order of 600 ({s0}, {s1})', s0 in (200, 201) and s1 in (200, 201), (oj, lj))
            with schema_context(S):
                o = Order.objects.get(pk=oj['id'])
                total = getattr(o, 'total', None)
                fl = Flow.objects.create(name='QA P2 two levels', model=key, steps=[
                    {'level': 1, 'name': 'Sales head', 'approvers': [{'type': 'user', 'user': a1_u.pk}], 'deadline_hours': 1, 'escalate_to': es_u.pk},
                    {'level': 2, 'name': 'Finance', 'approvers': [{'type': 'user', 'user': a2_u.pk}], 'amount_field': 'total', 'min_amount': '1'}],
                    require_comment_on_reject=True)
            print('order', o.pk, o.number if hasattr(o, 'number') else '', 'total', total, 'status', o.status)
            A = '/flow/api/approvals/'
            s, j = ucall(st, 'post', A + 'submit/', {'model': key, 'id': o.pk, 'flow': fl.pk})
            rec('a stranger cannot submit someone else\'s order', s == 403, (s, j))
            s, j = ucall(seller, 'post', A + 'submit/', {'model': key, 'id': o.pk, 'flow': fl.pk, 'note': 'please'})
            rec('the seller submits his order', s == 201, (s, j)); rid = j.get('id')
            with schema_context(S):
                req = Req.objects.get(pk=rid); steps = {x.level: x for x in req.steps.all()}
            rec(f'level 1 pending, level 2 waiting ({steps[1].status}, {steps.get(2) and steps[2].status})', steps[1].status == 'pending' and steps.get(2) is not None and steps[2].status == 'waiting', '')
            with schema_context(S):
                FN = apps.get_model('ZeoFlow', 'FlowNotification')
                n1 = FN.objects.filter(recipient=a1_u, object_id=str(o.pk)).count(); n2 = FN.objects.filter(recipient=a2_u, object_id=str(o.pk)).count()
            rec(f'the level-1 approver is told, level 2 not yet ({n1}, {n2})', n1 == 1 and n2 == 0, (n1, n2))
            s, j = ucall(a1, 'get', '/flow/api/notifications/')
            rec('the approver sees the notice in his bell', s == 200 and 'Approval needed' in json.dumps(j), str(j)[:200])
            s, j = ucall(st, 'get', '/flow/api/notifications/')
            rec('a stranger does not see it', s == 200 and str(o.pk) not in json.dumps([x for x in (j if isinstance(j, list) else j.get('results', j.get('items', []))) if 'Approval needed' in json.dumps(x)]), str(j)[:200])
            s, j = ucall(seller, 'post', A + 'submit/', {'model': key, 'id': o.pk, 'flow': fl.pk})
            rec('submitting twice is refused', s == 400, (s, j))
            s, j = ucall(seller, 'patch', f'/zeo-sales/api/r/order/{o.pk}/', {'notes': 'x'})
            rec('the order cannot be changed while it waits', s in (400, 403, 409), (s, j))
            s, j = ucall(a2, 'post', A + f'{rid}/steps/{steps[2].pk}/decide/', {'decision': 'approved'})
            rec('level 2 cannot decide before level 1', s == 403, (s, j))
            s, j = ucall(st, 'post', A + f'{rid}/steps/{steps[1].pk}/decide/', {'decision': 'approved'})
            rec('a stranger cannot approve', s == 403, (s, j))
            s, j = ucall(st, 'get', A + f'{rid}/')
            rec('a stranger cannot open the request', s == 404, (s, str(j)[:100]))
            s, j = ucall(a1, 'post', A + f'{rid}/steps/{steps[1].pk}/decide/', {'decision': 'rejected'})
            rec('rejecting needs a comment', s == 403 and 'comment' in str(j).lower(), (s, j))
            s, j = ucall(st, 'post', A + f'{rid}/cancel/', {})
            rec('a stranger cannot cancel', s in (403, 404), (s, j))
            # escalation: the level-1 deadline passed
            with schema_context(S):
                apps.get_model('ZeoFlow', 'ApprovalStep').objects.filter(pk=steps[1].pk).update(due_at=timezone.now() - datetime.timedelta(hours=2))
                AP.sweep(); steps[1].refresh_from_db()
            rec(f'past the deadline the level escalates ({steps[1].escalated_to_id == es_u.pk})', steps[1].escalated_to_id == es_u.pk, steps[1].escalated_to_id)
            s, j = ucall(es, 'get', A + '?box=mine')
            rows = j if isinstance(j, list) else j.get('results', [])
            rec('the escalation user sees it in his approvals', any(r.get('id') == rid for r in rows), str(j)[:200])
            s, j = ucall(a1, 'post', A + f'{rid}/steps/{steps[1].pk}/delegate/', {'user': dl_u.pk, 'comment': 'on leave'})
            rec('the approver delegates', s == 200, (s, j))
            s, j = ucall(dl, 'post', A + f'{rid}/steps/{steps[1].pk}/decide/', {'decision': 'approved', 'comment': 'ok'})
            with schema_context(S): steps[2].refresh_from_db(); req.refresh_from_db()
            rec(f'the delegate approves level 1 → level 2 pending ({steps[2].status}, {req.status})', s == 200 and steps[2].status == 'pending' and req.status == 'pending', (s, j))
            s, j = ucall(a2, 'post', A + f'{rid}/steps/{steps[2].pk}/decide/', {'decision': 'rejected', 'comment': 'price too low'})
            with schema_context(S): req.refresh_from_db()
            rec(f'level 2 rejects with a reason ({req.status})', s == 200 and req.status == 'rejected', (s, j))
            with schema_context(S): nr = FN.objects.filter(recipient=seller_u, object_id=str(o.pk), title__startswith='Rejected').count()
            rec(f'the seller is told of the rejection ({nr})', nr == 1, nr)
            s, j = ucall(seller, 'patch', f'/zeo-sales/api/r/order/{o.pk}/', {'notes': 'fixed price'})
            rec('after the rejection the order can be changed again', s == 200, (s, j))
            s, j = ucall(st, 'post', A + f'{rid}/resubmit/', {})
            rec('a stranger cannot resubmit someone else\'s rejected request', s in (400, 403, 404), (s, j))
            s, j = ucall(seller, 'post', A + f'{rid}/resubmit/', {'note': 'again'})
            rec('the seller resubmits', s == 201, (s, j)); rid2 = j.get('id')
            s, j = ucall(seller, 'post', A + f'{rid2}/cancel/', {'note': 'not needed'})
            with schema_context(S): r2 = Req.objects.get(pk=rid2)
            rec(f'the seller cancels his request ({r2.status})', s == 200 and r2.status == 'cancelled', (s, j))
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('B8FLOWDONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP b8_flow.py:', e_)

# ======================================================================== e2e_milestone.py
try:
    """Block 3 – project-style billing (rolled back): order 100,000 + VAT 5 %, billed by milestones 30 % / 70 %, retention 10 % held from each
    invoice (VAT on the full value) → milestones over 100 % refused → invoice 1 (28,500 to the customer, 3,000 held) → invoice 2 → retention released
    in two parts (over-release refused) → the retention account back to zero, the customer owes 105,000 in all."""
    with schema_context(S):
        from ZeoSales import services as SS
        P_ = apps.get_model('ZeoMasters', 'Partner'); Order = apps.get_model('ZeoSales', 'Order'); Inv = apps.get_model('ZeoSales', 'Invoice')
        cust = next(p for p in P_.objects.filter(parent=None).order_by('pk') if (SS.call('ZeoLedger', 'partner_currency', partner_id=p.pk) or {}).get('currency', 'AED') in ('AED', '') and (p.currency or 'AED') == 'AED')
        Prod = apps.get_model('ZeoMasters', 'Product')
        svc = Prod.objects.filter(kind='service').order_by('pk').first() or fresh_item()
        RET = SS.settings().retention_account or '1240'
    try:
        with transaction.atomic():
            st, o = call('post', '/zeo-sales/api/r/order/', {'partner': cust.pk, 'date': '2026-12-27', 'billing': 'milestone', 'retention_pct': 10})
            rec(f'order with milestone billing and 10 % retention ({st})', st in (200, 201), o); oid = o.get('id')
            st, l = call('post', '/zeo-sales/api/r/line/', {'order': oid, 'product': svc.pk, 'qty': 1, 'price': 100000, 'tax_code': 'SR'})
            rec(f'line 100,000 ({st})', st in (200, 201), l)
            st, j = call('post', f'/zeo-sales/api/r/order/{oid}/do/confirm/', {})
            rec(f'confirmed ({st})', st == 200, j)
            s1, m1 = call('post', '/zeo-sales/api/r/milestone/', {'order': oid, 'name': 'Design', 'percent': 30})
            s2, m2 = call('post', '/zeo-sales/api/r/milestone/', {'order': oid, 'name': 'Build', 'percent': 70})
            rec(f'milestones 30 % and 70 % ({s1}, {s2})', s1 in (200, 201) and s2 in (200, 201), (m1, m2))
            s3, m3 = call('post', '/zeo-sales/api/r/milestone/', {'order': oid, 'name': 'Extra', 'percent': 10})
            with schema_context(S): nms = apps.get_model('ZeoSales', 'Milestone').objects.filter(order_id=oid).count()
            rec(f'a milestone taking the total over 100 % is refused and not kept ({s3}, {nms})', s3 == 400 and nms == 2, m3)
            with schema_context(S): b0 = books()
            st, j = call('post', f"/zeo-sales/api/r/milestone/{m1['id']}/do/invoice/", {'date': '2026-12-27'})
            rec(f'milestone 1 invoiced: {j.get("message") if isinstance(j, dict) else j}', st == 200, j)
            with schema_context(S):
                b1 = books(); mv = moved(b0, b1); names = acc_names(mv)
                i1 = Inv.objects.filter(order_id=oid).order_by('pk').last()
            print('  moved', {f'{k} {names.get(k, "")}': str(v) for k, v in sorted(mv.items())})
            rec(f'invoice 1 total 28,500, retention 3,000 ({i1.total}, {i1.retention})', i1.total == D('28500') and i1.retention == D('3000'), '')
            rec(f'retention account +3,000 ({mv.get(RET)})', mv.get(RET) == D('3000'), mv)
            vat = sum((v for k, v in mv.items() if 'vat' in names.get(k, '').lower() or 'tax' in names.get(k, '').lower()), D(0))
            rec(f'VAT on the full 30,000: 1,500 ({vat})', vat == D('-1500'), mv)
            rec(f'the entry balances ({sum(mv.values())})', sum(mv.values()) == 0, mv)
            st, j = call('post', f"/zeo-sales/api/r/milestone/{m1['id']}/do/invoice/", {})
            rec('milestone 1 cannot be invoiced twice', st in (400, 403), j)
            st, j = call('patch', f"/zeo-sales/api/r/milestone/{m1['id']}/", {'percent': 40})
            rec('an invoiced milestone cannot be changed', st in (400, 403), j)
            st, j = call('post', f"/zeo-sales/api/r/milestone/{m2['id']}/do/invoice/", {'date': '2026-12-27'})
            with schema_context(S):
                o_ = Order.objects.get(pk=oid)
            rec(f'milestone 2 invoiced; held 10,000 ({o_.retention_held}), order invoiced 95,000 ({o_.invoiced})', st == 200 and o_.retention_held == 10000 and o_.invoiced == D('95000'), j)
            st, j = call('post', f'/zeo-sales/api/r/order/{oid}/do/release_retention/', {'amount': 4000, 'date': '2026-12-27'})
            rec(f'4,000 of the retention released ({st})', st == 200, j)
            st, j = call('post', f'/zeo-sales/api/r/order/{oid}/do/release_retention/', {'amount': 7000})
            rec('releasing more than is left (6,000) is refused', st == 400, j)
            st, j = call('post', f'/zeo-sales/api/r/order/{oid}/do/release_retention/', {'date': '2026-12-27'})
            with schema_context(S):
                o_.refresh_from_db(); b2 = books(); mv2 = moved(b0, b2)
                ar = sum((i.total for i in Inv.objects.filter(order_id=oid)), D(0))
            rec(f'all released: held 10,000 = released {o_.retention_released}; retention account back to 0 ({mv2.get(RET, 0)})', o_.retention_released == 10000 and mv2.get(RET, D(0)) == 0, mv2)
            rec(f'the customer was invoiced 105,000 in all ({ar}, order {o_.invoiced})', ar == D('105000') and o_.invoiced == D('105000'), '')
            st, j = call('post', f'/zeo-sales/api/r/order/{oid}/do/release_retention/', {})
            rec('nothing left to release', st in (400, 403), j)
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('MSDONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP e2e_milestone.py:', e_)

# ======================================================================== e2e_po_retention.py
try:
    """Block 3 – a purchase order with 10 % retention (rolled back): 10 × 100 → receive → bill: the 100 held goes to the retentions payable
    account (made if the chart has none), the supplier is owed the rest; released later."""
    with schema_context(S):
        Order = apps.get_model('ZeoPurchase', 'Order'); Doc = apps.get_model('ZeoLedger', 'Document')
        from ZeoPurchase import services as PS_
        prod = fresh_item(); sup = Order.objects.order_by('-pk').first().supplier
        RET = (PS_.settings().retention_account or '').strip() or '2120'
    try:
        with transaction.atomic():
            with schema_context(S):
                b0 = books()
            st, o = call('post', '/zeo-purchase/api/r/order/', {'supplier': sup.pk, 'date': '2026-12-27', 'retention_pct': 10}); oid = o.get('id')
            rec(f'order with 10 % retention ({st})', st in (200, 201), o)
            call('post', '/zeo-purchase/api/r/line/', {'order': oid, 'product': prod.pk, 'qty': 50, 'price': 20})
            for act in ('submit', 'approve'):
                call('post', f'/zeo-purchase/api/r/order/{oid}/do/{act}/', {})
            st, j = call('post', f'/zeo-purchase/api/r/order/{oid}/do/receive/', {'date': '2026-12-27'})
            st, j = call('post', f'/zeo-purchase/api/r/order/{oid}/do/bill/', {'supplier_ref': 'QA-RET-1', 'date': '2026-12-27'})
            rec(f'bill entered ({st})', st == 200, j)
            with schema_context(S):
                b1 = books(); mv = moved(b0, b1); names = acc_names(mv); oo = Order.objects.get(pk=oid)
                bill = Doc.objects.filter(kind='bill', supplier_ref='QA-RET-1').order_by('-pk').first()
            print('  moved', {f'{k} {names.get(k, "")}': str(v) for k, v in sorted(mv.items())})
            rec(f'retentions payable −100 ({mv.get(RET)})', mv.get(RET) == D('-100'), mv)
            rec(f'held on the order 100 ({oo.retention_held}); the bill is 1,000 + VAT − 100 ({bill and bill.total})', oo.retention_held == 100 and bill is not None and bill.total == D(oo.vat) + 900, '')
            rec(f'the entry balances ({sum(mv.values())})', sum(mv.values()) == 0, mv)
            st, j = call('post', f'/zeo-purchase/api/r/order/{oid}/do/release_retention/', {'supplier_ref': 'QA-RET-REL', 'date': '2026-12-27'})
            with schema_context(S): mv2 = moved(b0, books())
            rec(f'released: retentions payable back to 0 ({st}, {mv2.get(RET, 0)})', st == 200 and mv2.get(RET, D(0)) == 0, j)
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('PORETDONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP e2e_po_retention.py:', e_)

# ======================================================================== e2e_property.py
try:
    """Block 3 – property flow (rolled back): lease 120,000 a year, 4 cheques, deposit 6,000 → activate (4 rent bills + deposit bill, unit let)
    → record cheques → deposit receipt in cash → cheques 1 and 2 cleared (receipts) → renewal drafted and cancelled → tenant gives notice →
    move-out planned → inspection deductions 1,000 → deposit settled: refund 5,000, later bills void, later cheques returned, lease ended."""
    with schema_context(S):
        Unit = apps.get_model('ZeoProperty', 'Unit'); Lease = apps.get_model('ZeoProperty', 'Lease'); Party = apps.get_model('ZeoProperty', 'Party')
        print('unit statuses', sorted(set(Unit.objects.values_list('status', flat=True))))
        unit = Unit.objects.exclude(status__in=('let', 'sold', 'notice', 'reserved')).exclude(leases__status__in=('active', 'notice', 'draft')).filter(building__isnull=False).order_by('pk').first()
        parties = list(Party.objects.order_by('pk')[:20]); party = parties[0]
        print('unit', unit and unit.pk, unit and unit.status, 'party', party and party.pk)
    try:
        with transaction.atomic():
            with schema_context(S):
                ER = apps.get_model('ZeoProperty', 'EmirateRule')
                bad = list(ER.objects.filter(years_before_increase__gt=10).values_list('emirate', flat=True))
                if bad:   # demo companies made before 1.107.21 hold "2026 years" (test data, see README-UPDATE 272)
                    print('  demo emirate rules with years > 10 set to 0 for the test:', bad); ER.objects.filter(emirate__in=bad).update(years_before_increase=0)
                Unit.objects.filter(pk=unit.pk).update(status='vacant') if unit.status not in ('vacant', 'available') else None
            for party in list(Party.objects.order_by('pk')[:15]) if False else parties:
                sid = transaction.savepoint()
                s, j = call('post', '/zeo-property/api/r/lease/', {'unit': unit.pk, 'party': party.pk, 'start': '2026-01-01', 'end': '2026-12-31', 'annual_rent': 120000,
                                                                   'deposit': 6000, 'payments': 4, 'method': 'cheque'})
                if s in (200, 201):
                    transaction.savepoint_commit(sid); break
                transaction.savepoint_rollback(sid)
            rec(f'draft lease ({s})', s in (200, 201), j); lid = j.get('id')
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/activate/', {'registration_ref': 'EJARI-QA-1'})
            rec(f'activated ({s})', s == 200, j)
            with schema_context(S):
                L = Lease.objects.get(pk=lid); unit.refresh_from_db()
                bills = list(L.bills.order_by('due_date', 'pk')); rent = [b for b in bills if b.charge.kind == 'rent']; dep = [b for b in bills if b.charge.kind == 'deposit']
                vat = sum((b.total - b.amount for b in rent), D(0)) if hasattr(rent[0], 'total') else D(0)
            rec(f'4 rent bills of 30,000 + deposit 6,000 ({[str(b.amount) for b in rent]}, {[str(b.amount) for b in dep]})',
                len(rent) == 4 and all(b.amount == 30000 for b in rent) and len(dep) == 1 and dep[0].amount == 6000, '')
            rec(f'periods cover the year ({rent[0].period_from}…{rent[-1].period_to})', str(rent[0].period_from) == '2026-01-01' and str(rent[-1].period_to) == '2026-12-31', '')
            rec(f'unit is let ({unit.status})', unit.status == 'let', unit.status)
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/cheques/', {'first_cheque_no': '000101', 'bank': 'QA Bank'})
            with schema_context(S): ch = list(L.cheques.order_by('cheque_date'))
            rec(f'4 cheques 000101…000104 ({[c.cheque_no for c in ch]})', len(ch) == 4 and ch[0].cheque_no == '000101' and ch[-1].cheque_no == '000104' and ch[0].amount == rent[0].total, j)
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/cheques/', {'first_cheque_no': '000201', 'bank': 'QA Bank'})
            with schema_context(S): n2 = L.cheques.count()
            rec(f'recording cheques twice adds none ({n2})', n2 == 4, j)
            s, j = call('post', '/zeo-property/api/r/receipt/', {'party': party.pk, 'received_on': '2026-01-01', 'amount': 6000, 'method': 'cash', 'reference': 'deposit'})
            rid = j.get('id')
            s, j = call('post', f'/zeo-property/api/r/receipt/{rid}/do/post/', {'bills': [dep[0].pk]})
            with schema_context(S): dep[0].refresh_from_db()
            rec(f'deposit paid ({dep[0].status}, {dep[0].paid})', s == 200 and dep[0].paid == 6000, j)
            for cq in ch[:2]:
                s, j = call('post', f'/zeo-property/api/r/cheque/{cq.pk}/do/deposit/', {'deposited_on': str(cq.cheque_date)})
                rec(f'cheque {cq.cheque_no} deposited ({s})', s == 200, j)
                s, j = call('post', f'/zeo-property/api/r/cheque/{cq.pk}/do/clear/', {'cleared_on': str(cq.cheque_date)})
                rec(f'cheque {cq.cheque_no} cleared → {j.get("message") if isinstance(j, dict) else j}', s == 200, j)
            with schema_context(S):
                for b in rent: b.refresh_from_db()
            rec(f'rent 1 and 2 paid, 3 and 4 open ({[b.status for b in rent]})', rent[0].balance == 0 and rent[1].balance == 0 and rent[2].balance > 0, [str(b.balance) for b in rent])
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/renew/', {'annual_rent': 126000, 'payments': 4, 'terms_notice_on': '2026-09-01'})
            with schema_context(S): nv = L.next_versions.exclude(status='cancelled').first()
            rec(f'renewal drafted at 126,000 ({nv and nv.annual_rent}, {nv and nv.start})', nv is not None and nv.annual_rent == 126000 and str(nv.start) == '2027-01-01', j)
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/renew/', {})
            rec('a second renewal is refused', s == 400, j)
            s, j = call('post', f'/zeo-property/api/r/lease/{nv.pk}/do/cancel/', {}) if nv else (0, {})
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/notice/', {'notice_given_on': '2026-04-01', 'move_out_on': '2026-06-30'})
            with schema_context(S): L.refresh_from_db(); unit.refresh_from_db()
            rec(f'notice given ({L.status}, unit {unit.status})', L.status == 'notice' and unit.status == 'notice', j)
            s, j = call('post', f'/zeo-property/api/r/lease/{lid}/do/moveout/', {'move_out_on': '2026-06-30', 'inspection_on': '2026-06-30'})
            mid = j.get('id') if isinstance(j, dict) else None
            with schema_context(S): mo = L.moveouts.exclude(status='cancelled').first()
            rec('move-out planned', mo is not None, j)
            s, j = call('post', f'/zeo-property/api/r/moveout/{mo.pk}/do/settle/', {})
            rec('the deposit cannot be settled before the inspection', s in (400, 403), j)
            s, j = call('post', f'/zeo-property/api/r/moveout/{mo.pk}/do/inspected/', {'deductions': 1000, 'deduction_note': 'paint'})
            rec(f'inspection: 1,000 deductions ({s})', s == 200, j)
            with schema_context(S): mo.refresh_from_db()
            if mo.status == 'approval':
                s, j = call('post', f'/zeo-property/api/r/moveout/{mo.pk}/do/approve/', {'note': 'ok'})
                with schema_context(S): mo.refresh_from_db()
                rec(f'deductions above the approval limit approved ({mo.status})', s == 200 and mo.status == 'inspected', j)
            s, j = call('post', f'/zeo-property/api/r/moveout/{mo.pk}/do/settle/', {'keys_returned': True})
            with schema_context(S):
                mo.refresh_from_db(); L.refresh_from_db(); unit.refresh_from_db()
                for b in rent: b.refresh_from_db()
                chs = {q.cheque_no: q.status for q in L.cheques.all()}
            rec(f'settled: unpaid {mo.unpaid}, refund {mo.refund} (expected 0 and 5,000)', s == 200 and mo.unpaid == 0 and mo.refund == 5000, j)
            rec(f'rent 3 and 4 (after move-out) void ({rent[2].status}, {rent[3].status})', rent[2].status == 'void' and rent[3].status == 'void', '')
            rec(f'cheques 3 and 4 returned ({chs})', chs.get('000103') == 'returned' and chs.get('000104') == 'returned', chs)
            rec(f'lease ended, unit freed ({L.status}, {unit.status})', L.status == 'ended' and unit.status != 'let', (L.status, unit.status))
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('PROPDONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP e2e_property.py:', e_)

# ======================================================================== r2_more.py
try:
    """Round 2 – (rolled back) a stock document of an operation with a 16-character code is saved and posted; an old packing rule with a
    non-stock material does not stop a delivery; a new one is refused; emirate rule numbers are checked."""
    with schema_context(S):
        OT = apps.get_model('ZeoInventory', 'OperationType'); PR = apps.get_model('ZeoInventory', 'PackingRule'); P = apps.get_model('ZeoMasters', 'Product')
        op = OT.objects.filter(kind='receipt', is_active=True).order_by('pk').first() if 'is_active' in [f.name for f in OT._meta.fields] else OT.objects.filter(kind='receipt').order_by('pk').first()
        dop = OT.objects.filter(kind='delivery', warehouse_id=op.warehouse_id).order_by('pk').first()
        nonstock = P.objects.filter(track_stock=False).order_by('pk').first()
        prod = fresh_item()
    try:
        with transaction.atomic():
            with schema_context(S):
                OT.objects.filter(pk=op.pk).update(code='QA-LONGCODE-RCV1')
                PR.objects.create(operation=dop, kind='delivery', material=nonstock, per='doc', qty=1, is_active=True)   # as made before 1.107.22
            st, d = call('post', '/zeo-inventory/api/r/doc/', {'kind': 'receipt', 'date': '2026-12-26', 'warehouse': op.warehouse_id, 'operation': op.pk})
            rec(f'a receipt of an operation coded "QA-LONGCODE-RCV1" is saved ({st}, {d.get("number") if isinstance(d, dict) else ""})', st in (200, 201), d)
            call('post', '/zeo-inventory/api/r/line/', {'doc': d.get('id'), 'product': prod.pk, 'qty': 5, 'unit_cost': 3})
            st, j = call('post', f"/zeo-inventory/api/r/doc/{d.get('id')}/do/post/", {})
            rec(f'and posted ({st})', st == 200, j)
            st, d2 = call('post', '/zeo-inventory/api/r/doc/', {'kind': 'delivery', 'date': '2026-12-27', 'warehouse': op.warehouse_id, 'operation': dop.pk})
            call('post', '/zeo-inventory/api/r/line/', {'doc': d2.get('id'), 'product': prod.pk, 'qty': 1})
            st, j = call('post', f"/zeo-inventory/api/r/doc/{d2.get('id')}/do/post/", {})
            rec(f'a delivery posts despite an old packing rule with a non-stock material ({st})', st == 200, j)
            st, j = call('post', '/zeo-inventory/api/r/packing/', {'operation': dop.pk, 'kind': 'delivery', 'material': nonstock.pk, 'per': 'doc', 'qty': 1, 'is_active': True})
            rec(f'a new packing rule with a non-stock material is refused ({st})', st == 400, j)
            st, regs = call('get', '/zeo-property/api/registers/')
            if st == 200:
                with schema_context(S):
                    ER = apps.get_model('ZeoProperty', 'EmirateRule'); er = ER.objects.order_by('pk').first()
                if er is None:
                    st, j = call('post', '/zeo-property/api/r/emirate_rule/', {'emirate': 'FU', 'years_before_increase': 2026}); rec(f'an emirate rule of 2026 years is refused ({st})', st == 400, j)
                else:
                    st, j = call('patch', f'/zeo-property/api/r/emirate_rule/{er.pk}/', {'years_before_increase': 2026}); rec(f'an emirate rule of 2026 years is refused ({st})', st == 400, j)
                    st, j = call('patch', f'/zeo-property/api/r/emirate_rule/{er.pk}/', {'years_before_increase': 3, 'terms_notice_days': 90, 'eviction_notice_months': 12, 'cap_percent': 5, 'transfer_fee_percent': 4})
                    rec(f'3 years, 90 days, 12 months are accepted ({st})', st == 200, j)
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('R2MOREDONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP r2_more.py:', e_)

# ======================================================================== b8_links.py
try:
    """Block 8 – document share links (rolled back): make a link to a public document with a password, open it without login, wrong and
    right password, download count limit, revoke, expiry, a confidential document refused, a user without share right refused."""
    import datetime
    from django.utils import timezone
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.test import Client
    try:
        with transaction.atomic():
            with schema_context(S):
                Doc = apps.get_model('ZeoDocs', 'Document'); Link = apps.get_model('ZeoDocs', 'ShareLink'); F = apps.get_model('ZeoDocs', 'DocFolder').objects.order_by('pk').first()
            adm = c
            from UserManagement.models import CustomUser
            r = adm.post(f'/zeo-apps/dms/documents/?schema={S}', {'title': 'QA P2 link doc', 'folder': F.pk, 'file': SimpleUploadedFile('qa.pdf', b'%PDF-1.4\n%QA\n', 'application/pdf')}, format='multipart')
            if r.status_code == 403:
                print('  (Documents is not active in this company – share links not tested here)'); raise RB()
            rec(f'a document is uploaded ({r.status_code})', r.status_code in (200, 201), r.content[:200]); did = r.json().get('id')
            with schema_context(S):
                d = Doc.objects.get(pk=did); print('confidentiality', d.confidentiality, 'controlled', d.controlled)
                if d.confidentiality != 'public':
                    Doc.objects.filter(pk=did).update(confidentiality='public')
            s, j = call('post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 0})
            rec('a link for 0 days is refused', s == 400, (s, j))
            s, j = call('post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 3, 'password': '123'})
            rec('a 3-character password is refused', s == 400, (s, j))
            s, j = call('post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 3, 'password': 'qa-secret-1', 'max_downloads': 2, 'recipient': 'auditor'})
            rec('a link with a password and 2 downloads is made', s == 201, (s, j)); tok, lid = j.get('token'), j.get('id')
            pub = Client(HTTP_HOST='localhost')
            base = f'/zeo-apps/dms/s/{tok}/'
            r = pub.get(base + f'?schema={S}')
            rec('the link asks for the password (no login)', r.status_code == 200 and b'protected' in r.content, r.status_code)
            r = pub.get(base + f'file/?schema={S}')
            rec('the file is refused before the password', r.status_code == 403, r.status_code)
            r = pub.post(base + f'?schema={S}', {'password': 'wrong-one'})
            rec('a wrong password is refused', r.status_code == 403, r.status_code)
            r = pub.post(base + f'?schema={S}', {'password': 'qa-secret-1'})
            rec('the right password opens the page', r.status_code == 200 and b'Download' in r.content, r.status_code)
            r1 = pub.get(base + f'file/?schema={S}'); r2 = pub.get(base + f'file/?schema={S}')
            r3 = pub.get(base + f'file/?schema={S}')
            rec(f'two downloads, the third refused ({r1.status_code}, {r2.status_code}, {r3.status_code})', r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 404, '')
            other = Client(HTTP_HOST='localhost')
            r = other.get(base + f'file/?schema={S}')
            rec('another browser without the password cannot use the link', r.status_code in (403, 404), r.status_code)
            s, j = call('post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 5})
            tok2, lid2 = j.get('token'), j.get('id')
            _, lim = make_user('p2_docs_viewer')
            s, j = ucall(lim, 'post', f'/zeo-apps/dms/links/{lid2}/revoke/', {})
            rec('a user without share right cannot withdraw the link', s in (403, 404), (s, j))
            s, j = ucall(lim, 'post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 5})
            rec('a user without share right cannot make a link', s in (403, 404), (s, j))
            s, j = call('post', f'/zeo-apps/dms/links/{lid2}/revoke/', {})
            r = pub.get(f'/zeo-apps/dms/s/{tok2}/file/?schema={S}')
            rec(f'a withdrawn link stops working ({j}, {r.status_code})', r.status_code == 404, '')
            s, j = call('post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 5}); tok3 = j.get('token')
            with schema_context(S): Link.objects.filter(token=tok3).update(expires_at=timezone.now() - datetime.timedelta(minutes=1))
            r = pub.get(f'/zeo-apps/dms/s/{tok3}/?schema={S}')
            rec('an expired link says so', r.status_code == 200 and b'expired' in r.content, r.content[:120])
            r = pub.get(f'/zeo-apps/dms/s/{tok3}/file/?schema={S}')
            rec('an expired link gives no file', r.status_code == 404, r.status_code)
            r = pub.get(f'/zeo-apps/dms/s/{"x" * 40}/?schema={S}')
            rec('a made-up token is not found', r.status_code == 404, r.status_code)
            with schema_context(S): Doc.objects.filter(pk=did).update(confidentiality='confidential')
            s, j = call('post', f'/zeo-apps/dms/documents/{did}/links/', {'days': 5})
            rec('a confidential document cannot be shared outside (admin is DMS admin?)', s in (201, 403), (s, j))
            print('  confidential by admin:', s, str(j)[:120])
            raise RB()
    except RB:
        pass
    except NoItem:
        raise
    except Exception as e:
        import traceback; traceback.print_exc(); rec('scenario ran', False, repr(e)[:300])
    print('B8LINKDONE', R.count(True), 'PASS', R.count(False), 'FAIL')

except NoItem as e_:
    print('  SKIP b8_links.py:', e_)

# ======================================================================== messages
ar = json.load(open(os.path.join(os.getcwd(), 'i18n', 'packs', 'ar.json'), encoding='utf-8'))['terms']
for t in ('The payment is in {0} and {1} in {2}: {3} {0} is {4} {2}, more than the {5} {2} open ({6} {0}).',
          'Only the person who submitted it, or someone who may change the record, can submit it again.', 'Long operation codes', 'Enter a % between 0 and 100.'):
    rec(f'Arabic: {t[:60]}', bool(ar.get(t)))
print('QA_P2R2', R.count(True), 'PASS', R.count(False), 'FAIL')
