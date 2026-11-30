"""ZEO Job Costing v1.100.0 – retention: the retention limit (a % of the contract value, on the job and the subcontract), the retention release schedule
(stages such as 50 % at completion and 50 % at the end of the defects period, released by hand or by themselves on their date), the VAT
treatment of retention (phase2.ret_vat) with the company's own tax codes, and a warning when retention taxed on release has been held 12 months after
completion (Bahrain NBR VAT Real Estate Guide 3.12.2: a VAT due date at the latest 12 months after completion of a continuous supply – check the
rule of your country with your tax adviser). Every part is a feature or setting, off until switched on."""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from zeo.appkit.engine import Act, AppError, Reg, add_months, today

from . import phase2 as P2
from . import phase3 as P3
from . import phase6 as P6
from . import reports as RP
from . import services as S
from .app import ACC, ALL, JOB_EXTRA, MGR, R, app, money, run, tbl
from .models import JobCostSettings, JobProfile, RetentionEntry, RetentionStage, Subcontract

D0 = Decimal(0)
dec, r2, must = S.dec, S.r2, S.must
on = S.features_on


# ====================================================================== retention limit
def job_cap(job, claim, retention):
    """the retention of a claim within the job's limit: the limit % of the contract value less the retention already held on its invoiced claims"""
    pct = dec(getattr(job, 'retention_cap_pct', 0))
    if not pct or not on('retention_limit'):
        return retention
    cap = r2(dec(job.revised_value) * pct / 100)
    held = dec(RetentionEntry.objects.filter(job=job, side='customer', kind='held').exclude(source=claim.number or '-').aggregate(s=Sum('amount'))['s'])
    return max(D0, min(dec(retention), cap - held))


def sub_cap(sc, cert, retention):
    pct = dec(getattr(sc, 'retention_cap_pct', 0))
    if not pct or not on('retention_limit'):
        return retention
    cap = r2(dec(sc.revised_value) * pct / 100)
    held = dec(RetentionEntry.objects.filter(job=sc.job, side='subcontractor', partner_id=sc.supplier_id, kind='held').exclude(source=cert.number or '-')
               .aggregate(s=Sum('amount'))['s'])
    return max(D0, min(dec(retention), cap - held))


P2.RET_CAP_FN[0] = job_cap
P3.SUB_RET_CAP_FN[0] = sub_cap


# ====================================================================== release schedule
def make_stages(job, completion_pct=None):
    """the job's release schedule: at completion (the job's end date) and at the end of the defects period (the retention release date)"""
    must(not job.ret_stages.filter(status='released').exists(), 'A stage is already released – change the stages instead.')
    pct = dec(completion_pct) if completion_pct not in (None, '') else dec(JobCostSettings.get().stage_completion_pct)
    must(D0 <= pct <= 100, 'The % at completion is from 0 to 100.')
    job.ret_stages.all().delete()
    out = []
    if pct:
        out.append(RetentionStage.objects.create(job=job, sequence=1, name='Practical completion', pct=pct, due_date=job.end_date))
    if pct < 100:
        out.append(RetentionStage.objects.create(job=job, sequence=2, name='End of the defects period', pct=100 - pct, due_date=P6.release_date(job)))
    return out


def stage_amount(st):
    """the retention released by a stage: its % of all the retention held on the job; the last stage releases what is left"""
    held, rel, left = P2.retention_balance(st.job)
    later = st.job.ret_stages.filter(status='planned').exclude(pk=st.pk).filter(sequence__gte=st.sequence).exists()
    return left if not later else min(left, r2(held * dec(st.pct) / 100))


@transaction.atomic
def release_stage(st, user=None):
    must(st.status == 'planned', 'This stage is already released.')
    amt = stage_amount(st)
    must(amt > 0, 'No retention is held on the job.')
    e = P2.release_retention(st.job, amt, user, st.name[:40])
    st.status, st.amount, st.document = 'released', e.amount, e.document
    st.save(update_fields=['status', 'amount', 'document'])
    return st


def release_due():
    """nightly (setting: release by themselves): the stages whose date has come; a stage that cannot be released (open defects …) is noted, not forced"""
    if not JobCostSettings.get().auto_release_stages or not on('retention_stages'):
        return 0
    n = 0
    for st in RetentionStage.objects.filter(status='planned', due_date__lte=today()).select_related('job').order_by('job', 'sequence'):
        try:
            release_stage(st)
            n += 1
        except Exception as ex:   # noqa: BLE001
            RetentionStage.objects.filter(pk=st.pk).update(note=f'Not released on {today():%d/%m/%Y}: {ex}'[:200])
    return n


S.DAILY_EXTRA.append(lambda: release_due())


def a_stages(o, request, f):
    sts = run(lambda: make_stages(o, f.n('completion_pct')))
    return {'message': 'Release schedule: ' + '; '.join(f'{s.name} {s.pct} %' + (f' on {s.due_date:%d/%m/%Y}' if s.due_date else '') for s in sts) + '.'}


app.regs['job'].actions.append(Act('ret_stages', 'Retention release schedule', a_stages,
                                   lambda o, r: dec(o.retention_pct) > 0 and o.status != 'closed' and app.any(r, *MGR),
                                   fields=(('completion_pct', '% released at completion (the rest after the defects period)', 'decimal', False),),
                                   shown=lambda r: on('retention_stages')))


def a_release_stage(o, request, f):
    st = run(lambda: release_stage(o, request.user))
    return {'message': f'{st.amount:,.2f} released' + (f' – invoice {st.document}.' if st.document else '.')}


def stage_check(o, request, old):
    if dec(o.pct) <= 0 or dec(o.pct) > 100:
        raise AppError('The % is from more than 0 to 100.', 'pct')
    if o.status == 'planned':
        tot = dec(RetentionStage.objects.filter(job_id=o.job_id).exclude(pk=o.pk).aggregate(s=Sum('pct'))['s']) + dec(o.pct)
        if tot > 100:
            raise AppError(f'The stages of the job add up to {tot} % – at most 100 %.', 'pct')


R(Reg('retstage', RetentionStage, 'Retention stage', 'Retention release schedule', 'Billing', cols=('job', 'sequence', 'name', 'pct', 'due_date', 'status', 'amount', 'document'),
      form=('job', 'sequence', 'name', 'pct', 'due_date', 'note'), manage=ACC + MGR, view=ALL, create=MGR, child_of='job', search=('name', 'job__number'),
      filters=('status', 'job'), title='name', deletable=True, files=False, check=stage_check, edit_when=lambda o: o.status == 'planned',
      actions=[Act('release', 'Release this stage', a_release_stage, lambda o, r: o.status == 'planned' and app.any(r, *ACC, *MGR), style='primary',
                   confirm='An invoice in Accounting for this stage of the retention (with VAT when the job taxes retention on release).')],
      help='The stages of the retention release – e.g. 50 % at practical completion and 50 % at the end of the defects period; the last stage releases '
           'what is left.'))


# ====================================================================== VAT on retention: 12 months after completion
def vat_due_by(job):
    """retention taxed on release: the latest VAT due date (12 months after completion) – None for the full-value treatment"""
    return add_months(job.end_date, 12) if job.end_date and P2.ret_vat(job) == 'release' else None


def vat_warnings(jobs, days=60):
    out = []
    lim = today() + timedelta(days=days)
    for j in jobs:
        d = vat_due_by(j)
        if d and d <= lim:
            left = P2.retention_balance(j)[2]
            if left > 0:
                out.append((j, d, left))
    return out


# ====================================================================== the job, the dashboard and the report
def job_extra_p7(o, request):
    out = {'tables': []}
    if on('retention_stages') and o.ret_stages.exists():
        out['tables'].append(tbl('Retention release schedule', [('name', 'Stage', 'text'), ('pct', '%', 'number'), ('due', 'Release on', 'text'),
                                                                ('status', 'Status', 'text'), ('amount', 'Released', 'number'), ('doc', 'Invoice', 'text')],
                                 [{'name': s.name, 'pct': s.pct, 'due': s.due_date.strftime('%d/%m/%Y') if s.due_date else '', 'status': s.get_status_display(),
                                   'amount': s.amount, 'doc': s.document} for s in o.ret_stages.all()]))
    if dec(o.retention_pct):
        d = vat_due_by(o)
        out['tables'].append(tbl('VAT on retention', [('k', '', 'text'), ('v', '', 'text')],
                                 [{'k': 'Treatment', 'v': 'When released' if P2.ret_vat(o) == 'release' else 'Full value at each claim'}]
                                 + ([{'k': 'VAT due at the latest (12 months after completion)', 'v': d.strftime('%d/%m/%Y')}] if d else [])
                                 + ([{'k': 'Retention limit', 'v': f'{o.retention_cap_pct} % of the contract value'}] if dec(o.retention_cap_pct) and on('retention_limit') else [])))
    return out


JOB_EXTRA.append(job_extra_p7)

_dash6 = app.dashboard


def dashboard7(request):
    d = _dash6(request)
    try:
        jobs = list(JobProfile.objects.exclude(status='closed').filter(retention_pct__gt=0))
        if on('retention_stages'):
            due = RetentionStage.objects.filter(status='planned', due_date__lte=today() + timedelta(days=30), job__in=jobs).select_related('job')[:10]
            d['lists'].append({'title': 'Retention stages due', 'kind': 'retstage',
                               'rows': [{'id': s.pk, 'title': f'{s.job.number} {s.name}', 'sub': f'on {s.due_date:%d/%m/%Y}' if s.due_date else '',
                                         'badge': f'{s.pct} %'} for s in due]})
        w = vat_warnings(jobs)
        if w:
            d['lists'].append({'title': 'VAT on retention due (12 months after completion)', 'kind': 'job',
                               'rows': [{'id': j.pk, 'title': f'{j.number} {j.title}', 'sub': f'by {dd:%d/%m/%Y}', 'badge': money(left)} for j, dd, left in w[:10]]})
    except Exception:   # noqa: BLE001  the dashboard never fails for a list
        pass
    return d


app.dashboard = dashboard7


def p7_reports(a, page):
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def stages(run_):
        rows = []
        for s in RetentionStage.objects.select_related('job', 'job__partner').order_by('job__number', 'sequence'):
            rows.append({'job': f'{s.job.number} {s.job.title}', 'customer': str(s.job.partner or ''), 'stage': s.name, 'pct': float(s.pct),
                         'due': s.due_date.strftime('%d/%m/%Y') if s.due_date else '', 'status': s.get_status_display(), 'amount': float(s.amount),
                         'doc': s.document, 'note': s.note})
        return ([('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('stage', 'Stage', 'text'), ('pct', '%', 'number'), ('due', 'Release on', 'text'),
                 ('status', 'Status', 'text'), ('amount', 'Released', 'number'), ('doc', 'Invoice', 'text'), ('note', 'Note', 'text')], rows, {'no_totals': ('pct',)})
    return {'jc-retention-stages': ('Retention release schedule', 'Job Costing', 'The release stages of each job: % , date, status and the invoice.', stages, None, acc)}


RP.EXTRA.append(p7_reports)

# ====================================================================== the estimate takes the company's VAT rate
_est_defaults = app.regs['estimate'].defaults


def est_defaults7(o, request):
    if _est_defaults:
        _est_defaults(o, request)
    try:
        sent = 'vat_pct' in (getattr(request, 'data', None) or {})
    except Exception:   # noqa: BLE001
        sent = False
    if not o.pk and not sent:   # a new estimate without a VAT % typed: the company's standard rate (its country)
        o.vat_pct = S.vat_rate()


app.regs['estimate'].defaults = est_defaults7

# ====================================================================== the job and subcontract fields, settings, features
app.regs['job'].form = tuple(app.regs['job'].form) + ('retention_cap_pct',)
app.regs['subcontract'].form = tuple(app.regs['subcontract'].form) + ('retention_cap_pct',)
app.settings_fields = tuple(app.settings_fields) + ('stage_completion_pct', 'auto_release_stages')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('retention_limit', 'Retention limit', 'Billing', 'Retention stops once the retention held reaches a % of the contract value (job) or of the subcontract value.',
       needs=('retention',), fields={'job': ('retention_cap_pct',), 'subcontract': ('retention_cap_pct',)},
       in_use=lambda: JobProfile.objects.filter(retention_cap_pct__gt=0).count() + Subcontract.objects.filter(retention_cap_pct__gt=0).count()),
    _F('retention_stages', 'Retention release schedule', 'Billing', 'The retention released in stages – e.g. 50 % at practical completion and 50 % at the end of '
       'the defects period – by hand or by themselves on their date.', needs=('retention',), regs=('retstage',),
       settings=('stage_completion_pct', 'auto_release_stages'), in_use=lambda: RetentionStage.objects.count()),
]
