"""v1.106.16 QA 16/16 – multi-company and group on a real install: inter-company charge posted in both companies, inter-company balances
that agree, a sales order that makes the purchase order in the other company and an invoice that makes its supplier bill, and a
consolidation that eliminates the inter-company balances and adds up to 0. Everything runs in one transaction that is rolled back.

    ZEO_TEST_SCHEMA=<company A> ZEO_TEST_SCHEMA2=<company B> python manage.py shell < tests/qa16_multi_company_test.py

Both companies need Accounting, Sales, Purchase and Inventory active and the same company currency."""
import json
import os
import traceback
from datetime import date
from decimal import Decimal

from django.db import transaction
from django_tenants.utils import schema_context

A = os.environ.get('ZEO_TEST_SCHEMA', 'qa1')
B = os.environ.get('ZEO_TEST_SCHEMA2', 'qa2')
R = []


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:400]))


class Rollback(Exception):
    pass


def ic_accounts():
    """an inter-company receivable and payable account of the company (made for the test when there is none)"""
    from ZeoLedger.models import GLAccount
    rcv = GLAccount.objects.filter(type='asset', intercompany=True).first()
    pay = GLAccount.objects.filter(type='liability', intercompany=True).first()
    if rcv is None:
        rcv = GLAccount.objects.create(code='1199QA', name='Due from group companies (QA)', intercompany=True, group='current_asset')
    if pay is None:
        pay = GLAccount.objects.create(code='2199QA', name='Due to group companies (QA)', intercompany=True, group='current_liability')
    return rcv, pay


def link_to(other, other_name, partner_name):
    from ZeoInventory.models import InterCompany
    from ZeoLedger.models import IcLink
    from ZeoMasters.models import Partner
    p = Partner.objects.create(name=partner_name, kind='company')
    rcv, pay = ic_accounts()
    IcLink.objects.create(schema=other, name=other_name, partner=p, due_from=rcv, due_to=pay)
    InterCompany.objects.create(partner=p, other_schema=other, other_name=other_name)
    return p


def item(code):
    from ZeoMasters.models import Product
    return Product.objects.filter(code=code).first() or Product.objects.create(code=code, name='QA group item')


try:
    from ZeoLedger import group as G
    from ZeoLedger import services as S
    from ZeoLedger.models import ConsGroup, GLAccount, IcCharge
    from django.db.models import Sum
    with transaction.atomic():
        with schema_context(A):
            name_a = G.company_name(A)
        with schema_context(B):
            name_b = G.company_name(B)
            pa = link_to(A, name_a, f'{name_a} (group)')
            item('QAGRP-1')
            exp_b = GLAccount.objects.filter(type='expense', control='', is_heading=False, is_active=True).first()
            cur_b = S.base_currency()
        with schema_context(A):
            pb = link_to(B, name_b, f'{name_b} (group)')
            item('QAGRP-1')
            cur_a = S.base_currency()
            rec('setup', 'same company currency', cur_a == cur_b, f'{cur_a} / {cur_b}')
            inc_a = GLAccount.objects.filter(type='income', control='', is_heading=False, is_active=True).first()
            link = G.IcLink.objects.get(schema=B)
            # ------------------------------------------------ inter-company charge, posted in both companies
            ch = IcCharge.objects.create(date=date.today(), link=link, description='QA management fee', amount=Decimal('12500'),
                                         income_account=inc_a, their_account=exp_b.code)
            G.post_charge(ch)
            ch.refresh_from_db()
            rec('inter-company', 'charge posted here', ch.status == 'posted' and ch.entry_id is not None, ch.number)
        with schema_context(B):
            from ZeoLedger.models import Entry
            te = Entry.objects.filter(source='ic', reference=ch.number, status='posted').first()
            tl = te.lines.aggregate(d=Sum('debit'), c=Sum('credit')) if te else {}
            rec('inter-company', 'and the mirror entry in the other company', te is not None and tl['d'] == tl['c'] == Decimal('12500.00'),
                f'{te.number if te else None} {tl}')
        with schema_context(A):
            bal = [r for r in G.ic_balances(date.today()) if r['schema'] == B]
            rec('inter-company', 'balances agree in both companies (difference 0)', bal and bal[0].get('difference') == 0,
                {k: str(v) for k, v in (bal[0] if bal else {}).items()})
            # ------------------------------------------------ sales order here -> purchase order there; invoice -> supplier bill
            from ZeoMasters.models import Product
            from ZeoSales import services as SS
            from ZeoSales.models import Order, OrderLine
            prod = Product.objects.get(code='QAGRP-1')
            so = Order.objects.create(partner=pb, date=date.today())
            ln = OrderLine(order=so, product=prod, description='QA group item', qty=Decimal('4'), price=Decimal('250'))
            ln.is_service = True
            SS.price_line(ln)
            ln.save()
            SS.totals(so)
            SS.confirm(so, None, manager=True)
            so.refresh_from_db()
            from ZeoGroup.models import IcDoc
            d = IcDoc.objects.filter(kind='order', src_schema=A, src_id=so.pk).first()
            rec('inter-company', 'confirmed sales order makes the purchase order in the other company', d is not None and d.status == 'done',
                f'{so.number} {so.status} -> {d.status if d else None}: {d.note if d else ""}')
            if d is not None and d.status == 'done':
                with schema_context(B):
                    from ZeoPurchase.models import Order as PO
                    po = PO.objects.filter(pk=d.tgt_id).first()
                    rec('inter-company', 'purchase order: supplier is the selling company, same total', po is not None and po.supplier_id == pa.pk
                        and po.net == so.net, f'{po.number if po else None} {po.net if po else None} vs {so.net}')
                    if po is not None and po.status in ('approval', 'draft'):
                        from ZeoPurchase import services as PS
                        try:
                            PS.approve(po, None) if hasattr(PS, 'approve') else None
                        except Exception as ex:   # noqa: BLE001
                            rec('inter-company', 'approve the purchase order', False, ex)
                inv = SS.invoice(so, on=date.today())
                b = IcDoc.objects.filter(kind='bill', src_schema=A, src_id=inv.pk).first()
                rec('inter-company', 'customer invoice makes the supplier bill in the other company', b is not None and b.status == 'done',
                    f'{inv.doc_number} -> {b.status if b else None}: {b.note if b else ""}')
            # ------------------------------------------------ consolidation
            g = ConsGroup.objects.create(code='QAGRP', name='QA group', currency=cur_a, members=[{'schema': A, 'name': name_a}, {'schema': B, 'name': name_b}])
            d0, d1 = date(date.today().year, 1, 1), date.today()
            res = G.consolidate(g, d0, d1)
            cols, rows, notes, cta, ic_diff = res
            total = sum((r['cons'] for r in rows), Decimal(0))
            rec('consolidation', 'consolidated trial balance adds up to 0', abs(total) < Decimal('0.05'), f'{total} ({len(rows)} accounts, inter-company difference {ic_diff})')
            rcv, pay = ic_accounts()
            left = [(r['code'], r['total'], r['elim'], r['cons']) for r in rows if r['code'] in ((rcv.group_code or rcv.code), (pay.group_code or pay.code))]
            rec('consolidation', 'inter-company balances eliminated (0 after elimination)', left and all(x[3] == 0 for x in left), left)
            # the group sale above (invoice here, supplier bill there): its receivable / payable and revenue / cost are inside the group too
            ar = S.account('receivable')
            ap_code = None
            with schema_context(B):
                ap = S.account('payable')
                ap_code = ap.group_code or ap.code
            sale = [(r['code'], r['vals'], r['elim'], r['cons']) for r in rows if r['code'] in ((ar.group_code or ar.code), ap_code)]
            # v1.107.24 (P4): on companies that also trade outside the group the accounts keep their other balances – what must hold is that
            # the group sale's receivable and payable are eliminated, each by the invoice total (net + VAT)
            try:
                gross = Decimal(str(inv.total))
            except Exception:   # noqa: BLE001
                gross = None
            el = {x[0]: x[2] for x in sale}
            ar_c = ar.group_code or ar.code
            rec('consolidation', 'group sale: receivable / payable between the two companies eliminated',
                bool(sale) and el.get(ar_c, 0) < 0 and el.get(ap_code, 0) > 0 and el.get(ar_c, 0) + el.get(ap_code, 0) == 0
                and (gross is None or -el.get(ar_c, 0) == gross), [(k, str(v)) for k, v in el.items()] + [('invoice total', str(gross))])
            rv = [(r['code'], r['type'], r['vals'], r['elim'], r['cons']) for r in rows if r['type'] in ('income', 'expense')]
            inc_el = sum((x[3] for x in rv if x[1] == 'income'), Decimal(0)); exp_el = sum((x[3] for x in rv if x[1] == 'expense'), Decimal(0))
            rec('consolidation', 'group sale: revenue and cost inside the group eliminated (income and expense eliminations equal and opposite)',
                inc_el > 0 and inc_el + exp_el == 0, f'income {inc_el} expense {exp_el} – ' + str([(x[0], str(x[3])) for x in rv if x[3]]))
            per = {c: sum((r['vals'].get(c, Decimal(0)) for r in rows), Decimal(0)) for c in (A, B)}
            rec('consolidation', 'each company\'s translated trial balance adds up to 0', all(abs(v) < Decimal('0.05') for v in per.values()), per)
        raise Rollback()
except Rollback:
    pass
except Exception:
    rec('script', 'crashed', False, traceback.format_exc()[-900:])

print('@@RESULTS@@' + json.dumps(R))
for r in R:
    print(' | '.join(r)[:260])
print('FAIL:', sum(1 for r in R if r[2] == 'FAIL'), 'of', len(R))
