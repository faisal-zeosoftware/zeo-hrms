"""QA 12/16 (1.107.2) – the Insights builder (custom reports and dashboards) and saved views: build, group, sort, share by role, export,
and never data outside the viewer's rights (branches, record types, Settings › Field access). Leaves the company as it found it.
    ZEO_TEST_SCHEMA=<company with two branches of employees> ZEO_THROTTLE=off python manage.py shell < tests/qa12_insights_rights_test.py
"""
import io
import os
from collections import Counter

from django.contrib.auth.models import Group, Permission
from django.db import connection
from django_tenants.utils import schema_context
from rest_framework.test import APIClient

from UserManagement.models import CustomUser, company as Company

S = os.environ['ZEO_TEST_SCHEMA']
q = f'?schema={S}'
R = []


def check(name, ok, info=''):
    R.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + (f' – {info}' if info else ''), flush=True)


comp = Company.objects.get(schema_name=S)
admin = CustomUser.objects.get(username='admin')
made_users, made_groups = [], []


def user(name, groups, branches=None):
    u = CustomUser.objects.filter(username=name).first() or CustomUser.objects.create_user(username=name, email=f'{name}@qa12.test', password='Qa12#Rights2026')
    u.tenants.add(comp)
    made_users.append(u)
    with schema_context(S):
        from tenant_users.tenants.models import UserTenantPermissions
        from OrganisationManager.models import UserBranchAccess
        utp = UserTenantPermissions.objects.get_or_create(profile=u, defaults={'is_superuser': False, 'is_staff': False})[0]
        utp.groups.set(groups)
        UserBranchAccess.objects.filter(user=u).delete()
        if branches:
            UserBranchAccess.objects.create(user=u).branch.set(branches)
    cl = APIClient(HTTP_HOST='localhost')
    cl.force_authenticate(u)
    return u, cl


def group(name, codes):
    with schema_context(S):
        g = Group.objects.filter(name=name).first() or Group.objects.create(name=name)
        g.permissions.set(Permission.objects.filter(codename__in=codes))
        try:
            from ZeoApps import groupscope
            groupscope.claim(g) if hasattr(groupscope, 'claim') else None
        except Exception:   # noqa: BLE001
            pass
    made_groups.append(g)
    return g


ca = APIClient(HTTP_HOST='localhost')
ca.force_authenticate(admin)
with schema_context(S):
    from EmpManagement.models import emp_master
    from calendars.models import employee_leave_request
    from ZeoInsights.models import CustomReport, CustomDashboard
    from SavedViews.models import SavedView, SavedViewDefault
    from ZeoApps.models import CompanyOption
    by_branch = Counter(emp_master.objects.values_list('emp_branch_id', flat=True))
    B1 = next(b for b, n in by_branch.most_common() if b)
    n_all, n_b1 = emp_master.objects.count(), by_branch[B1]
    fa_before = CompanyOption.objects.filter(key='field_access').values_list('value', flat=True).first()
    reports_before = set(CustomReport.objects.values_list('id', flat=True))
    dash_before = set(CustomDashboard.objects.values_list('id', flat=True))
    views_before = set(SavedView.objects.values_list('id', flat=True))
print('employees', n_all, 'in branch', B1, n_b1)

g_hr = group('QA12 HR viewer', ['view_emp_master', 'view_employee_leave_request', 'view_brnch_mstr', 'view_dept_master'])
g_lv = group('QA12 Leave clerk', ['view_employee_leave_request'])
u1, c1 = user('qa12.hr.branch', [g_hr], [B1])      # HR viewer of one branch
u2, c2 = user('qa12.leave.clerk', [g_lv])          # leave requests only, every branch
u3, c3 = user('qa12.hr.nodob', [g_hr])             # HR viewer, every branch, date of birth hidden (Field access)

try:
    # ------------------------------------------------------------------ 1. build: columns, grouping, sort (as the administrator)
    emp_def = {'name': 'QA12 Employees', 'model': 'EmpManagement.emp_master', 'section': 'QA12',
               'columns': [{'field': 'emp_code'}, {'field': 'emp_first_name'}, {'field': 'emp_branch_id'}, {'field': 'emp_date_of_birth'},
                           {'field': 'emp_dept_id__dept_name'}],
               'sort': 'emp_code', 'shared': 'groups', 'groups': [g_hr.id]}
    r = ca.post(f'/insights/api/reports/{q}', emp_def, format='json')
    check('build a custom report (columns, sort, shared with a role)', r.status_code == 201, r.status_code)
    rep = r.json()
    key = rep['key']
    r = ca.get(f'/dashboard/api/reports/{key}/{q}')
    b = r.json()
    codes = [x['f_emp_code'] for x in b['rows']]
    check('run in the report centre: every employee', r.status_code == 200 and b['count'] == n_all, f"{b.get('count')} / {n_all}")
    check('sorted by the chosen field', codes == sorted(codes), codes[:5])
    with schema_context(S):
        upd = CustomReport.objects.get(pk=rep['id']).updated_at
    ca.get(f'/dashboard/api/reports/{key}/{q}')
    with schema_context(S):
        check('opening a custom report saves nothing', CustomReport.objects.get(pk=rep['id']).updated_at == upd)

    grp = dict(emp_def, name='QA12 Employees by branch', group_by='emp_branch_id', aggregates=[{'fn': 'count'}], sort='', shared='all')
    r = ca.post(f'/insights/api/reports/{q}', grp, format='json')
    gkey = r.json()['key']
    b = ca.get(f'/dashboard/api/reports/{gkey}/{q}').json()
    with schema_context(S):
        from OrganisationManager.models import brnch_mstr
        names = {str(x): x.pk for x in brnch_mstr.objects.all()}
    got = {row['group']: row['count'] for row in b['rows']}
    want = {str(next((n for n, i in names.items() if i == k), '(empty)')) if k else '(empty)': v for k, v in by_branch.items()}
    check('grouping with a count: equal to the employees of each branch', got == want, f'{got} / {want}')
    check('grouping total = every employee', b['totals'].get('count') == n_all, b['totals'])
    pdf = ca.post(f'/dashboard/api/reports/{gkey}/pdf/{q}', {}, format='json')
    if pdf.status_code == 200 and pdf.get('Content-Type', '').startswith('application/pdf'):
        from pypdf import PdfReader
        txt = ''.join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
        check('export (PDF): the captions and the total of the screen', 'Number' in txt and f'{n_all}' in txt, txt[:200].replace('\n', ' '))
    else:
        check('export (PDF)', False, pdf.status_code)

    # ------------------------------------------------------------------ 2. shared by role: rows of the viewer's branches only
    lst = c1.get(f'/dashboard/api/reports/{q}').json()
    lkeys = {x['key'] for x in (lst.get('reports') if isinstance(lst, dict) else lst)}
    check('shared with the role: listed for its member', key in lkeys)
    r = c1.get(f'/dashboard/api/reports/{key}/{q}')
    b1 = r.json()
    br = {x['f_emp_branch_id'] for x in b1.get('rows', [])}
    check('a member of one branch sees that branch only', r.status_code == 200 and b1['count'] == n_b1 and len(br) <= 1, f"{b1.get('count')} / {n_b1} {br}")
    r = c2.get(f'/dashboard/api/reports/{key}/{q}')
    check('not shared with the role / no right on employees: refused', r.status_code in (403, 400), r.status_code)
    lst = c2.get(f'/dashboard/api/reports/{q}').json()
    check('… and not listed', key not in {x['key'] for x in (lst.get('reports') if isinstance(lst, dict) else lst)})
    r = ca.post(f'/insights/api/reports/{q}', dict(emp_def, id=rep['id'], shared='me'), format='json')
    check('unshared ("only me"): its member can no longer run it', c1.get(f'/dashboard/api/reports/{key}/{q}').status_code in (400, 403))
    ca.post(f'/insights/api/reports/{q}', dict(emp_def, id=rep['id']), format='json')
    r = c1.post(f'/insights/api/reports/{q}', dict(emp_def, id=rep['id'], name='Hijack'), format='json')
    check('only its maker (or an administrator) changes a shared report', r.status_code == 403, r.status_code)

    # ------------------------------------------------------------------ 3. Settings › Field access: date of birth hidden from u3
    with schema_context(S):
        o, _ = CompanyOption.objects.get_or_create(key='field_access', defaults={'value': {}})
        val = dict(o.value or {})
        val['rules'] = list(val.get('rules') or []) + [{'id': 'qa12', 'model': 'EmpManagement.emp_master', 'field': 'emp_date_of_birth',
                                                        'mode': 'hide', 'users': [u3.pk], 'groups': [], 'active': True}]
        o.value = val
        o.save()
        from AccessControl import fieldaccess
        fieldaccess.forget()
    flds = [f['key'] for f in c3.get(f'/insights/api/fields/{q}&model=EmpManagement.emp_master').json()]
    check('a field hidden from the person is not offered in the builder', 'emp_date_of_birth' not in flds and 'emp_code' in flds)
    r = c3.post(f'/insights/api/reports/{q}', dict(emp_def, name='QA12 mine', shared='me'), format='json')
    check('… and a report with it is refused', r.status_code == 400, r.json().get('detail'))
    r = c3.post(f'/insights/api/reports/preview/{q}', dict(emp_def, columns=[{'field': 'emp_code'}], filters=[{'field': 'emp_date_of_birth', 'op': 'date_before', 'value': '1990-01-01'}]), format='json')
    check('… also as a filter (its values cannot be guessed)', r.status_code == 400, r.status_code)
    b3 = c3.get(f'/dashboard/api/reports/{key}/{q}').json()
    check('a shared report run by that person: the hidden column is left out', b3.get('count') == n_all and
          all('f_emp_date_of_birth' not in x for x in b3.get('rows', [])) and all(cc['key'] != 'f_emp_date_of_birth' for cc in b3.get('columns', [])),
          [cc['key'] for cc in b3.get('columns', [])])
    b1 = c1.get(f'/dashboard/api/reports/{key}/{q}').json()
    check('… while another member still sees it', any(cc['key'] == 'f_emp_date_of_birth' for cc in b1.get('columns', [])))

    # ------------------------------------------------------------------ 4. a linked record type the person may not view
    flds = [f['key'] for f in c2.get(f'/insights/api/fields/{q}&model=calendars.employee_leave_request').json()]
    check('fields of a linked record type the person may not view are not offered', not any(k.startswith('employee__') for k in flds) and 'start_date' in flds,
          [k for k in flds if k.startswith('employee__')][:5])
    lv_def = {'name': 'QA12 Leave', 'model': 'calendars.employee_leave_request', 'columns': [{'field': 'start_date'}, {'field': 'employee'},
              {'field': 'employee__emp_date_of_birth'}, {'field': 'employee__emp_personal_email'}], 'sort': 'start_date', 'shared': 'all'}
    r = c2.post(f'/insights/api/reports/{q}', dict(lv_def, shared='me'), format='json')
    check('… and a report reading them is refused', r.status_code == 400, r.json().get('detail'))
    r = ca.post(f'/insights/api/reports/{q}', lv_def, format='json')
    lkey = r.json()['key']
    with schema_context(S):
        n_lv = employee_leave_request.objects.count()
    b2 = c2.get(f'/dashboard/api/reports/{lkey}/{q}').json()
    check('a shared leave report run by the leave clerk: rows, without the employee details', b2.get('count') == n_lv and
          not any(cc['key'].startswith('f_employee_emp') for cc in b2.get('columns', [])), [cc['key'] for cc in b2.get('columns', [])])

    # ------------------------------------------------------------------ 5. dashboards shared by role
    dd = {'name': 'QA12 dashboard', 'shared': 'groups', 'groups': [g_hr.id],
          'cards': [{'id': 'n1', 'title': 'Employees', 'report': key, 'view': 'number'},
                    {'id': 'b1', 'title': 'By branch', 'report': key, 'view': 'bar', 'group': 'f_emp_branch_id'}]}
    r = ca.post(f'/insights/api/dashboards/{q}', dd, format='json')
    did = r.json()['id']
    check('build a dashboard of custom-report cards, shared with a role', r.status_code == 201, r.status_code)
    v1 = c1.get(f'/insights/api/dashboards/{did}/cards/n1/{q}').json()
    va = ca.get(f'/insights/api/dashboards/{did}/cards/n1/{q}').json()
    check('a card counts what its viewer may see (branch member / administrator)', v1.get('value') == n_b1 and va.get('value') == n_all, f"{v1.get('value')} / {va.get('value')}")
    dr = c1.get(f'/insights/api/dashboards/{did}/cards/b1/rows/{q}&label=*').json()
    check('drill-down of a card: the viewer\'s rows only', dr.get('count') == n_b1, dr.get('count'))
    check('a dashboard not shared with the role is not opened', c2.get(f'/insights/api/dashboards/{did}/{q}').status_code == 404)
    ca.post(f'/insights/api/dashboards/{q}', dict(dd, id=did, shared='all'), format='json')
    v2 = c2.get(f'/insights/api/dashboards/{did}/cards/n1/{q}').json()
    check('shared with everybody: a card of a report the viewer may not run shows no figure', v2.get('value') is None and bool(v2.get('error')), v2)
    r = c1.post(f'/insights/api/dashboards/{q}', dict(dd, id=did, name='Hijack'), format='json')
    check('only its maker (or an administrator) changes a dashboard', r.status_code == 403, r.status_code)

    # ------------------------------------------------------------------ 5b. the built-in dashboards and HR reports by rights
    check('CEO dashboard: refused without its right', c1.get(f'/dashboard/api/ceo/{q}').status_code == 403)
    with schema_context(S):
        other = emp_master.objects.exclude(emp_branch_id=B1).values_list('id', flat=True).first()
    if other:
        check("employee dashboard: another branch's employee (not one's team) refused", c1.get(f'/dashboard/api/employee/{other}/{q}').status_code == 403)
    hb = c1.get(f'/dashboard/api/reports/employees/{q}').json()
    check('HR report (Employees) for a branch member: that branch only', hb.get('count') == n_b1, hb.get('count'))
    hl = c2.get(f'/dashboard/api/reports/employees/{q}')
    check('HR report (Employees) without the right on employees: refused', hl.status_code == 403, hl.status_code)
    ov = c1.get(f'/dashboard/api/overview/{q}&fresh=1').json()
    check('main dashboard opens for a role with a few rights', isinstance(ov.get('cards'), list), list(ov)[:5])

    # ------------------------------------------------------------------ 6. saved views
    r = c1.post(f'/views/api/views/{q}', {'screen': 'qa12-employees', 'name': 'My branch', 'data': {'search': 'a', 'sort': {'col': 'emp_code', 'dir': 1}}}, format='json')
    vid = r.json().get('id')
    check('save a personal view', r.status_code == 201, r.status_code)
    check('a personal view is not seen by others', not c3.get(f'/views/api/views/{q}&screen=qa12-employees').json()['views'])
    r = c1.post(f'/views/api/views/{q}', {'screen': 'qa12-employees', 'name': 'Everybody', 'shared': True}, format='json')
    check('sharing with everyone needs the right to share', r.status_code == 403, r.status_code)
    r = c1.patch(f'/views/api/views/{vid}/{q}', {'share_groups': [g_lv.id]}, format='json')
    check('sharing with a role one is not in is refused', r.status_code == 403, r.status_code)
    r = c1.patch(f'/views/api/views/{vid}/{q}', {'share_groups': [g_hr.id]}, format='json')
    seen = c3.get(f'/views/api/views/{q}&screen=qa12-employees').json()['views']
    check('shared with one\'s own role: seen by its members', r.status_code == 200 and [v['id'] for v in seen] == [vid])
    check('… not by others', not c2.get(f'/views/api/views/{q}&screen=qa12-employees').json()['views'])
    r = c3.patch(f'/views/api/views/{vid}/{q}', {'name': 'Taken'}, format='json')
    check('a view shared with me cannot be changed by me', r.status_code == 403, r.status_code)
    c3.post(f'/views/api/views/default/{q}', {'screen': 'qa12-employees', 'view_id': vid}, format='json')
    with schema_context(S):
        from tenant_users.tenants.models import UserTenantPermissions
        UserTenantPermissions.objects.get(profile=u3).groups.remove(g_hr)
    r = c3.get(f'/views/api/views/{q}&screen=qa12-employees').json()
    with schema_context(S):
        kept = SavedViewDefault.objects.filter(user_id=u3.pk, screen='qa12-employees').exists()
    check('a default view no longer shared is not applied, and opening the list saves (deletes) nothing', r['default_id'] is None and kept, f"{r['default_id']} kept={kept}")
finally:
    with schema_context(S):
        CustomReport.objects.exclude(id__in=reports_before).delete()
        CustomDashboard.objects.exclude(id__in=dash_before).delete()
        SavedViewDefault.objects.filter(screen='qa12-employees').delete()
        SavedView.objects.exclude(id__in=views_before).delete()
        if fa_before is None:
            CompanyOption.objects.filter(key='field_access').delete()
        else:
            CompanyOption.objects.filter(key='field_access').update(value=fa_before)
        from AccessControl import fieldaccess
        fieldaccess.forget()
        from tenant_users.tenants.models import UserTenantPermissions
        from OrganisationManager.models import UserBranchAccess
        for u in made_users:
            UserTenantPermissions.objects.filter(profile=u).delete()
            UserBranchAccess.objects.filter(user=u).delete()
        for g in made_groups:
            g.delete()
    for u in made_users:
        u.tenants.remove(comp)
        with schema_context(S):   # the user's rows in the company (branch access, notices …) go with it
            CustomUser.objects.filter(pk=u.pk).delete()
print(f'{sum(1 for _, ok in R if ok)} / {len(R)} checks passed')
