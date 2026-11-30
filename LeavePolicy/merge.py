"""v1.87.0 (#201) – one home for every leave setting.

Before 1.87.0 some settings could be made in two or three places:
  below zero          leave type "negative"  · policy line "allow negative"  · leave type rule "at most below zero"
  document            policy line "needs a document"  · leave type rule "document above N days"
  minimum service     policy line "months of service"  · leave type rule "years of service"
  pay slabs           policy line "pay during leave"  · leave type pay rules (Leave types › Leave pay rule)
  entitlement, reset  the old leave entitlements and reset policies (hidden since 1.62) for leave types no policy has
  default policy      "one default policy" was kept by the screen only

`plan()` lists what moves to the policy line (and what HR should check afterwards); `apply()` moves it, once, in one
transaction, and keeps the report (LeaveRuleSettings.merged_at / merge_report). Nothing moves by itself: HR presses
"Move them" on Leave types. Nothing is deleted: the old rows stay, switched off (entitlement accrual / reset off).
"""
from django.apps import apps
from django.db import transaction
from django.utils import timezone

from Translations.i18n import tr

from . import more as MORE
from .models import LeavePolicy, LeavePolicyLine, LeaveRuleSettings, LeaveTypeRule

M = apps.get_model


def _lines_by_type():
    out = {}
    for l in LeavePolicyLine.objects.select_related('policy').order_by('policy_id', 'id'):
        out.setdefault(l.leave_type_id, []).append(l)
    return out


def _slabs_of_type(lt):
    rules = list(lt.pay_rules.all().order_by('sequence', 'id'))
    return [[float(r.days), float(r.pay_percentage)] for r in rules]


def _same_slabs(a, b):
    return [[float(x), float(y)] for x, y in (a or [])] == [[float(x), float(y)] for x, y in (b or [])]


def _ent_line(ent, reset):
    """the policy line fields of an old entitlement (+ its reset policy); (fields, notes for HR)"""
    notes = []
    rate = float(ent.accrual_rate or 0)
    f = {'accrual': 'monthly', 'days_per_year': 0.0}
    if ent.accrual_frequency == 'years':
        f.update(accrual='yearly', days_per_year=rate)
    elif ent.accrual_frequency == 'days':
        f.update(accrual='monthly', days_per_year=round(rate * 365, 2))
        notes.append(tr('{0}: the old entitlement earned {1:g} a day – now {2:g} days a year, earned monthly.', ent.leave_type.name, rate, f['days_per_year']))
    else:
        f.update(days_per_year=round(rate * 12, 2))
    mx = {'years': 12, 'months': 1, 'days': 1 / 30}.get(ent.effective_after_unit or 'months', 1)
    f['min_service_months'] = int(round((ent.min_experience or 0) * mx))
    if ent.effective_after_from == 'date_of_confirmation':
        f['after_probation'] = True
    if not ent.prorate_accrual:
        f['prorate'] = 'none'
    if reset is not None:
        if reset.allow_cf:
            if reset.cf_unit_or_percentage == 'percentage':
                notes.append(tr('{0}: the old reset carried {1}% forward – the policy line carries days; set "Carry forward at most".', ent.leave_type.name, reset.cf_value or 0))
            else:
                v = reset.cf_max_limit if reset.cf_max_limit is not None else reset.cf_value
                f['carry_forward_max'] = float(v) if v is not None else None
            if reset.carry_forward_choice == 'carry_forward_with_expiry' and reset.cf_expires_in_value:
                f['carry_forward_expiry_months'] = int(reset.cf_expires_in_value) * (12 if reset.cf_time_choice == 'years' else 1)
        else:
            f['carry_forward_max'] = 0.0
        if reset.allow_encashment:
            f['encashable'] = True
            if reset.encashment_max_limit is not None:
                f['encash_max_per_year'] = float(reset.encashment_max_limit)
    for k, lbl in (('departments', tr('departments')), ('branches', tr('branches')), ('designations', tr('designations')), ('categories', tr('categories'))):
        names = [str(x) for x in getattr(ent, k).all()]
        if names:
            notes.append(tr('{0}: the old entitlement was only for the {1} {2} – the policy line gives it to every employee of the policy; '
                            'narrow it on Leave types › Who & when or remove the line from the policies that should not have it.', ent.leave_type.name, lbl, ', '.join(names)))
    return f, notes


def plan(do=False, user=None):
    """{'moves': [text], 'check': [text], 'count': n}; with do=True the moves are written."""
    LT = M('calendars', 'leave_type')
    Ent = M('calendars', 'leave_entitlement')
    Reset = M('calendars', 'LeaveResetPolicy')
    moves, check = [], []
    by_type = _lines_by_type()
    rules = {r.leave_type_id: r for r in LeaveTypeRule.objects.all()}
    types = list(LT.objects.select_related('branch').prefetch_related('pay_rules').order_by('name'))
    from .setup_views import copy_of
    active_ids = set(LeavePolicyLine.objects.filter(policy__active=True).values_list('leave_type_id', flat=True))

    # 0. the old entitlements / reset policies
    ents = {}
    for e in Ent.objects.filter(accrual=True).select_related('leave_type').order_by('leave_type_id', 'min_experience', 'id'):
        ents.setdefault(e.leave_type_id, []).append(e)
    resets_on = list(Reset.objects.filter(reset=True))
    targets = list(LeavePolicy.objects.filter(active=True).order_by('id'))
    made_policy = None
    for lt in types:
        es = ents.get(lt.pk) or []
        if not es:
            continue
        if by_type.get(lt.pk) or copy_of(lt.pk, active_ids):
            moves.append(tr('{0}: the old entitlement is switched off – the leave policies already give this leave.', lt.name))
        else:
            e = next((x for x in es if not x.min_experience), es[0])
            rs = Reset.objects.filter(leave_entitlement=e).first() or Reset.objects.filter(leave_type=lt, leave_entitlement__isnull=True).first()
            fields, notes = _ent_line(e, rs)
            check += notes
            if len(es) > 1:
                check.append(tr('{0}: {1} old entitlement rows matched different employees – the first one was moved ({2:g} days a year); '
                                'add the others as "Days by length of service" or as lines of other policies.', lt.name, len(es), fields['days_per_year']))
            pols = targets or ([made_policy] if made_policy else [])
            if not pols:
                moves.append(tr('A default policy "Standard" is made for the leave types of the old entitlements.'))
                if do:
                    made_policy = LeavePolicy.objects.create(name=_free_name('Standard'), code=_free_code('STANDARD'), is_default=True)
                    targets = [made_policy]
                    pols = targets
            for p in (pols or [None]):
                moves.append(tr('{0}: {1:g} days a year ({2}) moved from the old entitlement to the policy {3}.', lt.name, fields['days_per_year'],
                                tr('monthly') if fields['accrual'] == 'monthly' else tr('yearly'), p.name if p else 'Standard'))
                if do and p is not None:
                    LeavePolicyLine.objects.get_or_create(policy=p, leave_type_id=lt.pk, defaults=fields)
        if do:
            Ent.objects.filter(pk__in=[x.pk for x in es]).update(accrual=False)
    for r in resets_on:
        lt_id = r.leave_type_id or (r.leave_entitlement.leave_type_id if r.leave_entitlement_id else None)
        if do:
            Reset.objects.filter(pk=r.pk).update(reset=False)
        if lt_id not in ents:
            moves.append(tr('{0}: the old reset policy is switched off – the leave year end of the policy line applies.',
                            next((t.name for t in types if t.pk == lt_id), '#%s' % lt_id)))
    if do:
        by_type = _lines_by_type()

    # 1–4 settings of the leave type / its rule that belong on the policy line
    for lt in types:
        ls = by_type.get(lt.pk) or []
        r = rules.get(lt.pk)
        if not ls:
            src = copy_of(lt.pk, active_ids)
            if src and (lt.negative or (r and (r.negative_limit is not None or r.document_above_days is not None or r.min_service_years))):
                check.append(tr('{0} is a branch copy: its own "below zero" / document / service settings are kept; the policy lines of the type it copies decide – '
                                'set them there.', lt.name + (' (%s)' % lt.branch if lt.branch_id else '')))
            continue
        if lt.negative:
            moves.append(tr('{0}: "balance may go below zero" moved from the leave type to {1} policy line(s).', lt.name, len(ls)))
            if do:
                for l in ls:
                    if not l.allow_negative:
                        l.allow_negative = True
                        l.save(update_fields=['allow_negative'])
                LT.objects.filter(pk=lt.pk).update(negative=False)
        if r is not None and r.negative_limit is not None:
            moves.append(tr('{0}: "at most {1:g} days below zero" moved to the policy lines.', lt.name, float(r.negative_limit)))
            if do:
                for l in ls:
                    m = dict(MORE.of(l))
                    m.setdefault('negative_limit', float(r.negative_limit))
                    l.more = m
                    l.save(update_fields=['more'])
                r.negative_limit = None
        if r is not None and r.document_above_days is not None:
            moves.append(tr('{0}: "document above {1:g} days" moved to the policy lines.', lt.name, float(r.document_above_days)))
            if do:
                for l in ls:
                    m = dict(MORE.of(l))
                    m.setdefault('document_above_days', float(r.document_above_days))
                    l.more, l.requires_document = m, True
                    l.save(update_fields=['more', 'requires_document'])
                r.document_above_days = None
        if r is not None and r.min_service_years:
            mo = int(round(float(r.min_service_years) * 12))
            moves.append(tr('{0}: "{1:g} years of service" moved to the policy lines ({2} months).', lt.name, float(r.min_service_years), mo))
            for l in ls:
                if l.min_service_months and l.min_service_months != mo:
                    check.append(tr('{0} – {1}: the line asked {2} months of service and the leave type {3} – the longer ({4}) is kept.',
                                    lt.name, l.policy.name, l.min_service_months, mo, max(mo, l.min_service_months)))
                if do and l.min_service_months < mo:
                    l.min_service_months = mo
                    l.save(update_fields=['min_service_months'])
            if do:
                r.min_service_years = None
        if do and r is not None:
            r.save()
        if lt.enable_leave_pay_rule:
            slabs = _slabs_of_type(lt)
            if slabs:
                moves.append(tr('{0}: the pay rules of the leave type ({1}) moved to the policy lines.', lt.name, ', '.join('%g@%g' % (a, b) for a, b in slabs)))
            for l in ls:
                if l.pay_slabs and slabs and not _same_slabs(l.pay_slabs, slabs):
                    check.append(tr('{0} – {1}: the policy line has its own pay slabs – kept (the pay rules of the leave type were not used for it).', lt.name, l.policy.name))
                elif do and slabs and not l.pay_slabs:
                    l.pay_slabs = slabs
                    l.save(update_fields=['pay_slabs'])
            if do:
                LT.objects.filter(pk=lt.pk).update(enable_leave_pay_rule=False)

    # 5. one default policy
    defs = list(LeavePolicy.objects.filter(is_default=True).order_by('id'))
    if len(defs) > 1:
        moves.append(tr('{0} policies were marked default – {1} stays the default, {2} not.', len(defs), defs[0].name, ', '.join(p.name for p in defs[1:])))
        if do:
            LeavePolicy.objects.filter(pk__in=[p.pk for p in defs[1:]]).update(is_default=False)

    out = {'moves': moves, 'check': check, 'count': len(moves)}
    if do:
        s = LeaveRuleSettings.get()
        s.merged_at = timezone.now()
        s.merge_report = {'moves': moves, 'check': check, 'by': getattr(user, 'pk', None)}
        s.save(update_fields=['merged_at', 'merge_report'])
    return out


def _free_name(base):
    n, i = base, 2
    while LeavePolicy.objects.filter(name=n).exists():
        n, i = '%s %d' % (base, i), i + 1
    return n


def _free_code(base):
    n, i = base, 2
    while LeavePolicy.objects.filter(code=n).exists():
        n, i = '%s%d' % (base, i), i + 1
    return n


def status():
    """for the list of Leave types: {'needed', 'count', 'done', 'check'}"""
    p = plan(False)
    s = LeaveRuleSettings.get()
    rep = s.merge_report or {}
    return {'needed': p['count'] > 0, 'count': p['count'], 'done': s.merged_at.strftime('%d/%m/%Y') if s.merged_at else '',
            'check': rep.get('check') or []}


@transaction.atomic
def apply(user=None):
    out = plan(True, user)
    out['moved'] = out['count']
    return out


def no_policy(limit=20):
    """employees in service that no leave policy reaches (no own policy, their category in none, no default policy)"""
    E = M('EmpManagement', 'emp_master')
    from . import engine
    maps = engine._run_maps()
    qs = E.objects.filter(is_active=True)
    names, n = [], 0
    for e in qs.only('id', 'emp_first_name', 'emp_last_name', 'emp_code', 'emp_ctgry_id').order_by('emp_code'):
        p = maps['over'].get(e.pk) or (maps['by_cat'].get(e.emp_ctgry_id_id) if e.emp_ctgry_id_id else None) or maps['default']
        if p is None:
            n += 1
            if len(names) < limit:
                names.append(('%s %s' % (e.emp_first_name or '', e.emp_last_name or '')).strip() + (' (%s)' % e.emp_code if e.emp_code else ''))
    return {'count': n, 'names': names}
