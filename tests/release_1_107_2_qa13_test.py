"""v1.107.2 – QA 13/16 on 1.107.1 (setup, industries, countries and sample data): each fault found, checked so it stays fixed.
Everything runs in one transaction that is rolled back at the end, so the companies are left as they were.
Run: python manage.py shell < tests/release_1_107_2_qa13_test.py
Optional: SRV_SCHEMA (a service demo company with AMC contracts), SA_SCHEMA (a Saudi company with a payroll run and a POS sale), QA_SCHEMA (a Qatari company with a payroll run),
          IN_SCHEMA (an Indian company with a posted sales invoice). Without them those checks are skipped."""
import os
import re
import traceback
from decimal import Decimal

from django.db import transaction
from django_tenants.utils import schema_context

R = []


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:500]))


class Rollback(Exception):
    pass


def run():
    # 1. General / other has a demo company (it was "unknown country or industry")
    from DataTools.demo_data import spec_for, INDUSTRIES
    from DataTools.demo_subs import choices
    try:
        sp = spec_for('AE', 'OTH')
        rec('demo', 'General / other: a demo company of its own', sp[2] == 'OTH' and 'OTH' in INDUSTRIES, sp)
    except Exception as e:   # noqa: BLE001
        rec('demo', 'General / other: a demo company of its own', False, e)
    rec('demo', 'General / other offered on the demo form', any(k == 'OTH' for k, _ in choices()))
    from DataTools.demo_apps import content
    rec('demo', 'General / other: the content of Services', bool(content('OTH').get('customers')))

    # 2. the demo payroll runs are paid (the payroll journals reach the books)
    src = open(os.path.join(os.path.dirname(__import__('DataTools').__file__), 'demo_data.py')).read()
    rec('demo', 'demo payroll runs set to Paid on their payment date', "'status': 'paid', 'payment_date'" in src)

    # 3. the demo company's tax registration number in the country's form
    from DataTools.demo_erp import demo_tax_number as T
    rec('demo', 'UAE TRN 15 digits 100…0003', re.fullmatch(r'100\d{8}0003', T('AE', 'X')) is not None, T('AE', 'X'))
    rec('demo', 'Saudi VAT number 15 digits 3…3', re.fullmatch(r'3\d{13}3', T('SA', 'X')) is not None, T('SA', 'X'))
    rec('demo', 'Indian GSTIN 29 + PAN + 1Z + check', re.fullmatch(r'29[A-Z]{5}\d{4}[A-Z]1Z\d', T('IN', 'X')) is not None, T('IN', 'X'))
    rec('demo', 'no VAT number in Qatar and Kuwait', T('QA', 'X') == '' and T('KW', 'X') == '')

    # 4. ZATCA phase 1 QR code: TLV fields read back
    from ZeoLedger import zatca as Z
    import datetime
    q = Z.read_qr(Z.phase1_qr('Seller Co', '300000000000003', datetime.datetime(2026, 11, 3, 10, 0), Decimal('115.00'), Decimal('15.00')))
    rec('ksa', 'phase 1 QR: seller, VAT no., time, total, VAT', q == {1: 'Seller Co', 2: '300000000000003', 3: '2026-11-03T10:00:00Z', 4: '115.00', 5: '15.00'}, q)

    # 5. India: the financial year of a new company without one is 1 April
    from ZeoApps import countrydefaults as CD
    rec('india', 'statutory financial year of India', CD.FY_START.get('IN') == (4, 1))

    # 6. the WPS agent of the country
    from PayrollPlus import bankfiles as B
    rec('wps', 'Saudi Arabia → Mudad, UAE → CBUAE SIF, Qatar → none (bulk transfer CSV)',
        B.WPS_AGENT_OF.get('SA') == 'mudad' and B.WPS_AGENT_OF.get('AE') == 'cbuae' and 'QA' not in B.WPS_AGENT_OF)

    from django.conf import settings as _st
    if 'testserver' not in _st.ALLOWED_HOSTS:
        _st.ALLOWED_HOSTS = list(_st.ALLOWED_HOSTS) + ['testserver']
    # 7. India: only a GSTIN is a GSTIN; an item's HS code is its HSN
    from ZeoLedger import india as IN
    class _P: tax_id = 'WHOLESALE VENDOR 6'
    class _G: tax_id = '29AGEGC8730E1Z2'
    class _I: hs_code = '8471.30'
    rec('india', 'a partner tax number that is not a GSTIN is not sent as GSTIN', IN._gstin(_P()) == '' and IN._gstin(_G()) == '29AGEGC8730E1Z2')
    rec('india', "an item's HS code is its HSN", IN._hsn(_I()) == '847130', IN._hsn(_I()))
    # 8. the service flow job and the screens' country values
    import importlib
    rec('demo', 'demo-service job (AMC → visits → invoices) exists', hasattr(importlib.import_module('DataTools.demo_service'), 'from_row'))
    lw = open(os.path.join(os.path.dirname(__import__('DataTools').__file__), 'management', 'commands', 'load_workbook.py')).read()
    rec('demo', 'demo-service job registered in the loader', "'demo-service'" in lw)
    from DataTools import demo_screens as DSC
    import random
    rec('demo', 'screens: IBAN of the country (Saudi 24 characters)', DSC.iban(random.Random(1), 'SA').startswith('SA') and len(DSC.iban(random.Random(1), 'SA')) == 24)
    rec('demo', 'screens: no random serial tracking on item settings', DSC.HINTS['ZeoInventory.itemsetting']['tracking'](None, 0) == 'none')
    rec('demo', 'screens: no show / faulty are the exceptional path', bool(DSC.NEGATIVE.match('no_show')) and bool(DSC.NEGATIVE.match('faulty')))
    from rest_framework.test import APIClient
    from UserManagement.models import CustomUser
    adm = CustomUser.objects.filter(is_superuser=True).order_by('pk').first()
    c = APIClient(raise_request_exception=False)
    c.force_authenticate(adm)

    def call(method, path, data, schema):
        r = getattr(c, method)(f'{path}{"&" if "?" in path else "?"}schema={schema}', data=data, format='json')
        try:
            return r.status_code, r.json()
        except Exception:   # noqa: BLE001
            return r.status_code, {}

    sa = os.environ.get('SA_SCHEMA')
    if sa:
        with schema_context(sa):
            from django.apps import apps
            run_ = apps.get_model('PayrollManagement', 'PayrollRun').objects.order_by('-year', '-month').first()
            sale = apps.get_model('ZeoPOS', 'Sale').objects.filter(kind='sale').order_by('-pk').first() if apps.is_installed('ZeoPOS') else None
        if run_:
            st, f = call('post', f'/payroll-plus/api/run-payments/{run_.pk}/file/', {'method': 'wps', 'kind': 'file', 'preview': True}, sa)
            rec('wps', 'Saudi run: the Mudad wage file, in SAR', st == 200 and 'Mudad' in str(f.get('layout_name')) and (f.get('summary') or {}).get('currency') == 'SAR',
                (st, f.get('layout_name'), f.get('summary'), f.get('detail')))
            rec('wps', 'Saudi run: Iqama taken from the documents (nobody left out for it)',
                not any('iqama' in str(x.get('reason', '')).lower() for x in f.get('skipped') or []), (f.get('skipped') or [])[:3])
        if sale:
            st, r = call('get', f'/zeo-pos/api/pos/receipt/?id={sale.pk}', None, sa)
            ok = st == 200 and r.get('qr_kind') == 'zatca'
            rec('ksa', 'Saudi POS receipt: ZATCA QR', ok and Z.read_qr(r['qr']).get(4) is not None, (st, r.get('qr_kind')))
    qa = os.environ.get('QA_SCHEMA')
    if qa:
        with schema_context(qa):
            from django.apps import apps
            run_ = apps.get_model('PayrollManagement', 'PayrollRun').objects.order_by('-year', '-month').first()
        if run_:
            st, f = call('post', f'/payroll-plus/api/run-payments/{run_.pk}/file/', {'method': 'wps', 'kind': 'file', 'preview': True}, qa)
            rec('wps', 'Qatar run: no UAE SIF – the bulk transfer CSV in QAR', st == 200 and 'SIF' not in str(f.get('layout_name')) and
                (f.get('summary') or {}).get('currency') == 'QAR', (st, f.get('layout_name'), f.get('summary'), f.get('detail'), run_.pk))
    # 9. the service flow on a service company: AMC → visit (its own day) → invoice; a refused payment keeps the invoice
    srv = os.environ.get('SRV_SCHEMA')
    if srv:
        with schema_context(srv):
            from django.utils import timezone as _tz
            from ZeoProjects.models import AMCBilling, AMCContract, CustomerEquipment, ServiceVisit
            from DataTools import demo_service as DS
            rec('service', 'AMC contracts with preventive visits done', AMCContract.objects.exists() and ServiceVisit.objects.exists(),
                (AMCContract.objects.count(), ServiceVisit.objects.count()))
            eq = CustomerEquipment.objects.exclude(last_pm_date=None).order_by('last_pm_date').first()
            rec('service', "equipment's last preventive date is the visit's day, not the day it was typed",
                eq is not None and eq.last_pm_date < _tz.localdate(), getattr(eq, 'last_pm_date', None))
            today = _tz.localdate()
            due = AMCBilling.objects.filter(due_date__lte=today, contract__title__startswith='Service contract')
            rec('service', 'every instalment due by today is invoiced', due.exists() and not due.filter(invoice_no='').exists(),
                list(due.filter(invoice_no='').values_list('pk', flat=True))[:5])
            # make an instalment open again, then a payment the books refuse: the invoice must stay
            b = due.order_by('-due_date').first()
            from ZeoProjects import billing as _B
            orig = _B.add_payment
            def _refuse(*a, **k):
                raise _B.BillingError('Accounting: Bank is reconciled')
            AMCBilling.objects.filter(pk=b.pk).update(invoice_no='', status='planned')
            _B.add_payment = _refuse
            try:
                DS._bill(b.contract, today, adm)
            finally:
                _B.add_payment = orig
            b.refresh_from_db()
            rec('service', 'a refused payment leaves the AMC invoice made', bool(b.invoice_no), (b.status, b.invoice_no))
    ind = os.environ.get('IN_SCHEMA')
    if ind:
        with schema_context(ind):
            from ZeoLedger import india as IN
            from ZeoLedger.models import Document
            d = Document.objects.filter(kind='invoice', status__in=('posted', 'part_paid', 'paid')).first()
            if d:
                js = IN.einvoice_json(d)
                rec('india', 'e-invoice JSON: seller legal name and address', bool(js['SellerDtls'].get('LglNm')) and 'Addr1' in js['SellerDtls'] and
                    'Loc' in js['SellerDtls'], js['SellerDtls'])
                rec('india', 'e-invoice JSON: buyer address', 'Addr1' in js['BuyerDtls'] and 'Loc' in js['BuyerDtls'], js['BuyerDtls'])


try:
    with transaction.atomic():
        run()
        raise Rollback()
except Rollback:
    pass
except Exception:   # noqa: BLE001
    R.append(('test', 'crashed', 'FAIL', traceback.format_exc()[-600:]))
n = sum(1 for r in R if r[2] == 'PASS')
for r in R:
    print(f'{r[2]}  [{r[0]}] {r[1]}' + (f' :: {r[3]}' if r[2] == 'FAIL' else ''))
print(f'== release_1_107_2: {n}/{len(R)} passed')
