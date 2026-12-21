"""v1.107.15 – QA 13/16 repeated by hand on 1.107.14 (7 countries, garage, AMC, property, restaurant): each fault found, checked so it
stays fixed. Everything runs in one transaction that is rolled back at the end.
Run: python manage.py shell < tests/release_1_107_15_test.py
Optional: GARAGE_SCHEMA (a company with the Garage app and a vehicle), AMC_SCHEMA (a company with an AMC contract of monthly lines)."""
import os
import traceback

from django.db import transaction
from django_tenants.utils import schema_context

R = []


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:500]))


class Rollback(Exception):
    pass


def run():
    from django.apps import apps
    from django.conf import settings as _st
    if 'testserver' not in _st.ALLOWED_HOSTS:
        _st.ALLOWED_HOSTS = list(_st.ALLOWED_HOSTS) + ['testserver']
    # 1. garage: a new job card takes the customer of the vehicle – the form does not ask for it first
    from ZeoGarage.app import app as GA
    from zeo.appkit import engine as E
    reg = GA.regs['job']
    rec('garage', 'job card: Customer is filled by the register (not required in the form)', 'customer' in (getattr(reg, 'filled', ()) or ()))
    try:
        m = E.fmeta(reg, 'customer')
    except Exception as e:   # noqa: BLE001
        m = {'error': str(e)[:200]}
    if m is not None:
        rec('garage', 'job card form: Customer not marked required', m.get('required') is False, m)
    # 2. garage: suggested work from the customer's words
    from ZeoGarage import services as GS
    rec('garage', '"80,000 km" is read as 80000', '80000' in GS._words('80,000 km service'), GS._words('80,000 km service'))
    rec('garage', 'a price "1,250.50" stays two numbers apart from the thousands', GS._words('1,250.50') == ['1250', '50'], GS._words('1,250.50'))
    rec('garage', '"squeaking" meets "squeal", "brakes" meets "brake"', GS._same('squeaking', 'squeal') and GS._same('brakes', 'brake'))
    rec('garage', 'short or numeric words still need the same word ("ac" ≠ "acid", 80000 ≠ 80001)', not GS._same('acid', 'ac') and not GS._same('80001', '80000'))
    gs = os.environ.get('GARAGE_SCHEMA')
    if gs:
        with schema_context(gs):
            Job = apps.get_model('ZeoGarage', 'Job')
            Veh = apps.get_model('ZeoGarage', 'Vehicle')
            v = Veh.objects.order_by('pk').first()
            if v is not None:
                from datetime import date
                j = Job(vehicle=v, date=date.today(), concern='80,000 km service, brakes squeaking', job_type='service')
                j.customer_id = v.customer_id
                j.number = 'JC-QA-TEST'
                try:
                    j.save()
                    names = [s.name for s, _ in GS.suggestions(j)]
                except Exception as e:   # noqa: BLE001
                    names = ['error ' + str(e)[:200]]
                rec('garage', '"80,000 km service, brakes squeaking" suggests the major service and the brake pads',
                    any('Major service' in n for n in names) and any('brake pads' in n.lower() for n in names), names)
    # 3. AMC billing lines: planned lines in date order (they have no due date yet)
    import inspect
    from ZeoProjects import billing as PB
    rec('amc', 'billing lines sorted by the planned date when there is no due date', "r.get('planned_date')" in inspect.getsource(PB.collections))
    am = os.environ.get('AMC_SCHEMA')
    if am:
        with schema_context(am):
            from django.test import RequestFactory
            from UserManagement.models import CustomUser
            from ZeoProjects import access as PA
            rq = RequestFactory().get('/')
            rq.user = CustomUser.objects.filter(is_superuser=True).first()
            try:
                out = PB.collections(rq, PA, {'kind': 'amc', 'stage': 'all'})
                rows = [x for x in out['items'] if x['stage'] == 'planned']
                ds = [x['planned_date'] for x in rows]
                rec('amc', 'planned AMC lines listed in date order', ds == sorted(ds) and len(ds) > 1, ds[:6])
            except Exception as e:   # noqa: BLE001
                rec('amc', 'planned AMC lines listed in date order', False, e)


try:
    with transaction.atomic():
        run()
        raise Rollback()
except Rollback:
    pass
except Exception:   # noqa: BLE001
    R.append(('test', 'crashed', 'FAIL', traceback.format_exc()[-800:]))
n = sum(1 for r in R if r[2] == 'PASS')
for r in R:
    print(f'{r[2]}  [{r[0]}] {r[1]}' + (f' :: {r[3]}' if r[2] == 'FAIL' else ''))
print(f'== release_1_107_15: {n}/{len(R)} passed')
