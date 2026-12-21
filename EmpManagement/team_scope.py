"""1.107.14 (O-1): the employee list for approvers without the "view employees" right.

Line managers usually hold only a read-only HR role, so /employee/api/emplist/ was refused (403) and the
Employee filter on Leave, Loan, Advance and other approval screens stayed empty. They now get a list that
holds only their own team: themselves, their direct reports, and the employees whose requests they approve
(or approved, or were delegated). Nobody else's records are shown.
"""
from django.apps import apps
from django.db.models import Q


def _emp_model():
    return apps.get_model('EmpManagement', 'emp_master')


def _employee_paths(model, emp):
    """Field paths from an approval model to an employee id: 'employee_id' or '<fk>__employee_id'."""
    paths = []
    for f in model._meta.get_fields():
        if not getattr(f, 'many_to_one', False) or getattr(f, 'related_model', None) is None:
            continue
        if f.name == 'employee' and f.related_model is emp:
            paths.append('employee_id')
    if paths:
        return paths
    for f in model._meta.get_fields():
        if not getattr(f, 'many_to_one', False) or getattr(f, 'related_model', None) is None:
            continue
        try:
            sub = f.related_model._meta.get_field('employee')
        except Exception:
            continue
        if getattr(sub, 'related_model', None) is emp:
            paths.append(f'{f.name}__employee_id')
    return paths


def team_employee_ids(user):
    emp = _emp_model()
    user_model = user.__class__
    own = list(emp.objects.filter(users=user).values_list('id', flat=True))
    ids = set(own)
    ids.update(emp.objects.filter(Q(emp_reporting_manager=user) | Q(emp_reports_to__in=own)).values_list('id', flat=True))
    for model in apps.get_models():
        try:
            fa = model._meta.get_field('approver')
        except Exception:
            continue
        if getattr(fa, 'related_model', None) is not user_model:
            continue
        who = Q(approver=user)
        try:
            model._meta.get_field('deligate_to'); who |= Q(deligate_to=user)
        except Exception:
            pass
        for path in _employee_paths(model, emp):
            try:
                ids.update(x for x in model.objects.filter(who).values_list(path, flat=True) if x)
            except Exception:
                continue
    return ids


def has_full_employee_view(user):
    """True when EmployeePermission would allow the list (superuser, ESS, or a group with view_emp_master)."""
    if user.is_superuser or getattr(user, 'is_ess', False):
        return True
    try:
        from tenant_users.permissions.models import UserTenantPermissions
        p = UserTenantPermissions.objects.get(profile=user)
    except Exception:
        return False
    if p.is_superuser:
        return True
    return any(g.permissions.filter(codename='view_emp_master').exists() for g in p.groups.all())
