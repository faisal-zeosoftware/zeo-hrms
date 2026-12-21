"""v1.107.10 – QA 13/16 on 1.107.9 entered by hand in the browser (setup, the 7 countries, industries, demo data): each fault found,
checked so it stays fixed. Everything runs in one transaction that is rolled back at the end, so the companies are left as they were.
Run: python manage.py shell < tests/qa13_1_107_10_test.py
Optional (a company of that country with an employee and, for SA, an Iqama-less record): AE_SCHEMA, SA_SCHEMA, BH_SCHEMA, IN_SCHEMA.
Without them the checks of that country are skipped; the code checks always run."""
import os
import re
import traceback
from decimal import Decimal

from django.db import transaction
from django_tenants.utils import schema_context

R = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__import__('ZeoApps').__file__)))
FE = os.path.join(os.path.dirname(ROOT), 'zeo-frontend', 'hrms-project', 'src', 'app')


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:500]))


def src(*parts):
    p = os.path.join(FE, *parts)
    return open(p, encoding='utf-8').read() if os.path.exists(p) else ''


class Rollback(Exception):
    pass


def run():
    from django.conf import settings as _st
    if 'testserver' not in _st.ALLOWED_HOSTS:
        _st.ALLOWED_HOSTS = list(_st.ALLOWED_HOSTS) + ['testserver']
    from rest_framework.test import APIClient
    from UserManagement.models import CustomUser
    adm = CustomUser.objects.filter(is_superuser=True).order_by('pk').first()
    c = APIClient(raise_request_exception=False)
    c.force_authenticate(adm)

    def call(method, path, schema, data=None):
        r = getattr(c, method)(f'{path}{"&" if "?" in path else "?"}schema={schema}', data=data, format='json')
        try:
            return r.status_code, r.json()
        except Exception:   # noqa: BLE001
            return r.status_code, {}

    # 1. the employee page: no server error where a document card has no expiry in the country pack (Saudi Arabia, Qatar)
    from EmployeeProfile import record as ER
    import inspect
    rec('employee', 'a document card without an expiry field does not read getattr(identity, None)',
        "None if not f else" in inspect.getsource(ER.doc_cards))
    # 2. the company list has no public schema and no company template
    from UserManagement.views import CompanyViewSet
    v = CompanyViewSet(); v.request = None; v.format_kwarg = None; v.kwargs = {}
    names = set(v.get_queryset().values_list('schema_name', flat=True))
    rec('company', 'Settings › Company does not list "public" or the company template', 'public' not in names and not any(n.startswith('zeo_template') for n in names), sorted(names)[:5])
    # 3. a purchase VAT code on a customer invoice is refused when posting
    from ZeoLedger import services as LS
    rec('vat', 'post_doc refuses a VAT code of the other side (sales / purchases)', 'exclude(tax__use=' in inspect.getsource(LS.post_doc))   # 1.107.12: the one post_doc check kept (README-UPDATE 262.2)
    # 4. the GSTR-3B lines carry their names and the tax payable
    rec('vat', 'GSTR-3B: names of the tables and the tax payable line', "'Outward taxable supplies'" in inspect.getsource(LS.return_rows)
        and "'Tax payable (3.1 a + d − 4 C)'" in inspect.getsource(LS.return_rows))
    # 5. a VAT return of a period already covered is refused; a new form opens on the company's own return and the period just ended
    from ZeoLedger import app as LA
    rec('vat', 'one VAT return a period', 'covers this period already' in inspect.getsource(LA.vat_defaults2))
    rec('vat', 'new VAT return: the company\'s own return and the period just ended', callable(getattr(LA.app.regs['vat'], 'form_defaults', None)))
    # 6. Bahrain SIO: wage ceiling BHD 4,000 (the pack, and companies made before it)
    from CountryPack import packs as PK
    src_pk = inspect.getsource(PK)
    rec('bahrain', 'SIO schemes carry the BHD 4,000 ceiling', src_pk.count("'max_base': 4000") >= 3)
    from PayrollPlus import country170 as C170, statutory as ST
    rec('bahrain', 'SIO end-of-service part capped too', C170.BH_SIO_MAX_WAGE == Decimal('4000'))
    rec('bahrain', 'a scheme without a ceiling in Bahrain is capped at 4,000', "== 'BH'" in inspect.getsource(ST.compute) and "Decimal('4000')" in inspect.getsource(ST.compute))
    # 7. the paying account and the currency of the run follow the company's country
    from PayrollPlus import run_payments as RP, workspace as WS
    rec('payroll', 'paying account before set-up: Mudad in Saudi Arabia, bank file elsewhere', 'Mudad wage file (no set-up)' in inspect.getsource(RP._wps_default_name))
    rec('payroll', 'run page and salary register carry the currency', inspect.getsource(WS).count("'currency': _company_currency()") >= 2)
    # 8. garage: Deliver on an unpaid invoice says why it was not delivered
    from ZeoGarage import services as GS
    rec('garage', 'Deliver: "Not delivered yet … not fully paid"', 'Not delivered yet: invoice' in inspect.getsource(GS))
    # 9. no app state is read in the public schema (no traceback 16 times a minute)
    from ZeoApps import services as AS
    from django.db import connection
    with schema_context('public'):
        try:
            rec('apps', 'is_active in the public schema: off, no error', AS.is_active('payroll') is False)
        except Exception as e:   # noqa: BLE001
            rec('apps', 'is_active in the public schema: off, no error', False, e)
    # 10. India: IFSC in place of the routing code, and checked
    from EmployeeProfile import services as EPS, serializers as EPZ
    rec('india', 'bank form: IFSC code, no UAE routing code', "'IFSC code'" in inspect.getsource(EPS) and "route_code'] = ('_off'" in inspect.getsource(EPS))
    rec('india', 'IFSC checked: 4 letters, 0, 6 letters or digits', r"[A-Z]{4}0[A-Z0-9]{6}" in inspect.getsource(EPZ))
    rec('employee', 'WPS readiness by country (UAE / Saudi Arabia / none elsewhere)', "'Iqama / national ID'" in inspect.getsource(ER))

    # 11. the screens (source of the Angular app; the built files carry the same)
    rec('ui', 'Add Salary keeps the employee chosen', 'this.zPre ? (+this.zPre as any)' in src('employee-salary', 'employee-salary.component.ts'))
    rec('ui', 'company form offers Trading, Restaurant, Garage, Service', all(k in src('shared-ui', 'z-forms.ts') for k in ("'TRD'", "'FNB'", "'AUT'", "'SRV'")))
    rec('ui', 'a sample bundle does not replace the industry chosen', 'ownInd' in src('schema-creation', 'schema-creation.component.ts'))
    rec('ui', 'messages without field codes ("non_field_errors:")', 'non_field_errors' in src('shared-ui', 'z-toast.ts'))
    rec('ui', 'money in the company currency on the employee page', '__zeoCur' in src('employee-record', 'er.service.ts'))
    rec('ui', 'payroll run in the company currency', 'get cur()' in src('payroll-plus', 'payroll-run.component.ts'))

    # 12. per country, on real companies (optional)
    sa = os.environ.get('SA_SCHEMA')
    if sa:
        with schema_context(sa):
            rec('ksa', 'company currency SAR', WS._company_currency() == 'SAR', WS._company_currency())
            rec('ksa', 'paying account: Mudad', RP._wps_default_name() == 'Mudad wage file (no set-up)', RP._wps_default_name())
            from django.apps import apps as _apps
            e = _apps.get_model('EmpManagement', 'Emp_Master').objects.order_by('pk').first()
            if e:
                try:
                    from EmployeeProfile.models import EmployeeIdentity
                    d = ER.doc_cards(EmployeeIdentity.objects.filter(employee_id=e.pk).first(), e)
                    rec('ksa', 'employee document cards build (no 500 on the employee page)', isinstance(d, (list, dict)), type(d))
                except Exception as ex:   # noqa: BLE001
                    rec('ksa', 'employee record builds (no 500 on the document cards)', False, ex)
    ae = os.environ.get('AE_SCHEMA')
    if ae:
        with schema_context(ae):
            from ZeoLedger.models import VatReturn
            from zeo.appkit.engine import AppError
            v = VatReturn.objects.order_by('pk').first()
            if v:
                o = VatReturn(start=v.start, end=v.end, form=v.form)
                try:
                    LA.vat_defaults2(o, None)
                    rec('vat', 'a second return of a period is refused', False)
                except AppError as e:
                    rec('vat', 'a second return of a period is refused', 'covers this period already' in str(e), e)
            fd = LA._vat_form_default()
            rec('vat', 'new return: UAE VAT 201 and the period just ended', fd['form'] == 'AE' and fd['end'] < __import__('datetime').date.today().isoformat(), fd)
    bh = os.environ.get('BH_SCHEMA')
    if bh:
        with schema_context(bh):
            rec('bahrain', 'company currency BHD', WS._company_currency() == 'BHD', WS._company_currency())
    ind = os.environ.get('IN_SCHEMA')
    if ind:
        with schema_context(ind):
            rec('india', 'company currency INR', WS._company_currency() == 'INR', WS._company_currency())
            rec('india', 'paying account: bank bulk transfer file', RP._wps_default_name() == 'Bank bulk transfer file (no set-up)', RP._wps_default_name())
            from ZeoLedger.models import VatReturn
            import datetime as _dt
            rows, _ = LS.return_rows(VatReturn(form='IN', start=_dt.date(2026, 11, 1), end=_dt.date(2026, 11, 30)))
            lab = {r['box']: r['label'] for r in rows}
            rec('india', 'GSTR-3B rows named, tax payable line', lab.get('3.1a') == 'Outward taxable supplies' and '6.1' in lab, lab)
    # 13. a company still being made (no app tables yet): the app is off, without a traceback
    import logging
    seen = []
    h = logging.Handler(); h.emit = lambda rec_: seen.append(rec_.levelno)
    lg = logging.getLogger(AS.__name__); lg.addHandler(h)
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute('CREATE SCHEMA zeo_qa_empty_1071')
            with schema_context('zeo_qa_empty_1071'):
                v = AS.is_active('projects')
            raise Rollback()
    except Rollback:
        pass
    finally:
        lg.removeHandler(h)
    rec('apps', 'a company still being made: app off, no error logged', v is False and logging.ERROR not in seen, (v, seen))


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
print(f'== release_1_107_10: {n}/{len(R)} passed')
