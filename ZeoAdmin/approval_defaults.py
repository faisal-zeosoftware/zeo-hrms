"""v1.56.1 – the standard approval chains: the reporting manager approves.

A request type without an approval workflow for the employee's branch was refused ("Approval workflow is not configured for
this branch") – in a new company every late-in / early-out, advance salary, resignation and air-ticket request failed until
someone set the chains up by hand. ensure() adds, for every branch that has none, a workflow "Reporting manager" with one
level (the employee's reporting manager approves), and the same for every leave type and loan type. Nothing that exists is
changed. Run by setup_zeo and the company creation, for a new branch, by the setup guide (step 10) and by
`python manage.py ensure_approval_chains`.

v1.88.0 (#203) – USER'S RULE: by default every approval is "No approval". A company made from 1.88.0 on has the mode
"no_approval" (CompanyOption approvals_default): every chain ZEO makes – for a new company, a new branch, a new leave / loan /
request / document / asset type, by any loader – is "No approval", and a request type or branch without a chain is approved as made
(never refused, never sent to the reporting manager by itself). Approvals exist only where the user sets them up (Approval levels,
or the setup guide's choice per request type). A company made before keeps its behaviour until HR presses "Make these No approval".
"""
import logging

from django.apps import apps
from django.db import transaction

log = logging.getLogger(__name__)
ROLE = 'Reporting Manager'
# (label, workflow model, level model, related name of the levels, level fields)
SIMPLE = [
    ('Late in / early out', 'calendars.LatinEarlyApprovalWorkflow', 'calendars.LateinEarlyoutApprovalLevel'),
    ('Advance salary', 'PayrollManagement.AdvanceApprovalWorkflow', 'PayrollManagement.AdvanceCommonWorkflow'),
    ('Resignation', 'EmpManagement.ResignationApprovalWorkflow', 'EmpManagement.ResignationApprovalLevel'),
    ('Air ticket', 'PayrollManagement.AirticketApprovalWorkflow', 'PayrollManagement.AirticketWorkflow'),
]
PAYROLL = ('Advance salary', 'Air ticket')   # v1.67.19: made only while Payroll is active


def _on(key):
    """v1.67.19: the chains belong to HR (advance salary and air ticket to Payroll) – none while the app is off."""
    try:
        from ZeoApps.services import is_active
        return is_active(key)
    except Exception:   # noqa: BLE001
        return True


MODE_KEY = 'approvals_default'


def _opt():
    return apps.get_model('ZeoApps', 'CompanyOption')


def no_approval_mode():
    """True: chains ZEO makes and request types without a chain are "No approval" (#203)."""
    try:
        r = _opt().objects.filter(key=MODE_KEY).first()
        return bool(r and (r.value or {}).get('mode') == 'no_approval')
    except Exception:   # noqa: BLE001
        return False


def set_no_approval_mode(user=None):
    from django.utils import timezone
    _opt().objects.update_or_create(key=MODE_KEY, defaults={'value': {'mode': 'no_approval', 'at': timezone.now().isoformat(),
                                                                       'by': getattr(user, 'email', '') or ''}})


CHOICE_KEY = 'approvals_choice'   # v1.106.13 (QA 14): {request kind label: 'no_approval' | 'reporting_manager'} chosen by the user


def chosen_kind(label):
    """v1.106.13 (QA 14 ESS): the kind the user chose for this request kind in the setup guide / Approvals (None: never chosen).
    The choice was applied only to the chains that existed then – General, Document and Asset requests had no types yet, so the
    types made later got "No approval" and a money request (general request with an amount) was approved by nobody."""
    if not label:
        return None
    try:
        r = _opt().objects.filter(key=CHOICE_KEY).first()
        k = ((r.value or {}) if r else {}).get(label)
        return k if k in ('no_approval', 'reporting_manager') else None
    except Exception:   # noqa: BLE001
        return None


def remember_choices(choices, user=None):
    from django.utils import timezone
    keep = {k: v for k, v in (choices or {}).items() if v in ('no_approval', 'reporting_manager')}
    if not keep:
        return
    r = _opt().objects.filter(key=CHOICE_KEY).first()
    val = dict((r.value or {}) if r else {})
    val.update(keep)
    val['_at'] = timezone.now().isoformat()
    val['_by'] = getattr(user, 'email', '') or ''
    _opt().objects.update_or_create(key=CHOICE_KEY, defaults={'value': val})


def new_kind(label=None):
    """the kind of a chain a loader / a new type / a new branch gets: the user's choice for that request kind (v1.106.13), else
    "No approval" in the no-approval mode, else as before"""
    c = chosen_kind(label)
    if c:
        return c
    if no_approval_mode():
        return 'no_approval'
    try:
        from ZeoApps.hrfeatures import on as _feat
        return 'reporting_manager' if _feat('approvals') else 'no_approval'
    except Exception:   # noqa: BLE001
        return 'reporting_manager'


def fallback_kind(label=None):
    """a request whose type / branch has no chain: the user's choice for the request kind (v1.106.13), else approved as made in the
    no-approval mode, else the reporting manager (before 1.88.0)"""
    c = chosen_kind(label)
    if c:
        return c
    return 'no_approval' if no_approval_mode() else 'reporting_manager'


def fill_missing():
    """the no-approval mode: give every type / branch without a chain a "No approval" one (a request is never refused for it); returns
    what was added – used where a request would otherwise be refused ("Approval workflow is not configured")."""
    if not no_approval_mode():
        return []
    try:
        return ensure(kind='no_approval')
    except Exception:   # noqa: BLE001
        log.exception('no-approval chains')
        return []


def _m(label):
    try:
        return apps.get_model(*label.split('.'))
    except LookupError:
        return None


def missing(branches=None):
    """[(label, branch names)] of the request types some branch has no workflow for."""
    B = apps.get_model('OrganisationManager', 'brnch_mstr')
    brs = list(branches) if branches is not None else list(B.objects.all())
    out = []
    for label, wf, lv in SIMPLE:
        W = _m(wf)
        if W is None:
            continue
        covered = set(W.objects.values_list('branch', flat=True))
        miss = [b.branch_name for b in brs if b.pk not in covered]
        if miss:
            out.append((label, miss))
    LT, LW = _m('calendars.leave_type'), _m('calendars.LVApprovalWorkflow')
    if LT is not None:
        have = set(LW.objects.values_list('request_type_id', 'branch'))
        miss = set()
        for t in LT.objects.all():
            for b in brs:
                if (t.branch_id in (None, b.pk)) and (t.pk, b.pk) not in have:
                    miss.add(b.branch_name)
        if miss:
            out.append(('Leave', sorted(miss)))
    # v1.88.0 (#203): loan types and general / document / asset request types without a chain too
    LoT, LoW = _m('PayrollManagement.LoanType'), _m('PayrollManagement.LoanApprovalWorkflow')
    if LoT is not None and LoW is not None and _on('payroll'):
        have = set(LoW.objects.values_list('loan_type_id', flat=True))
        miss = [t.name for t in LoT.objects.all() if t.pk not in have and not getattr(t, 'use_common_workflow', False)]
        if miss:
            out.append(('Loans', miss))
    for label, tmodel, wmodel, fk in TYPED:
        T, Wf = _m(tmodel), _m(wmodel)
        if T is None or Wf is None:
            continue
        have = {t for t, b in Wf.objects.values_list(f'{fk}_id', 'branch')}
        miss = [str(t) for t in T.objects.all() if t.pk not in have and not getattr(t, 'use_common_workflow', False)]
        if miss:
            out.append((label, miss[:10] + (['…'] if len(miss) > 10 else [])))
    return out


@transaction.atomic
def ensure(branches=None, user=None, kind=None, only=None):
    """Adds the chains that are missing (of `kind`, else new_kind()); `only`: the labels of the request types to do. Returns a list of
    what was added (labels)."""
    B = apps.get_model('OrganisationManager', 'brnch_mstr')
    brs = list(branches) if branches is not None else list(B.objects.all())
    if not brs or not _on('hrms'):
        return []
    pay = _on('payroll')
    added = []
    given = kind   # v1.75.1 approval hierarchy off: "No approval"; v1.88.0 (#203) the no-approval mode: always "No approval"
    want = (lambda lbl: only is None or lbl in only)
    for label, wf, lv in SIMPLE:
        if label in PAYROLL and not pay or not want(label):
            continue
        kind = given or new_kind(label)   # v1.106.13 (QA 14): the user's choice for this request kind
        role = ROLE if kind == 'reporting_manager' else 'No approval'
        W, L = _m(wf), _m(lv)
        if W is None or L is None:
            continue
        covered = set(W.objects.values_list('branch', flat=True))
        need = [b for b in brs if b.pk not in covered]
        if not need:
            continue
        w = W.objects.filter(approval_type=kind).order_by('id').first()
        if w is None:
            w = W.objects.create(approval_type=kind)
            fk = next(f.name for f in L._meta.concrete_fields if f.is_relation and f.related_model is W)
            kw = {fk: w, 'level': 1}
            if any(f.name == 'role' for f in L._meta.concrete_fields):
                kw['role'] = role
            L.objects.create(**kw)
        w.branch.add(*need)
        added.append(f'{label}: {", ".join(b.branch_name for b in need)}')
    # leave types: one reporting-manager workflow per type and branch that has none
    LT, LW = _m('calendars.leave_type'), _m('calendars.LVApprovalWorkflow')
    if LT is not None and LW is not None and want('Leave'):
        kind = given or new_kind('Leave')
        have = set(LW.objects.values_list('request_type_id', 'branch'))
        n = 0
        for t in LT.objects.all():
            need = [b for b in brs if t.branch_id in (None, b.pk) and (t.pk, b.pk) not in have]
            if not need:
                continue
            w = LW.objects.filter(request_type=t, approval_type=kind).order_by('id').first() or \
                LW.objects.create(request_type=t, approval_type=kind, created_by=user)
            w.branch.add(*need)
            n += 1
        if n:
            added.append(f'Leave: {n} leave types')
    # loan types: one reporting-manager workflow each
    LoT, LoW, LoL = _m('PayrollManagement.LoanType'), _m('PayrollManagement.LoanApprovalWorkflow'), _m('PayrollManagement.LoanApprovalLevels')
    if LoT is not None and LoW is not None and pay and want('Loans'):
        kind = given or new_kind('Loans')
        role = ROLE if kind == 'reporting_manager' else 'No approval'
        n = 0
        for t in LoT.objects.all():
            if t.use_common_workflow if hasattr(t, 'use_common_workflow') else False:
                continue
            w = LoW.objects.filter(loan_type=t).first()
            if w is None:
                w = LoW.objects.create(loan_type=t, approval_type=kind)
                LoL.objects.create(workflow=w, level=1, role=role)
                n += 1
            missing_b = [b for b in brs if not w.branch.filter(pk=b.pk).exists()]
            if missing_b:
                w.branch.add(*missing_b)
        if n:
            added.append(f'Loans: {n} loan types')
    # v1.67.19 (walkthrough): general requests, document requests and asset requests – one reporting-manager workflow per type
    # and branch, like leave (the button said "every request type that has no chain yet" but left these out)
    for label, tmodel, wmodel, fk in TYPED:
        T, Wf = _m(tmodel), _m(wmodel)
        if T is None or Wf is None or not want(label):
            continue
        kind = given or new_kind(label)
        have = set(Wf.objects.values_list(f'{fk}_id', 'branch'))
        # a workflow of the type without branches is used for every branch (the request falls back to it) – kept as it is
        every = {t for t, b in have if b is None}
        n = 0
        for t in T.objects.all():
            if getattr(t, 'use_common_workflow', False) or t.pk in every:
                continue
            bf = next((f for f in T._meta.get_fields() if f.name == 'branch'), None)
            if bf is not None and bf.many_to_many:
                only = set(t.branch.values_list('pk', flat=True))   # none ticked = every branch
            else:
                only = {t.branch_id} if getattr(t, 'branch_id', None) else set()
            need = [b for b in brs if (not only or b.pk in only) and (t.pk, b.pk) not in have]
            if not need:
                continue
            w = Wf.objects.filter(**{fk: t, 'approval_type': kind}).order_by('id').first()
            if w is None:
                kw = {fk: t, 'approval_type': kind}
                if any(f.name == 'created_by' for f in Wf._meta.concrete_fields) and user is not None and getattr(user, 'pk', None):
                    kw['created_by'] = user
                w = Wf.objects.create(**kw)
            w.branch.add(*need)
            n += 1
        if n:
            added.append(f'{label}: {n} types')
    return added


# (label, type model, workflow model, foreign key of the workflow to the type)
TYPED = [
    ('General requests', 'EmpManagement.RequestType', 'EmpManagement.ApprovalWorkflow', 'request_type'),
    ('Document requests', 'EmpManagement.DocRequestType', 'EmpManagement.DocumentApprovalWorkflow', 'request_type'),
    ('Asset requests', 'OrganisationManager.AssetType', 'OrganisationManager.AssetApprovalWorkflow', 'asset_type'),
]


# ------------------------------------------------------------------ v1.88.0 (#203) the chain of each request type, chosen by the user
# (label, workflow model, label of ensure())
CHOICES = [
    ('Leave', 'calendars.LVApprovalWorkflow', 'Leave'),
    ('Late in / early out', 'calendars.LatinEarlyApprovalWorkflow', 'Late in / early out'),
    ('Loans', 'PayrollManagement.LoanApprovalWorkflow', 'Loans'),
    ('Advance salary', 'PayrollManagement.AdvanceApprovalWorkflow', 'Advance salary'),
    ('Air ticket', 'PayrollManagement.AirticketApprovalWorkflow', 'Air ticket'),
    ('General requests', 'EmpManagement.ApprovalWorkflow', 'General requests'),
    ('Document requests', 'EmpManagement.DocumentApprovalWorkflow', 'Document requests'),
    ('Resignation', 'EmpManagement.ResignationApprovalWorkflow', 'Resignation'),
    ('Asset requests', 'OrganisationManager.AssetApprovalWorkflow', 'Asset requests'),
]
# v1.107.10 (QA 1 by hand, B1079-06): expense reports were missing from the choice – a company that chose "Reporting manager" for
# every request still had its expense claims approved by nobody (the default expense policy is "No approval", #203). Expense
# reports have no chain table: the choice sets the approval roles of the expense policies (["none"] / ["reporting_manager"]).
EXPENSE = ('Expense reports', 'ExpenseManagement.ExpensePolicy', None)


def all_choices():
    """the request kinds of setup guide › Approvals: the chains (CHOICES) and expense reports"""
    return CHOICES + [EXPENSE]


def _expense_kind(roles):
    roles = list(roles or [])
    if roles == ['none']:
        return 'no_approval'
    if roles == ['reporting_manager']:
        return 'reporting_manager'
    return 'multi_approval' if roles else ('no_approval' if no_approval_mode() else 'multi_approval')


KIND_LABEL = {'no_approval': 'No approval', 'reporting_manager': 'Reporting manager', 'multi_approval': 'Approval levels'}


def current(label):
    """{kind: number of chains} of one request type"""
    wf = next((w for l, w, _ in all_choices() if l == label), None)
    W = _m(wf) if wf else None
    if W is None:
        return {}
    out = {}
    if label == EXPENSE[0]:   # v1.107.10 the expense policies
        for roles in W.objects.filter(active=True).values_list('approval_roles', flat=True):
            k = _expense_kind(roles)
            out[k] = out.get(k, 0) + 1
        return out
    for k in W.objects.values_list('approval_type', flat=True):
        out[k] = out.get(k, 0) + 1
    return out


def summary():
    """v1.107.10 (QA 1 by hand, B1079-02): ['Leave: Reporting manager', 'Late in / early out: No approval', …] – what each request kind
    really is now (setup_zeo printed "Approval chains (reporting manager): Late in …, Resignation …" for chains made "No approval")"""
    out = []
    for label, _wf, _e in all_choices():
        cur = current(label)
        if cur:
            out.append(f'{label}: ' + ', '.join(KIND_LABEL.get(k, k) + (f' ({n})' if n > 1 else '') for k, n in sorted(cur.items())))
    return out


def plan_choices(choices):
    """[(label, now text, new text)] of the request types whose choice changes something; choices {label: kind | 'keep'}"""
    from Translations.i18n import tr
    rows = []
    for label, wf, _ in all_choices():
        k = (choices or {}).get(label)
        if k not in ('no_approval', 'reporting_manager'):
            continue
        cur = current(label)
        now = ', '.join(f'{tr(KIND_LABEL.get(a, a))} ({n})' for a, n in sorted(cur.items())) or tr('No chain (as made)' if no_approval_mode() else 'No chain')
        if set(cur) == {k}:
            continue
        rows.append((label, now, tr(KIND_LABEL[k])))
    return rows


@transaction.atomic
def apply_choices(choices, user=None):
    """every chain of the chosen request types becomes the chosen kind; branches / types without one get it too"""
    done = []
    remember_choices(choices, user)   # v1.106.13 (QA 14): types and branches made later get the chosen kind too
    for label, wf, ens in all_choices():
        k = (choices or {}).get(label)
        if k not in ('no_approval', 'reporting_manager'):
            continue
        W = _m(wf)
        if W is None:
            continue
        n = 0
        if label == EXPENSE[0]:   # v1.107.10 (B1079-06) the expense policies: no approval / the reporting manager
            want = ['none'] if k == 'no_approval' else ['reporting_manager']
            for pol in W.objects.all():
                if list(pol.approval_roles or []) != want:
                    pol.approval_roles = want
                    pol.save(update_fields=['approval_roles', 'updated_at'])
                    n += 1
            done.append(f'{label}: {n} expense polic{"y" if n == 1 else "ies"} changed')
            continue
        for w in W.objects.exclude(approval_type=k):
            w.approval_type = k
            w.save(update_fields=['approval_type'])
            n += 1
            if k == 'reporting_manager':   # the single automatic level of a chain ZEO made: the reporting manager
                for rel in w._meta.related_objects:
                    if rel.one_to_many and any(f.name == 'role' for f in rel.related_model._meta.concrete_fields):
                        rel.related_model.objects.filter(**{rel.field.name: w}, role='No approval').update(role=ROLE)
        added = ensure(user=user, kind=k, only=[ens])
        done.append(f'{label}: {n} chain(s) changed' + (f'; {", ".join(added)}' if added else ''))
    return done


# ------------------------------------------------------------------ v1.88.0 (#203) the approval switches of the other apps
def approval_on():
    """the default of an "… needs approval" switch: off in a company with no approval by default, on before (callable model default)"""
    return not no_approval_mode()


# (model, field) – singletons (settings) and records that carry their own approval switch; new companies start with them off
APP_SWITCHES = [
    ('ZeoCRM.CRMSettings', 'enquiry_approval'), ('ZeoAssets.AssetSettings', 'audit_approval'),
    ('ZeoProjects.ProjectsSettings', 'approval_not_covered'), ('ZeoProjects.DevRequest', 'needs_customer_approval'),
    ('ZeoPeople.BenefitPlan', 'needs_approval'), ('ZeoHSE.PermitType', 'requires_contractor_approval'),
    ('ZeoPurchase.PurchaseSettings', 'request_approval'), ('ZeoInventory.InvSettings', 'requisition_approval'),
]


def new_company():
    """company creation: no approval by default – the mode, the "No approval" chains and every app switch off"""
    set_no_approval_mode()
    for label, field in APP_SWITCHES:
        M_ = _m(label)
        if M_ is None or not any(f.name == field for f in M_._meta.concrete_fields):
            continue
        try:
            M_.objects.filter(**{field: True}).update(**{field: False})
        except Exception:   # noqa: BLE001
            log.exception('approval switch %s.%s', label, field)
    EP = _m('ExpenseManagement.ExpensePolicy')
    if EP is not None:
        try:
            EP.objects.filter(is_default=True).update(approval_roles=['none'])
        except Exception:   # noqa: BLE001
            log.exception('expense policy')
    try:   # every chain made from the template is "No approval"
        for _, wf, _e in CHOICES:
            W = _m(wf)
            if W is not None:
                W.objects.exclude(approval_type='no_approval').update(approval_type='no_approval')
    except Exception:   # noqa: BLE001
        log.exception('no approval chains')
    try:   # v1.107.2 (QA, agreed 06 Dec 2026): the money and time-off requests go to the reporting manager (no manager: branch HR →
        # company HR → administrator); every other request stays "No approval". One click in the setup guide's step 10 turns them off.
        from ZeoApps.hrfeatures import save as _feat_save
        _feat_save({'approvals': True})   # the hierarchy is on (step 10 shows the chains); the other chains stay "No approval"
        apply_choices({k: 'reporting_manager' for k in MANAGER_DEFAULT})
    except Exception:   # noqa: BLE001
        log.exception('manager approval by default')
    return True


# v1.107.2: the request kinds a new company has approved by the reporting manager (the rest start as "No approval", #203)
# v1.107.10 (B1079-06): expense reports too – an expense claim is money paid to the employee
MANAGER_DEFAULT = ('Leave', 'Loans', 'Advance salary', 'Air ticket', 'Expense reports')


@transaction.atomic
def make_no_approval(user=None):
    """an existing company: the request types refused or sent to the reporting manager for want of a chain get "No approval" and the
    company follows the rule from now on (new types / branches "No approval"); chains set up are not changed"""
    before = missing()
    set_no_approval_mode(user)
    added = ensure(user=user, kind='no_approval')
    return before, added
