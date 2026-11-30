"""v1.11.0 – employee transfer and rejoining settlement APIs."""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from datetime import date

from django.apps import apps
from django.utils.dateparse import parse_date
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import rejoin as rj_svc
from . import transfer as tr_svc
from .models import EmployeeTransfer, RejoinSettlement
from Translations.i18n import tr as _tr  # v1.15.0 language packs: messages in the user's language
from django.db.models import Q  # v1.22.0 branch rights
from AccessControl.access import allowed_branches, emp_ids_in_branches, branch_allows  # v1.22.0 branch rights

M = apps.get_model
TRANSFER = ('run_employee_transfer', 'add_employeetransfer', 'change_emp_master')
REJOIN = ('change_employeerejoining', 'add_employeerejoining', 'change_employee_leave_request')


def _can(request, codes):
    from Chatter.views import has_code
    return has_code(request, *codes)


def _branches_ok(request, *ids):
    from AccessControl.access import ctx
    c = ctx(request)
    if c.admin or c.branches is None:
        return True
    return all(i in c.branches for i in ids if i)


def _person(e):
    if e is None:
        return ''
    n = ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)
    return f'{n} ({e.emp_code})' if n else e.emp_code


def _names():
    g = lambda m, f: dict(M(*m.split('.')).objects.values_list('id', f))
    return {'b': g('OrganisationManager.brnch_mstr', 'branch_name'), 'd': g('OrganisationManager.dept_master', 'dept_name'),
            'g': g('OrganisationManager.desgntn_master', 'desgntn_job_title'), 'c': g('OrganisationManager.ctgry_master', 'ctgry_title'),
            'u': _UserNames()}   # v1.62.0 people: managers by name (was the login name)


class _UserNames(dict):
    """v1.62.0 people: user id -> "Name (code)", looked up on first use."""
    def get(self, k, default=None):
        if k in (None, ''):
            return default
        if k not in self:
            from .names import user_name
            self[k] = user_name(k) or default
        return dict.get(self, k, default)


def _build(data, user):
    t = EmployeeTransfer(employee_id=int(data.get('employee') or 0), effective_date=parse_date(str(data.get('effective_date') or '')) or _zt_today(),
                         to_branch_id=data.get('to_branch') or None, to_department_id=data.get('to_department') or None,
                         to_designation_id=data.get('to_designation') or None, to_category_id=data.get('to_category') or None,
                         to_manager_id=data.get('to_manager') or None, salary_changes={k: v for k, v in (data.get('salary_changes') or {}).items() if v not in ('', None)},
                         reason=(data.get('reason') or '')[:255], created_by_id=getattr(user, 'pk', None))
    try:  # v1.12.0: optional to_location / to_division / to_section / to_cost_center / to_grade / to_job_position / to_employment_type
        if apps.is_installed('OrgStructure'):
            from OrgStructure.hooks import transfer_options
            t.options = {**(t.options or {}), **transfer_options(data)}
    except Exception:
        pass
    # v1.73.7 the salary template switch: the new template and whether the amounts of matching items are kept
    if data.get('template'):
        try:
            t.options = {**(t.options or {}), 'template': int(data.get('template')),
                         'keep_amounts': str(data.get('keep_amounts', True)).lower() not in ('0', 'false')}
        except (TypeError, ValueError):
            pass
    # v1.80.0 (#210) the answers to the recalculation questions
    for k, ok in (('leave_mode', ('keep', 'prorate', 'recalc')), ('salary_past', ('arrears', 'none'))):
        if data.get(k) in ok:
            t.options = {**(t.options or {}), k: data.get(k)}
    return t


class TransfersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _can(request, TRANSFER + ('view_employeetransfer',)):
            return Response({'detail': _tr('You may not see transfers.')}, status=403)
        n = _names()
        E = M('EmpManagement', 'emp_master')
        emps = {e.pk: e for e in E.objects.filter(pk__in=EmployeeTransfer.objects.values('employee_id'))}
        rows = []
        transfers = EmployeeTransfer.objects.all()
        mine = allowed_branches(request)   # v1.22.0 branch rights: transfers of the user's employees / from or to their branches
        if mine is not None:
            transfers = transfers.filter(Q(employee_id__in=emp_ids_in_branches(mine)) | Q(from_branch_id__in=mine) | Q(to_branch_id__in=mine))
        for t in transfers[:500]:
            rows.append({'id': t.id, 'number': t.number, 'employee_id': t.employee_id, 'employee': _person(emps.get(t.employee_id)), 'effective_date': t.effective_date,
                         'from_branch': n['b'].get(t.from_branch_id, ''), 'to_branch': n['b'].get(t.to_branch_id, ''),
                         'from_department': n['d'].get(t.from_department_id, ''), 'to_department': n['d'].get(t.to_department_id, ''),
                         'to_designation': n['g'].get(t.to_designation_id, ''), 'to_category': n['c'].get(t.to_category_id, ''),
                         'to_manager': n['u'].get(t.to_manager_id, ''), 'status': t.get_status_display(), 'reason': t.reason,
                         'done': (t.result or {}).get('done', []), 'done_at': t.done_at, 'org': (t.options or {}).get('org') or {}})
        return Response(rows)

    def post(self, request):
        """Create a transfer: carried out now when the date has come, else scheduled.
        v1.45.0: {request: true} (a move on the org chart) only asks HR – status 'requested', HR approves or rejects it."""
        if request.data.get('request'):
            return _request_transfer(request)
        if not _can(request, TRANSFER):
            return Response({'detail': _tr('You may not transfer employees.')}, status=403)
        t = _build(request.data, request.user)
        emp = M('EmpManagement', 'emp_master').objects.filter(pk=t.employee_id).first()
        if emp is None:
            return Response({'detail': _tr('Choose the employee.')}, status=400)
        if not _branches_ok(request, emp.emp_branch_id_id, t.to_branch_id):
            return Response({'detail': _tr('You may only transfer between branches you have access to.')}, status=403)
        p = tr_svc.plan(t)
        if p['blockers']:
            return Response({'detail': ' '.join(p['blockers']), 'plan': p}, status=400)
        if p.get('preview_token') and str(request.data.get('preview_token') or '') != p['preview_token']:   # v1.80.0 (#210) compulsory preview
            return Response({'detail': _tr('Preview the change first and check the current and new figures – the change has not been saved.'),
                             'plan': p, 'code': 'preview_needed'}, status=400)
        t.from_branch_id, t.from_department_id = emp.emp_branch_id_id, emp.emp_dept_id_id
        t.save()
        if t.effective_date <= _zt_today():
            try:
                done = tr_svc.apply(t, request.user)
            except ValueError as e:
                return Response({'detail': str(e)}, status=400)
            return Response({'id': t.pk, 'status': 'done', 'done': done})
        return Response({'id': t.pk, 'status': 'scheduled', 'plan': p})


class TransferPreviewView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _can(request, TRANSFER):
            return Response({'detail': _tr('You may not transfer employees.')}, status=403)
        return Response(tr_svc.plan(_build(request.data, request.user)))


class ChangeLockView(APIView):
    """v1.80.0 (#210): whether branch / department / designation / category of the employee are changed only with the change wizard"""
    permission_classes = [IsAuthenticated]

    def get(self, request, emp_id):
        from .figures import has_calculations, LOCKED_FIELDS
        emp = M('EmpManagement', 'emp_master').objects.filter(pk=emp_id).first()
        if emp is None:
            return Response({'detail': _tr('Employee not found.')}, status=404)
        locked = has_calculations(emp)
        return Response({'locked': locked, 'fields': list(LOCKED_FIELDS) if locked else [],
                         'message': _tr('Branch, department, designation and category change with the change wizard: it shows the current and new salary and leave figures and asks how to recalculate them.') if locked else ''})


class TransferActionView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, action):
        if not _can(request, TRANSFER):
            return Response({'detail': _tr('You may not transfer employees.')}, status=403)
        t = EmployeeTransfer.objects.filter(pk=pk).first()
        if t is None:
            return Response({'detail': _tr('Transfer not found.')}, status=404)
        # v1.22.0 branch rights: the employee's current branch and the target branch must be the user's (as when creating)
        emp = M('EmpManagement', 'emp_master').objects.filter(pk=t.employee_id).first()
        if not _branches_ok(request, emp.emp_branch_id_id if emp else None, t.from_branch_id, t.to_branch_id):
            return Response({'detail': _tr('You may only transfer between branches you have access to.')}, status=403)
        if t.status == 'requested':   # v1.45.0
            return _decide_request(request, t, emp, action)
        if t.status != 'scheduled':
            return Response({'detail': _tr('This transfer is {0}.', t.get_status_display().lower())}, status=400)
        if action == 'cancel':
            t.status = 'cancelled'
            t.save(update_fields=['status'])
            return Response({'status': 'cancelled'})
        try:
            return Response({'status': 'done', 'done': tr_svc.apply(t, request.user)})
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)


# ------------------------------------------------------------------ v1.45.0 transfer requests (org chart: drag an employee under another manager)
def _emp_user_ids(emp):
    return {x for x in (getattr(emp, 'emp_reporting_manager_id', None), getattr(emp, 'users_id', None)) if x}


def _request_transfer(request):
    E = M('EmpManagement', 'emp_master')
    d = request.data
    emp = E.objects.filter(pk=d.get('employee')).first()
    if emp is None:
        return Response({'detail': _tr('Choose the employee.')}, status=400)
    new_mgr_emp = E.objects.filter(pk=d.get('to_manager_employee')).first() if d.get('to_manager_employee') else None
    to_user = d.get('to_manager') or (new_mgr_emp.users_id if new_mgr_emp else None)
    if not to_user:
        return Response({'detail': _tr('{0} has no user login, so cannot be a reporting manager.', str(new_mgr_emp) if new_mgr_emp else '')}, status=400)
    if new_mgr_emp is not None and new_mgr_emp.pk == emp.pk:
        return Response({'detail': _tr('An employee cannot report to himself.')}, status=400)
    me = request.user.pk
    allowed = _can(request, TRANSFER) or me in {emp.emp_reporting_manager_id, int(to_user)} or \
        M('EmpManagement', 'emp_master').objects.filter(users_id=me, pk=getattr(emp, 'emp_reports_to_id', None)).exists()
    if not allowed:
        return Response({'detail': _tr('Only the managers concerned or HR can ask for this move.')}, status=403)
    if EmployeeTransfer.objects.filter(employee_id=emp.pk, status='requested').exists():
        return Response({'detail': _tr('A transfer request for {0} is already waiting for HR.', str(emp))}, status=400)
    t = _build({**{k: d.get(k) for k in d}, 'to_manager': to_user}, request.user)
    t.employee_id = emp.pk
    t.from_branch_id, t.from_department_id, t.from_manager_id = emp.emp_branch_id_id, emp.emp_dept_id_id, emp.emp_reporting_manager_id
    t.status = 'requested'
    t.reason = (d.get('reason') or 'Moved on the org chart')[:255]
    t.save()
    # HR is told in the inbox and the bell
    try:
        from Chatter.models import InboxItem
        from Chatter.collab import _bell
        from Chatter.views import uname
        from UserManagement.models import CustomUser
        from django.db import connection
        from django.db.models import Q as _Q
        from tenant_users.tenants.models import UserTenantPermissions
        from ZeoCloud.companyadmin import admin_q as _aq   # v1.67.7 (admin) administrators of THIS company (was the shared flag)
        ids = set(UserTenantPermissions.objects.filter(_aq() | _Q(groups__permissions__codename__in=TRANSFER))
                  .filter(profile__tenants__schema_name=connection.schema_name).values_list('profile_id', flat=True))   # v1.67.6 (setup) this company's HR only
        hr = CustomUser.objects.filter(pk__in=ids, is_active=True)
        who = uname(request.user)
        title = f'Transfer request: {emp} to report to {uname(CustomUser.objects.filter(pk=to_user).first())}'
        page = '/main-sidebar/sub-sidebar/employee-transfer'
        for u in hr:
            InboxItem.objects.create(user=u, kind='transfer', model='HRActions.employeetransfer', object_id=str(t.pk), record_label=str(emp),
                                     page=page, title=title[:255], body=f'Asked by {who}. {t.reason}', from_name=who)
            _bell(u, title, f'Asked by {who}. {t.reason}', page, 'HRActions.employeetransfer', t.pk)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('transfer request notification')
    return Response({'id': t.pk, 'status': 'requested'}, status=201)


def _decide_request(request, t, emp, action):
    if action in ('reject', 'cancel'):
        t.status = 'rejected' if action == 'reject' else 'cancelled'
        t.result = {**(t.result or {}), 'decided_by': request.user.pk, 'note': str(request.data.get('note') or '')[:255]}
        t.save(update_fields=['status', 'result'])
        return Response({'status': t.status})
    if action not in ('approve', 'apply'):
        return Response({'detail': _tr('Approve or reject the request.')}, status=400)
    p = tr_svc.plan(t)
    if p['blockers']:
        return Response({'detail': ' '.join(p['blockers']), 'plan': p}, status=400)
    if t.effective_date <= _zt_today():
        t.status = 'scheduled'
        t.save(update_fields=['status'])
        try:
            return Response({'status': 'done', 'done': tr_svc.apply(t, request.user)})
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)
    t.status = 'scheduled'
    t.save(update_fields=['status'])
    return Response({'status': 'scheduled', 'plan': p})


# ------------------------------------------------------------------ v1.45.0 warnings (employee timeline)
WARN = ('change_emp_master', 'add_employeewarning', 'run_employee_transfer')


def _warn_json(w):
    return {'id': w.id, 'employee_id': w.employee_id, 'date': w.date, 'level': w.level, 'level_label': w.get_level_display(), 'subject': w.subject,
            'details': w.details, 'status': w.status, 'acknowledged_on': w.acknowledged_on, 'issued_by': w.issued_by_name, 'created_at': w.created_at}


class WarningsView(APIView):
    """GET ?employee=<id>; POST {employee, date, level, subject, details}."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _can(request, WARN + ('view_employeewarning',)):
            return Response({'detail': _tr('You may not see warnings.')}, status=403)
        from .models import EmployeeWarning
        qs = EmployeeWarning.objects.all()
        if str(request.query_params.get('employee') or '').isdigit():
            qs = qs.filter(employee_id=int(request.query_params['employee']))
        mine = allowed_branches(request)
        if mine is not None:
            qs = qs.filter(employee_id__in=emp_ids_in_branches(mine))
        return Response([_warn_json(w) for w in qs[:500]])

    def post(self, request):
        if not _can(request, WARN):
            return Response({'detail': _tr('You may not give warnings.')}, status=403)
        from .models import EmployeeWarning
        from Chatter.views import uname
        d = request.data
        emp = M('EmpManagement', 'emp_master').objects.filter(pk=d.get('employee')).first()
        if emp is None:
            return Response({'detail': _tr('Choose the employee.')}, status=400)
        if not _branches_ok(request, emp.emp_branch_id_id):
            return Response({'detail': _tr('This employee is not in your branches.')}, status=403)
        subject = str(d.get('subject') or '').strip()
        if not subject:
            return Response({'detail': _tr('Write the subject.'), 'subject': ['required']}, status=400)
        w = EmployeeWarning.objects.create(employee_id=emp.pk, date=parse_date(str(d.get('date') or '')) or _zt_today(),
                                           level=d.get('level') if d.get('level') in dict(EmployeeWarning.LEVELS) else 'written',
                                           subject=subject[:150], details=str(d.get('details') or ''), issued_by_id=request.user.pk,
                                           issued_by_name=uname(request.user)[:150])
        return Response(_warn_json(w), status=201)


class WarningActionView(APIView):
    """POST warnings/<pk>/<withdraw|acknowledge>/"""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, action):
        if not _can(request, WARN):
            return Response({'detail': _tr('You may not change warnings.')}, status=403)
        from .models import EmployeeWarning
        w = EmployeeWarning.objects.filter(pk=pk).first()
        if w is None:
            return Response({'detail': _tr('Warning not found.')}, status=404)
        if action == 'withdraw':
            w.status = 'withdrawn'
        elif action == 'acknowledge':
            w.acknowledged_on = _zt_today()
        else:
            return Response({'detail': _tr('Unknown action.')}, status=400)
        w.save()
        return Response(_warn_json(w))


# ------------------------------------------------------------------ rejoining
class RejoinsView(APIView):
    """GET ?state=open|settled|all – returns from leave with the gap; POST {leave_request, rejoin_date} – record a return."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _can(request, REJOIN + ('view_employeerejoining',)):
            return Response({'detail': _tr('You may not see rejoinings.')}, status=403)
        from AccessControl.access import ctx
        c = ctx(request)
        RJ = M('calendars', 'EmployeeRejoining')
        qs = RJ.objects.select_related('employee', 'leave_request', 'leave_request__leave_type').order_by('-rejoining_date')
        if not c.admin and c.branches is not None:
            qs = qs.filter(employee__emp_branch_id__in=c.branches)
        settled = {s.rejoining_id: s for s in RejoinSettlement.objects.all()}
        state = request.query_params.get('state', 'open')
        rows = []
        for r in qs[:500]:
            s = settled.get(r.pk)
            if state == 'open' and s or state == 'settled' and not s:
                continue
            g = rj_svc.gap(r)
            rows.append({'id': r.pk, 'employee': _person(r.employee), 'employee_id': r.employee_id, 'leave': r.leave_request.document_number,
                         'leave_request_id': r.leave_request_id, 'leave_type': r.leave_request.leave_type.name, 'start': r.leave_request.start_date,
                         'end': r.leave_request.end_date, 'rejoin_date': r.rejoining_date, 'kind': g['kind'], 'days': g['days'],
                         'settled': bool(s), 'treatment': s.get_treatment_display() if s else '', 'unpaid': s.unpaid_days if s else None,
                         'from_leave': s.days_from_leave if s else None, 'absent': s.absent_days if s else None, 'excused': s.excused_days if s else None, 'returned': s.returned_days if s else None})
        return Response(rows)

    def post(self, request):
        if not _can(request, REJOIN):
            return Response({'detail': _tr('You may not record rejoinings.')}, status=403)
        LR = M('calendars', 'employee_leave_request')
        req = LR.objects.filter(pk=request.data.get('leave_request'), status='approved').select_related('employee').first()
        back = parse_date(str(request.data.get('rejoin_date') or ''))
        if req is None or back is None:
            return Response({'detail': _tr('Choose an approved leave and the date the employee is back.')}, status=400)
        if not branch_allows(request, employee_id=req.employee_id):   # v1.22.0 branch rights
            return Response({'detail': _tr('You can only work with your branches.')}, status=403)
        if back <= req.start_date:
            return Response({'detail': _tr('The return date must be after the leave started.')}, status=400)
        RJ = M('calendars', 'EmployeeRejoining')
        r = RJ.objects.filter(leave_request=req).first()
        if r and RejoinSettlement.objects.filter(rejoining_id=r.pk).exists():
            return Response({'detail': _tr('This return is already settled.')}, status=400)
        if r:
            RJ.objects.filter(pk=r.pk).update(rejoining_date=back)
        else:
            r = RJ.objects.create(employee=req.employee, leave_request=req, rejoining_date=back, created_by=request.user)
        r.refresh_from_db()
        g = rj_svc.gap(r)
        return Response({'id': r.pk, 'kind': g['kind'], 'days': g['days']})


class RejoinSettleView(APIView):
    """POST /<id>/preview|settle {treatment, leave_type, note}"""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, action):
        if not _can(request, REJOIN):
            return Response({'detail': _tr('You may not settle rejoinings.')}, status=403)
        r = M('calendars', 'EmployeeRejoining').objects.select_related('employee', 'leave_request', 'leave_request__leave_type').filter(pk=pk).first()
        if r is None or not branch_allows(request, employee_id=r.employee_id):   # v1.22.0 branch rights
            return Response({'detail': _tr('Rejoining not found.')}, status=404)
        tr, lt = request.data.get('treatment') or 'unpaid', request.data.get('leave_type') or None
        if action == 'preview':
            return Response(rj_svc.plan(r, tr, lt))
        try:
            s, p = rj_svc.settle(r, tr, lt, user=request.user, note=request.data.get('note') or '')
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)
        except Exception as e:
            from django.core.exceptions import ValidationError
            if isinstance(e, ValidationError):
                return Response({'detail': ' '.join(e.messages)}, status=400)
            raise
        return Response({'ok': True, 'lines': p['lines'], 'requests': s.request_ids})
