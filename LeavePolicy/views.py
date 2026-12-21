"""Leave policies, UAE setup, accrual / year end, ledger, planner and encashment approval (v1.10.0)."""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import calendar as cal
from datetime import date, datetime, timedelta

from django.apps import apps
from django.db import transaction
from django.db.models import Q, Sum  # v1.22.0 branch rights; v1.49.0 Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import serializers, status, viewsets
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import engine, setup
from .models import EmployeeLeavePolicy, LeaveLedger, LeavePolicy, LeavePolicyLine
from Translations.i18n import tr  # v1.15.0 language packs: messages in the user's language
from AccessControl.access import limit_by_branch, check_branch, allowed_branches, branch_allows, BRANCH_DENIED, deny_branch  # v1.22.0 branch rights

M = apps.get_model
READ = {'view_leavepolicy', 'view_leave_type', 'view_leave_entitlement', 'view_emp_leave_balance', 'view_employee_leave_request', 'view_leavereport'}
WRITE = {'add_leavepolicy', 'change_leavepolicy', 'add_leave_type', 'change_leave_type', 'add_leave_entitlement', 'change_leave_entitlement'}
RUN = {'run_leave_accrual', 'change_leavepolicy', 'change_leave_entitlement'}
ENCASH = {'change_leaveencashment', 'add_leaveencashment'}


def _ctx(request):
    from AccessControl.access import ctx
    return ctx(request)


def can(request, codes):
    c = _ctx(request)
    return c.admin or bool(c.codes & codes)


def lt_names(qs):
    """v1.106.13 (QA 2/16) leave types are kept per branch with the same name: "Annual Leave" was offered three times – the branch is
    added when a name is used more than once. {id: label}"""
    rows = list(qs.values_list('id', 'name', 'branch__branch_name'))
    seen = {}
    for _, n, _b in rows:
        seen[n] = seen.get(n, 0) + 1
    return {i: (f'{n} · {b}' if seen.get(n, 0) > 1 and b else n) for i, n, b in rows}


from .models import LeaveCategory as _ZdLeaveCategory, BlackoutPeriod as _ZdBlackoutPeriod   # noqa: E402  v1.106.9 ZEO Developer

class LeaveHR(BasePermission):
    message = 'You may not manage leave policies.'

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        return can(request, READ if request.method in ('GET', 'HEAD', 'OPTIONS') else WRITE)


def _type_names():
    return dict(M('calendars', 'leave_type').objects.values_list('id', 'name'))


def _emp(pk):
    return M('EmpManagement', 'emp_master').objects.filter(pk=pk).first()


def person(e):
    if e is None:
        return ''
    n = ' '.join(x for x in [e.emp_first_name, e.emp_middle_name, e.emp_last_name] if x and str(x).strip())
    return f'{n} ({e.emp_code})' if n else e.emp_code


# ------------------------------------------------------------------ policies
class LineSerializer(serializers.ModelSerializer):
    leave_type_name = serializers.SerializerMethodField()

    class Meta:
        model = LeavePolicyLine
        exclude = ['policy']

    def get_leave_type_name(self, o):
        return self.context.get('types', {}).get(o.leave_type_id, f'#{o.leave_type_id}')

    def validate_pay_slabs(self, v):
        try:
            v = [[float(a), float(b)] for a, b in (v or [])]
        except (TypeError, ValueError):
            raise serializers.ValidationError(tr('Pay slabs are pairs of [days, pay %].'))
        if any(a <= 0 or not 0 <= b <= 100 for a, b in v):
            raise serializers.ValidationError(tr('Days must be more than 0 and pay % between 0 and 100.'))
        return v

    def validate_service_steps(self, v):
        """v1.12.0: [{from_year, days, carry_forward_max}] – from service year 2 up, one step per year, sorted."""
        out = []
        for s in (v or []):
            if not isinstance(s, dict):
                raise serializers.ValidationError(tr('Each step is {"from_year": …, "days": …}.'))
            try:
                y, d = int(s.get('from_year')), float(s.get('days'))
            except (TypeError, ValueError):
                raise serializers.ValidationError(tr('Each step needs a service year and days a year.'))
            if y < 2:
                raise serializers.ValidationError(tr('Steps start from service year 2 (year 1 uses the days a year of the line).'))
            if d < 0 or d > 366:
                raise serializers.ValidationError(tr('Service year {0}: days a year between 0 and 366.', y))
            cf = s.get('carry_forward_max')
            if cf in ('', None):
                cf = None
            else:
                try:
                    cf = float(cf)
                except (TypeError, ValueError):
                    raise serializers.ValidationError(tr('Service year {0}: carry-forward limit must be a number.', y))
                if cf < 0:
                    raise serializers.ValidationError(tr('Service year {0}: carry-forward limit cannot be negative.', y))
            out.append({'from_year': y, 'days': d, 'carry_forward_max': cf})
        years = [x['from_year'] for x in out]
        if len(years) != len(set(years)):
            raise serializers.ValidationError(tr('Each service year once.'))
        return sorted(out, key=lambda x: x['from_year'])

    def validate_more(self, v):
        """v1.73.8 – the more rules (LeavePolicy/more.py): known keys only, numbers checked."""
        from .more import clean
        try:
            return clean(v or {})
        except ValueError as e:
            raise serializers.ValidationError(str(e))

    NON_NEGATIVE = ('days_per_year', 'max_per_request', 'max_per_year', 'carry_forward_max', 'encash_max_per_year',
                    'comp_full_day_hours', 'comp_half_day_hours')

    def validate(self, data):
        # v1.67.19: days and hours of a line are never negative (−5 days a year took 5 days off every balance at the accrual);
        # the screen's min="0" was the only check
        bad = {}
        for f in self.NON_NEGATIVE:
            v = data.get(f)
            if v is not None and float(v) < 0:
                bad[f] = tr('Cannot be negative.')
        if data.get('days_per_year') is not None and float(data['days_per_year']) > 366:
            bad['days_per_year'] = tr('At most 366 days a year.')
        if bad:   # the screen names the leave type of the line
            raise serializers.ValidationError(bad)
        prorate = data.get('prorate', getattr(self.instance, 'prorate', 'calendar'))
        accrual = data.get('accrual', getattr(self.instance, 'accrual', 'monthly'))
        if prorate == 'worked' and accrual != 'monthly':
            raise serializers.ValidationError({'prorate': tr('Days worked needs leave earned monthly (yearly leave is given at the start of the year, before the days are worked).')})
        if data.get('service_steps') and accrual not in ('monthly', 'yearly'):
            raise serializers.ValidationError({'service_steps': tr('Days by length of service need leave earned monthly or yearly.')})
        return data


class PolicySerializer(serializers.ModelSerializer):
    lines = LineSerializer(many=True, required=False)
    employees_count = serializers.SerializerMethodField()
    categories = serializers.SerializerMethodField()

    class Meta:
        model = LeavePolicy
        fields = '__all__'

    def get_employees_count(self, o):
        Emp = M('EmpManagement', 'emp_master')
        over = set(EmployeeLeavePolicy.objects.values_list('employee_id', flat=True))
        by_cat = Emp.objects.filter(is_active=True, emp_ctgry_id__in=o.category_ids or []).exclude(pk__in=over).count()
        # v1.62.11 (regression): an employee given this policy who has left (inactive) was still counted – only active ones now
        n = by_cat + Emp.objects.filter(is_active=True, pk__in=o.employees.values_list('employee_id', flat=True)).count()
        if o.is_default and o.active:   # v1.26.0: the default policy also covers employees whose category no policy names
            named = set()
            for p in LeavePolicy.objects.filter(active=True):
                named.update(p.category_ids or [])
            from django.db.models import Q
            n += Emp.objects.filter(is_active=True).filter(Q(emp_ctgry_id__isnull=True) | ~Q(emp_ctgry_id__in=named or [0])).exclude(pk__in=over).count()
        return n

    def get_categories(self, o):
        return list(M('OrganisationManager', 'ctgry_master').objects.filter(pk__in=o.category_ids or []).values_list('ctgry_title', flat=True))

    def validate(self, data):
        cats = data.get('category_ids')
        if cats is not None:
            others = LeavePolicy.objects.exclude(pk=getattr(self.instance, 'pk', None))
            taken = {c: p.name for p in others for c in (p.category_ids or [])}
            clash = [taken[c] for c in cats if c in taken]
            if clash:
                raise serializers.ValidationError({'category_ids': tr('A category can be in one policy only; already in {0}.', ", ".join(sorted(set(clash))))})
        lines = self.initial_data.get('lines')
        if lines is not None:
            ids = [l.get('leave_type_id') for l in lines]
            if len(ids) != len(set(ids)):
                raise serializers.ValidationError({'lines': tr('Each leave type once per policy.')})
        return data

    def to_internal_value(self, data):
        try:
            return super().to_internal_value(data)
        except serializers.ValidationError as e:
            det = e.detail if isinstance(e.detail, dict) else {}
            le = det.get('lines')
            if isinstance(le, dict):          # DRF gives {index: errors} for a nested list
                le = [le.get(str(i), le.get(i)) for i in range(len(data.get('lines') or []))] if isinstance(data, dict) else le
            if isinstance(le, list) and isinstance(data, dict) and isinstance(data.get('lines'), list):
                names = _type_names()
                msgs = []
                for raw, err in zip(data['lines'], le):
                    if err:
                        nm = names.get(raw.get('leave_type_id'), f"#{raw.get('leave_type_id')}")
                        for f, v in (err.items() if isinstance(err, dict) else [('', err)]):
                            for m in (v if isinstance(v, list) else [v]):
                                msgs.append(f'{nm}: {m}')
                if msgs:
                    raise serializers.ValidationError({'detail': ' '.join(msgs), 'lines': le})
            raise

    @transaction.atomic
    def _save_lines(self, policy, lines):
        if lines is None:
            return
        keep = []
        for l in lines:
            l = dict(l)
            l.pop('id', None)
            obj, _ = LeavePolicyLine.objects.update_or_create(policy=policy, leave_type_id=l.pop('leave_type_id'), defaults=l)
            keep.append(obj.pk)
        policy.lines.exclude(pk__in=keep).delete()

    def create(self, data):
        lines = data.pop('lines', None)
        if data.get('is_default'):
            LeavePolicy.objects.update(is_default=False)
        p = LeavePolicy.objects.create(**data)
        self._save_lines(p, lines)
        return p

    def update(self, inst, data):
        lines = data.pop('lines', None)
        # v1.80.4 (#210): a change of days / accrual that moves employees' leave needs the preview and the answer first
        from . import change as CH
        chk = None
        if lines is not None:
            cur = {l.leave_type_id: l for l in inst.lines.all()}
            ch, seen = [], set()
            for l in lines:
                lt = l.get('leave_type_id')
                seen.add(lt)
                o = cur.get(lt)
                old = (o.days_per_year, o.accrual) if o else None
                new = (l.get('days_per_year', o.days_per_year if o else 0), l.get('accrual', o.accrual if o else 'monthly'))
                ch.append((inst, lt, old, new))
            ch += [(inst, lt, (o.days_per_year, o.accrual), None) for lt, o in cur.items() if lt not in seen]
            req = self.context.get('request')
            chk = CH.check(ch, (req.data.get('change') if req is not None and hasattr(req, 'data') else None))

        # v1.107.14 (H4): only a policy made the default takes the default off the others – saving Labour took it off Office staff
        if data.get('is_default'):
            LeavePolicy.objects.exclude(pk=inst.pk).update(is_default=False)
        for k, v in data.items():
            setattr(inst, k, v)
        inst.save()
        self._save_lines(inst, lines)
        if chk:   # v1.80.4 (#210) the answer: leave adjustment lines from the date
            req = self.context.get('request')
            CH.apply(chk[0], chk[1], getattr(req, 'user', None))
        return inst


class PolicyViewSet(viewsets.ModelViewSet):
    permission_classes = [LeaveHR]
    serializer_class = PolicySerializer
    queryset = LeavePolicy.objects.prefetch_related('lines', 'employees')

    def update(self, request, *a, **kw):   # v1.80.4 (#210): the preview of a change that moves employees' leave
        from . import change as CH
        try:
            with transaction.atomic():
                return super().update(request, *a, **kw)
        except CH.PreviewNeeded as e:
            return Response(CH.response(e.preview), status=400)

    def get_serializer_context(self):
        return {**super().get_serializer_context(), 'types': _type_names()}


class EmployeePolicySerializer(serializers.ModelSerializer):
    employee = serializers.SerializerMethodField()
    policy_name = serializers.CharField(source='policy.name', read_only=True)

    class Meta:
        model = EmployeeLeavePolicy
        fields = ['id', 'employee_id', 'employee', 'policy', 'policy_name', 'note', 'assigned_at']

    def get_employee(self, o):
        return person(_emp(o.employee_id))

    def validate_employee_id(self, v):
        if not _emp(v):
            raise serializers.ValidationError(tr('Employee not found.'))
        return v


class EmployeePolicyViewSet(viewsets.ModelViewSet):
    permission_classes = [LeaveHR]
    serializer_class = EmployeePolicySerializer
    queryset = EmployeeLeavePolicy.objects.select_related('policy')

    # v1.22.0 branch rights: employee_id is a plain integer column, so the central row filter cannot see the branch
    def get_queryset(self):
        return limit_by_branch(self.request, super().get_queryset(), emp_field='employee_id')

    def perform_create(self, serializer):
        check_branch(self.request, employee_id=serializer.validated_data.get('employee_id'))
        serializer.save()

    def perform_update(self, serializer):
        check_branch(self.request, employee_id=serializer.validated_data.get('employee_id', serializer.instance.employee_id))
        serializer.save()


# ------------------------------------------------------------------ v1.62.1 which leave types the policies cover
class CoverageView(APIView):
    """GET – the leave types no active policy covers (they follow the rules on the leave type itself: Leave types › Entitlement)
    and the branch copies of a type that a policy line covers (e.g. Annual Leave of the Dubai branch follows the line of the
    head-office Annual Leave)."""
    permission_classes = [LeaveHR]

    def get(self, request):
        LT = M('calendars', 'leave_type')
        managed = engine.managed_type_ids()
        lined = set(LeavePolicyLine.objects.filter(policy__active=True).values_list('leave_type_id', flat=True))
        rows = list(LT.objects.select_related('branch').order_by('name', 'id'))
        names = {t.pk: t.name for t in rows}
        branch = lambda t: t.branch.branch_name if t.branch_id else ''
        out, copies = [], []
        for t in rows:
            if t.pk not in managed:
                out.append({'id': t.pk, 'name': t.name, 'code': t.code, 'branch': branch(t)})
            elif t.pk not in lined:
                src = next((j for j in lined if engine.twin_type(j, t.branch_id) == t.pk), None)
                copies.append({'id': t.pk, 'name': t.name, 'branch': branch(t), 'follows_id': src,
                               'follows': names.get(src), 'follows_branch': next((branch(x) for x in rows if x.pk == src), '')})
        return Response({'uncovered': out, 'branch_copies': copies})


# ------------------------------------------------------------------ an employee's effective policy
class EffectiveView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        c = _ctx(request)
        emp = _emp(request.query_params.get('employee')) if request.query_params.get('employee') else c.emp
        if emp is None:
            return Response({'detail': tr('Employee not found.')}, status=404)
        if not (c.admin or (c.emp and c.emp.pk == emp.pk) or (c.codes & READ and (c.branches is None or emp.emp_branch_id_id in c.branches))):
            return Response({'detail': tr('You may not see this employee.')}, status=403)
        p = engine.policy_for(emp)
        names = _type_names()
        out = {'employee': person(emp), 'employee_id': emp.pk, 'policy': p.name if p else None, 'policy_id': p.pk if p else None,
               'how': ('assigned to the employee' if EmployeeLeavePolicy.objects.filter(employee_id=emp.pk).exists() else
                       'by category' if p and emp.emp_ctgry_id_id in (p.category_ids or []) else 'default policy') if p else 'no policy',
               'service_months': engine.months_of_service(emp, _zt_today()), 'lines': []}
        for l in (engine.emp_lines(emp, p) if p else []):   # v1.62.1: the employee's branch copy of each leave type
            bal = float(engine.balance_row(emp.pk, l.leave_type_id).balance or 0)
            taken = None
            if l.accrual in ('per_event', 'none'):   # no running balance: show what was taken this leave year
                ys, ye = engine.leave_year(p, _zt_today(), emp)
                taken, bal = float(engine.used_in(emp.pk, l.leave_type_id, ys, ye) or 0), None
            now_days, st = engine.step_on(l, emp, _zt_today())
            out['lines'].append({'leave_type': names.get(l.leave_type_id), 'leave_type_id': l.leave_type_id, 'days_per_year': now_days,
                                 'service_year': engine.service_year(emp, _zt_today()), 'step_from_year': st[0] if st else None,
                                 'accrual': l.get_accrual_display(), 'balance': bal, 'taken': taken, 'eligible': (l.gender in ('B', emp.emp_gender or '')) and
                                 engine.months_of_service(emp, _zt_today()) >= l.min_service_months})
        return Response(out)


# ------------------------------------------------------------------ UAE setup, accrual, year end, ledger start
class CountrySetupView(APIView):
    """v1.73.23 (item 154): the standard leave setup of the company's country – UAE (setup.py) or SA / QA / OM / BH / KW / IN
    (country_setup.py)."""
    permission_classes = [LeaveHR]

    def _pack(self):
        from CountryPack import services as cp
        return cp.pack_code()

    def get(self, request):
        from . import country_setup
        p = self._pack()
        if p == 'AE':
            return Response({**setup.preview(), 'country': 'AE', 'country_name': 'United Arab Emirates'})
        d = country_setup.preview(p)
        if d is None:
            return Response({'detail': tr('There is no standard leave setup for this country yet – add the leave types and a policy yourself.')}, status=404)
        # v1.73.25: the rules, the law and what is not loaded in the reader's language
        d['leave_types'] = [{**t, 'description': tr(t['description'])} for t in d['leave_types']]
        d['law'], d['left_out'] = tr(d['law']), [tr(x) for x in d['left_out']]
        return Response(d)

    def post(self, request):
        from . import country_setup
        p = self._pack()
        if p == 'AE':
            return Response(setup.load(request.user))
        if country_setup.country_of(p) is None:
            return Response({'detail': tr('There is no standard leave setup for this country yet – add the leave types and a policy yourself.')}, status=404)
        return Response({**country_setup.load(p, request.user), 'categories_mapped': []})


class UAESetupView(APIView):
    permission_classes = [LeaveHR]

    def get(self, request):
        return Response(setup.preview())

    def post(self, request):
        return Response(setup.load(request.user))


def _all_branches(request):
    """v1.107.2 (F-09): a user with branch rows that cover every branch may run the company-wide accrual / year end (before,
    any branch row – even one for each branch – refused it, and the screen then showed "Nothing to do")"""
    a = allowed_branches(request)
    if a is None:
        return True
    try:
        from django.apps import apps as _apps
        ids = set(_apps.get_model('OrganisationManager', 'brnch_mstr').objects.values_list('pk', flat=True))
        return bool(ids) and ids <= set(a)
    except Exception:   # noqa: BLE001
        return False


class AccrualView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not can(request, RUN):
            return Response({'detail': tr('You may not run leave accrual.')}, status=403)
        if not _all_branches(request):   # v1.22.0 branch rights: the run covers every branch (no employee filter)
            return Response({'detail': tr('Leave accrual runs for the whole company – your user is limited to some branches. '
                                          'Ask the company administrator to run it, or give your user every branch.')}, status=403)
        m = request.data.get('month')       # 'YYYY-MM' (the month to credit)
        frm = request.data.get('from')      # v1.107.2 (G6): 'YYYY-MM' – every month from this one to `month` (default last month)
        if frm:
            try:
                fy, fm = map(int, str(frm).split('-')[:2])
                start = date(fy, fm, 1)
                if m:
                    ty, tm = map(int, str(m).split('-')[:2])
                else:
                    last = date.today().replace(day=1) - timedelta(days=1)
                    ty, tm = last.year, last.month
                end = date(ty, tm, 1)
            except ValueError:
                return Response({'detail': tr('Month as YYYY-MM.')}, status=400)
            if start > end or (end.year - start.year) * 12 + end.month - start.month >= 120:
                return Response({'detail': tr('Choose up to 120 months, the first one before the last one.')}, status=400)
            months, total, d = [], 0, start
            while d <= end:
                r = engine.run_accrual(date(d.year, d.month, cal.monthrange(d.year, d.month)[1]), request.user.pk, preview=bool(request.data.get('preview')))
                months.append({'month': r.get('month'), 'count': r.get('count', 0)})
                total += r.get('count', 0) or 0
                d = date(d.year + (d.month // 12), d.month % 12 + 1, 1)
            return Response({'months': months, 'count': total, 'preview': bool(request.data.get('preview'))})
        on = None
        if m:
            try:
                y, mm = map(int, str(m).split('-')[:2])
                on = date(y, mm, cal.monthrange(y, mm)[1])
            except ValueError:
                return Response({'detail': tr('Month as YYYY-MM.')}, status=400)
        return Response(engine.run_accrual(on, request.user.pk, preview=bool(request.data.get('preview'))))


class YearEndView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not can(request, RUN):
            return Response({'detail': tr('You may not run the leave year end.')}, status=403)
        if not _all_branches(request):   # v1.22.0 branch rights: the run covers every branch (no employee filter)
            return Response({'detail': tr('Only the company administrator can run the leave year end for the whole company.')}, status=403)
        d = parse_date(str(request.data.get('date') or '')) if request.data.get('date') else None
        r = engine.run_year_end(d, request.user.pk, preview=bool(request.data.get('preview')))
        names = _type_names()
        for x in r['lines']:
            x['leave_type'] = names.get(x['leave_type_id'])
        return Response(r)


class LedgerStartView(APIView):
    """Start the ledger from today's balances (an opening line per employee and leave type where the ledger is empty)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not can(request, RUN):
            return Response({'detail': tr('You may not do this.')}, status=403)
        d = parse_date(str(request.data.get('date') or '')) or _zt_today()
        n = 0
        for b in limit_by_branch(request, M('calendars', 'emp_leave_balance').objects.all(), emp_field='employee'):  # v1.22.0 branch rights
            if not LeaveLedger.objects.filter(employee_id=b.employee_id, leave_type_id=b.leave_type_id).exists() and b.balance:
                LeaveLedger.objects.create(employee_id=b.employee_id, leave_type_id=b.leave_type_id, date=d, kind='opening',
                                           days=float(b.balance), note='Balance when the ledger started', created_by_id=request.user.pk)
                n += 1
        return Response({'opening_lines': n})


class OpeningsView(APIView):
    """POST {"date": "YYYY-MM-DD", "rows": [{"employee_code", "leave_type", "days"}], "mode": "set"|"add"} – opening balances with a ledger line."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not can(request, RUN | {'add_emp_leave_balance', 'change_emp_leave_balance', 'import_emp_leave_balance'}):
            return Response({'detail': tr('You may not load opening balances.')}, status=403)
        d = parse_date(str(request.data.get('date') or '')) or _zt_today()
        mode = request.data.get('mode') or 'set'
        adj = request.data.get('kind') == 'adjustment'   # v1.62.0 people
        adj_note = str(request.data.get('note') or '').strip()
        if adj and not adj_note:
            return Response({'note': [tr('Say why the balance is adjusted.')]}, status=400)
        Emp, LT = M('EmpManagement', 'emp_master'), M('calendars', 'leave_type')
        types = {t.name.lower(): t for t in LT.objects.all()} | {(t.code or '').lower(): t for t in LT.objects.all()}
        for t in LT.objects.all():   # v1.26.0: "AL" also matches code "AL-SCHEMA"
            if t.code and '-' in t.code:
                types.setdefault(t.code.split('-')[0].lower(), t)
        rows = request.data.get('rows') or []
        f = request.FILES.get('file') if hasattr(request, 'FILES') else None
        if f is not None:   # v1.26.0: upload a file – long (employee_code, leave_type, days) or wide (Employee Code + one column per leave type)
            try:
                from EmpManagement.bulk_import import read_file, _txt
                header, data_rows = read_file(f.name, f.read())
            except Exception:
                return Response({'detail': tr('The file could not be read. Save it as CSV (UTF-8) or .xlsx.')}, status=400)
            hn = [str(h or '').strip().lower().replace('*', '') for h in header]
            ci = next((i for i, h in enumerate(hn) if h in ('employee code', 'employee_code', 'emp code', 'emp id', 'code')), None)
            if ci is None:
                return Response({'detail': tr('The file needs an "Employee Code" column.')}, status=400)
            if 'leave_type' in hn or 'leave type' in hn:
                li = hn.index('leave_type') if 'leave_type' in hn else hn.index('leave type')
                di = next((i for i, h in enumerate(hn) if h in ('days', 'balance', 'opening', 'opening balance', 'openings')), None)   # v1.62.10 (item 170): the template's "Openings" column
                rows = [{'employee_code': _txt(r[ci]), 'leave_type': _txt(r[li]), 'days': (r[di] if di is not None and di < len(r) else None), '_line': n + 2}
                        for n, r in enumerate(data_rows) if ci < len(r)]
            else:
                cols = [(i, h) for i, h in enumerate(header) if i != ci and str(h or '').strip().lower() in types]
                if not cols:
                    return Response({'detail': tr('No column is a leave type – name the columns as the leave types (e.g. Annual Leave, Sick Leave) or use employee_code, leave_type, days.')}, status=400)
                rows = [{'employee_code': _txt(r[ci]), 'leave_type': str(h).strip(), 'days': r[i], '_line': n + 2}
                        for n, r in enumerate(data_rows) for i, h in cols if ci < len(r) and i < len(r) and r[i] not in (None, '')]
        emps = {e.emp_code.upper(): e for e in Emp.objects.all().only('id', 'emp_code', 'emp_branch_id')}
        dry = str(request.data.get('dry_run') or '').lower() in ('1', 'true', 'yes')   # v1.79.2 Test: every row checked, nothing saved
        done, errors, problems = 0, [], []
        from Chatter.tracking import paused
        _p = paused(); _p.__enter__()
        for i, r in enumerate(rows, 1):
            e = emps.get(str(r.get('employee_code', '')).strip().upper())
            t = types.get(str(r.get('leave_type', '')).strip().lower())
            if t is not None and e is not None and t.branch_id and t.branch_id != e.emp_branch_id_id:
                # v1.62.0: a leave type made per branch (same code / name in each branch) – take the employee's branch's own type;
                # the opening of a Sharjah employee was booked on the Dubai type when both had the code AL-…
                t = next((x for x in LT.objects.filter(branch_id=e.emp_branch_id_id)
                          if str(r.get('leave_type', '')).strip().lower() in (x.name.lower(), (x.code or '').lower(), (x.code or '').split('-')[0].lower())), t)
            try:
                days = float(r.get('days'))
            except (TypeError, ValueError):
                days = None
            line = r.get('_line') or i + 1   # the line of the file (the header is line 1)
            if e is not None and not branch_allows(request, employee_id=e.pk):   # v1.22.0 branch rights
                errors.append(tr('Row {0}: ', line) + tr(BRANCH_DENIED))   # v1.107.14 (QA): the file's line, as in the table (was the data row, one less)
                problems.append({'row': line, 'ok': False, 'employee_code': r.get('employee_code'), 'errors': [tr(BRANCH_DENIED)]})
                continue
            if not e or not t or days is None:
                why = (tr('Employee code: no employee "{0}"', r.get('employee_code')) if not e else tr('Leave type: "{0}" not found', r.get('leave_type')) if not t
                       else tr('Days: "{0}" is not a number', r.get('days')))
                if e and not t:   # v1.107.14 (QA): "did you mean", as the other imports say
                    import difflib
                    near = difflib.get_close_matches(str(r.get('leave_type', '')).strip().lower(), [x.name.lower() for x in LT.objects.all()], n=1, cutoff=0.75)
                    if near:
                        nm = next(x.name for x in LT.objects.all() if x.name.lower() == near[0])
                        why += ' – ' + tr('did you mean “{0}”?', nm)
                errors.append(tr('Row {0}: ', line) + (tr('employee not found') if not e else tr('leave type not found') if not t else tr('days must be a number')))
                problems.append({'row': line, 'ok': False, 'employee_code': r.get('employee_code'), 'errors': [why]})
                continue
            if dry:
                done += 1
                continue
            cur = float(engine.balance_row(e.pk, t.pk).balance or 0)
            delta = days - cur if mode == 'set' else days
            if delta:
                if adj:   # v1.62.0 people: an adjustment from the Leave balance grid – same rights and booking, its own ledger kind and reason
                    engine.post(e.pk, t.pk, d, 'adjustment', delta, note=(adj_note or f'Adjustment {delta:+g}')[:255], user_id=request.user.pk, move_balance=True)
                else:
                    engine.post(e.pk, t.pk, d, 'opening', delta, note=f'Opening balance ({mode} {days:g})', user_id=request.user.pk, move_balance=True)
            done += 1
        _p.__exit__(None, None, None)
        return Response({'loaded': 0 if dry else done, 'ok': done, 'dry_run': dry, 'errors': errors[:500], 'error_count': len(errors), 'rows': len(rows), 'total': len(rows),
                         'problems': problems[:20000], 'only_problems': True})


class LedgerView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        c = _ctx(request)
        emp = _emp(request.query_params.get('employee')) if request.query_params.get('employee') else c.emp
        if emp is None:
            return Response({'detail': tr('Employee not found.')}, status=404)
        if not (c.admin or (c.emp and c.emp.pk == emp.pk) or (c.codes & READ and (c.branches is None or emp.emp_branch_id_id in c.branches))):
            return Response({'detail': tr('You may not see this employee.')}, status=403)
        qs = LeaveLedger.objects.filter(employee_id=emp.pk)
        if request.query_params.get('leave_type'):
            qs = qs.filter(leave_type_id=request.query_params['leave_type'])
        names, run, rows = _type_names(), {}, []
        for l in qs.order_by('leave_type_id', 'date', 'id'):
            run[l.leave_type_id] = round(run.get(l.leave_type_id, 0) + l.days, 2)
            rows.append({'date': l.date, 'leave_type': names.get(l.leave_type_id), 'kind': l.get_kind_display(), 'days': l.days,
                         'balance': run[l.leave_type_id], 'note': l.note})
        return Response({'employee': person(emp), 'rows': rows})


# ------------------------------------------------------------------ leave planner
class PlannerView(APIView):
    """GET ?from=YYYY-MM-DD&to=…&branch=1,2&department=&leave_type=&status=approved,pending – who is away when."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        c = _ctx(request)
        q = request.query_params
        d0 = parse_date(q.get('from') or '') or _zt_today().replace(day=1)
        d1 = parse_date(q.get('to') or '') or (d0.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if (d1 - d0).days > 120:
            return Response({'detail': tr('Choose at most 4 months.')}, status=400)
        Emp = M('EmpManagement', 'emp_master')
        emps = Emp.objects.filter(is_active=True).select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id')
        team_only = not (c.admin or c.codes & READ)
        if team_only:
            from DashboardManagement.services import team_ids
            ids = set(team_ids(request.user)) | ({c.emp.pk} if c.emp else set())
            emps = emps.filter(pk__in=ids)
        if c.branches is not None and not team_only:
            emps = _in_locs(emps.filter(emp_branch_id__in=c.branches))   # v1.106.9 and the user's locations
        branches = [int(x) for x in (q.get('branch') or '').split(',') if x.strip().isdigit()]
        if branches:
            emps = _in_locs(emps.filter(emp_branch_id__in=branches))   # v1.106.9 and the user's locations
        if q.get('department'):
            emps = emps.filter(emp_dept_id=q['department'])
        statuses = [s for s in (q.get('status') or 'approved,pending').split(',') if s in ('approved', 'pending')]
        LR = M('calendars', 'employee_leave_request')
        reqs = LR.objects.filter(employee__in=emps, status__in=statuses, start_date__lte=d1, end_date__gte=d0).select_related('leave_type')
        if q.get('leave_type'):
            reqs = reqs.filter(leave_type_id=q['leave_type'])
        by_emp = {}
        for r in reqs:
            by_emp.setdefault(r.employee_id, []).append({'id': r.pk, 'number': r.document_number, 'type': r.leave_type.name, 'type_id': r.leave_type_id,
                                                         'category': r.leave_type.leave_category, 'from': max(r.start_date, d0), 'to': min(r.end_date, d1),
                                                         'start': r.start_date, 'end': r.end_date, 'days': float(r.approved_days or r.applied_days or r.number_of_days or 0),
                                                         'status': r.status, 'half': r.dis_half_day})
        hol = set()
        rows = []
        for e in emps.order_by('emp_dept_id__dept_name', 'emp_first_name'):
            rows.append({'id': e.pk, 'employee': person(e), 'department': e.emp_dept_id.dept_name if e.emp_dept_id_id else '',
                         'branch': e.emp_branch_id.branch_name if e.emp_branch_id_id else '', 'leaves': by_emp.get(e.pk, [])})
        # public holidays and weekends of the first employee's calendars (company calendars are usually shared)
        first = emps.first()
        wk = sorted(engine._weekend_days(first)) if first else []
        if first:
            hol = sorted(d for d in engine._holidays(first) if d0 <= d <= d1)
        away = {}
        for r in rows:
            for l in r['leaves']:
                d = l['from']
                while d <= l['to']:
                    away[d.isoformat()] = away.get(d.isoformat(), 0) + 1
                    d += timedelta(days=1)
        types = sorted({(l['type_id'], l['type'], l['category']) for r in rows for l in r['leaves']})
        return Response({'from': d0, 'to': d1, 'weekend': wk, 'holidays': hol, 'rows': rows, 'away': away,
                         'leave_types': [{'id': i, 'name': n, 'category': k} for i, n, k in types], 'headcount': len(rows)})


# ------------------------------------------------------------------ encashment approval
def _payroll_plus():
    try:
        from PayrollPlus import services
        return services
    except ImportError:
        return None


class EncashmentView(APIView):
    """GET ?status=pending – encashments with their checks; POST {id, action: approve|reject, remarks}."""
    permission_classes = [IsAuthenticated]
    from PayrollManagement.models import LeaveEncashment as zeo_model   # v1.67.15 data loads stamp the business date of the decision

    def get(self, request):
        if not can(request, ENCASH | {'view_leaveencashment'}):
            return Response({'detail': tr('You may not see encashments.')}, status=403)
        c = _ctx(request)
        LE = M('PayrollManagement', 'LeaveEncashment')
        qs = LE.objects.select_related('employee', 'leave_type', 'payroll_run').order_by('-id')
        if request.query_params.get('status'):
            qs = qs.filter(status__in=request.query_params['status'].split(','))
        if c.branches is not None:
            qs = qs.filter(employee__emp_branch_id__in=c.branches)
        out = []
        for e in qs[:500]:
            out.append({'id': e.pk, 'employee': person(e.employee), 'employee_id': e.employee_id, 'leave_type': e.leave_type.name,
                        'days': float(e.encashment_days), 'amount': float(e.encashment_amount), 'basic': float(e.basic_salary),
                        'balance_now': float(engine.balance_row(e.employee_id, e.leave_type_id).balance or 0), 'status': e.get_status_display(),
                        'requested': e.created_at.date() if getattr(e, 'created_at', None) else None, 'remarks': e.remarks or '',
                        'payroll_run': str(e.payroll_run) if e.payroll_run_id else '', 'problems': engine.check_encashment(e) if e.status in ('draft', 'pending') else []})
        _pp = _payroll_plus()
        if _pp:   # v1.18.0: the approval steps (HR → Finance → management)
            for r in out:
                r['steps'] = _pp.encashment_steps_row(r['id'])
        return Response({'rows': out})

    def post(self, request):
        return self.decide(request, request.data)

    def decide(self, request, data):
        """v1.107.2: also used by the phone app's approvals (ZeoMobile) – data {id, action, remarks}."""
        if not can(request, ENCASH | {'approve_leaveencashment_final'}):
            return Response({'detail': tr('You may not approve encashments.')}, status=403)
        with transaction.atomic():   # v1.107.3: one decision – two clicks at the same moment encashed the days twice
            return self._decide(request, data)

    def _decide(self, request, data):   # v1.107.2 data: the screen or the phone app (QA 14)
        LE = M('PayrollManagement', 'LeaveEncashment')
        pk = data.get('id')
        e = LE.objects.select_for_update().filter(pk=pk).first() if str(pk or '').isdigit() else None
        if e is None:
            return Response({'detail': tr('Encashment not found.')}, status=404)
        c = _ctx(request)
        if c.branches is not None and e.employee.emp_branch_id_id not in c.branches:
            return Response({'detail': tr('Encashment not found.')}, status=404)
        if e.status not in ('draft', 'pending'):
            return Response({'detail': tr('This encashment is already {0}.', e.get_status_display().lower())}, status=400)
        if e.employee.users_id and e.employee.users_id == request.user.pk:   # v1.107.3: never one's own (admins included)
            return Response({'detail': tr('You cannot approve or reject your own leave encashment.')}, status=403)
        act = data.get('action')
        what = f'{float(e.encashment_days):g} days of {e.leave_type.name}'
        if act == 'reject':
            why = str(data.get('remarks') or '').strip()
            if not why:   # v1.107.3: the employee is told why
                return Response({'remarks': [tr('Say why the encashment is rejected.')]}, status=400)
            e.status, e.remarks = 'rejected', why[:500]
            e.save(update_fields=['status', 'remarks'])
            _tell_encashment(e, 'Leave encashment rejected', f'Your request to encash {what} is rejected: {why}')
            return Response({'status': e.get_status_display()})
        if act != 'approve':
            return Response({'detail': tr('action is approve or reject.')}, status=400)
        errs = engine.check_encashment(e)
        if errs:
            return Response({'detail': ' '.join(errs), 'problems': errs}, status=400)
        _pp = _payroll_plus()
        if _pp:   # v1.18.0: HR → Finance → management chain (when switched on)
            try:
                _pp.check_final_encashment(e, request.user, c.codes, c.admin)
            except _pp.Refused as ex:
                return Response({'detail': ex.message}, status=ex.status)
        elif not can(request, ENCASH):
            return Response({'detail': tr('You may not approve encashments.')}, status=403)
        with transaction.atomic():
            days = float(e.encashment_days)
            if not float(e.encashment_amount or 0):      # keep the amount of the company formula; else basic / 30 × days
                basic = engine.basic_of(e.employee) or float(e.basic_salary or 0)
                e.basic_salary = basic
                e.encashment_amount = round(basic / float(e.fixed_days or 30) * days, 2)
            e.status, e.approved_by, e.approved_at = 'approved', request.user, timezone.now()
            if data.get('remarks'):
                e.remarks = str(data['remarks'])[:500]
            e.save()
            engine.post(e.employee_id, e.leave_type_id, _zt_today(), 'encashed', -days, ref=e,
                        note=f'Encashed {days:g} days – AED {float(e.encashment_amount):,.2f} (paid with the next payroll)', user_id=request.user.pk, move_balance=True)
            if _pp:
                _pp.record_final_encashment(e, request.user, data.get('remarks') or '')
            transaction.on_commit(lambda: _tell_encashment(e, 'Leave encashment approved',
                                                           f'Your request to encash {what} is approved – AED {float(e.encashment_amount):,.2f}, paid with the next payroll.'))
        return Response({'status': e.get_status_display(), 'amount': float(e.encashment_amount)})


def _tell_encashment(e, title, message):
    """v1.107.3: the employee hears of the decision on the encashment."""
    try:
        from zeo.module_helpers import notify
        notify(employee=e.employee, title=title, message=message, notification_type='leave')
    except Exception:   # noqa: BLE001
        pass


# ------------------------------------------------------------------ v1.11.0: approvers by role, escalation, compensatory off
APPROVE_CODES = {'change_lvapprovalworkflow', 'add_lvapprovalworkflow', 'change_leaveapprovallevels', 'add_leaveapprovallevels',
                 'change_leave_escalation', 'add_leave_escalation', 'change_leavepolicy'}


def _uname(u):
    """v1.62.1: "Name (code)" of the person (HRActions.names, as the other 1.62 approval screens) – the approver lists showed
    login names (gdis_admin)."""
    if u is None:
        return ''
    try:
        from HRActions.names import user_obj_name
        n = user_obj_name(u)
        if n:
            return n
    except Exception:
        pass
    full = ' '.join(x for x in [getattr(u, 'first_name', ''), getattr(u, 'last_name', '')] if x)
    return f'{full} ({u.username})' if full else u.username


class ApproversView(APIView):
    """GET: who holds each role, leave workflows with their levels, users to choose from.
    POST {org_roles: [{role, branch_id, department_id, user_id|null}]} and/or {levels: [{level_id, role, escalate_role,
    approver_id, escalate_to_id, escalate_after_days, escalate_after_hours, escalate_after_minutes}]}"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not can(request, READ | APPROVE_CODES):
            return Response({'detail': tr('You may not see the approvers.')}, status=403)
        from .models import LevelRole, OrgRole
        from .approvers import resolve
        U = M('UserManagement', 'CustomUser')
        from django.db import connection   # v1.26.0: users of this company only (the user table is shared by all companies)
        users = {u.pk: u for u in U.objects.filter(is_active=True, tenants__schema_name=connection.schema_name).distinct().order_by('username')}
        mine = allowed_branches(request)   # v1.22.0 branch rights: other branches' roles / workflows / branches are hidden
        org_roles = OrgRole.objects.all()
        if mine is not None:
            org_roles = org_roles.filter(Q(branch_id__in=mine) | Q(branch_id__isnull=True))
        roles = [{'role': r.role, 'branch_id': r.branch_id, 'department_id': r.department_id, 'user_id': r.user_id,
                  'user': _uname(users.get(r.user_id)) or f'#{r.user_id} (inactive)'} for r in org_roles]
        WF = M('calendars', 'LVApprovalWorkflow')
        lr = {x.level_id: x for x in LevelRole.objects.all()}
        wfs = []
        for w in WF.objects.select_related('request_type').prefetch_related('branch', 'leave_levels').order_by('request_type__name'):
            if mine is not None and w.branch.all() and not any(b.pk in mine for b in w.branch.all()):   # v1.22.0 branch rights
                continue
            lv = []
            for l in w.leave_levels.all().order_by('level'):
                r = lr.get(l.pk)
                lv.append({'level_id': l.pk, 'level': l.level, 'role': r.role if r else 'user', 'escalate_role': r.escalate_role if r else '',
                           'approver_id': l.approver_id, 'approver': _uname(l.approver), 'escalate_to_id': l.escalate_to_id,
                           'escalate_after_days': l.escalate_after_days, 'escalate_after_hours': l.escalate_after_hours,
                           'escalate_after_minutes': l.escalate_after_minutes})
            wfs.append({'id': w.pk, 'leave_type': w.request_type.name, 'leave_type_id': w.request_type_id, 'approval_type': w.approval_type,
                        'approval_type_label': w.get_approval_type_display(), 'branches': [b.branch_name for b in w.branch.all()], 'levels': lv})
        # a sample: who would approve for each employee at level 1 of their annual leave workflow
        Br = M('OrganisationManager', 'brnch_mstr'); D = M('OrganisationManager', 'dept_master')
        return Response({'org_roles': roles, 'workflows': wfs, 'roles': LevelRole.ROLES, 'org_role_kinds': OrgRole.ROLES,
                         'users': sorted(({'id': u.pk, 'name': _uname(u)} for u in users.values()), key=lambda x: x['name'].lower()),   # v1.62.1 by name
                         'branches': [{'id': b.pk, 'name': b.branch_name} for b in (Br.objects.all() if mine is None else Br.objects.filter(pk__in=mine)).order_by('branch_name')],  # v1.22.0 branch rights
                         'departments': [{'id': d.pk, 'name': d.dept_name} for d in D.objects.all().order_by('dept_name')]})

    @transaction.atomic
    def post(self, request):
        if not can(request, APPROVE_CODES):
            return Response({'detail': tr('You may not change the approvers.')}, status=403)
        from .models import LevelRole, OrgRole
        L = M('calendars', 'LeaveApprovalLevels')
        U = M('UserManagement', 'CustomUser')
        valid_roles = {k for k, _ in LevelRole.ROLES}
        for r in request.data.get('org_roles') or []:
            key = dict(role=r.get('role'), branch_id=r.get('branch_id') or None, department_id=r.get('department_id') or None)
            if key['role'] not in {k for k, _ in OrgRole.ROLES}:
                return Response({'detail': tr('Unknown role {0}.', key["role"])}, status=400)
            if key['role'] == 'branch_hr' and not key['branch_id']:
                return Response({'detail': tr('Branch HR manager needs a branch.')}, status=400)
            if key['role'] == 'department_head' and not key['department_id']:
                return Response({'detail': tr('Department head needs a department.')}, status=400)
            # v1.22.0 branch rights: branch users only set roles of their own branches (not company-wide / department-only roles)
            mine = allowed_branches(request)
            if mine is not None and str(key['branch_id']) not in {str(b) for b in mine}:
                deny_branch()
            if not r.get('user_id'):
                OrgRole.objects.filter(**key).delete()
                continue
            from django.db import connection   # v1.26.0: a user of this company
            if not U.objects.filter(pk=r['user_id'], is_active=True, tenants__schema_name=connection.schema_name).exists():
                return Response({'detail': tr('Choose an active user of this company.')}, status=400)
            OrgRole.objects.update_or_create(**key, defaults={'user_id': r['user_id']})
        for x in request.data.get('levels') or []:
            lvl = L.objects.filter(pk=x.get('level_id')).first()
            if lvl is None:
                return Response({'detail': tr('Approval level not found.')}, status=400)
            mine = allowed_branches(request)   # v1.22.0 branch rights: only levels of workflows limited to the user's branches
            if mine is not None:
                wf_br = list(lvl.workflow.branch.values_list('pk', flat=True)) if lvl.workflow_id else []
                if not wf_br or any(b not in mine for b in wf_br):
                    deny_branch()
            role = x.get('role') or 'user'
            esc = x.get('escalate_role') or ''
            if role not in valid_roles or (esc and esc not in valid_roles):
                return Response({'detail': tr('Unknown approver role.')}, status=400)
            if role == 'user' and not (x.get('approver_id') or lvl.approver_id):
                return Response({'detail': tr('Level {0}: choose the user or a role.', lvl.level)}, status=400)
            LevelRole.objects.update_or_create(level_id=lvl.pk, defaults={'role': role, 'escalate_role': esc})
            upd = {}
            if 'approver_id' in x:
                upd['approver_id'] = x['approver_id'] or None
            if 'escalate_to_id' in x:
                upd['escalate_to_id'] = x['escalate_to_id'] or None
            for k in ('escalate_after_days', 'escalate_after_hours', 'escalate_after_minutes'):
                if k in x:
                    upd[k] = max(int(x[k] or 0), 0)
            if upd:
                L.objects.filter(pk=lvl.pk).update(**upd)
        return Response({'ok': True})


class WhoApprovesView(APIView):
    """GET ?employee=&leave_type= – who the request would go to now, level by level (for checking the setup)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not can(request, READ | APPROVE_CODES):
            return Response({'detail': tr('You may not see the approvers.')}, status=403)
        from .approvers import resolve
        emp = _emp(request.query_params.get('employee'))
        LT = M('calendars', 'leave_type').objects.filter(pk=request.query_params.get('leave_type')).first()
        if emp is None or LT is None:
            return Response({'detail': tr('Choose an employee and a leave type.')}, status=400)
        check_branch(request, employee_id=emp.pk)  # v1.22.0 branch rights
        WF = M('calendars', 'LVApprovalWorkflow')
        w = WF.objects.filter(request_type=LT, branch__in=[emp.emp_branch_id]).first()
        if w is None:
            return Response({'employee': person(emp), 'workflow': None, 'steps': [], 'note': 'No workflow for this branch – the request is approved straight away.'})
        steps = []
        if w.approval_type == 'reporting_manager':
            u, how = resolve(None, emp)
            steps.append({'level': 1, 'approver': _uname(u), 'how': how})
        elif w.approval_type == 'multi_approval':
            for l in w.leave_levels.all().order_by('level'):
                u, how = resolve(l, emp)
                steps.append({'level': l.level, 'approver': _uname(u), 'how': how})
        return Response({'employee': person(emp), 'workflow': w.get_approval_type_display(), 'steps': steps})


class EscalationView(APIView):
    """GET: approvals due for escalation now (nothing changes). POST: escalate them now."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not can(request, READ | APPROVE_CODES):
            return Response({'detail': tr('You may not see escalations.')}, status=403)
        from .approvers import escalate_due
        return Response({'due': escalate_due(dry=True)})

    def post(self, request):
        if not can(request, APPROVE_CODES):
            return Response({'detail': tr('You may not run escalations.')}, status=403)
        from .approvers import escalate_due
        return Response({'escalated': escalate_due()})


class BalanceExplainedView(APIView):
    """v1.49.0 – every balance of an employee explained for this leave year: the rule (how it is earned, carry-forward cap and
    expiry, encashment limit), opening / carried / earned / taken / encashed / lapsed, what is still to be earned by the year
    end, the carried days that expire and when, and what may be encashed now. GET ?employee= (default: me)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        c = _ctx(request)
        emp = _emp(request.query_params.get('employee')) if request.query_params.get('employee') else c.emp
        if emp is None and not request.query_params.get('employee'):
            # v1.106.11 (1.106.10 bulk test N6): a login with no employee record (an accountant, a buyer …) opening the
            # self-service leave page – nothing to explain, not a refused call
            return Response({'employee': None, 'policy': None, 'types': [], 'detail': tr('No employee record is linked to your login.')})
        if emp is None:
            return Response({'detail': tr('Employee not found.')}, status=404)
        if not (c.admin or (c.emp and c.emp.pk == emp.pk) or (c.codes & READ and (c.branches is None or emp.emp_branch_id_id in c.branches))):
            return Response({'detail': tr('You may not see this employee.')}, status=403)
        p = engine.policy_for(emp)
        if p is None:
            return Response({'employee': person(emp), 'policy': None, 'types': []})
        today = _zt_today()
        ys, ye = engine.leave_year(p, today, emp)
        names = _type_names()
        out = []
        for l in engine.emp_lines(emp, p):   # v1.62.1: the employee's branch copy of each leave type
            if l.accrual in ('per_event', 'none') or (l.gender not in ('B', emp.emp_gender or '')):
                continue
            led = LeaveLedger.objects.filter(employee_id=emp.pk, leave_type_id=l.leave_type_id)
            by = {}
            for k, v in led.filter(date__range=(ys, today)).values_list('kind', 'days'):
                by[k] = round(by.get(k, 0) + v, 2)
            before = round(led.filter(date__lt=ys).aggregate(s=Sum('days'))['s'] or 0, 2)
            carried = engine._carried(emp.pk, l.leave_type_id, ys - timedelta(days=1))
            bal = float(engine.balance_row(emp.pk, l.leave_type_id).balance or 0)
            per_year, _st = engine.step_on(l, emp, today)
            # v1.62.4 (item 74): the months not credited yet, by the accrual rules (first-year rule, joining / leaving, rounding) –
            # was days a year × months to the year end (this month not counted) / 12: 2.5 on 2 November instead of 5 (or 14)
            to_earn = engine.to_earn_by_year_end(emp, l, today, ye) if l.accrual == 'monthly' else 0
            cf_exp = None
            cf_left = None
            if carried and l.carry_forward_expiry_months:
                cf_exp = (ys.replace(day=1) + timedelta(days=31 * l.carry_forward_expiry_months)).replace(day=1) - timedelta(days=1)
                used = -float(by.get('taken', 0) + by.get('cancelled', 0) + by.get('encashed', 0))
                cf_left = round(max(carried - max(used, 0), 0), 2) if cf_exp >= today else 0
            enc_now = None
            if l.encashable:
                done = -float(by.get('encashed', 0))
                cap = float(l.encash_max_per_year) if l.encash_max_per_year is not None else None
                enc_now = round(max(0, min(bal, (cap - done) if cap is not None else bal)), 2)
            lim = engine.cf_limit(l, emp, ye)
            try:   # v1.107.2 (QA suggestion) days sent for encashment and not approved yet – still in the balance
                LE = apps.get_model('PayrollManagement', 'LeaveEncashment')
                enc_wait = round(float(LE.objects.filter(employee=emp, leave_type_id=l.leave_type_id, status__in=('draft', 'pending'))
                                       .aggregate(s=Sum('encashment_days'))['s'] or 0), 2)
            except Exception:   # noqa: BLE001
                enc_wait = 0
            out.append({'encash_pending': enc_wait,'leave_type_id': l.leave_type_id, 'leave_type': names.get(l.leave_type_id), 'accrual': l.get_accrual_display(),
                        'unit': apps.get_model('calendars', 'leave_type').objects.filter(pk=l.leave_type_id).values_list('unit', flat=True).first() or 'days',   # v1.62.4 (item 81)
                        'days_per_year': per_year, 'first_year_uae': l.first_year_uae, 'after_probation': l.after_probation,
                        'carry_forward_max': lim, 'carry_forward_expiry_months': l.carry_forward_expiry_months, 'excess_action': l.get_excess_action_display(),
                        'encashable': l.encashable, 'encash_max_per_year': l.encash_max_per_year,
                        'year': {'from': ys, 'to': ye}, 'brought_forward': before, 'carried': carried,
                        'opening': by.get('opening', 0), 'earned': by.get('accrual', 0), 'taken': -by.get('taken', 0) - by.get('cancelled', 0),
                        'encashed': -by.get('encashed', 0), 'lapsed': -by.get('lapsed', 0), 'adjusted': by.get('adjustment', 0) + by.get('reset', 0),
                        'balance': bal, 'to_earn_by_year_end': to_earn, 'balance_at_year_end': round(bal + to_earn, 2),
                        # v1.107.10 (QA 1 by hand): "Keep (flag for HR)" keeps the days above the cap – the card said 60 carried while
                        # 111.5 stay in the balance (Labour policy); the days above the cap are shown as kept for HR
                        'carry_at_year_end': round(min(bal + to_earn, lim), 2) if lim is not None and l.excess_action != 'keep' else round(bal + to_earn, 2),
                        'kept_above_cap': round(max(bal + to_earn - lim, 0), 2) if lim is not None and l.excess_action == 'keep' else 0,
                        'carried_expiry': cf_exp, 'carried_left_to_use': cf_left, 'encashable_now': enc_now})
        return Response({'employee': person(emp), 'employee_id': emp.pk, 'policy': p.name, 'service_months': engine.months_of_service(emp, today),
                         'types': out})


# ------------------------------------------------------------------ v1.51.0 leave conflicts
def _may_see(c, request, emp):
    if c.admin or (c.emp and c.emp.pk == emp.pk):
        return True
    if c.codes & READ and (c.branches is None or emp.emp_branch_id_id in c.branches):
        return True
    try:
        from DashboardManagement.services import team_ids
        return emp.pk in set(team_ids(request.user))
    except Exception:
        return False


class LeaveCheckView(APIView):
    """POST {leave_type, start_date, end_date, half_day, employee?, request?, has_document?} → {days, errors, warnings} before sending."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .conflicts import check
        c = _ctx(request)
        d = request.data
        emp = _emp(d.get('employee')) if d.get('employee') else c.emp
        if emp is None:
            return Response({'detail': tr('Employee not found.')}, status=404)
        if not _may_see(c, request, emp):
            return Response({'detail': tr('You may not see this employee.')}, status=403)
        LT = apps.get_model('calendars', 'leave_type')
        lt = LT.objects.filter(pk=d.get('leave_type')).first()
        a, b = parse_date(str(d.get('start_date') or '')), parse_date(str(d.get('end_date') or ''))
        if lt is None or a is None or b is None:
            return Response({'detail': tr('Choose the leave type and the dates.')}, status=400)
        if b < a:
            return Response({'days': 0, 'errors': [tr('The end date is before the start date.')], 'warnings': []})
        if (b - a).days > 400:
            return Response({'detail': tr('Choose at most a year.')}, status=400)
        by = request.user.pk
        from .leave_rules import extras   # v1.65.0 (items 82, 84): the birth date / the leave it extends, checked like the request
        with extras(birth_date=d.get('birth_date') or None, extension_of=d.get('extension_of') or None):
            res = check(emp, lt, a, b, str(d.get('half_day')).lower() in ('1', 'true'), exclude_id=d.get('request') or None, created_by_id=by,
                        document=str(d.get('has_document')).lower() in ('1', 'true'), hours=d.get('hours') or d.get('leave_duration'))   # v1.62.4 (item 81)
        res['unit'] = lt.unit or 'days'   # v1.62.4 (item 81)
        from .engine import scheduled_days as _sched
        if res.get("unit") != "hours" and not _sched(emp, a, b):
            # v1.107.10 (QA 14): a Saturday–Sunday leave showed "2 day(s) of leave" above "the request would take 0 days"
            res['days'] = 0
        return Response(res)


class ConflictSettingsView(APIView):
    """GET / PUT the conflict settings and the blackout periods; POST blackouts/ adds one, DELETE blackouts/<id>/ removes it."""
    zeo_model = _ZdBlackoutPeriod   # v1.106.9 ZEO Developer: scripts create / change it through this screen
    permission_classes = [IsAuthenticated]

    def _row(self, p):
        return {'id': p.pk, 'name': p.name, 'start_date': p.start_date, 'end_date': p.end_date, 'branch_ids': p.branch_ids,
                'department_ids': p.department_ids, 'exempt_leave_type_ids': p.exempt_leave_type_ids, 'action': p.action, 'note': p.note, 'active': p.active}

    def get(self, request, pk=None):
        from .models import BlackoutPeriod, ConflictSettings
        c = _ctx(request)
        s = ConflictSettings.get()
        D, B, LT = M('OrganisationManager', 'dept_master'), M('OrganisationManager', 'brnch_mstr'), M('calendars', 'leave_type')
        return Response({'same_role_max': s.same_role_max, 'dept_min_present_pct': s.dept_min_present_pct, 'count_pending': s.count_pending,
                         'blackouts': [self._row(p) for p in BlackoutPeriod.objects.all()], 'can_edit': bool(c.admin or c.codes & WRITE),
                         'options': {'departments': [{'id': x.pk, 'name': x.dept_name} for x in D.objects.order_by('dept_name')],
                                     'branches': [{'id': x.pk, 'name': x.branch_name} for x in B.objects.order_by('branch_name')],
                                     'leave_types': [{'id': i, 'name': n} for i, n in lt_names(LT.objects.order_by('name', 'branch__branch_name')).items()]}})

    def put(self, request, pk=None):
        from .models import ConflictSettings
        c = _ctx(request)
        if not (c.admin or c.codes & WRITE):
            return Response({'detail': tr('Only HR changes the leave settings.')}, status=403)
        s = ConflictSettings.get()
        d = request.data
        try:
            if 'same_role_max' in d:
                s.same_role_max = max(0, min(50, int(d['same_role_max'])))
            if 'dept_min_present_pct' in d:
                s.dept_min_present_pct = max(0, min(100, int(d['dept_min_present_pct'])))
        except (TypeError, ValueError):
            return Response({'detail': tr('Give whole numbers.')}, status=400)
        if 'count_pending' in d:
            s.count_pending = str(d['count_pending']).lower() in ('1', 'true')
        s.save()
        return self.get(request)

    def post(self, request, pk=None):
        from .models import BlackoutPeriod
        c = _ctx(request)
        if not (c.admin or c.codes & WRITE):
            return Response({'detail': tr('Only HR changes the leave settings.')}, status=403)
        d = request.data
        a, b = parse_date(str(d.get('start_date') or '')), parse_date(str(d.get('end_date') or ''))
        name = (d.get('name') or '').strip()
        # v1.67.19 (field check): a longer name / note was cut without a word – said instead
        if len(name) > 120 or len(d.get('note') or '') > 255:
            return Response({'detail': tr('The name may have at most 120 characters and the note 255.')}, status=400)
        if not name or a is None or b is None or b < a:
            return Response({'detail': tr('Give the name and the dates (the end on or after the start).')}, status=400)
        ints = lambda v: [int(x) for x in (v or []) if str(x).isdigit()]  # noqa: E731
        p = BlackoutPeriod.objects.filter(pk=d.get('id')).first() if d.get('id') else BlackoutPeriod()
        if p is None:
            return Response({'detail': tr('Not found.')}, status=404)
        p.name, p.start_date, p.end_date = name, a, b
        p.branch_ids, p.department_ids, p.exempt_leave_type_ids = ints(d.get('branch_ids')), ints(d.get('department_ids')), ints(d.get('exempt_leave_type_ids'))
        p.action = d.get('action') if d.get('action') in ('warn', 'block') else 'warn'
        p.note = (d.get('note') or '')[:255]
        p.active = str(d.get('active', True)).lower() not in ('0', 'false')
        p.save()
        return Response(self._row(p), status=201)

    def delete(self, request, pk=None):
        from .models import BlackoutPeriod
        c = _ctx(request)
        # v1.67.19 (access rights field check): an add / change right deleted blackout periods – deleting needs a delete right
        if not (c.admin or c.codes & {'delete_leavepolicy', 'delete_leave_type', 'delete_leave_entitlement', 'delete_blackoutperiod'}):
            return Response({'detail': tr('Only HR changes the leave settings.')}, status=403)
        BlackoutPeriod.objects.filter(pk=pk).delete()
        return Response(status=204)


# ================================================================== v1.73.7 leave categories
def _lcat(c, used):
    return {'id': c.pk, 'key': c.key, 'name': c.name, 'name_ar': c.name_ar, 'header': c.header, 'header_ar': c.header_ar, 'order': c.order,
            'system': c.system, 'like': c.like, 'active': c.active, 'types': used.get(c.key, 0)}


class LeaveCategoriesView(APIView):
    """GET the leave categories (with how many leave types use each); POST a company category."""
    zeo_model = _ZdLeaveCategory   # v1.106.9 ZEO Developer: scripts create / change it through this screen
    permission_classes = [LeaveHR]

    def get(self, request):
        from django.db.models import Count
        from .categories import ensure
        from .models import LeaveCategory
        ensure()
        used = dict(M('calendars', 'leave_type').objects.values('leave_category').annotate(n=Count('id')).values_list('leave_category', 'n'))
        return Response({'categories': [_lcat(c, used) for c in LeaveCategory.objects.all()]})

    def post(self, request):
        import re
        from .categories import SYSTEM, ensure
        from .models import LeaveCategory
        ensure()
        b = request.data
        name = ' '.join(str(b.get('name') or '').split())[:80]
        probs = {}
        if not name:
            probs['name'] = 'Required.'
        like = str(b.get('like') or '')
        if like not in SYSTEM:
            probs['like'] = 'Choose the system category it behaves like.'
        key = re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')[:28] or 'category'
        if key in SYSTEM:
            probs['name'] = 'This is the name of a system category – rename that one instead.'
        elif LeaveCategory.objects.filter(key=key).exists() or LeaveCategory.objects.filter(name__iexact=name).exists():
            probs['name'] = 'There is a category with this name already.'
        if probs:
            return Response({'detail': 'Check the marked fields.', 'errors': probs}, status=400)
        base = LeaveCategory.objects.filter(key=like).first()
        c = LeaveCategory.objects.create(key=key, name=name, name_ar=str(b.get('name_ar') or '')[:80], header=str(b.get('header') or '')[:80],
                                         header_ar=str(b.get('header_ar') or '')[:80], order=int(b.get('order') or ((base.order + 1) if base else 100)),
                                         system=False, like=like)
        return Response(_lcat(c, {}), status=201)


class LeaveCategoryOneView(APIView):
    permission_classes = [LeaveHR]

    def patch(self, request, pk):
        from .models import LeaveCategory
        c = LeaveCategory.objects.filter(pk=pk).first()
        if c is None:
            return Response({'detail': 'Not found.'}, status=404)
        b, probs = request.data, {}
        if 'name' in b:
            name = ' '.join(str(b.get('name') or '').split())[:80]
            if not name:
                probs['name'] = 'Required.'
            elif LeaveCategory.objects.filter(name__iexact=name).exclude(pk=c.pk).exists():
                probs['name'] = 'There is a category with this name already.'
            else:
                c.name = name
        for f in ('name_ar', 'header', 'header_ar'):
            if f in b:
                setattr(c, f, str(b.get(f) or '').strip()[:80])
        if 'order' in b:
            try:
                c.order = max(0, min(9999, int(b.get('order'))))
            except (TypeError, ValueError):
                probs['order'] = 'A whole number.'
        if 'active' in b:
            on = str(b.get('active')).lower() in ('1', 'true')
            if not on and c.key == 'annual':
                probs['active'] = 'Annual leave is used by accruals, leave salary and the gratuity – it stays active.'
            else:
                c.active = on
        if 'key' in b and b.get('key') != c.key:
            probs['key'] = 'The key of a category does not change.'
        if 'like' in b and b.get('like') != c.like and not c.system:
            from .categories import SYSTEM
            if b.get('like') not in SYSTEM:
                probs['like'] = 'Choose the system category it behaves like.'
            else:
                c.like = b.get('like')
        if probs:
            return Response({'detail': 'Check the marked fields.', 'errors': probs}, status=400)
        c.save()
        n = M('calendars', 'leave_type').objects.filter(leave_category=c.key).count()
        return Response(_lcat(c, {c.key: n}))

    def delete(self, request, pk):
        from .models import LeaveCategory
        c = LeaveCategory.objects.filter(pk=pk).first()
        if c is None:
            return Response({'detail': 'Not found.'}, status=404)
        if c.system:
            return Response({'detail': 'A system category is not deleted – make it inactive instead.'}, status=409)
        n = M('calendars', 'leave_type').objects.filter(leave_category=c.key).count()
        if n:
            return Response({'detail': f'{n} leave types use this category – move them to another category first.'}, status=409)
        c.delete()
        return Response(status=204)


from AccessControl.access import in_my_locations as _in_locs   # v1.106.9 location-level restriction on the branch-filtered employee lists
