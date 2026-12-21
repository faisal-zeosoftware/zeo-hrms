"""v1.22.0 – a branch added after the company was set up gets the set-up of the first branch.

Before, only departments, designations, categories and document numbering reached a new branch, so it had no weekend or
holiday calendar, no leave types, no salary components and no leave approval workflow – leave requests of its employees
failed with "Approval workflow not configured for this branch." until someone set it all up by hand.

copy_setup(new_branch) copies from the oldest other branch (or a given one):
- calendars assigned to that branch (weekend, holiday) – the new branch is added to the same assignment;
- company-wide leave types (no branch) – the new branch joins their approval workflows and entitlements;
- leave types of that branch – copied with their entitlements, reset policies, pay rules and approval workflows;
- salary components of that branch – copied (same codes and formulas); salary / pay structures and document types – joined.
Nothing that already exists for the new branch is changed. Safe to run again.
"""
import contextvars
import logging

from django.apps import apps
from django.db import transaction

log = logging.getLogger(__name__)

# v1.62.1 (user request 2 Nov): the branch form chooses where a new branch takes its setup from.
# CHOICE is set around the save by BranchSerializer: None = the first branch (as before), 'none' = copy nothing,
# or a branch id. RESULT holds what was copied, for the answer of the request.
CHOICE = contextvars.ContextVar('zeo_branch_copy_from', default=None)
RESULT = contextvars.ContextVar('zeo_branch_copy_result', default=None)


def for_new_branch(new, user=None):
    """Called by the post_save signal of a new branch: copies from the chosen branch (or the first one)."""
    choice = CHOICE.get()
    if choice == 'none':
        # nothing copied – but every request type still gets its default approval (reporting manager), so the branch's
        # requests do not fail with "Approval workflow not configured" while it is being set up
        try:
            from ZeoAdmin.approval_defaults import ensure as _chains
            _chains([new], user=user)
        except Exception:
            log.exception('approval chains of the new branch')
        RESULT.set({'source': None, 'skipped': True})
        return {}
    Branch = M('OrganisationManager', 'brnch_mstr')
    source = None
    if choice not in (None, ''):
        source = Branch.objects.exclude(pk=new.pk).filter(pk=choice).first()
    if source is None and not Branch.objects.exclude(pk=new.pk).exists():
        return {}
    done = copy_setup(new, source=source, user=user)
    src = source or Branch.objects.exclude(pk=new.pk).order_by('pk').first()
    RESULT.set({'source': src.branch_name if src else None, 'copied': done})
    return done


def M(app, model):
    try:
        return apps.get_model(app, model)
    except LookupError:
        return None


def _clone(obj, **changes):
    """A copy of obj (concrete fields), with changes; many-to-many fields are copied as they are."""
    m2m = {f.name: list(getattr(obj, f.name).all()) for f in obj._meta.many_to_many}
    obj = type(obj).objects.get(pk=obj.pk)
    obj.pk = None
    obj.id = None
    for k, v in changes.items():
        setattr(obj, k, v)
    obj._state.adding = True
    obj.save()
    for k, vals in m2m.items():
        if k == 'branch' or k == 'branches':
            continue
        getattr(obj, k).set(vals)
    return obj


def _join(model, field, source, new, **flt):
    """Add the new branch wherever the source branch is in a many-to-many branch field."""
    if model is None:
        return 0
    n = 0
    for o in model.objects.filter(**{field: source}, **flt).distinct():
        rel = getattr(o, field)
        if not rel.filter(pk=new.pk).exists():
            rel.add(new)
            n += 1
    return n


def copy_setup(new, source=None, user=None):
    Branch = M('OrganisationManager', 'brnch_mstr')
    if source is None:
        source = Branch.objects.exclude(pk=new.pk).order_by('pk').first()
    if source is None:
        return {}
    done = {}
    with transaction.atomic():
        # calendars
        done['weekend'] = _join(M('calendars', 'assign_weekend'), 'branch', source, new, related_to='branch')
        done['holiday'] = _join(M('calendars', 'assign_holiday'), 'branch', source, new, related_to='branch')
        # company-wide leave types: workflows and entitlements that cover the source branch cover the new one too
        WF, Ent, LT = M('calendars', 'LVApprovalWorkflow'), M('calendars', 'leave_entitlement'), M('calendars', 'leave_type')
        done['workflows'] = _join(WF, 'branch', source, new, request_type__branch__isnull=True)
        done['entitlements'] = _join(Ent, 'branches', source, new, leave_type__branch__isnull=True)
        # leave types of the source branch
        Reset, Pay = M('calendars', 'LeaveResetPolicy'), M('calendars', 'LeavePayRule')
        made = 0
        for t in LT.objects.filter(branch=source):
            if LT.objects.filter(branch=new).filter(code=t.code).exists() or LT.objects.filter(branch=new, name=t.name).exists():
                continue
            nt = _clone(t, branch=new)
            made += 1
            for e in Ent.objects.filter(leave_type=t):
                ne = _clone(e, leave_type=nt)
                ne.branches.set([new])
                if Reset is not None:
                    for r in Reset.objects.filter(leave_entitlement=e):
                        _clone(r, leave_type=nt, leave_entitlement=ne)
            if Reset is not None:
                for r in Reset.objects.filter(leave_type=t, leave_entitlement__isnull=True):
                    _clone(r, leave_type=nt)
            if Pay is not None:
                for p in Pay.objects.filter(leave_type=t):
                    _clone(p, leave_type=nt)
            for w in WF.objects.filter(request_type=t):
                nw = _clone(w, request_type=nt)
                nw.branch.set([new])
            if not WF.objects.filter(request_type=nt).exists():   # every leave type needs a workflow
                nw = WF.objects.create(request_type=nt, approval_type=__import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind('Leave'), created_by=user)   # v1.88.0 (#203) "No approval" in a company with no approval by default
                nw.branch.set([new])
        done['leave_types'] = made
        # payroll
        SC = M('PayrollManagement', 'SalaryComponent')
        made = 0
        for c in SC.objects.filter(branch=source):
            if SC.objects.filter(branch=new, code=c.code).exists() or SC.objects.filter(branch=new, name=c.name).exists():
                continue
            extra = {}
            # 1.67.19 (P-BUG-01): the old default Gratuity of the source branch (an addition) is not copied as one – the new branch gets
            # it as type Others, not on the payslip (a provision; gratuity is paid by the final settlement)
            if c.code == 'GTY' and c.formula == 'monthly_gratuity_accrual' and c.component_type == 'addition':
                extra = {'component_type': 'others', 'show_in_payslip': False}
            _clone(c, branch=new, **extra)
            made += 1
        done['salary_components'] = made
        done['salary_structures'] = _join(M('PayrollManagement', 'SalaryStructure'), 'branch', source, new)
        done['pay_structures'] = _join(M('PayrollManagement', 'PayStructure'), 'branch', source, new)
        done['document_types'] = _join(M('EmpManagement', 'document_type'), 'branch', source, new)
        # 1.107.6 (F-31, Gridline MEP test): the approval set-ups of payslips, loans, advances, air tickets, documents, assets,
        # resignations, late in / early out and general requests did not reach a new branch – its payslips were approved with
        # no approver ("Auto Approval (no approval set-up for the branch)") while the source branch had two levels.
        # The new branch joins the source branch's set-up when it has none of its own.
        done['other_approvals'] = 0
        for app, model in (('PayrollManagement', 'PayslipApprovalWorkflow'), ('PayrollManagement', 'LoanApprovalWorkflow'),
                           ('PayrollManagement', 'AdvanceApprovalWorkflow'), ('PayrollManagement', 'AirticketApprovalWorkflow'),
                           ('EmpManagement', 'DocumentApprovalWorkflow'),
                           ('EmpManagement', 'ResignationApprovalWorkflow'), ('OrganisationManager', 'AssetApprovalWorkflow'),
                           ('calendars', 'LatinEarlyApprovalWorkflow')):
            W = M(app, model)
            if W is None or W.objects.filter(branch=new).exists():
                continue
            done['other_approvals'] += _join(W, 'branch', source, new)
        try:   # v1.106.16 (QA 15 ESS): general, document and asset request types – the new branch had none
            from SelfService.request_defaults import join_branch
            done['request_types'] = join_branch(new, source)
        except Exception:   # noqa: BLE001
            log.exception('request types of the new branch')
    try:   # v1.56.1: the approval chains the source branch did not have (reporting manager)
        from ZeoAdmin.approval_defaults import ensure as _chains
        done['approval_chains'] = _chains([new], user=user)
    except Exception:
        log.exception('approval chains of the new branch')
    return done
