"""QA 12/16 (1.107.2) – the location filter of the HR reports and dashboards: ?location=, a user limited to his locations, employees
without a location in every location (the same rule as the lists). Turns location control on for the test and restores the company.
    ZEO_TEST_SCHEMA=<company> ZEO_THROTTLE=off python manage.py shell < tests/qa12_location_test.py
"""
import os

from django.contrib.auth.models import Group, Permission
from django_tenants.utils import schema_context
from rest_framework.test import APIClient

from UserManagement.models import CustomUser, company as Company

S = os.environ['ZEO_TEST_SCHEMA']
q = f'?schema={S}'
R = []


def check(name, ok, info=''):
    R.append(bool(ok))
    print(('PASS ' if ok else 'FAIL ') + name + (f' – {info}' if info else ''), flush=True)


def clear_cache():
    from OrgStructure import location as L
    L._cache.clear() if hasattr(L, '_cache') else None


comp = Company.objects.get(schema_name=S)
ca = APIClient(HTTP_HOST='localhost')
ca.force_authenticate(CustomUser.objects.get(username='admin'))
with schema_context(S):
    from OrgStructure.models import OrgSettings, Location, EmployeeOrg, UserLocationAccess
    from EmpManagement.models import emp_master
    s = OrgSettings.objects.first() or OrgSettings.objects.create()
    before = {f: getattr(s, f) for f in ('use_locations', 'location_control', 'location_restrict')}
    org_before = {o.employee_id: o.location_id for o in EmployeeOrg.objects.all()}
    emps = list(emp_master.objects.filter(is_active=True).order_by('id').values_list('id', flat=True))
    l1 = Location.objects.create(code='QA12-L1', name='QA12 Site One')
    l2 = Location.objects.create(code='QA12-L2', name='QA12 Site Two')
    in1, in2 = emps[:3], emps[3:5]
    for e in emps:
        EmployeeOrg.objects.update_or_create(employee_id=e, defaults={'location': l1 if e in in1 else (l2 if e in in2 else None)})
    s.use_locations = s.location_control = s.location_restrict = True
    s.save()
    clear_cache()
    g = Group.objects.create(name='QA12 Location HR')
    g.permissions.set(Permission.objects.filter(codename__in=['view_emp_master', 'view_report']))
u = CustomUser.objects.create_user(username='qa12.loc', email='qa12.loc@qa12.test', password='Qa12#Loc2026')
u.tenants.add(comp)
try:
    with schema_context(S):
        from tenant_users.tenants.models import UserTenantPermissions
        UserTenantPermissions.objects.get_or_create(profile=u, defaults={'is_superuser': False, 'is_staff': False})[0].groups.set([g])
        UserLocationAccess.objects.create(user_id=u.pk, location_ids=[l1.pk])
    cu = APIClient(HTTP_HOST='localhost')
    cu.force_authenticate(u)
    n_all = len(emps)
    unplaced = n_all - len(in1) - len(in2)
    for key in ('employees', 'headcount-asof'):
        a = ca.get(f'/dashboard/api/reports/{key}/{q}').json()
        x1 = ca.get(f'/dashboard/api/reports/{key}/{q}&location={l1.pk}').json()
        x2 = ca.get(f'/dashboard/api/reports/{key}/{q}&location={l2.pk}').json()
        act = lambda d: sum(1 for r in d.get('rows', []) if str(r.get('status', 'Active')).lower() in ('active', ''))   # noqa: E731
        check(f'{key}: the company (no location picked) = every active employee', act(a) == n_all, (act(a), n_all))
        check(f'{key}: location One = its employees + those without a location', act(x1) == len(in1) + unplaced, (act(x1), len(in1), unplaced))
        check(f'{key}: location Two = its employees + those without a location', act(x2) == len(in2) + unplaced, (act(x2), len(in2), unplaced))
        y = cu.get(f'/dashboard/api/reports/{key}/{q}').json()
        check(f'{key}: a user of location One sees its employees only (+ those without a location)', act(y) == len(in1) + unplaced, (act(y),))
        y2 = cu.get(f'/dashboard/api/reports/{key}/{q}&location={l2.pk}').json()
        check(f'{key}: … and asking for location Two does not widen it', act(y2) == len(in1) + unplaced, (act(y2),))
finally:
    with schema_context(S):
        UserLocationAccess.objects.filter(user_id=u.pk).delete()
        from tenant_users.tenants.models import UserTenantPermissions
        UserTenantPermissions.objects.filter(profile=u).delete()
        for e in emps:
            if e in org_before:
                EmployeeOrg.objects.filter(employee_id=e).update(location_id=org_before[e])
            else:
                EmployeeOrg.objects.filter(employee_id=e).delete()
        Location.objects.filter(code__in=['QA12-L1', 'QA12-L2']).delete()
        s = OrgSettings.objects.first()
        for f, v in before.items():
            setattr(s, f, v)
        s.save()
        clear_cache()
        Group.objects.filter(name='QA12 Location HR').delete()
        u.tenants.remove(comp)
        CustomUser.objects.filter(pk=u.pk).delete()
print(f'{sum(R)} / {len(R)} checks passed')
