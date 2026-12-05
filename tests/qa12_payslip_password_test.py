"""QA 12/16 – password-protected payslips: for each password rule the employee's download and the e-mailed payslip are locked, open with
the employee's password (and show the net pay), not with a wrong one; HR's download stays plain; data missing → the reason (409).
Everything it changes is put back.
    ZEO_TEST_SCHEMA=<company with payslips> python manage.py shell < tests/qa12_payslip_password_test.py"""
import io
import os
import re

from django.core import mail
from django.db import connection
from django.test import override_settings
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']
RES = []


def check(name, ok, info=''):
    RES.append(bool(ok))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {str(info)[:400]}'), flush=True)


def opens(b, pw):
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(b))
    if not r.is_encrypted:
        return 'plain', '\n'.join(p.extract_text() or '' for p in r.pages)
    if pw is None:
        try:
            return 'locked', (r.pages[0].extract_text() or '')
        except Exception:   # noqa: BLE001
            return 'locked', ''
    ok = r.decrypt(pw)
    if not ok:
        return 'wrong', ''
    return 'opened', '\n'.join(p.extract_text() or '' for p in r.pages)


connection.set_schema(S)
from PayrollManagement.models import Payslip
from PayrollPlus import payslip_lock as L
ps = (Payslip.objects.filter(net_salary__gt=0).select_related('employee', 'payroll_run')
      .order_by('-payroll_run__year', '-payroll_run__month').first())
saved = L.settings()
emp = ps.employee if ps else None
old_user = emp.users_id if emp else None
connection.set_schema_to_public()
user, _ = CustomUser.objects.get_or_create(username='qa_payslip_emp', defaults={'email': 'qa_payslip_emp@example.test'})
from UserManagement.models import company as _Co
_co = _Co.objects.get(schema_name=S)
try:
    user.tenants.add(_co)   # a member of the company, as the employee's login is
except Exception as _e:   # noqa: BLE001
    print('tenant add', repr(_e))
connection.set_schema(S)
if emp is not None and not emp.users_id:   # the employee's own login (rolled back at the end)
    type(emp).objects.filter(pk=emp.pk).update(users=user)
    emp.users_id = user.pk
else:
    user = emp.users
connection.set_schema_to_public()
check('a payslip of an employee with a login in the sample data', ps is not None)
admin = CustomUser.objects.get(username='admin')
ce = APIClient(HTTP_HOST='localhost'); ce.force_authenticate(user)
ca = APIClient(HTTP_HOST='localhost'); ca.force_authenticate(admin)
q = f'?schema={S}'
net = f'{float(ps.net_salary):,.2f}'

from django.apps import apps as _apps
_EI = _apps.get_model('EmployeeProfile', 'EmployeeIdentity')
connection.set_schema(S)
_ident = _EI.objects.filter(employee_id=emp.pk).first()
_ident_new = _ident is None
_old_ident = (getattr(_ident, 'passport_no', ''), getattr(_ident, 'emirates_id', '')) if _ident else None
connection.set_schema_to_public()
try:
    for rule in ('dob', 'code_passport4', 'code_eid4', 'code_passport4+', 'code_eid4+'):
        if rule.endswith('+'):   # the same rules with the passport and Emirates ID filled in
            rule = rule[:-1]
            connection.set_schema(S)
            if _ident is None:
                _ident = _EI.objects.create(employee_id=emp.pk, passport_no='N 1234 7K21', emirates_id='784-1990-1234567-1')
            else:
                _EI.objects.filter(pk=_ident.pk).update(passport_no='N 1234 7K21', emirates_id='784-1990-1234567-1')
            connection.set_schema_to_public()
        connection.set_schema(S)
        L.save({'enabled': True, 'rule': rule, 'on_email': True, 'on_download': True})
        try:
            pw = L.password_for(emp, rule)
        except L.NoPassword as e:
            pw = None
            why = str(e)
        connection.set_schema_to_public()
        r = ce.get(f'/payroll/api/payslip/{ps.pk}/pdf/{q}')
        body = r.content if not getattr(r, 'streaming', False) else b''.join(r.streaming_content)
        if pw is not None:
            print('password', rule, pw)
        if pw is None:
            check(f'{rule}: data missing – the employee is told why (409), never a plain file', r.status_code == 409, (r.status_code, body[:200]))
            continue
        st, _ = opens(body, None)
        check(f'{rule}: the employee\'s download is locked', r.status_code == 200 and st == 'locked' and r.get('X-Payslip-Protected') == '1', (r.status_code, st, body[:80]))
        st, txt = opens(body, pw)
        flat = re.sub(r'\s+', ' ', txt)
        check(f'{rule}: it opens with the password and shows the net pay {net}', st == 'opened' and (net in flat or net.replace(',', '') in flat), (st, flat[:300]))
        st, _ = opens(body, pw[:-1] + ('0' if pw[-1] != '0' else '1'))
        check(f'{rule}: a wrong password does not open it', st == 'wrong', st)
        r2 = ca.get(f'/payroll/api/payslip/{ps.pk}/pdf/{q}')
        b2 = r2.content if not getattr(r2, 'streaming', False) else b''.join(r2.streaming_content)
        check(f'{rule}: HR\'s download stays plain', r2.status_code == 200 and opens(b2, None)[0] == 'plain', (r2.status_code, b2[:80]))
        connection.set_schema(S)
        with override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            mail.outbox = []
            from PayrollManagement.utils import send_payslip_email_detail
            from django.core.mail import get_connection
            res = send_payslip_email_detail(Payslip.objects.get(pk=ps.pk), connection=get_connection(), sender='payroll@example.test')
            att = [a for m in mail.outbox for a in m.attachments]
        connection.set_schema_to_public()
        if att:
            data = att[0][1] if isinstance(att[0], tuple) else att[0].get_payload(decode=True)
            st, _ = opens(data, None)
            st2, _ = opens(data, pw)
            check(f'{rule}: the e-mailed payslip is locked and opens with the password', st == 'locked' and st2 == 'opened', (st, st2, res))
        else:
            check(f'{rule}: the payslip is e-mailed', False, (res, len(mail.outbox)))
    connection.set_schema(S)
    L.save({'enabled': False})
    connection.set_schema_to_public()
    r = ce.get(f'/payroll/api/payslip/{ps.pk}/pdf/{q}')
    body = r.content if not getattr(r, 'streaming', False) else b''.join(r.streaming_content)
    check('setting off: the employee\'s payslip is plain', r.status_code == 200 and opens(body, None)[0] == 'plain', r.status_code)
finally:
    connection.set_schema(S)
    L.save(saved)
    type(emp).objects.filter(pk=emp.pk).update(users_id=old_user)
    if _ident is not None:
        if _ident_new:
            _EI.objects.filter(pk=_ident.pk).delete()
        else:
            _EI.objects.filter(pk=_ident.pk).update(passport_no=_old_ident[0], emirates_id=_old_ident[1])
    connection.set_schema_to_public()
print(f'\n{sum(RES)} / {len(RES)} checks passed')
