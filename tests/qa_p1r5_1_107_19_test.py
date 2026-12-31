"""v1.107.19 – Priority 1 points not tested before (QA list, blocks 1, 4, 5, 6), retested on 1.107.18: the bugs found are fixed. Every
change to the company runs in a transaction that is rolled back, so the company is left as it was.
Run: ZEO_TEST_SCHEMA=<a company with employees, payroll and documents> python manage.py shell < tests/qa_p1r5_1_107_19_test.py
Optional: ZEO_TEST_USER=<username of an administrator of that company> (default: the first administrator found)

  1  ?limit=-5 / ?limit=abc answered 500 on /asset-plus/api/events/ and /flow/api/runs/ (and other lists)
  2  the record number in the title of a ZEO Developer printed document was not escaped
  3  .mht / .mhtml (web archives that run script) were accepted as uploads
  4  ZEO People e-signature link: a signed or expired request could be declined, and new codes sent for it
  5  Garage sign link: a second signature replaced the check-in / hand-over signature already given
  6  planned hours of an employee without a shift plan counted Saturdays and Sundays (31 × 8 = 248 h in January) – the overtime hourly
     rate (basic ÷ planned hours) fell below the law's minimum
  7  an overtime entry of the type "Night OT" was paid at the normal rate (1.25) instead of the night rate (at least 1.50)
  8  Ask ZEO: "How do I issue an invoice?" / "كيف أصدر فاتورة؟" was offered the work-permit guide (one shared action word)"""
import datetime
import json
import secrets
import os
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.db import transaction
from django.test import Client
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


# ---------------------------------------------------------------- without a company
from zeo.paging import qlimit
check('1 limit: -5, 0, abc, empty → the default; 99999 → the ceiling; 40 → 40',
      (qlimit('-5', 30, 500), qlimit(0, 30, 500), qlimit('abc', 30, 500), qlimit('99999', 30, 500), qlimit('', 30, 500), qlimit(None, 30, 500), qlimit('40', 30, 500))
      == (30, 30, 30, 500, 30, 30, 40))
from zeo import uploadguard as UG


class _F:
    def __init__(self, name, data=b'<html><script>alert(1)</script></html>'):
        self.name, self.size, self._d, self._p = name, len(data), data, 0

    def read(self, n=-1):
        d = self._d[self._p:] if n < 0 else self._d[self._p:self._p + n]
        self._p += len(d)
        return d

    def seek(self, p, w=0):
        self._p = p

    def tell(self):
        return self._p

    def chunks(self, size=65536):
        yield self._d


for nm in ('page.mhtml', 'page.MHT', 'x.xht', 'x.xslt'):
    try:
        UG.check(_F(nm))
        check(f'3 upload {nm} refused', False, 'accepted')
    except UG.Refused:
        check(f'3 upload {nm} refused', True)
try:
    UG.check(_F('notes.txt', b'plain text'))
    check('3 a plain text file is still accepted', True)
except UG.Refused as e:
    check('3 a plain text file is still accepted', False, e)
from ZeoDocs import services as DS
check('3 Documents refuse .mhtml / .mht', {'.mhtml', '.mht'} <= DS.BLOCKED_EXT)
import inspect
from ZeoDeveloper import views as DV
check('2 printed document: the record number in the title is escaped', '<title>{_esc(r.number)}</title>' in inspect.getsource(DV))
from AskZeo import help as H, words as W
from types import SimpleNamespace as N
check('8 Arabic "فاتورة" (invoice) is understood', 'invoice' in W.canon('كيف أصدر فاتورة؟'), W.canon('كيف أصدر فاتورة؟'))
ar = json.load(open(os.path.join(os.getcwd(), 'i18n', 'packs', 'ar.json'), encoding='utf-8'))['terms']
for t in ('This document is not waiting for a signature.', 'The request has expired – ask HR to send it again.',
          'This is already signed – ask the garage if something needs to change.'):
    check(f'Arabic: {t}', bool(ar.get(t)))

if not S:
    print('  (set ZEO_TEST_SCHEMA to run the checks on a company)')
else:
    if 'testserver' not in settings.ALLOWED_HOSTS:
        settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ['testserver']
    from rest_framework_simplejwt.tokens import RefreshToken
    from UserManagement.models import CustomUser
    u = os.environ.get('ZEO_TEST_USER')
    if u:
        adm = CustomUser.objects.get(username=u)
    else:
        from ZeoCloud.companyadmin import is_admin
        adm = next((x for x in CustomUser.objects.filter(tenants__schema_name=S, is_active=True).order_by('pk') if is_admin(x.pk, S)), None)
    check('an administrator of the company', adm is not None)
    TOK = 'Bearer ' + str(RefreshToken.for_user(adm).access_token) if adm else ''

    def call(method, url, data=None, auth=True):
        kw = {'HTTP_AUTHORIZATION': TOK} if auth else {}
        sep = '&' if '?' in url else '?'
        if method == 'get':
            r = Client().get(f'{url}{sep}schema={S}', **kw)
        else:
            r = getattr(Client(), method)(f'{url}{sep}schema={S}', data=json.dumps(data or {}, default=str), content_type='application/json', **kw)
        try:
            return r.status_code, json.loads(r.content or b'{}')
        except ValueError:
            return r.status_code, {}

    # 1 negative / text limits
    for url in ('/asset-plus/api/events/', '/flow/api/runs/'):
        for v in ('-5', 'abc', '0'):
            st, _ = call('get', f'{url}?limit={v}')
            check(f'1 {url}?limit={v}: no server error ({st})', st < 500, st)

    with schema_context(S):
        # 8 Ask ZEO guides
        c = N(admin=True, codes=set())
        got = [g['title']['en'] for g in H.find_guides(c, 'How do I issue an invoice?')]
        check('8 "How do I issue an invoice?" is not given the work-permit guide', not any('permit' in t.lower() for t in got), got)
        got = [g['title']['en'] for g in H.find_guides(c, 'كيف أصدر فاتورة؟')]
        check('8 "كيف أصدر فاتورة؟" is not given the work-permit guide', not any('permit' in t.lower() for t in got), got)
        miss = [g['title']['en'] for g in H.guides() if g['title']['en'] not in [x['title']['en'] for x in H.find_guides(c, g['title']['en'], n=3)]
                and H.guide_ok(c, g, H.active_apps())]
        check('8 every guide is still found by its own title', not miss, miss)

        # 6 planned hours: weekend days of the rule's default hours are off
        from AttendancePlus import engine as E
        from AttendancePlus.payroll import standard_hours
        from calendars.workdays import weekend_names
        Emp = apps.get_model('EmpManagement', 'emp_master')
        start = datetime.date(2027, 1, 4)    # Monday – a week of 7 days
        end = start + datetime.timedelta(days=6)
        tested = 0
        for e in Emp.objects.filter(emp_status=True).order_by('pk')[:40]:
            rule = E.rule_for(e)
            days = [start + datetime.timedelta(days=i) for i in range(7)]
            infos = [E.shift_info(e, d, rule) for d in days]
            if not infos or any((not x) or x.get('source') != 'rule' for x in infos):
                continue   # only an employee without a shift plan (the rule's default hours every day)
            wk = weekend_names(e, start)
            if not wk:
                continue
            try:
                from calendars.utils import get_employee_holidays
                hol = set(get_employee_holidays(e, start, end))
            except Exception:   # noqa: BLE001
                hol = set()
            hrs, n = standard_hours(e, start, end)
            work = [d for d in days if d.strftime('%A') not in wk and d not in hol]
            check(f'6 {e.emp_code}: planned days of the week {start:%d/%m}–{end:%d/%m} = {len(work)} (weekend {sorted(wk)} off), not 7', n == len(work), (n, len(work), hrs))
            tested += 1
            if tested >= 3:
                break
        check('6 an employee without a shift plan to test', tested > 0)

        # 7 Night OT rate
        e = Emp.objects.filter(emp_status=True).order_by('pk').first()
        if e is not None:
            rule = E.rule_for(e)
            r_night = E._ot_rate(e, rule, 'NIGHT')
            r_norm = E._ot_rate(e, rule, 'NORMAL')
            check(f'7 Night OT rate {r_night} ≥ 1.50 and above the normal rate {r_norm}', Decimal(r_night) >= Decimal('1.5') and Decimal(r_night) > Decimal(r_norm), (r_night, r_norm))
            if rule.ot_rate_night:
                check('7 Night OT uses the attendance rule\'s night rate', Decimal(r_night) == Decimal(str(rule.ot_rate_night)), (r_night, rule.ot_rate_night))

        # 4 e-signature link
        SR = apps.get_model('ZeoPeople', 'SignRequest')
        from django.utils import timezone

        def sign_case(status_, expired):
            s = SR.objects.create(number='QA-' + secrets.token_hex(5).upper(), title='QA 1.107.19', signer_name='QA Signer', signer_email='qa.signer@example.com', status=status_,
                                  token='qa10719' + timezone.now().strftime('%H%M%S%f'), text='Text',
                                  expires_at=timezone.now() + datetime.timedelta(days=(-1 if expired else 5)), signature=('data:image/png;base64,AA' if status_ == 'signed' else ''))
            st1, _ = call('post', f'/zeo-people/api/public-sign/{s.token}/', {'decline': 'no'}, auth=False)
            st2, _ = call('post', f'/zeo-people/api/public-sign/{s.token}/', {'otp': 'send'}, auth=False)
            s.refresh_from_db()
            return st1, st2, s.status
        v = rolled(lambda: sign_case('signed', False))
        check('4 a SIGNED request cannot be declined or get a code through the link (stays signed)', v and v[0] == 400 and v[1] == 400 and v[2] == 'signed', v)
        v = rolled(lambda: sign_case('sent', True))
        check('4 an EXPIRED request cannot be declined (marked expired)', v and v[0] == 400 and v[2] == 'expired', v)
        v = rolled(lambda: (lambda s: (call('post', f'/zeo-people/api/public-sign/{s.token}/', {'decline': 'not me'}, auth=False)[0], SR.objects.get(pk=s.pk).status))(
            SR.objects.create(number='QA-' + secrets.token_hex(5).upper(), title='QA 1.107.19', signer_name='QA', signer_email='qa.signer@example.com', status='sent', token='qa10719w' + timezone.now().strftime('%f'),
                              text='Text', expires_at=timezone.now() + datetime.timedelta(days=5))))
        check('4 a request waiting for its signature can still be declined', v and v[0] == 200 and v[1] == 'declined', v)

        # 5 garage signature
        try:
            Job = apps.get_model('ZeoGarage', 'Job')
            from ZeoGarage import services2 as G2
            from ZeoGarage import services as G
            job = Job.objects.order_by('-pk').first()
        except LookupError:
            job = None
        if job is not None:
            def g_case():
                Job.objects.filter(pk=job.pk).update(signature_in='', signed_in_by='')
                j = Job.objects.get(pk=job.pk)
                G2.save_signature(j, 'in', 'data:image/png;base64,FIRST', 'First signer')
                try:
                    G2.save_signature(j, 'in', 'data:image/png;base64,SECOND', 'Second signer')
                    second = 'accepted'
                except G.GarageError:
                    second = 'refused'
                j.refresh_from_db()
                return second, j.signature_in, j.signed_in_by
            v = rolled(g_case)
            check('5 garage: a second check-in signature is refused, the first stays', v and v[0] == 'refused' and v[1].endswith('FIRST') and v[2] == 'First signer', v)
        else:
            print('  (no garage job card in this company – check 5 not run)')

print(f'qa_p1r5_1_107_19: {ok} ok, {bad} FAIL')
