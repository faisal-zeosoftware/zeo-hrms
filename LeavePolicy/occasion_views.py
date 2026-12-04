"""v1.87.0 (#202) – Leave › Setup › Leave grants: occasions, Run now, the grants waiting for approval.

GET    api/occasions/                    occasions + options (kinds, date fields, leave types, categories, departments, branches)
POST   api/occasions/ {…}                add an occasion (no grant for days before it is made unless "starts_on" is given)
PUT    api/occasions/<id>/ {…}           change it;  DELETE api/occasions/<id>/  delete it (its grants stay)
POST   api/occasions/run/ {from, to, occasion?, preview}   who gets what (preview) / give it
GET    api/occasion-grants/?status=      the grants (pending first)
POST   api/occasion-grants/<id>/ {approve: true|false, note}
"""
from datetime import date

from django.apps import apps
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from Translations.i18n import tr
from zeo.tz import today as _zt_today

from . import occasions as O
from .models import LeaveGrant, LeaveOccasion
from .views import READ, WRITE, _ctx, person

M = apps.get_model
FIELDS = ('name', 'kind', 'leave_type_id', 'days', 'pay', 'date_field', 'repeat', 'event_date', 'period', 'category_ids', 'department_ids',
          'branch_ids', 'within', 'within_days', 'once_a_year', 'needs_approval', 'notify', 'starts_on', 'active')


def _can(request, codes):
    c = _ctx(request)
    return c.admin or bool(c.codes & codes)


def _row(o, names):
    d = {k: getattr(o, k) for k in FIELDS}
    d['id'] = o.pk
    d['kind_label'] = tr(o.get_kind_display())
    d['leave_type'] = names.get(o.leave_type_id, '')
    d['pay_label'] = O.pay_label(o.pay)
    d['granted'] = o.grants.exclude(status='rejected').count()
    return d


def _ids(v):
    out = []
    for x in v or []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def _clean(d, inst=None):
    bad, v = {}, {}
    v['name'] = ' '.join(str(d.get('name') or '').split())[:120]
    if not v['name']:
        bad['name'] = [tr('Give the occasion a name.')]
    v['kind'] = d.get('kind')
    if v['kind'] not in dict(LeaveOccasion.KINDS):
        bad['kind'] = [tr('Choose the occasion.')]
    lt = M('calendars', 'leave_type').objects.filter(pk=d.get('leave_type_id') or 0).first()
    if lt is None:
        bad['leave_type_id'] = [tr('Choose the leave type.')]
    else:
        v['leave_type_id'] = lt.pk
    try:
        v['days'] = float(d.get('days'))
        if v['days'] <= 0 or v['days'] > 60 or (v['days'] * 2) != int(v['days'] * 2):
            raise ValueError
    except (TypeError, ValueError):
        bad['days'] = [tr('Give the days: more than 0, whole or half days, at most 60.')]
    v['pay'] = d.get('pay') if d.get('pay') in ('paid', 'unpaid') else 'type'
    v['date_field'] = str(d.get('date_field') or '')[:120]
    v['repeat'] = 'once' if d.get('repeat') == 'once' else 'yearly'
    if v['kind'] == 'wedding' and not d.get('repeat'):
        v['repeat'] = 'once'
    if v['kind'] in ('custom_date', 'wedding') and not v['date_field']:
        if v['kind'] == 'wedding':
            v['date_field'] = 'custom:Marriage date'
        else:
            bad['date_field'] = [tr('Choose the employee date field.')]
    if v['date_field'] and v['date_field'] not in {f['key'] for f in O.date_fields()}:
        bad['date_field'] = [tr('There is no employee date field "{0}" – add it in Settings › Employee fields (type Date).', v['date_field'].replace('custom:', ''))]
    ev = d.get('event_date')
    v['event_date'] = date.fromisoformat(str(ev)[:10]) if ev else None
    if v['kind'] == 'event' and not v['event_date']:
        bad['event_date'] = [tr('Give the date of the event.')]
    v['period'] = 'quarter' if d.get('period') == 'quarter' else 'month'
    for k in ('category_ids', 'department_ids', 'branch_ids'):
        v[k] = _ids(d.get(k))
    v['within'] = d.get('within') if d.get('within') in ('month', 'days') else 'none'
    try:
        v['within_days'] = int(d.get('within_days')) if d.get('within_days') not in (None, '') else None
    except (TypeError, ValueError):
        bad['within_days'] = [tr('Give a whole number of days.')]
    if v['within'] == 'days' and not v.get('within_days'):
        bad['within_days'] = [tr('Give the days to use the grant in.')]
    for k, dflt in (('once_a_year', True), ('needs_approval', False), ('notify', True), ('active', True)):
        x = d.get(k, dflt)
        v[k] = x if isinstance(x, bool) else str(x).lower() in ('1', 'true', 'yes', 'on')
    so = d.get('starts_on')
    v['starts_on'] = date.fromisoformat(str(so)[:10]) if so else (inst.starts_on if inst else _zt_today())
    return v, bad


class OccasionsView(APIView):
    zeo_model = LeaveOccasion   # v1.106.9 ZEO Developer: scripts create / change it through this screen
    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        if not _can(request, READ):
            return Response({'detail': tr('Only HR sees leave grants.')}, status=403)
        LT = M('calendars', 'leave_type')
        names = dict(LT.objects.values_list('id', 'name'))
        rows = [_row(o, names) for o in LeaveOccasion.objects.all()]
        opts = {'kinds': [{'value': k, 'label': tr(l)} for k, l in LeaveOccasion.KINDS],
                'pay': [{'value': k, 'label': tr(l)} for k, l in LeaveOccasion.PAY],
                'date_fields': O.date_fields(),
                'leave_types': [{'id': i, 'name': _ltn.get(i, n), 'type': t} for _ltn in [__import__('LeavePolicy.views', fromlist=['lt_names']).lt_names(LT.objects.all())]
                                for i, n, t in LT.objects.order_by('name').values_list('id', 'name', 'type')],   # v1.106.13 the branch when a name repeats
                'categories': [{'id': x.pk, 'name': x.ctgry_title} for x in M('OrganisationManager', 'ctgry_master').objects.all()],
                'departments': [{'id': x.pk, 'name': x.dept_name} for x in M('OrganisationManager', 'dept_master').objects.all()],
                'branches': [{'id': x.pk, 'name': x.branch_name} for x in M('OrganisationManager', 'brnch_mstr').objects.all()]}
        return Response({'occasions': rows, 'options': opts, 'pending': LeaveGrant.objects.filter(status='pending').count()})

    def post(self, request, pk=None):
        if not _can(request, WRITE):
            return Response({'detail': tr('Only HR changes leave grants.')}, status=403)
        v, bad = _clean(request.data)
        if bad:
            return Response(bad, status=400)
        o = LeaveOccasion.objects.create(**v)
        return Response(_row(o, dict(M('calendars', 'leave_type').objects.values_list('id', 'name'))), status=201)

    def put(self, request, pk=None):
        if not _can(request, WRITE):
            return Response({'detail': tr('Only HR changes leave grants.')}, status=403)
        o = LeaveOccasion.objects.filter(pk=pk).first()
        if o is None:
            return Response({'detail': tr('Not found.')}, status=404)
        v, bad = _clean(request.data, o)
        if bad:
            return Response(bad, status=400)
        for k, x in v.items():
            setattr(o, k, x)
        o.save()
        return Response(_row(o, dict(M('calendars', 'leave_type').objects.values_list('id', 'name'))))

    def delete(self, request, pk=None):
        if not _can(request, WRITE):
            return Response({'detail': tr('Only HR changes leave grants.')}, status=403)
        LeaveOccasion.objects.filter(pk=pk).delete()
        return Response(status=204)


class RunView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _can(request, WRITE):
            return Response({'detail': tr('Only HR gives leave grants.')}, status=403)
        d = request.data
        t = _zt_today()
        try:
            a = date.fromisoformat(str(d.get('from') or t.isoformat())[:10])
            b = date.fromisoformat(str(d.get('to') or t.isoformat())[:10])
        except ValueError:
            return Response({'detail': tr('Give the dates.')}, status=400)
        if b < a or (b - a).days > 366:
            return Response({'detail': tr('Choose at most one year, from an earlier to a later date.')}, status=400)
        occ = LeaveOccasion.objects.filter(pk=d.get('occasion')).first() if d.get('occasion') else None
        preview = str(d.get('preview', True)).lower() in ('1', 'true', 'yes')
        r = O.run(a, b, user_id=request.user.pk, preview=preview, occasion=occ)
        return Response({**r, 'preview': preview, 'count': len(r['rows'])})


class GrantListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        if not _can(request, READ):
            return Response({'detail': tr('Only HR sees leave grants.')}, status=403)
        c = _ctx(request)
        qs = LeaveGrant.objects.select_related('occasion').all()
        st = request.query_params.get('status')
        if st:
            qs = qs.filter(status=st)
        rows = list(qs.order_by('status', '-occasion_date', '-id')[:500])
        E = M('EmpManagement', 'emp_master')
        emps = {e.pk: e for e in E.objects.filter(pk__in={r.employee_id for r in rows})}
        if c.branches is not None and not c.admin:
            rows = [r for r in rows if emps.get(r.employee_id) and emps[r.employee_id].emp_branch_id_id in c.branches]
        names = dict(M('calendars', 'leave_type').objects.values_list('id', 'name'))
        return Response([{'id': g.pk, 'occasion': g.occasion.name if g.occasion else tr('HR grant'), 'employee_id': g.employee_id,
                          'employee': person(emps.get(g.employee_id)), 'leave_type': names.get(g.leave_type_id, ''), 'days': g.days,
                          'pay': O.pay_label(g.pay), 'date': g.occasion_date, 'status': g.status, 'status_label': tr(g.get_status_display()),
                          'expires_on': g.expires_on, 'used': g.used, 'lapsed': g.lapsed, 'reason': g.reason} for g in rows])

    def post(self, request, pk=None):
        if not _can(request, WRITE | {'change_emp_leave_balance'}):
            return Response({'detail': tr('Only HR approves leave grants.')}, status=403)
        g = LeaveGrant.objects.filter(pk=pk).select_related('occasion').first()
        if g is None:
            return Response({'detail': tr('Not found.')}, status=404)
        if g.status != 'pending':
            return Response({'detail': tr('This grant is decided already.')}, status=400)
        ok = str(request.data.get('approve', True)).lower() in ('1', 'true', 'yes')
        O.decide(g, ok, request.user.pk, str(request.data.get('note') or ''))
        return Response({'id': g.pk, 'status': g.status})
