"""v1.105.0 – demo records for the HR screens that are not list viewsets: Shift planner (roster periods, availability, open shifts,
shift change requests, on-call duties), Self-service (letter templates, letter requests, profile change requests, grievances) and HR
actions (transfers, warnings).

Each screen is posted to its own API as the company administrator, with the employees, branches, departments, designations, shifts
and dates of the company, then taken through its actions (submit → approve → publish …): most all the way, some left waiting, a few
rejected. A screen that refuses a record says why; the reason is kept in the result.
"""
import datetime
import logging
import random

from .demo_screens import _text_for

log = logging.getLogger(__name__)

# path, model, actions in order (path of an action: <path><pk>/<action>/), extra values
TARGETS = [
    ('/shift-planner/api/shift-master/', 'calendars.Shift', [], {'@rows': [
        {'name': 'Morning', 'code': 'M', 'start_time': '07:00', 'end_time': '15:00', 'colour': '#1f7a4d'},
        {'name': 'General', 'code': 'G', 'start_time': '09:00', 'end_time': '18:00', 'colour': '#1f4e9a'},
        {'name': 'Evening', 'code': 'E', 'start_time': '15:00', 'end_time': '23:00', 'colour': '#b38b2d'},
        {'name': 'Night', 'code': 'N', 'start_time': '23:00', 'end_time': '07:00', 'colour': '#5b3a8e', 'night_shift': True}]}),
    ('/shift-planner/api/periods/', 'ShiftPlanner.RosterPeriod', ['generate', 'submit', 'approve', 'publish'], {'generate': True}),
    ('/shift-planner/api/availability/', 'ShiftPlanner.Availability', [], {}),
    ('/shift-planner/api/open-shifts/', 'ShiftPlanner.OpenShift', [], {'slots': 2, '@future': ('date',), '@also': {'shift': 'shift_id'}}),
    ('/shift-planner/api/requests/', 'ShiftPlanner.ShiftRequest', ['approve'], {'kind': 'change', '@future': ('date', 'swap_date'),
                                                                                 '@also': {'shift': 'to_shift_id', 'to_shift': 'to_shift_id'}}),
    ('/shift-planner/api/on-call/', 'ShiftPlanner.OnCallDuty', ['approve'], {'start_time': '18:00', 'end_time': '23:00', 'hours': 5}),
    ('/self-service/api/letter-templates/', 'SelfService.LetterTemplate', [], {'language': 'en', 'is_active': True,
                                                                             'body': 'This is to certify that {{employee_name}} is employed with {{company_name}} as {{designation}} since {{joining_date}}.'}),
    ('/self-service/api/complaints/mine/', 'SelfService.Grievance', [], {'confidential': False, 'anonymous': False, '@as_emp': True}),
    ('/hr-actions/api/warnings/', 'HRActions.EmployeeWarning', [], {}),
    ('/hr-actions/api/transfers/', 'HRActions.EmployeeTransfer', ['approve'], {}),
]
ID_OF = {'employee_id': ('EmpManagement', 'emp_master'), 'swap_employee_id': ('EmpManagement', 'emp_master'),
         'branch_id': ('OrganisationManager', 'brnch_mstr'), 'to_branch_id': ('OrganisationManager', 'brnch_mstr'),
         'department_id': ('OrganisationManager', 'dept_master'), 'to_department_id': ('OrganisationManager', 'dept_master'),
         'to_designation_id': ('OrganisationManager', 'desgntn_master'), 'to_category_id': ('OrganisationManager', 'ctgry_master'),
         'shift_id': ('calendars', 'Shift'), 'from_shift_id': ('calendars', 'Shift'), 'to_shift_id': ('calendars', 'Shift'),
         'default_shift_id': ('calendars', 'Shift'), 'swap_shift_id': ('calendars', 'Shift')}
SKIP = {'id', 'number', 'status', 'created_at', 'updated_at', 'created_by_id', 'submitted_by_id', 'submitted_at', 'approved_by_id', 'approved_at',
        'published_by_id', 'published_at', 'decided_by_id', 'decided_at', 'decision_note', 'peer_decided_at', 'token_hash', 'assigned_user_ids',
        'escalated', 'escalation_level', 'escalated_at', 'outcome', 'acknowledged_at', 'resolved_at', 'closed_at', 'feedback_rating', 'feedback_text',
        'result', 'done_at', 'from_branch_id', 'from_department_id', 'from_designation_id', 'from_category_id', 'from_manager_id', 'approver_id',
        'issued_by_id', 'issued_by_name', 'acknowledged_on', 'user_id', 'version', 'updated_by_id', 'sla_days', 'due_date'}


def _ids(app, model):
    from django.apps import apps
    try:
        return list(apps.get_model(app, model).objects.order_by('pk').values_list('pk', flat=True)[:80])
    except Exception:   # noqa: BLE001
        return []


def _body(model, extra, rnd, i, start, end):
    from django.db import models as M
    b = {}
    d0 = start + datetime.timedelta(days=(i * 4) % max(1, (end - start).days))
    for f in model._meta.fields:
        n = f.name if not isinstance(f, M.ForeignKey) else f.attname
        if n in SKIP or f.primary_key or n in extra:
            continue
        if n in ID_OF:
            ids = _ids(*ID_OF[n])
            if ids:
                b[n] = rnd.choice(ids)
                b[n[:-3]] = b[n]
            continue
        if isinstance(f, M.ForeignKey):
            continue
        if f.choices:
            ch = [k for k, _ in f.choices if k not in ('', None)]
            if ch:
                b[n] = rnd.choice(ch)
            continue
        if isinstance(f, M.BooleanField):
            continue
        if isinstance(f, M.DateField):
            if 'to' in n or 'end' in n or 'until' in n:
                b[n] = (d0 + datetime.timedelta(days=13)).isoformat()
            else:
                b[n] = d0.isoformat()
            continue
        if isinstance(f, M.TimeField):
            b[n] = '09:00'
            continue
        if isinstance(f, (M.IntegerField, M.DecimalField, M.PositiveIntegerField)):
            if n == 'weekday':
                b[n] = i % 7
            elif n.endswith('_id'):
                continue
            else:
                b[n] = 1 + i % 5
            continue
        if isinstance(f, (M.CharField, M.TextField)):
            if f.blank and rnd.random() < .3:
                continue
            b[n] = _text_for(n, str(f.verbose_name), getattr(f, 'max_length', None) or 200, rnd, i, model._meta.verbose_name_plural)
    for k, v in extra.items():
        if not k.startswith('@'):
            b[k] = v
    for n in extra.get('@future', ()):   # screens that take today or later only (open shifts, shift changes)
        b[n] = (datetime.date.today() + datetime.timedelta(days=1 + i % 12)).isoformat()
    for k, src in (extra.get('@also') or {}).items():
        if src in b:
            b[k] = b[src]
    return b


def fill(schema, n=10, start=None, end=None, seed=9):
    from django.apps import apps
    from django.contrib.auth import get_user_model
    from django_tenants.utils import schema_context
    from rest_framework.test import APIClient
    from .demo_drf import _call
    logging.getLogger('django.request').setLevel(logging.ERROR)
    rnd = random.Random(seed)
    today = datetime.date.today()
    start = start or today.replace(day=1) - datetime.timedelta(days=31)
    end = end or today
    stats = {'created': 0, 'flow': 0, 'by_screen': {}}
    with schema_context(schema):
        U = get_user_model()
        admin = U.objects.filter(username=f'{schema}_admin').first() or U.objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
        client = APIClient(HTTP_HOST='localhost')
        client.force_authenticate(admin)
        for path, label, acts, extra in TARGETS:
            try:
                model = apps.get_model(label)
            except LookupError:
                continue
            have = model.objects.count()
            rec = stats['by_screen'].setdefault(path, {'module': label.split('.')[0], 'screen': model._meta.verbose_name_plural.title(),
                                                       'before': have, 'created': 0, 'flow': 0, 'why': ''})
            fails = 0
            rows = extra.get('@rows')
            for k in range(len(rows) if rows else max(0, n - have)):
                i = have + k + 1
                if rows:
                    if model.objects.filter(name=rows[k]['name']).exists():
                        continue
                    body = dict(rows[k])
                else:
                    body = _body(model, extra, rnd, i, start, end)
                cl = client
                if extra.get('@as_emp'):   # an employee's own request (grievance): as that employee
                    from EmpManagement.models import emp_master
                    with_login = emp_master.objects.filter(users__isnull=False).order_by('pk')
                    if not with_login.exists():   # v1.106.6 sample data has no employee logins: an employee's own request is left out
                        rec['why'] = rec['why'] or 'no employee with a login'
                        break
                    e = with_login[i % with_login.count()]
                    cl = APIClient(HTTP_HOST='localhost')
                    cl.force_authenticate(e.users)
                st, res = _call(cl, schema, 'post', path, dict(body), model, rec['screen'])
                if st == 400 and isinstance(res, dict) and isinstance(res.get('plan'), dict) and res['plan'].get('preview_token'):
                    body['preview_token'] = res['plan']['preview_token']   # the compulsory preview, then the change
                    st, res = _call(cl, schema, 'post', path, dict(body), model, rec['screen'])
                pk = None
                if st < 300 and isinstance(res, dict):
                    pk = res.get('id') or (res.get('period') or res.get('request') or res.get('record') or {}).get('id') if isinstance(res, dict) else None
                    if pk is None:
                        x = model.objects.order_by('-pk').first()
                        pk = x.pk if x is not None and model.objects.count() > have + rec['created'] else None
                if not pk:
                    fails += 1
                    rec['why'] = f'{st}: {str(res)[:200]}'
                    if fails >= 3 and rec['created'] == 0:
                        break
                    continue
                rec['created'] += 1
                stats['created'] += 1
                stop = len(acts) if i % 10 < 6 else (i % 10 - 6)
                done = 0
                for a in acts[:stop]:
                    data = {'note': 'OK', 'status': 'investigating', 'user_ids': [admin.pk]} if a in ('status', 'assign') else {'note': 'OK'}
                    st2, _ = _call(client, schema, 'post', f'{path}{pk}/{a}/', data, model, rec['screen'])
                    if st2 < 300:
                        done += 1
                if i % 10 == 9 and acts:
                    _call(client, schema, 'post', f'{path}{pk}/reject/', {'note': 'Not possible on that date.'}, model, rec['screen'])
                if done:
                    rec['flow'] += 1
                    stats['flow'] += 1
    return stats


def from_row(row):
    from django.db import connection
    st = fill(connection.schema_name, int(row.get('n') or 10))
    return {'preventive_jobs': 1, 'created': st['created'], 'flow': st['flow']}
