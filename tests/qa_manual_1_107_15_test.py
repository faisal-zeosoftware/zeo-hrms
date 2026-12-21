# v1.107.15 – manual entry test of 1.107.14 (README-UPDATE 265)
# Run: ZEO_TEST_SCHEMA=falcon python manage.py shell < tests/qa_manual_1_107_15_test.py
import os
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA', 'falcon')
ok = fail = 0


def check(name, cond, extra=''):
    global ok, fail
    if cond:
        ok += 1; print('  ok  ', name)
    else:
        fail += 1; print('  FAIL', name, extra)


with schema_context(SCHEMA):
    from django.contrib.auth import get_user_model
    from rest_framework.test import APIRequestFactory, force_authenticate
    from ZeoMasters import quick as Q

    # 1: a list with no order of its own comes in name order (countries)
    from Core.models import cntry_mstr
    rows = Q._choices_of_qs(cntry_mstr.objects.all())
    labels = [r['label'] for r in rows]
    check('countries of a quick form are in name order', labels == sorted(labels, key=lambda x: (x or '').casefold()), labels[:5])

    # 2: "Air ticket policy" is a known list name and its quick form is offered
    Q.aliases()
    check('"air ticket policy" names its own list', Q.aliases().get('airticketpolicy', '').endswith('airticket-policy/'))
    U = get_user_model()
    admin = U.objects.filter(is_superuser=True).first() or U.objects.filter(is_staff=True).first()
    if admin is not None:
        f = APIRequestFactory()
        req = f.get('/zeo-masters/api/quick/meta/', {'alias': 'air ticket policy,policy'}); force_authenticate(req, user=admin)
        r = Q.QuickMetaView.as_view()(req)
        check('quick form of an air ticket policy is offered', r.status_code == 200 and r.data.get('ok') and r.data.get('model') == 'AirTicketPolicy', getattr(r, 'data', None))
        # a shared name with records shown: the list that holds them is used
        from PayrollManagement.models import AirTicketPolicy
        p = AirTicketPolicy.objects.first()
        if p is not None:
            req = f.get('/zeo-masters/api/quick/meta/', {'alias': 'policy', 'seen': p.name.lower()}); force_authenticate(req, user=admin)
            r = Q.QuickMetaView.as_view()(req)
            check('"policy" with air ticket policies shown finds that list', r.data.get('model') == 'AirTicketPolicy', r.data)
        else:
            print('  (no air ticket policy in this company – the shared-name check is skipped)')
    else:
        print('  (no administrator user – the quick form checks are skipped)')

with schema_context(SCHEMA):
    # 4: an air ticket allocation whose ticket was taken leaves nothing
    from types import SimpleNamespace
    from decimal import Decimal
    import datetime as _dt
    from PayrollPlus import air_tickets as AT
    from PayrollManagement.models import AirTicketAllocation
    a = AirTicketAllocation.objects.select_related('employee', 'policy').first()
    if a is None:
        print('  (no air ticket allocation in this company – the taken-ticket check is skipped)')
    else:
        r = AT.alloc_row(a, _dt.date.today(), True)
        ok_ = r['remaining'] == AT.d2(Decimal('0')) and r['used'] == AT.d2(a.amount or 0)
        if ok_:
            ok += 1; print('  ok   a taken ticket leaves nothing')
        else:
            fail += 1; print('  FAIL a taken ticket leaves nothing', r['remaining'], r['used'])
        r = AT.alloc_row(a, _dt.date.today(), False)
        print('  (not taken: remaining', r['remaining'], ')')

print(f'\n{ok} ok, {fail} failed')
