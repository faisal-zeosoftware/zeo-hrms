"""v1.79.8 (#209) – payroll rule options API, mounted at /payroll-plus/:
GET api/pay-rules/                      every payroll rule with its options and, for the current month, what it means in words
GET PUT api/pay-rules/<id>/options/     {salary_period: month | window, pay_next_month: bool, frequency: monthly | weekly | biweekly | semimonthly,
                                        first_start, pay_days_after}  (v1.80.2 #217); GET ?year=&month= describes that month
"""
from django.apps import apps
from rest_framework.response import Response

from Translations.i18n import tr
from zeo.tz import today

from . import payrules as PR
from .views import Base

READ = {'view_paystructure', 'change_paystructure', 'add_paystructure'}
WRITE = {'change_paystructure', 'add_paystructure'}


def _ps():
    return apps.get_model('PayrollManagement', 'PayStructure')


def _row(ps, y, m):
    o = PR.options(ps)
    who = []
    for rel in ('branch', 'department', 'category', 'designation'):
        try:
            who += [str(x) for x in getattr(ps, rel).all()[:6]]
        except Exception:   # noqa: BLE001
            pass
    ids = {}
    for rel in ('branch', 'department', 'category', 'designation'):
        try:
            ids[rel] = list(getattr(ps, rel).values_list('pk', flat=True))
        except Exception:   # noqa: BLE001
            ids[rel] = []
    return {'id': ps.pk, 'who': ', '.join(who) or tr('The whole company'), 'cycle': ps.attendance_cycle_type, **ids,
            'fixed_days': ps.fixed_working_days, 'working_days': list(ps.working_days or []), 'overtime_source': ps.overtime_source,
            'start_month': ps.payroll_start_month.isoformat() if ps.payroll_start_month else None,
            'cutoff_day': ps.cycle_end_day, 'payday': ps.payday, 'salary_days': ps.salary_calculation_type,
            'salary_period': o['salary_period'], 'pay_next_month': o['pay_next_month'], 'month': PR.describe(ps, y, m),
            # v1.107.2 (F-07/F-20): overtime rate basis
            'ot_basis': o['ot_basis'], 'ot_components': o['ot_components'], 'ot_hours_basis': o['ot_hours_basis'],
            'ot_fixed_days': o['ot_fixed_days'], 'ot_hours_per_day': o['ot_hours_per_day'],
            # v1.80.2 (#217): the working week from the weekend calendar; the pay frequency (a pay calendar for the rule)
            'weekend': [tr(d) for d in PR.DAYS if d in PR.weekend_off(None, ps)], 'work_week': PR.work_week(None, ps), **PR.frequency(ps)}


class PayRulesView(Base):
    def get(self, request):
        if not self.can(READ):
            return Response({'detail': tr('You may not see the payroll rules.')}, status=403)
        d = today()
        return Response([_row(ps, d.year, d.month) for ps in _ps().objects.all().order_by('pk')])


class PayRuleOptionsView(Base):
    def get(self, request, pk):
        if not self.can(READ):
            return Response({'detail': tr('You may not see the payroll rules.')}, status=403)
        ps = _ps().objects.filter(pk=pk).first()
        if ps is None:
            return Response({'detail': tr('Not found.')}, status=404)
        d = today()
        try:
            y, m = int(request.GET.get('year') or d.year), int(request.GET.get('month') or d.month)
        except ValueError:
            y, m = d.year, d.month
        return Response(_row(ps, y, m))

    def put(self, request, pk):
        if not self.can(WRITE):
            return Response({'detail': tr('You may not change the payroll rules.')}, status=403)
        ps = _ps().objects.filter(pk=pk).first()
        if ps is None:
            return Response({'detail': tr('Not found.')}, status=404)
        sp = request.data.get('salary_period')
        if sp is not None and sp not in ('month', 'window'):
            return Response({'salary_period': tr('Choose the whole month or the cut-off window.')}, status=400)
        nm = request.data.get('pay_next_month')
        PR.save_options(ps.pk, salary_period=sp, pay_next_month=None if nm is None else str(nm).lower() in ('1', 'true', 'yes', 'on'))
        _ot = {k: request.data[k] for k in ('ot_basis', 'ot_components', 'ot_hours_basis', 'ot_fixed_days', 'ot_hours_per_day')
               if k in request.data}
        if _ot:   # v1.107.2 (F-07/F-20)
            try:
                PR.save_overtime(ps.pk, _ot)
            except ValueError as e:
                return Response({'overtime': str(e), 'detail': str(e)}, status=400)
        if 'frequency' in request.data:   # v1.80.2 (#217)
            try:
                PR.save_frequency(ps, request.data.get('frequency'), request.data.get('first_start'), request.data.get('pay_days_after'),
                                  _row(ps, today().year, today().month)['who'])
            except ValueError as e:
                return Response({'frequency': str(e), 'detail': str(e)}, status=400)
        d = today()
        return Response(_row(ps, d.year, d.month))
