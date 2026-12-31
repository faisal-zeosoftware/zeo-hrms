"""v1.107.20 – Priority 1 round 2 on 1.107.19: the faults found are fixed, and the points round 1 could not test on the demo data are
covered. Every change to the company is rolled back.
Run: ZEO_TEST_SCHEMA=<a company with employees and documents> python manage.py shell < tests/qa_p1r6_1_107_20_test.py

  1  the outside signer's e-mail carried "/sign/<token>" – no address, no company – and no page answered it: an outside person could
     not sign; now <site>/sign/<company>/<token>, a page without login
  2  a cancelled, declined or expired e-signature link still showed the document text and gave out the PDF
  3  leave encashment amounts were rounded as floats (3,001.25 × 3 ÷ 30 = 300.125 → 300.12, not 300.13)
  also: air-ticket accrual, reverse-charge VAT on a supplier bill, branch-wise numbering"""
import datetime
import json
import os
import secrets
from decimal import Decimal
from types import SimpleNamespace as N

from django.apps import apps
from django.conf import settings
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA', '')
ok = bad = 0


def check(name, cond, extra=''):
    global ok, bad
    if cond:
        ok += 1
        print('  ok  ', name)
    else:
        bad += 1
        print('  FAIL', name, ' –', str(extra)[:400])


class Rollback(Exception):
    pass


def rolled(fn):
    out = {}
    try:
        with transaction.atomic():
            out['v'] = fn()
            raise Rollback()
    except Rollback:
        pass
    return out.get('v')


ar = json.load(open(os.path.join(os.getcwd(), 'i18n', 'packs', 'ar.json'), encoding='utf-8'))['terms']
for t in ('This link is closed', 'Ask the sender for a new one if you still need to sign.', 'This link is not valid. Ask the sender for a new one.',
          'Signed. Thank you – the signed PDF is below.', 'Declined. The sender is told.'):
    check(f'Arabic: {t[:60]}', bool(ar.get(t)))

if not S:
    print('  (set ZEO_TEST_SCHEMA to run the checks on a company)')
else:
    if 'localhost' not in settings.ALLOWED_HOSTS and '*' not in settings.ALLOWED_HOSTS:
        settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ['localhost']
    with schema_context(S):
        SR = apps.get_model('ZeoPeople', 'SignRequest')
        from ZeoPeople import app as PA

        # 1 the outside signer's link
        def link_case():
            s = SR.objects.create(number='QA-' + secrets.token_hex(5).upper(), title='QA 1.107.20', signer_name='Outside signer', signer_email='qa.outside@example.com', status='sent',
                                  token=secrets.token_urlsafe(24), text='Text to sign', expires_at=timezone.now() + datetime.timedelta(days=5))
            return PA.sign_link(s), s.token
        v = rolled(link_case)
        check('1 the signer link has the site address, the company and the token', v and v[0].startswith('http') and f'/sign/{S}/{v[1]}' in v[0], v)

        # 2 what the link shows by status
        def view_case(status_, days):
            s = SR.objects.create(number='QA-' + secrets.token_hex(5).upper(), title='QA 1.107.20', signer_name='Outside signer', signer_email='qa.outside@example.com', status=status_,
                                  token=secrets.token_urlsafe(24), text='Secret text of the offer', expires_at=timezone.now() + datetime.timedelta(days=days))
            g = Client(HTTP_HOST='localhost').get(f'/zeo-people/api/public-sign/{s.token}/?schema={S}')
            dc = Client(HTTP_HOST='localhost').get(f'/zeo-people/api/public-sign/{s.token}/document/?schema={S}')
            j = g.json() if g.status_code == 200 else {}
            return g.status_code, j.get('status'), j.get('text'), dc.status_code
        v = rolled(lambda: view_case('sent', 5))
        check('2 a request waiting for its signature shows its text', v and v[0] == 200 and v[2] == 'Secret text of the offer', v)
        for st, days, label in (('cancelled', 5, 'cancelled'), ('declined', 5, 'declined'), ('sent', -1, 'expired')):
            v = rolled(lambda: view_case(st, days))
            check(f'2 a {label} request: status only, no text, no document', v and v[0] == 200 and not v[2] and v[1] == label and v[3] == 404, v)

        # 3 encashment rounding
        from LeavePolicy import engine as LE
        Emp = apps.get_model('EmpManagement', 'emp_master')
        e = Emp.objects.filter(emp_status=True).order_by('pk').first()
        if e is not None:
            orig_b, orig_r = LE.basic_of, LE.balance_row
            LE.basic_of = lambda emp: 3001.25
            LE.balance_row = lambda eid, lt: N(balance=Decimal('30'))
            try:
                LT = apps.get_model('calendars', 'leave_type') if any(m.__name__ == 'leave_type' for m in apps.get_app_config('calendars').get_models()) else None
                lt_id = LT.objects.order_by('pk').values_list('pk', flat=True).first() if LT else None
                v = rolled(lambda: str(LE.encashment_request(e, lt_id, 3).encashment_amount)) if lt_id else None
                check('3 encashment 3,001.25 × 3 ÷ 30 = 300.13 (half up)', v == '300.13', v)
            finally:
                LE.basic_of, LE.balance_row = orig_b, orig_r

        # air-ticket accrual
        from PayrollPlus import air_policy as A, services as PS
        keep = (A.policy_rules, A.running_cycle, A.value, PS._unpaid_between)
        try:
            A.policy_rules = lambda pid: {'accrual': 'monthly'}
            A.running_cycle = lambda e_, p, d: (datetime.date(2026, 1, 16), datetime.date(2027, 1, 15))
            A.value = lambda e_, p, d: (Decimal('2400'), [], None)
            PS._unpaid_between = lambda e_, a, b: 0
            amt, _ = A.accrued(N(pk=1), N(pk=1, frequency_years=1), datetime.date(2026, 3, 31))
            check('air ticket 2,400 a year from 16/01: 503.23 accrued to 31/03', amt == Decimal('503.23'), amt)
            amt, _ = A.accrued(N(pk=1), N(pk=1, frequency_years=1), datetime.date(2027, 1, 15))
            check('air ticket: a whole cycle accrues 2,400.00', amt == Decimal('2400.00'), amt)
        finally:
            A.policy_rules, A.running_cycle, A.value, PS._unpaid_between = keep

        # reverse charge
        from ZeoLedger import services as L
        Tax = apps.get_model('ZeoLedger', 'Tax'); Doc = apps.get_model('ZeoLedger', 'Document'); DL = apps.get_model('ZeoLedger', 'DocumentLine')
        EL = apps.get_model('ZeoLedger', 'EntryLine')
        src = DL.objects.filter(doc__kind='bill', account__isnull=False).select_related('doc').order_by('-pk').first()
        if src is not None:
            def rc_case():
                t = Tax.objects.filter(use='purchase', treatment='RC', is_active=True).first() or \
                    Tax.objects.create(code='QA-RC5', name='QA reverse charge 5 %', use='purchase', treatment='RC', rate=Decimal('5'))
                day = timezone.localdate()
                a, b = day.replace(day=1), day
                before = L.vat201(a, b)
                d = Doc.objects.create(kind='bill', partner=src.doc.partner, date=day, supplier_ref='QA-RC-10720')
                DL.objects.create(doc=d, description='Service from abroad', account=src.account, qty=1, price=Decimal('10000'), tax=t)
                L.post_doc(d)
                d.refresh_from_db()
                after = L.vat201(a, b)
                g = lambda r, k, f: Decimal(str(next(x for x in r[0] if x['box'] == k)[f]))
                ls = list(EL.objects.filter(entry=d.entry).values_list('debit', 'credit'))
                return (d.total, sum(x[0] for x in ls) == sum(x[1] for x in ls), g(after, '3', 'vat') - g(before, '3', 'vat'),
                        g(after, '10', 'vat') - g(before, '10', 'vat'), g(after, '10', 'amount') - g(before, '10', 'amount'), after[1] - before[1])
            v = rolled(rc_case)
            check('reverse charge bill 10,000: payable 10,000, entry balances, boxes 3 and 10 +500 VAT, box 10 +10,000, VAT due unchanged',
                  v and v[0] == Decimal('10000') and v[1] and v[2] == 500 and v[3] == 500 and v[4] == 10000 and v[5] == 0, v)

        # branch-wise numbering
        from ZeoAdmin import numbering as NB
        P = apps.get_model('ZeoAdmin', 'NumberingPattern'); C = apps.get_model('ZeoAdmin', 'NumberingCounter')
        B = apps.get_model('OrganisationManager', 'brnch_mstr')
        bs = list(B.objects.order_by('id')[:2])
        if len(bs) == 2:
            def nb_case():
                row = P.objects.order_by('id').first() or P.objects.create()
                row.active, row.scope, row.restart, row.pattern = True, 'branch', 'year', '{TYPE}-{BRANCH}-{SEQ:4}'
                row.save()
                C.objects.filter(type='leave_request').delete()
                return NB.next_number('leave_request', bs[0]), NB.next_number('leave_request', bs[0]), NB.next_number('leave_request', bs[1])
            v = rolled(nb_case)
            check('branch numbering: 0001, 0002 in the first branch, 0001 in the second, each with its code',
                  v and v[0].endswith('0001') and v[1].endswith('0002') and v[2].endswith('0001') and v[0] != v[2], v)

print(f'qa_p1r6_1_107_20: {ok} ok, {bad} FAIL')
