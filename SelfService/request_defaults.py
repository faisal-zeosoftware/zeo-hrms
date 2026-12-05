"""v1.106.10 (ESS check, open point 247.4): the standard types of a company that has none, so My requests › General request,
Document or letter and Asset are not empty in a new company (as the loan types, v1.67.16). Made the first time HR or an employee
reads the list in a company with no type at all; each type gets the same approval chain as one HR adds (the reporting manager
approves, or "No approval" in a company that chose no approval by default – ZeoAdmin.approval_defaults.new_kind)."""
from django.apps import apps
from django.db import transaction

GENERAL_TYPES = [
    ('Reimbursement', 'Money spent for the company, paid back to the employee'),
    ('Work from home', 'Working from home on given days'),
    ('Other request', 'Anything not listed'),
]
DOCUMENT_TYPES = [
    ('Passport release', 'The passport kept by HR, released for travel or renewal'),
    ('Labour contract copy', 'A copy of the employment contract'),
    ('Visa / Emirates ID copy', 'A copy of the residence visa or ID card'),
]
ASSET_TYPES = [
    ('Laptop', 'Company laptop'),
    ('Mobile phone', 'Company mobile phone'),
    ('SIM card', 'Company SIM card'),
    ('Access card', 'Office access card'),
    ('Tools and equipment', 'Tools and equipment for the job'),
]


def _m(a, n):
    try:
        return apps.get_model(a, n)
    except LookupError:
        return None


def _kind(label=None):
    return __import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind(label)   # v1.106.13: the choice for the kind


def _branches():
    B = _m('OrganisationManager', 'brnch_mstr')
    return list(B.objects.all()) if B is not None else []


def _owner(user):
    if getattr(user, 'pk', None):
        return user
    U = _m('UserManagement', 'CustomUser')
    return U.objects.filter(is_superuser=True).order_by('pk').first() if U is not None else None


# v1.106.16 (QA 15 ESS): request types belong to the branches that existed when they were made (the setup guide makes them at its
# Approvals step). A branch added later had no general, document or asset request type – its employees could not make those requests.
_KINDS = (('EmpManagement', 'RequestType', 'EmpManagement', 'ApprovalWorkflow', 'request_type'),
          ('EmpManagement', 'DocRequestType', 'EmpManagement', 'DocumentApprovalWorkflow', 'request_type'),
          ('OrganisationManager', 'AssetType', 'OrganisationManager', 'AssetApprovalWorkflow', 'asset_type'))


def join_branch(new, source=None, kinds=_KINDS):
    """The branch `new` gets the request types of `source` (default: the first branch that has some) and their approval chains."""
    n = 0
    for ta, tm, wa, wm, fk in kinds:
        T, W = _m(ta, tm), _m(wa, wm)
        if T is None or T.objects.filter(branch=new).exists():
            continue
        src = source
        if src is None or not T.objects.filter(branch=src).exists():
            B = _m('OrganisationManager', 'brnch_mstr')
            src = next((b for b in B.objects.exclude(pk=new.pk).order_by('pk') if T.objects.filter(branch=b).exists()), None) if B else None
        if src is None:
            continue
        with transaction.atomic():
            for t in T.objects.filter(branch=src).distinct():
                t.branch.add(new)
                n += 1
                if W is not None:
                    for w in W.objects.filter(**{fk: t}, branch=src).distinct():
                        w.branch.add(new)
    return n


def _cover_branches():
    """Every branch without a request type of a kind joins those of the first branch (repairs companies with a branch added later)."""
    try:
        for b in _branches():
            join_branch(b)
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('request types of a later branch')


def ensure_general_types(user=None):
    T, W, L = _m('EmpManagement', 'RequestType'), _m('EmpManagement', 'ApprovalWorkflow'), _m('EmpManagement', 'ApprovalLevel')
    if T is not None and T.objects.exists():
        _cover_branches()
    if T is None or T.objects.exists():
        return []
    owner = _owner(user)
    if owner is None:
        return []
    made, brs = [], _branches()
    with transaction.atomic():
        for name, what in GENERAL_TYPES:
            t = T.objects.create(name=name, description=what, created_by=owner)
            t.branch.set(brs)
            if not W.objects.filter(request_type=t).exists():
                w = W.objects.create(request_type=t, approval_type=_kind('General requests'))
                w.branch.set(brs)
                L.objects.create(workflow=w, level=1, role='Auto Level', approver=None)
            made.append(name)
    return made


def ensure_document_types(user=None):
    T, W, L = _m('EmpManagement', 'DocRequestType'), _m('EmpManagement', 'DocumentApprovalWorkflow'), _m('EmpManagement', 'DocumentApprovalLevel')
    if T is not None and T.objects.exists():
        _cover_branches()
    if T is None or T.objects.exists():
        return []
    made, brs = [], _branches()
    with transaction.atomic():
        for name, what in DOCUMENT_TYPES:
            t = T.objects.create(type_name=name, description=what)
            t.branch.set(brs)
            if not W.objects.filter(request_type=t).exists():
                w = W.objects.create(request_type=t, approval_type=_kind('Document requests'))
                w.branch.set(brs)
                L.objects.create(workflow=w, level=1, role='Auto Level', approver=None)
            made.append(name)
    return made


def ensure_asset_types(user=None):
    T, W = _m('OrganisationManager', 'AssetType'), _m('OrganisationManager', 'AssetApprovalWorkflow')
    if T is not None and T.objects.exists():
        _cover_branches()
    if T is None or T.objects.exists():
        return []
    made, brs = [], _branches()
    with transaction.atomic():
        for name, what in ASSET_TYPES:
            t = T.objects.create(name=name, description=what)   # the signal makes its chain (OrganisationManager.signals)
            t.branch.set(brs)
            for w in W.objects.filter(asset_type=t):
                w.branch.set(brs)
            made.append(name)
    return made
