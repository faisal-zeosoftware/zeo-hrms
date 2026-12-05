"""v1.106.17 ZEO Books support tickets: the console's rules, who may raise tickets, tickets and replies in the support company's
Projects app, what the customer sees, files, and the signed Enterprise relay. One transaction, rolled back.

    ZEO_TEST_SCHEMA=<customer company with a cloud account> ZEO_SUPPORT_SCHEMA=<the support company> \
        python manage.py shell < tests/qa16_support_test.py
"""
import datetime as dt
import json
import os
import time
import traceback

from django.core.files.base import ContentFile
from django.db import transaction
from django.test.utils import setup_test_environment
from django_tenants.utils import schema_context

CUST = os.environ.get('ZEO_TEST_SCHEMA') or 'qa2'
SUPP = os.environ.get('ZEO_SUPPORT_SCHEMA') or 'qa1'
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append((name, bool(ok), detail))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {detail}'))


def run():
    from django.contrib.auth import get_user_model
    from ZeoCloud import services as CS, support as SP
    from ZeoCloud.models import AccountCompany, CloudSettings, SupportUser
    from ZeoLicence.models import IssuedLicence
    from UserManagement.models import company
    from zeo.tz import today

    U = get_user_model()
    admin = U.objects.get(email='admin@qa.test')
    clerk = U.objects.get(email='clerk@qa.test')
    co = company.objects.get(schema_name=CUST)
    clerk.tenants.add(co)
    link = AccountCompany.objects.select_related('account', 'account__plan').get(company=co)
    acc = link.account
    acc.state, acc.support, acc.renews_on, acc.support_customer_id = 'active', '', today() + dt.timedelta(days=200), None
    acc.save()
    acc.plan.support_included, acc.plan.support_sla = True, ''
    acc.plan.save()
    CS.forget(CUST)
    c = CloudSettings.get()
    c.support_enabled, c.support_schema, c.support_trial, c.support_grace_days, c.support_admins_only = False, '', True, 15, True
    c.save()

    def ent():
        with schema_context(CUST):
            return SP.entitlement()

    def as_user(u, op, **kw):
        with schema_context(CUST):
            return SP.run(op, u, **kw)

    def refused(u, op, needle, **kw):
        try:
            as_user(u, op, **kw)
            return False, 'not refused'
        except SP.SupportError as e:
            return needle.lower() in str(e).lower(), str(e)

    # ------------------------------------------------------------ console switch
    e = ent()
    check('service off: no tickets, with the support e-mail and phone', not e['allowed'] and e['code'] == 'off' and e['contact']['email'], e)
    c.support_enabled = True
    c.support_schema = SUPP
    c.save()
    e = ent()
    check('service on, active account on a plan with support: allowed', e['allowed'] and e['code'] == 'active' and e['subscriber'] == acc.name, e)
    with schema_context(SUPP):
        check('the support company itself does not raise tickets to itself', SP.entitlement()['code'] == 'support_company')

    # ------------------------------------------------------------ the account's rules
    acc.support = 'block'; acc.save()
    check('Block on the customer page stops tickets', ent()['code'] == 'blocked')
    acc.support = ''; acc.state = 'suspended'; acc.save()
    check('a suspended account cannot raise tickets', ent()['code'] == 'suspended')
    acc.support = 'allow'; acc.save()
    check('Always allow overrides the state', ent()['allowed'] and ent()['code'] == 'override')
    acc.support = ''; acc.state = 'trial'; acc.trial_ends = today() + dt.timedelta(days=5); acc.save()
    check('trial accounts may raise tickets when the console allows it', ent()['allowed'] and ent()['code'] == 'trial')
    c.support_trial = False; c.save()
    check('…and not when it does not', ent()['code'] == 'trial')
    c.support_trial = True; c.save()
    acc.trial_ends = today() - dt.timedelta(days=1); acc.save()
    check('a trial that ended cannot', ent()['code'] == 'trial_ended')
    acc.state = 'active'; acc.save()
    acc.plan.support_included = False; acc.plan.save()
    check('a plan without support cannot', ent()['code'] == 'plan')
    acc.plan.support_included = True; acc.plan.save()
    acc.renews_on = today() - dt.timedelta(days=10); acc.save()
    check('renewal 10 days ago, grace 15: still allowed', ent()['allowed'])
    acc.renews_on = today() - dt.timedelta(days=20); acc.save()
    check('renewal 20 days ago, grace 15: lapsed', ent()['code'] == 'lapsed' and 'renewal' in ent()['reason'])
    acc.renews_on = today() + dt.timedelta(days=200); acc.save()

    # ------------------------------------------------------------ users
    with schema_context(CUST):
        check('company administrators may raise tickets', SP.may_raise(admin))
        check('other users may not while the console allows administrators only', not SP.may_raise(clerk))
    ok, msg = refused(clerk, 'list', 'administrators')
    check('…and are told to ask their administrator', ok, msg)
    SupportUser.objects.create(company=co, user=clerk, by=admin)
    with schema_context(CUST):
        check('a user the administrator chose may', SP.may_raise(clerk))
    SupportUser.objects.filter(company=co, user=clerk).delete()
    c.support_admins_only = False; c.save()
    with schema_context(CUST):
        check('everybody may when the console allows all users', SP.may_raise(clerk))

    # ------------------------------------------------------------ a ticket
    with schema_context(SUPP):
        from ZeoProjects.models import SLAPolicy
        sla = SLAPolicy.objects.filter(is_active=True).first()
    if sla:
        acc.plan.support_sla = sla.name; acc.plan.save()
    t = as_user(admin, 'create', subject='Payslip PDF shows the wrong month', description='December payslips print November.', priority='high',
                app='payroll', page='/main-sidebar/salary-options/payroll-run/12', version='1.106.17',
                files=[ContentFile(b'%PDF-1.4 test', name='payslip.pdf')])
    check('ticket made, with a number and the customer\'s priority', t.get('number') and t['priority'] == 'high', t)
    acc.refresh_from_db()
    with schema_context(SUPP):
        from ZeoProjects.models import Contact, Customer, Ticket, TicketFile
        tk = Ticket.objects.get(pk=t['id'])
        cust = Customer.objects.get(pk=acc.support_customer_id)
        check('it is in the support company\'s Projects app, for the account\'s customer', tk.customer_id == cust.pk and cust.code == f'ZEO-A{acc.pk}', cust.code)
        check('the customer gets the plan\'s SLA', not sla or cust.default_sla_id == sla.pk)
        check('the user is the ticket\'s contact', tk.contact and tk.contact.email == admin.email)
        check('company, app, user, version and screen are written on the ticket', all(x in tk.description for x in
              ('App: Payroll', f'Company: {co.name}', admin.email, 'ZEO Books 1.106.17', 'payroll-run/12')), tk.description[:300])
        check('the screenshot is attached', TicketFile.objects.filter(ticket=tk, name='payslip.pdf').exists())
        check('the SLA clock runs', tk.response_due is not None or tk.sla_policy_id is None)
    t2 = as_user(clerk, 'create', subject='Cannot see the leave balance', description='Leave balance is empty for me.', app='hrms')
    with schema_context(SUPP):
        check('a second user of the same company: the same customer, a new contact',
              Ticket.objects.get(pk=t2['id']).customer_id == cust.pk and Contact.objects.filter(customer=cust).count() >= 2)
    lst_admin = as_user(admin, 'list')
    lst_clerk = as_user(clerk, 'list')
    check('administrators see all the company\'s tickets', {t['id'], t2['id']} <= {x['id'] for x in lst_admin}, len(lst_admin))
    check('a user sees only their own tickets', [x['id'] for x in lst_clerk] == [t2['id']], lst_clerk)
    ok, msg = refused(clerk, 'detail', 'not found', id=t['id'])
    check('a user cannot open another user\'s ticket', ok, msg)

    # ------------------------------------------------------------ conversation
    with schema_context(SUPP):
        from ZeoProjects import services as PS
        PS.add_message(tk, 'Please send the payroll run number.', user=admin, via='staff', author_name='Adept support')
        PS.add_message(tk, 'internal: check the print template', user=admin, internal=True, via='staff', author_name='Adept support')
    d = as_user(admin, 'detail', id=t['id'])
    bodies = [m['body'] for m in d['messages']]
    check('Adept\'s reply is shown to the customer', 'Please send the payroll run number.' in bodies, bodies)
    check('internal notes are never shown to the customer', not any('internal:' in b for b in bodies), bodies)
    d = as_user(admin, 'reply', id=t['id'], body='Run DXB-12/2026.', files=[ContentFile(b'png', name='screen.png')])
    check('the customer\'s reply is added to the ticket', any(m['body'] == 'Run DXB-12/2026.' and m['from_customer'] for m in d['messages']), d['messages'][-1:])
    ok, msg = refused(admin, 'create', 'subject', subject='', description='x')
    check('a ticket needs a subject', ok, msg)
    ok, msg = refused(admin, 'create', 'at most', subject='Too many', description='x', files=[ContentFile(b'1', name=f'{i}.txt') for i in range(6)])
    check('at most 5 files', ok, msg)
    with schema_context(SUPP):
        Ticket.objects.filter(pk=t['id']).update(stage='closed')
    ok, msg = refused(admin, 'reply', 'closed', id=t['id'], body='still?')
    check('a closed ticket takes no reply – raise a new one', ok, msg)
    acc.support = 'block'; acc.save()
    ok, msg = refused(admin, 'create', 'switched off', subject='x', description='y')
    check('a blocked account cannot raise tickets through the API either', ok, msg)
    acc.support = ''; acc.save()

    # ------------------------------------------------------------ console overview
    rows = SP.console_rows()
    r = next((x for x in rows if x['kind'] == 'account' and x['id'] == acc.pk), None)
    check('console: the account with its state and ticket counts', r and r['allowed'] and r['total'] >= 2 and r['open'] >= 1, r)

    # ------------------------------------------------------------ Enterprise relay (Adept's server side)
    il = IssuedLicence.objects.create(licence_id='QA-LIC-1', client='QA Enterprise LLC', installation_id='ZEO-QA-INST', valid_from=today(),
                                      valid_until=today() + dt.timedelta(days=300), text='QA-LICENCE-TEXT')
    key = SP._licence_key(il.text)

    def call(op, payload, ts=None, k=key, files=()):
        body = json.dumps({'op': op, 'licence_id': il.licence_id, 'installation_id': il.installation_id, 'payload': payload,
                           'files': [{'name': n, 'data': __import__('base64').b64encode(b).decode()} for n, b in files]})
        ts = str(ts or int(time.time()))
        return SP.remote_serve(body.encode(), ts, SP._sign(k, ts, body))

    out = call('create', {'email': 'it@qa-enterprise.test', 'name': 'IT Manager', 'subject': 'Backup job failed', 'description': 'Nightly backup failed.',
                          'priority': 'critical', 'app': 'general', 'company': 'QA Enterprise LLC', 'all': True}, files=[('log.txt', b'error')])
    il.refresh_from_db()
    with schema_context(SUPP):
        et = Ticket.objects.get(pk=out['id'])
        check('Enterprise: a signed request makes the ticket for the licence\'s customer', et.customer.code == f'ZEO-E{il.pk}' and et.priority == 'critical')
        check('Enterprise: the file arrives', TicketFile.objects.filter(ticket=et, name='log.txt').exists())
    check('Enterprise: list over the relay', [x['id'] for x in call('list', {'email': 'it@qa-enterprise.test', 'all': True})['tickets']] == [out['id']])
    for name, kw, needle in (('a wrong signature is refused', {'k': b'x' * 32}, 'not signed'),
                             ('an old request is refused', {'ts': int(time.time()) - 3600}, 'too old')):
        try:
            call('list', {'email': 'x'}, **kw)
            check(name, False)
        except SP.SupportError as ex:
            check(name, needle in str(ex) and ex.status == 403, str(ex))
    il.valid_until = today() - dt.timedelta(days=60); il.save()
    try:
        call('list', {'email': 'x'})
        check('an ended licence is refused', False)
    except SP.SupportError as ex:
        check('an ended licence is refused', 'ended' in str(ex), str(ex))

    # ------------------------------------------------------------ the API
    from rest_framework.test import APIRequestFactory, force_authenticate
    from ZeoCloud import support_views as SV
    rf = APIRequestFactory()
    q = f'?schema={CUST}'
    if True:
        req = rf.get('/cloud/api/support/status/' + q)
        force_authenticate(req, user=admin)
        r = SV.SupportStatusView.as_view()(req)
        check('API: status for an administrator', r.status_code == 200 and r.data['may_raise'] and r.data['is_admin'], r.data)
        req = rf.post('/cloud/api/support/tickets/' + q, {'subject': 'From the API', 'description': 'Hello', 'app': 'accounting'}, format='multipart')
        force_authenticate(req, user=admin)
        r = SV.SupportTicketsView.as_view()(req)
        check('API: a ticket from the form', r.status_code == 201 and r.data['number'], r.data)
        req = rf.put('/cloud/api/support/people/' + q, {'users': [clerk.pk]}, format='json')
        force_authenticate(req, user=clerk)
        r = SV.SupportPeopleView.as_view()(req)
        check('API: only administrators choose who contacts support', r.status_code == 403)
        req = rf.put('/cloud/api/support/people/' + q, {'users': [clerk.pk]}, format='json')
        force_authenticate(req, user=admin)
        r = SV.SupportPeopleView.as_view()(req)
        check('API: an administrator chooses a user', r.status_code == 200 and any(u['id'] == clerk.pk and u['chosen'] for u in r.data['users']), r.data)
        req = rf.get(f'/cloud/api/support/tickets/?schema={SUPP}')
        force_authenticate(req, user=clerk)
        r = SV.SupportTicketsView.as_view()(req)
        check('API: a user cannot use a company they do not belong to', r.status_code == 403, r.status_code)
        req = rf.get('/cloud/api/support/status/')
        force_authenticate(req, user=admin)
        check('API: the company must be named', SV.SupportStatusView.as_view()(req).status_code == 400)


setup_test_environment()
try:
    with transaction.atomic():
        try:
            run()
        finally:
            transaction.set_rollback(True)
except Exception:
    traceback.print_exc()
    RESULTS.append(('crashed', False, traceback.format_exc()[-600:]))
fails = [r for r in RESULTS if not r[1]]
print(f'\nFAIL: {len(fails)} of {len(RESULTS)}')
