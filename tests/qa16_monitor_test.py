"""v1.106.16 QA 16/16 item 12 – live monitoring: an error answer carries its bug reference and is in the error register (the same error
always the same reference), the alert e-mail names it, slow requests are logged and alerted, the daily report and System health list them.

    python manage.py shell < tests/qa16_monitor_test.py
"""
import os
import shutil
import tempfile
import time
from datetime import date
from unittest import mock

from django.core import mail
from django.test import Client, override_settings
from django.test.utils import setup_test_environment

setup_test_environment()   # e-mails go to mail.outbox
SCHEMA = os.environ.get('ZEO_TEST_SCHEMA', 'qa1')

R = []


def rec(name, ok, detail=''):
    R.append((name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


d = tempfile.mkdtemp(prefix='zeo-monitor-')
try:
    with override_settings(ZEO_MONITOR_DIR=d, ZEO_ALERT_EMAILS='ops@qa.test', ZEO_SLOW_REQUEST_SECONDS=0.3, ZEO_SLOW_ALERT_COUNT=3,
                           ZEO_REAL_EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                           EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', ALLOWED_HOSTS=['*'], DEBUG=False):
        from django.core.cache import cache
        cache.clear()
        from zeo import monitor
        from AskZeo import views as AV
        c = Client(raise_request_exception=False)
        from django.test import RequestFactory
        from UserManagement.models import CustomUser
        from ZeoCloud import security as sec
        rq = RequestFactory().post('/users/token/')
        rq.META['REMOTE_ADDR'] = '127.0.0.1'
        AUTH = 'Bearer ' + sec.tokens(CustomUser.objects.filter(is_superuser=True).order_by('id').first(), rq, 'password')['access']

        def boom(self, request, *a, **k):
            raise RuntimeError('QA monitor test – broken view 12345')
        refs = []
        with mock.patch.object(AV.HomeView, 'get', boom):
            for i in range(2):
                r = c.get(f'/ask-zeo/api/home/?schema={SCHEMA}', HTTP_HOST='localhost', HTTP_AUTHORIZATION=AUTH)
                refs.append((r.status_code, r.get('X-ZEO-Error-Ref')))
        rec('an error answer (500) carries its bug reference', refs[0][0] == 500 and (refs[0][1] or '').startswith('ERR-'), refs)
        rec('the same error has the same reference', refs[0][1] == refs[1][1], refs)
        rows = monitor.read('errors', date.today())
        mine = [x for x in rows if x.get('ref') == refs[0][1]]
        rec('the error register has both, with the reference', len(mine) == 2, f'{len(rows)} lines, {len(mine)} with {refs[0][1]}')
        sub = [m.subject for m in mail.outbox]
        rec('the alert e-mail names the reference – once (30-minute throttle)', sum(refs[0][1] in s for s in sub) == 1, sub)

        def slow(self, request, *a, **k):
            time.sleep(0.4)
            from rest_framework.response import Response
            return Response({'ok': True})
        mail.outbox.clear()
        with mock.patch.object(AV.HomeView, 'get', slow):
            for i in range(3):
                c.get(f'/ask-zeo/api/home/?schema={SCHEMA}', HTTP_HOST='localhost', HTTP_AUTHORIZATION=AUTH)
        srows = monitor.read('slow', date.today())
        rec('slow requests logged (all 3, and any other request over the limit)', len([x for x in srows if x['seconds'] >= 0.4]) >= 3 and srows[-1]['path'] == '/ask-zeo/api/home/', [(x['path'], x['seconds']) for x in srows])
        rec('slow address alerted once', sum('Slow:' in m.subject for m in mail.outbox) == 1, [m.subject for m in mail.outbox])
        rep = monitor.report(date.today())
        rec('daily report: the error with its count and "new"', rep['errors'] and rep['errors'][0]['ref'] == refs[0][1] and rep['errors'][0]['count'] == 2
            and rep['errors'][0]['new'], rep['errors'][:1])
        rec('daily report: the slow address', rep['slow'] and rep['slow'][0]['count'] >= 3, rep['slow'][:1])
        mail.outbox.clear()
        out = monitor.daily_report(date.today())
        rec('daily report e-mailed', out['mails'] == 1 and mail.outbox and 'Daily error report' in mail.outbox[0].subject,
            [m.subject for m in mail.outbox])
        from ZeoAdmin import health as H
        hc = {x['key']: x for x in H.check_monitor()}
        rec('System health shows errors and slow requests (24 h)', hc.get('errors', {}).get('state') == 'warn' and hc.get('slow', {}).get('state') == 'warn',
            {k: (v['state'], v['text']) for k, v in hc.items()})
finally:
    shutil.rmtree(d, ignore_errors=True)

for r in R:
    print(' | '.join(r)[:300])
print('FAIL:', sum(1 for r in R if r[1] == 'FAIL'), 'of', len(R))
