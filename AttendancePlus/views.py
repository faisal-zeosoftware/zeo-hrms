"""AttendancePlus API (v1.12.0) – mounted at /attendance-plus/api/ (ADMS device endpoints at /iclock/)."""
from datetime import timedelta

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status as st, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import engine as E
from . import models as M
from . import serializers as SER
from . import services as S
from .access import (APPermission, branch_ok, c, can_see_employee, hr_employee_ids, hr_for_employee, is_hr, me,
                     team_ids, visible_employee_ids)
from Translations.i18n import tr  # v1.15.0 language packs: messages in the user's language


def refused(exc):
    return Response({'detail': str(exc)}, status=getattr(exc, 'code', 400))


def _emp(emp_id):
    from EmpManagement.models import emp_master
    return get_object_or_404(emp_master.objects.select_related('emp_branch_id', 'users'), pk=emp_id)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


BACKGROUND_PUNCHES = 1000   # v1.79.1 more punches than this are saved in the background (the window shows the count)

class APViewSet(viewsets.ModelViewSet):
    zeo_access = False
    zeo_scope = False
    permission_classes = [APPermission]
    filter_params = {}
    employee_field = None
    branch_field = None
    hr_only_read = False

    def get_queryset(self):
        qs = super().get_queryset()
        for param, lookup in self.filter_params.items():
            val = self.request.query_params.get(param)
            if val not in (None, ''):
                if val.lower() in ('true', 'false'):
                    val = val.lower() == 'true'
                qs = qs.filter(**{lookup: val.split(',') if lookup.endswith('__in') else val})
        if self.employee_field:
            ids = visible_employee_ids(self.request)
            if ids is not None:
                qs = qs.filter(**{f'{self.employee_field}__in': ids})
            pick = getattr(c(self.request), 'pick', None)
            if pick and self.request.method in ('GET', 'HEAD', 'OPTIONS'):
                # v1.67.18 (checklist 33.6): the branches ticked in the top bar narrow these lists for administrators too (the
                # screens' own Branch filter is gone – one branch filter)
                from AccessControl.access import emp_ids_in_branches
                qs = qs.filter(**{f'{self.employee_field}__in': emp_ids_in_branches(pick)})
        elif self.branch_field:
            x = c(self.request)
            if not x.admin and x.branches is not None:
                qs = qs.filter(Q(**{f'{self.branch_field}__in': x.branches}) | Q(**{f'{self.branch_field}__isnull': True}))
        return qs

    def list(self, request, *args, **kwargs):
        # v1.26.0: the employees of all rows in one query (the serializer read them one row at a time)
        qs = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(qs)
        items = page if page is not None else list(qs)
        ctx = self.get_serializer_context()
        try:
            from .serializers import _emp_map
            ids = list({getattr(o, 'employee_id', None) for o in items} - {None})
            if ids:
                _emp_map(ctx, ids)
        except Exception:
            pass
        ser = self.get_serializer_class()(items, many=True, context=ctx)
        return self.get_paginated_response(ser.data) if page is not None else Response(ser.data)

    def _check_branch(self, serializer):
        if self.branch_field:
            b = serializer.validated_data.get(self.branch_field, getattr(serializer.instance, self.branch_field, None))
            if not branch_ok(self.request, b):
                raise PermissionDenied(tr('You can only set this up for your own branches.'))

    def perform_create(self, serializer):
        self._check_branch(serializer)
        serializer.save()

    def perform_update(self, serializer):
        self._check_branch(serializer)
        serializer.save()

    def perform_destroy(self, instance):
        if self.branch_field and not branch_ok(self.request, getattr(instance, self.branch_field)):
            raise PermissionDenied(tr('You can only delete records of your own branches.'))
        instance.delete()


# ----------------------------------------------------------------------------- setup
class RuleViewSet(APViewSet):
    queryset = M.AttendanceRule.objects.all()
    serializer_class = SER.RuleSerializer
    filter_params = {'scope': 'scope', 'active': 'is_active', 'branch': 'branch_id'}
    branch_field = 'branch_id'

    def get_queryset(self):
        # v1.22.0 branch rights: rules without a branch (company / department / category / employee) pass the branch
        # filter; employee rules must also belong to an employee of the user's branches
        qs = super().get_queryset()
        x = c(self.request)
        if not x.admin and x.branches is not None:
            from AccessControl.access import emp_ids_in_branches
            qs = qs.exclude(Q(scope='employee') & ~Q(employee_id__in=emp_ids_in_branches(x.branches)))
        return qs

    def _check_branch(self, serializer):
        """Branch-restricted HR: branch rules of their branches and employee rules of their employees only;
        company / department / category rules need an HR user for all branches."""
        g = lambda k: serializer.validated_data.get(k, getattr(serializer.instance, k, None))  # noqa: E731
        scope = g('scope') or 'company'
        x = c(self.request)
        if x.admin or x.branches is None:
            return
        if scope == 'branch' and branch_ok(self.request, g('branch_id')):
            return
        if scope == 'employee' and g('employee_id') and hr_for_employee(self.request, g('employee_id')):
            return
        raise PermissionDenied(tr('You can only set up rules for your own branches or their employees. '
                               'Company, department and category rules are set up by HR for all branches.'))

    def perform_destroy(self, instance):
        x = c(self.request)
        if not (x.admin or x.branches is None or (instance.scope == 'branch' and branch_ok(self.request, instance.branch_id))
                or (instance.scope == 'employee' and instance.employee_id and hr_for_employee(self.request, instance.employee_id))):
            raise PermissionDenied(tr('You can only delete rules of your own branches.'))
        instance.delete()

    @action(detail=False, methods=['get'])
    def effective(self, request):
        """The rule and the shift that apply to an employee on a day (for the rules screen / ESS)."""
        emp_id = request.query_params.get('employee') or (me(request) and me(request).id)
        if not emp_id or not can_see_employee(request, emp_id):
            raise PermissionDenied(tr('You can only look at your own or your team\'s rules.'))
        e = _emp(emp_id)
        day = E.as_date(request.query_params.get('date') or E.today())
        r = E.rule_for(e)
        sh = E.shift_info(e, day, r)
        return Response({'rule': SER.RuleSerializer(r).data if r.id else {'name': r.name, 'id': None},
                         'shift': {k: (E.local(v).isoformat() if hasattr(v, 'tzinfo') and v else v) for k, v in (sh or {}).items()},
                         'methods': [{'value': k, 'label': v} for k, v in M.METHODS]})


class IPViewSet(APViewSet):
    queryset = M.IPRestriction.objects.all()
    serializer_class = SER.IPSerializer
    filter_params = {'branch': 'branch_id', 'active': 'is_active'}
    branch_field = 'branch_id'
    hr_only_read = True
    self_service_actions = {'my_ip'}

    @action(detail=False, methods=['get'])
    def my_ip(self, request):
        e = me(request)
        ip = S.client_ip(request)
        ok, msg = S.ip_allowed(e, ip) if e else (None, '')
        return Response({'ip': ip, 'allowed': ok, 'message': msg})


class DeviceViewSet(APViewSet):
    queryset = M.Device.objects.all()
    serializer_class = SER.DeviceSerializer
    filter_params = {'branch': 'branch_id', 'active': 'is_active', 'type': 'device_type'}
    branch_field = 'branch_id'
    hr_only_read = True

    @action(detail=False, methods=['get'])
    def unknown(self, request):
        """v1.107.2 (QA 7/16) devices that call ZEO but are not registered (or are switched off) – their punches wait on the device
        and come in once it is registered here"""
        from django.conf import settings as _st
        from django.db import connection as _c
        rows = S.unknown_devices(_c.schema_name, cloud=bool(getattr(_st, 'ZEO_CLOUD', False)))
        return Response({'devices': rows, 'help': tr('Register the serial number on Attendance › Devices (or switch the device on): '
                                                     'the device then sends every punch it keeps.')})

    def perform_create(self, serializer):
        super().perform_create(serializer)
        S.forget_unknown_device(serializer.instance.serial_number)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        S.forget_unknown_device(serializer.instance.serial_number)

    @action(detail=True, methods=['post'])
    def new_key(self, request, pk=None):
        d = self.get_object()
        if not branch_ok(request, d.branch_id):
            raise PermissionDenied(tr('You can only change devices of your own branches.'))
        d.api_key = M.new_token()
        d.save(update_fields=['api_key'])
        return Response(SER.DeviceSerializer(d).data)


class KioskViewSet(APViewSet):
    queryset = M.Kiosk.objects.all()
    serializer_class = SER.KioskSerializer
    filter_params = {'branch': 'branch_id', 'active': 'is_active'}
    branch_field = 'branch_id'
    hr_only_read = True

    @action(detail=True, methods=['post'])
    def new_token(self, request, pk=None):
        k = self.get_object()
        if not branch_ok(request, k.branch_id):
            raise PermissionDenied(tr('You can only change kiosks of your own branches.'))
        k.token = M.new_token()
        k.save(update_fields=['token'])
        return Response(SER.KioskSerializer(k).data)


# ----------------------------------------------------------------------------- punches
class PunchViewSet(APViewSet):
    queryset = M.Punch.objects.select_related('device', 'kiosk').all()
    serializer_class = SER.PunchSerializer
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    filter_params = {'employee': 'employee_id', 'date': 'work_date', 'from': 'work_date__gte', 'to': 'work_date__lte',
                     'source': 'source', 'void': 'is_void', 'device': 'device_id', 'kiosk': 'kiosk_id'}
    employee_field = 'employee_id'
    self_service_actions = {'punch', 'my_status', 'my_qr', 'set_pin'}
    http_method_names = ['get', 'post', 'head', 'options']

    def create(self, request, *args, **kwargs):
        """HR manual punch for an employee (source = manual)."""
        emp_id = request.data.get('employee_id')
        if not emp_id or not hr_for_employee(request, emp_id):
            raise PermissionDenied(tr('Only HR of the employee\'s branch can add punches for an employee.'))
        try:
            ts = S._parse_dt(request.data.get('ts'))
        except S.Refused as exc:
            return refused(exc)
        if not ts:
            raise ValidationError({'ts': tr('Give the punch date and time.')})
        kind = request.data.get('kind') or 'auto'
        if kind not in dict(M.PUNCH_KINDS):
            raise ValidationError({'kind': tr('Unknown punch type.')})
        p, created = E.add_punch(_emp(emp_id), ts, kind, 'manual', user_id=request.user.id, note=request.data.get('note') or '',
                                 check=False)
        return Response(SER.PunchSerializer(p).data, status=201 if created else 200)

    @action(detail=False, methods=['post'])
    def punch(self, request):
        """Clock in / out / break / lunch for yourself (web, mobile, biometric selfie, site QR).
        HR (or an HR-registered shared device login) may punch for an employee of their branches."""
        x = c(request)
        target = request.data.get('employee') or request.data.get('employee_id')
        e = x.emp
        if target and (e is None or str(target) != str(e.id)):
            if not hr_for_employee(request, target):
                raise PermissionDenied(tr('You can only punch for yourself.'))
            e = _emp(target)
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        kind = request.data.get('kind') or 'auto'
        if kind not in dict(M.PUNCH_KINDS):
            raise ValidationError({'kind': tr('Unknown punch type.')})
        method = (request.data.get('source') or request.data.get('method') or 'web').lower()
        if method not in ('web', 'mobile', 'biometric', 'qr'):
            raise ValidationError({'source': tr('Use web, mobile, biometric or qr here (kiosks and devices have their own endpoints).')})
        kiosk = None
        rule = E.rule_for(e)
        lat, lng = request.data.get('lat') or request.data.get('latitude'), request.data.get('lng') or request.data.get('longitude')
        photo = request.FILES.get('photo') or request.data.get('photo') or None
        try:
            from calendars.face_utils import convert_base64_to_file
            photo = convert_base64_to_file(photo, 'punch') if photo else None
        except Exception:
            pass
        verified = 'login'
        try:
            if method == 'qr':
                kiosk = S.kiosk_from_site_qr(request.data.get('site_qr'))
                verified = 'qr'
            if method == 'biometric':
                face = request.FILES.get('face_photo') or request.data.get('face_photo') or photo
                if not face:
                    raise S.Refused('Take a face photo to punch with face recognition.')
                from calendars import face_utils
                enc = face_utils.get_face_encoding(face_utils.convert_base64_to_file(face, 'face'))
                if not enc or not face_utils.verify_face(e.face_encoding, enc):
                    raise S.Refused('Your face did not match the registered face. Try again in good light or ask HR to register your face.', 403)
                verified = 'face'
            geo = S.check_punch(e, rule, method, ip=S.client_ip(request), lat=lat, lng=lng, photo=photo)
            p, created = E.add_punch(e, None, kind, method, kiosk=kiosk, device_ref=request.data.get('device_id') or '',
                                     ip=S.client_ip(request), lat=lat or None, lng=lng or None,
                                     location=request.data.get('location') or '', photo=photo, verified_by=verified,
                                     user_id=request.user.id)
            if created:   # v1.69.0: a repeated punch (same minute) returns the first one – its geofence result is kept, not overwritten
                p.geofence_ok = geo
                p.save(update_fields=['geofence_ok'])
        except (S.Refused, E.PunchError) as exc:
            return refused(exc)
        day = M.AttendanceDay.objects.filter(employee_id=e.id, date=p.work_date).first()
        return Response({'detail': tr('{0} recorded at {1:%H:%M}.', dict(M.PUNCH_KINDS).get(p.resolved_kind or p.kind), E.local(p.ts)),
                         'punch': SER.PunchSerializer(p).data, 'day': SER.DaySerializer(day).data if day else None},
                        status=201 if created else 200)

    @action(detail=False, methods=['get'])
    def my_status(self, request):
        """Current state for the punch buttons: what the next punch is, today's punches, breaks."""
        x = c(request)
        target = request.query_params.get('employee')
        e = x.emp
        if target and (e is None or str(target) != str(e.id)):
            if not can_see_employee(request, target):
                raise PermissionDenied(tr('You can only see your own attendance.'))
            e = _emp(target)
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        rule = E.rule_for(e)
        day = E.work_date_for(e, E.now(), rule)
        ps = E.resolve_kinds(list(M.Punch.objects.filter(employee_id=e.id, work_date=day, is_void=False).order_by('ts')))
        on_break = None
        for p in ps:
            if p.resolved_kind in ('break_out', 'lunch_out'):
                on_break = p.resolved_kind
            elif p.resolved_kind in ('break_in', 'lunch_in', 'out'):
                on_break = None
        nk = E.next_kind(e.id, day)
        d = M.AttendanceDay.objects.filter(employee_id=e.id, date=day).first()
        sh = E.shift_info(e, day, rule)
        return Response({
            'employee_id': e.id, 'work_date': day, 'next': nk, 'clocked_in': nk == 'out', 'on_break': on_break,
            'punches': SER.PunchSerializer(ps, many=True).data, 'day': SER.DaySerializer(d).data if d else None,
            'shift': ({'name': sh.get('name'), 'start': E.local(sh['start']).strftime('%H:%M') if sh.get('start') else '',
                       'end': E.local(sh['end']).strftime('%H:%M') if sh.get('end') else '', 'off': sh.get('off')} if sh else None),
            'methods': rule.allowed_methods or [m for m in M.METHOD_KEYS if m not in ('import', 'correction', 'manual')],
            'require_gps': rule.require_gps or rule.require_geofence, 'require_selfie': rule.require_selfie, 'require_ip': rule.require_ip,
        })

    @action(detail=False, methods=['get'])
    def my_qr(self, request):
        """Badge QR text for the employee (yourself, or any employee for HR) – show it as a QR code."""
        target = request.query_params.get('employee')
        e = me(request)
        if target and (e is None or str(target) != str(e.id)):
            if not hr_for_employee(request, target):
                raise PermissionDenied(tr('You can only see your own QR badge.'))
            e = _emp(target)
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        return Response({'employee_id': e.id, 'employee_code': e.emp_code, 'qr': S.employee_qr(e)})

    @action(detail=False, methods=['post'])
    def reset_qr(self, request):
        emp_id = request.data.get('employee')
        if not emp_id or not hr_for_employee(request, emp_id):
            raise PermissionDenied(tr('Only HR can cancel QR badges.'))
        k = S.employee_key(int(emp_id))
        k.qr_version += 1
        k.save(update_fields=['qr_version', 'updated_at'])
        return Response({'detail': tr('The old QR badge no longer works. Print the new one.'), 'qr': S.employee_qr(_emp(emp_id))})

    @action(detail=False, methods=['post'])
    def set_pin(self, request):
        target = request.data.get('employee')
        e = me(request)
        if target and (e is None or str(target) != str(e.id)):
            if not hr_for_employee(request, target):
                raise PermissionDenied(tr('You can only set your own kiosk PIN.'))
            e = _emp(target)
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        try:
            S.set_pin(e.id, request.data.get('pin'))
        except S.Refused as exc:
            return refused(exc)
        own = me(request)   # v1.62.0 a PIN set by HR for somebody else is a start PIN; the employee's own PIN is theirs
        M.EmployeeKey.objects.filter(employee_id=e.id).update(pin_must_change=not (own is not None and own.id == e.id))
        return Response({'detail': tr('Kiosk PIN saved.')})

    @action(detail=True, methods=['post'])
    def void(self, request, pk=None):
        p = self.get_object()
        if not hr_for_employee(request, p.employee_id):
            raise PermissionDenied(tr('Only HR can remove punches.'))
        p.is_void = True
        p.void_reason = (request.data.get('reason') or 'Removed by HR')[:255]
        p.save(update_fields=['is_void', 'void_reason'])
        E.recompute_day(p.employee_id, p.work_date)
        return Response(SER.PunchSerializer(p).data)

    @action(detail=False, methods=['post'], url_path='import')
    def import_file(self, request):
        """Bulk import punches from CSV / Excel (columns employee_code, date, time, type).
        ?preview=1 (default) only checks the file; commit=1 saves the valid rows."""
        if not is_hr(request):
            raise PermissionDenied(tr('Only HR can import punches.'))
        f = request.FILES.get('file')
        if not f:
            raise ValidationError({'file': tr('Choose a CSV or Excel file with columns employee_code, date, time, type.')})
        try:
            rows = S.read_rows(f)
        except Exception:
            raise ValidationError({'file': tr('The file could not be read. Save it as CSV (UTF-8) or .xlsx.')})
        commit = str(request.data.get('commit') or request.query_params.get('commit') or '').lower() in ('1', 'true', 'yes')
        rows = S.expand_daily(rows)
        if len(rows) > BACKGROUND_PUNCHES:   # v1.79.1 a large file is checked / saved in the background with the count
            from DataTools import import_jobs as J
            from . import import_tasks  # noqa: F401 – registers the task
            allowed = hr_employee_ids(request)
            job = J.start_task(request, 'AttendancePlus.import_tasks:punches', rows, {'allowed_ids': sorted(allowed) if allowed is not None else None, 'commit': commit,
                                                                         'page': request.data.get('page') or '/main-sidebar/attendance-plus/punch-import'},
                               label='Punches', dry=not commit)
            return Response({'job': J.public(job)}, status=202)
        res = S.import_punches(rows, commit=commit, user_id=request.user.id, allowed_ids=hr_employee_ids(request))
        tot = {k: sum(1 for r in res if r['status'] == k) for k in ('ok', 'duplicate', 'error', 'imported')}
        # v1.26.0: a month of daily rows is tens of thousands of punches – send the errors and the first rows only
        note = res[0].get('note', '') if res else ''
        shown = [r for r in res if r['status'] == 'error'][:1000] + [r for r in res if r['status'] != 'error'][:300]
        shown.sort(key=lambda r: r['row'])
        return Response({'committed': commit, 'totals': tot, 'rows': shown, 'total_rows': len(res), 'note': note})


# ----------------------------------------------------------------------------- daily results
def _any_date(v):
    """v1.62.1: a date as yyyy-mm-dd or dd/mm/yyyy (None when empty; ValueError when not a date)."""
    from datetime import datetime as _dt
    if v in (None, ''):
        return None
    s = str(v).strip()[:10]
    for f in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return _dt.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError(s)


class DayViewSet(APViewSet):
    queryset = M.AttendanceDay.objects.all()
    serializer_class = SER.DaySerializer
    filter_params = {'employee': 'employee_id', 'date': 'date', 'from': 'date__gte', 'to': 'date__lte', 'status': 'status__in',
                     'branch': 'branch_id', 'late': 'is_late', 'early': 'is_early', 'missing': 'missing_punch', 'night': 'is_night_shift'}
    employee_field = 'employee_id'
    http_method_names = ['get', 'post', 'head', 'options']
    self_service_actions = {'my_month'}

    def create(self, request, *args, **kwargs):
        raise PermissionDenied(tr('Daily results are calculated from punches. Use Recalculate or add a punch / correction.'))

    @action(detail=True, methods=['post'])
    def ask_recheck(self, request, pk=None):
        """v1.62.0 people – "Ask to recheck" on Daily attendance: the employee is asked (in-app notification and e-mail when
        configured) to confirm where they are now with a location recheck from the mobile app / My attendance – the same
        location recheck as the Recheck screen (calendars AttendanceRecheck). Only for a day that is clocked in and not out."""
        day = self.get_object()
        from EmpManagement.models import emp_master
        e = emp_master.objects.filter(pk=day.employee_id).first()
        if e is None:
            return Response({'detail': tr('Employee not found.')}, status=404)
        if not day.first_in or day.last_out:
            return Response({'detail': tr('A recheck is asked while the employee is at work: clocked in and not yet out.')}, status=400)
        name = ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)
        try:
            from zeo.module_helpers import notify
            notify(employee=e, title=tr('Please confirm your location'),
                   message=tr('HR asks you to confirm where you are now: open My attendance and press Recheck location ({0}).', day.date.strftime('%d/%m/%Y')),
                   notification_type='attendance', template_type='attendance_recheck')
        except Exception:
            pass
        sent_mail = False
        try:
            from calendars.models import Attendance
            from calendars.views import AttendanceRecheckViewSet
            att = Attendance.objects.filter(employee_id=e.pk, date=day.date).first()
            if att is not None:
                sent_mail = bool(AttendanceRecheckViewSet().send_recheckin_email(att))
        except Exception:
            sent_mail = False
        return Response({'detail': tr('{0} was asked to confirm the location.', name) + (' ' + tr('An e-mail was sent too.') if sent_mail else '')})

    @action(detail=False, methods=['get'])
    def my_month(self, request):
        """ESS: one month with a row for every day (status, in / out, late, early, OT, break) and totals."""
        target = request.query_params.get('employee')
        e = me(request)
        if target and (e is None or str(target) != str(e.id)):
            if not can_see_employee(request, target):
                raise PermissionDenied(tr('You can only see your own attendance.'))
            e = _emp(target)
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        t = E.today()
        y, mth = int(request.query_params.get('year') or t.year), int(request.query_params.get('month') or t.month)
        start = t.replace(year=y, month=mth, day=1)
        end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        have = {d.date: d for d in M.AttendanceDay.objects.filter(employee_id=e.id, date__range=(start, end))}
        last = min(end, t)
        d = start
        while d <= last:   # fill days not calculated yet
            if d not in have:
                have[d] = E.recompute_day(e, d, sync_calendar=False)
            d += timedelta(days=1)
        days = [SER.DaySerializer(have[k], context={}).data for k in sorted(have)]
        s = E.day_summary(e, start, end)
        ot = sum(x.ot_minutes + x.period_ot_minutes for x in have.values())
        return Response({'employee_id': e.id, 'employee_code': e.emp_code, 'year': y, 'month': mth, 'days': days,
                         'totals': dict(s, ot_minutes=ot)})

    @action(detail=False, methods=['get'])
    def board(self, request):
        """Daily board for HR / managers: who is in, out, late, absent, on leave or has a missing punch."""
        from EmpManagement.models import emp_master
        day = E.as_date(request.query_params.get('date') or E.today())
        ids = visible_employee_ids(request)
        if ids is not None and not is_hr(request) and not team_ids(request):
            raise PermissionDenied(tr('The daily board is for HR and managers.'))
        emps = emp_master.objects.filter(is_active=True)
        if ids is not None:
            emps = emps.filter(id__in=ids)
        b = request.query_params.get('branch')
        if b:
            emps = emps.filter(emp_branch_id=b)
        have = {d.employee_id: d for d in M.AttendanceDay.objects.filter(date=day, employee_id__in=emps.values('id'))}
        rows, counts = [], {}
        for e in emps.order_by('emp_code'):
            d = have.get(e.id) or E.recompute_day(e, day, sync_calendar=False)
            data = SER.DaySerializer(d, context={}).data
            state = d.status
            if state in ('present', 'half_day') and d.first_in and not d.last_out:
                state = 'in'
            elif state in ('present', 'half_day') and d.last_out:
                state = 'out'
            data['board_state'] = state
            counts[state] = counts.get(state, 0) + 1
            if d.is_late:
                counts['late'] = counts.get('late', 0) + 1
            rows.append(data)
        st_filter = request.query_params.get('state')
        if st_filter:
            rows = [r for r in rows if r['board_state'] == st_filter or (st_filter == 'late' and r['is_late'])]
        return Response({'date': day, 'counts': counts, 'rows': rows})

    @action(detail=False, methods=['get'])
    def missing(self, request):
        E.refresh_missing(visible_employee_ids(request))
        qs = self.get_queryset().filter(Q(missing_punch=True) | Q(status='missing_punch'))
        return Response(SER.DaySerializer(qs[:500], many=True).data)

    @action(detail=False, methods=['post'])
    def recompute(self, request):
        """HR: recalculate one employee (or all visible) for a date range (max 62 days)."""
        from EmpManagement.models import emp_master
        if not is_hr(request):
            raise PermissionDenied(tr('Only HR can recalculate attendance.'))
        # v1.62.1 (tester 30-10 item 195): a date the screen sends as dd/mm/yyyy (or any bad value) ended in a 500
        try:
            a = _any_date(request.data.get('from') or request.data.get('date')) or E.today()
            b = _any_date(request.data.get('to')) or a
        except ValueError:
            raise ValidationError({'from': tr('Enter the dates as dd/mm/yyyy.')})
        if b < a or (b - a).days > 62:
            raise ValidationError({'to': tr('Pick a range of up to 62 days.')})
        if b > E.today():       # v1.12.0: days after today are calculated when they come (no empty future rows)
            b = E.today()
        emp_id = request.data.get('employee')
        if isinstance(emp_id, dict):
            emp_id = emp_id.get('id')
        if emp_id not in (None, '') and not str(emp_id).isdigit():
            raise ValidationError({'employee': tr('Choose the employee from the list.')})
        ids = hr_employee_ids(request)
        if emp_id:
            if ids is not None and int(emp_id) not in ids:
                raise PermissionDenied(tr('This employee is not in your branches.'))
            emps = emp_master.objects.filter(pk=emp_id)
        else:
            emps = emp_master.objects.filter(is_active=True)
            if ids is not None:
                emps = emps.filter(id__in=ids)
        # v1.62.1 (tester 30-10 item 195): all employees for a month is ~1,500 employee-days (about 0.2 s each) – the
        # request ran for minutes and the web server ended it with an Internal Server Error; one bad day also stopped
        # the whole run. Now: more than 300 employee-days are recalculated in the background (as the punch import does),
        # and a day that cannot be calculated is logged and skipped.
        import logging
        log = logging.getLogger(__name__)
        todo = []
        for e in emps:
            d = a
            while d <= b:
                todo.append((e, d))
                d += timedelta(days=1)

        def _run(items):
            bad = 0
            for e, d in items:
                try:
                    E.recompute_day(e, d)
                except Exception:
                    bad += 1
                    log.exception('recompute %s %s', getattr(e, 'pk', e), d)
            return bad

        if len(todo) > 300:
            import threading
            from django.db import close_old_connections, connection as _c
            schema = _c.schema_name

            def _bg():
                close_old_connections()
                try:
                    _c.set_schema(schema)
                    _run(todo)
                finally:
                    close_old_connections()
            threading.Thread(target=_bg, daemon=True).start()
            return Response({'detail': tr('{0} employee-days are being recalculated in the background. Refresh the list in a few minutes.', len(todo)),
                             'count': len(todo), 'background': True}, status=st.HTTP_202_ACCEPTED)
        bad = _run(todo)
        n = len(todo) - bad
        msg = tr('Recalculated {0} employee-days.', n)
        if bad:
            msg += ' ' + tr('{0} days could not be calculated – see the server log.', bad)
        return Response({'detail': msg, 'count': n, 'failed': bad})


# ----------------------------------------------------------------------------- corrections
class CorrectionViewSet(APViewSet):
    queryset = M.CorrectionRequest.objects.all()
    serializer_class = SER.CorrectionSerializer
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    filter_params = {'employee': 'employee_id', 'status': 'status__in', 'from': 'date__gte', 'to': 'date__lte', 'kind': 'kind',
                     'branch': 'branch_id'}
    employee_field = 'employee_id'
    self_service_actions = {'create', 'manager_approve', 'manager_reject', 'hr_approve', 'hr_reject', 'cancel'}
    http_method_names = ['get', 'post', 'head', 'options']

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['team'] = team_ids(self.request) if not c(self.request).admin else None
        if c(self.request).admin:
            ctx['team'] = set(self.get_queryset().values_list('employee_id', flat=True))
        ctx['hr_ids'] = hr_employee_ids(self.request) if is_hr(self.request) else 'none'
        return ctx

    def get_queryset(self):
        qs = super().get_queryset()
        stage = self.request.query_params.get('stage')
        if stage == 'manager':
            x = c(self.request)
            qs = qs.filter(status='manager')
            if not x.admin:
                qs = qs.filter(employee_id__in=team_ids(self.request))
        elif stage == 'hr':
            qs = qs.filter(status='hr')
            ids = hr_employee_ids(self.request) if is_hr(self.request) else set()
            if ids is not None:
                qs = qs.filter(employee_id__in=ids)
        elif self.request.query_params.get('mine'):
            e = me(self.request)
            qs = qs.filter(employee_id=e.id if e else -1)
        return qs

    def create(self, request, *args, **kwargs):
        e = me(request)
        target = request.data.get('employee_id') or request.data.get('employee')
        by_hr = False
        if target and (e is None or str(target) != str(e.id)):
            if not hr_for_employee(request, target):
                raise PermissionDenied(tr('You can only request corrections for yourself.'))
            e, by_hr = _emp(target), True
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        # v1.49.0 regularisation reasons: proof photo / document and the monthly limit of the chosen reason
        from . import v149
        code = (request.data.get('reason_code') or '').strip()
        photo = request.FILES.get('photo') or request.data.get('photo') or None
        if photo and isinstance(photo, str):
            from calendars.face_utils import convert_base64_to_file
            photo = convert_base64_to_file(photo, 'regularise') if photo.startswith('data:') else None
        day = S.pdate(request.data.get('date')) if hasattr(S, 'pdate') else None
        if day is None:
            from django.utils.dateparse import parse_date
            day = parse_date(str(request.data.get('date') or '')) or E.local(E.now()).date()
        if code:
            v149.reasons()
            problem = v149.check_reason(e.id, code, day, bool(photo), bool(request.FILES.get('attachment')))
            if problem:
                return Response({'detail': tr(problem)}, status=400)
        try:
            cr = S.new_correction(e, request.data, request.user, by_hr=by_hr, attachment=request.FILES.get('attachment'))
        except S.Refused as exc:
            return refused(exc)
        if code or photo:
            cr.reason_code = code[:20]
            if photo:
                cr.photo = photo
            cr.save(update_fields=['reason_code', 'photo'])
        return Response(self.get_serializer(cr).data, status=201)

    def _obj(self, pk):
        return get_object_or_404(M.CorrectionRequest, pk=pk)

    def _decide(self, request, pk, stage, approve):
        cr = self._obj(pk)
        from EmpManagement.models import emp_master
        e = emp_master.objects.get(pk=cr.employee_id)
        x = c(request)
        if stage == 'manager':
            if not (x.admin or e.emp_reporting_manager_id == request.user.id):
                raise PermissionDenied(tr('Only the employee\'s reporting manager can approve at this stage.'))
            if x.emp and x.emp.id == e.id and not x.admin:
                raise PermissionDenied(tr('You cannot approve your own correction.'))
            fn = S.manager_decide
        else:
            if not hr_for_employee(request, e.id):
                raise PermissionDenied(tr('Only HR of the employee\'s branch can give the final approval.'))
            if x.emp and x.emp.id == e.id and not x.admin:
                raise PermissionDenied(tr('You cannot approve your own correction.'))
            fn = S.hr_decide
        note = request.data.get('note') or request.data.get('reason') or ''
        if not approve and len(str(note).strip()) < 3:
            raise ValidationError({'note': tr('Write why the correction is rejected.')})
        try:
            cr = fn(cr, request.user, approve, note)
        except S.Refused as exc:
            return refused(exc)
        return Response(self.get_serializer(cr).data)

    @action(detail=True, methods=['post'])
    def manager_approve(self, request, pk=None):
        return self._decide(request, pk, 'manager', True)

    @action(detail=True, methods=['post'])
    def manager_reject(self, request, pk=None):
        return self._decide(request, pk, 'manager', False)

    @action(detail=True, methods=['post'])
    def hr_approve(self, request, pk=None):
        return self._decide(request, pk, 'hr', True)

    @action(detail=True, methods=['post'])
    def hr_reject(self, request, pk=None):
        return self._decide(request, pk, 'hr', False)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        cr = self._obj(pk)
        e = me(request)
        if not (e and e.id == cr.employee_id) and not hr_for_employee(request, cr.employee_id):
            raise PermissionDenied(tr('You can only cancel your own requests.'))
        if cr.status not in ('manager', 'hr'):
            return Response({'detail': tr('Only requests waiting for approval can be cancelled.')}, status=400)
        cr.status = 'cancelled'
        cr.save(update_fields=['status', 'updated_at'])
        return Response(self.get_serializer(cr).data)


# ----------------------------------------------------------------------------- kiosk & devices (token auth)
class TokenView(APIView):
    zeo_access = False
    zeo_scope = False
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser, MultiPartParser, FormParser]


def _kiosk(request):
    tok = request.META.get('HTTP_X_KIOSK_TOKEN') or request.data.get('kiosk_token') if hasattr(request, 'data') else None
    tok = tok or request.query_params.get('token')
    k = M.Kiosk.objects.filter(token=tok, is_active=True).first() if tok else None
    if not k:
        raise S.Refused('This kiosk is not registered or was switched off. Ask HR for the kiosk link.', 401)
    M.Kiosk.objects.filter(pk=k.pk).update(last_seen=E.now())
    return k


class KioskInfoView(TokenView):
    def get(self, request):
        try:
            k = _kiosk(request)
        except S.Refused as exc:
            return refused(exc)
        out = {'name': k.name, 'allow_qr': k.allow_qr, 'allow_pin': k.allow_pin, 'allow_face': k.allow_face,
               'show_site_qr': k.show_site_qr, 'take_photo': k.take_photo, 'self_service': k.self_service, 'time': E.local(E.now()).strftime('%Y-%m-%d %H:%M:%S')}
        if k.show_site_qr:
            out['site_qr'], out['expires_in'] = S.site_qr(k)
        return Response(out)


class KioskPunchView(TokenView):
    def post(self, request):
        try:
            k = _kiosk(request)
            qr = request.data.get('qr') or request.data.get('barcode')
            if qr:
                if not k.allow_qr:
                    raise S.Refused('This kiosk does not accept badges / QR codes.', 403)
                e, how = S.employee_from_qr(qr), 'qr'
            elif request.data.get('employee_code') and request.data.get('pin'):
                if not k.allow_pin:
                    raise S.Refused('This kiosk does not accept PIN punches.', 403)
                e, how = S.employee_from_pin(request.data.get('employee_code'), request.data.get('pin')), 'pin'
            elif request.data.get('face_photo') and request.data.get('employee_code'):
                if not k.allow_face:
                    raise S.Refused('This kiosk does not use face recognition.', 403)
                from EmpManagement.models import emp_master
                from calendars import face_utils
                e = emp_master.objects.filter(emp_code__iexact=request.data.get('employee_code'), is_active=True).first()
                enc = face_utils.get_face_encoding(face_utils.convert_base64_to_file(request.data.get('face_photo'), 'face')) if e else None
                if not e or not enc or not face_utils.verify_face(e.face_encoding, enc):
                    raise S.Refused('Face not recognised. Try again or use your badge.', 403)
                how = 'face'
            else:
                raise S.Refused('Scan your badge / QR code, or enter your employee code and PIN.')
            if k.branch_id and e.emp_branch_id_id and k.branch_id != e.emp_branch_id_id:
                pass   # employees may punch at another branch's kiosk; the punch records the kiosk
            rule = E.rule_for(e)
            S.check_punch(e, rule, 'kiosk')
            kind = request.data.get('kind') or 'auto'
            if kind not in dict(M.PUNCH_KINDS):
                raise S.Refused('Unknown punch type.')
            shot = request.data.get('photo') or None   # v1.49.0 kiosk photo with every punch
            if k.take_photo and not shot:
                raise S.Refused('Look at the camera – the kiosk takes a photo with every punch.')
            if shot and isinstance(shot, str):
                from calendars.face_utils import convert_base64_to_file
                shot = convert_base64_to_file(shot, 'kiosk') if shot.startswith('data:') else None
            p, created = E.add_punch(e, None, kind, 'kiosk', kiosk=k, device_ref=k.name, ip=S.client_ip(request), verified_by=how)
            if shot and created and not p.photo:
                p.photo = shot
                p.save(update_fields=['photo'])
        except (S.Refused, E.PunchError) as exc:
            return refused(exc)
        name = ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)
        return Response({'detail': tr('{0}: {1} at {2:%H:%M}.', name, dict(M.PUNCH_KINDS).get(p.resolved_kind or p.kind), E.local(p.ts)),
                         'employee': name, 'kind': p.resolved_kind or p.kind, 'time': E.local(p.ts).strftime('%H:%M')},
                        status=201 if created else 200)


class DevicePushView(TokenView):
    """Generic JSON push: header X-Device-Key (or api_key), body {"punches": [{"pin"|"employee_code", "time", "type"}]}."""

    def post(self, request):
        if not isinstance(request.data, dict):   # v1.106.13 (QA 7/16) a list or text body answered 500
            return Response({'detail': tr('Send a JSON object: {"punches": [{"pin", "time", "type"}]}.')}, status=400)
        key = request.META.get('HTTP_X_DEVICE_KEY') or request.data.get('api_key')
        d = M.Device.objects.filter(api_key=key, is_active=True).first() if key else None
        if not d:
            return Response({'detail': tr('Unknown or inactive device key.')}, status=401)
        rows = []
        for r in request.data.get('punches') or []:
            rows.append((r.get('pin') or r.get('employee_code') or '', r.get('time') or r.get('timestamp') or '', r.get('type') or r.get('status') or ''))
        if not rows:
            return Response({'detail': tr('Send a list "punches" with pin, time (YYYY-MM-DD HH:MM:SS) and type.')}, status=400)
        return Response(S.device_punches(d, rows, S.client_ip(request)))


# ---- ZKTeco ADMS (iclock) ------------------------------------------------------------
def _plain(text, code=200):
    return HttpResponse(text, content_type='text/plain', status=code)


def _device_tz_hours(device):
    """v1.106.16 (QA 7/16 again) the hours from UTC of the device's branch (else the company) – the handshake always said 4, so a
    device of a company in Saudi Arabia, Qatar, Bahrain or Kuwait (UTC+3) set its clock one hour wrong. Half hours as 5.5 (India)."""
    try:
        from datetime import datetime
        from zeo.tz import branch_zone_name, zone
        off = datetime.now(zone(branch_zone_name(getattr(device, 'branch_id', None)) or 'Asia/Dubai')).utcoffset()
        h = off.total_seconds() / 3600 if off is not None else 4
        return int(h) if float(h).is_integer() else h
    except Exception:   # noqa: BLE001
        return 4


class ADMSView(TokenView):
    parser_classes = []

    def _device(self, request):
        sn = request.query_params.get('SN') or request.query_params.get('sn')
        d = M.Device.objects.filter(serial_number=sn, is_active=True).first() if sn else None
        if d:
            S.device_seen(d, S.client_ip(request))
        elif sn:   # v1.107.2 (QA 7/16) a device of this company that is switched off: noted for the Devices screen
            from django.db import connection as _c
            body = request.body if request.method == 'POST' else b''
            lines = body.count(b'\n') + (1 if body and not body.endswith(b'\n') else 0) if (request.query_params.get('table') or '').upper() == 'ATTLOG' else 0
            S.note_unknown_device(sn, S.client_ip(request), lines, schema=_c.schema_name)
        return d


class ADMSCData(ADMSView):
    def get(self, request):
        d = self._device(request)
        if not d:
            return _plain('Device not registered', 401)
        stamp = d.last_stamp or 'None'
        return _plain('\n'.join([
            f'GET OPTION FROM: {d.serial_number}', f'ATTLOGStamp={stamp}', 'OPERLOGStamp=9999', 'ATTPHOTOStamp=None',
            'ErrorDelay=30', 'Delay=10', 'TransTimes=00:00;14:05', 'TransInterval=1', 'TransFlag=TransData AttLog',
            f'TimeZone={_device_tz_hours(d)}', 'Realtime=1', 'Encrypt=None', '']))

    def post(self, request):
        d = self._device(request)
        if not d:
            return _plain('Device not registered', 401)
        table = (request.query_params.get('table') or '').upper()
        body = request.body.decode('utf-8', errors='replace')
        if table != 'ATTLOG':
            return _plain('OK')
        res = S.device_punches(d, S.parse_attlog(body), S.client_ip(request))
        stamp = request.query_params.get('Stamp')
        if stamp:
            M.Device.objects.filter(pk=d.pk).update(last_stamp=stamp[:32])
        return _plain(f'OK: {res["received"]}')


class ADMSGetRequest(ADMSView):
    def get(self, request):
        d = self._device(request)
        return _plain('OK' if d else 'Device not registered', 200 if d else 401)


class ADMSDeviceCmd(ADMSView):
    def post(self, request):
        return _plain('OK')


# ------------------------------------------------------------------ v1.49.0 regularisation reasons, overtime law and breakdown, punch photos
class _V149(APIView):
    permission_classes = []
    zeo_access = False
    zeo_scope = False

    def initial(self, request, *args, **kwargs):
        from rest_framework.permissions import IsAuthenticated
        self.permission_classes = [IsAuthenticated]
        super().initial(request, *args, **kwargs)

    def hr(self, request):
        x = c(request)
        return x.admin or bool({'change_attendancerule', 'view_attendancerule', 'change_correctionrequest', 'view_punch', 'change_punch', 'view_attendance', 'change_attendance'} & x.codes)


class RegularisationReasonsView(_V149):
    zeo_model = M.RegularisationReason   # v1.106.9 ZEO Developer: scripts create / change it through this screen
    def get(self, request):
        from . import v149
        rs = v149.reasons()
        if not (request.query_params.get('all') and self.hr(request)):
            rs = rs.filter(is_active=True)
        return Response([v149.reason_json(r) for r in rs])

    def post(self, request):
        from . import v149
        if not (c(request).admin or {'change_attendancerule', 'change_attendance'} & c(request).codes):
            raise PermissionDenied(tr('Only attendance administrators change the reasons.'))
        d = request.data
        r = M.RegularisationReason.objects.filter(pk=d.get('id')).first() if d.get('id') else M.RegularisationReason()
        if r is None:
            return Response({'detail': tr('Reason not found.')}, status=404)
        code = (d.get('code') or r.code or '').strip().upper()[:20]
        if not code or not (d.get('name') or r.name):
            return Response({'detail': tr('Give the code and the name.')}, status=400)
        if M.RegularisationReason.objects.filter(code=code).exclude(pk=r.pk).exists():
            return Response({'detail': tr('This code is used by another reason.')}, status=400)
        r.code, r.name = code, (d.get('name') or r.name)[:120]
        if d.get('kind') in dict(M.CorrectionRequest.KINDS):
            r.kind = d['kind']
        for f in ('needs_photo', 'needs_attachment', 'waive_penalty', 'is_active'):
            if f in d:
                setattr(r, f, d.get(f) in (True, 'true', '1', 1))
        if 'max_per_month' in d:
            r.max_per_month = _int(d.get('max_per_month')) or None
        if 'order' in d:
            r.order = _int(d.get('order')) or 0
        r.save()
        return Response(v149.reason_json(r), status=201)


class OtLawView(_V149):
    """GET the overtime rates of the company country's law; POST {rules: [ids] (empty = all), country} – put them on the attendance rules."""
    def get(self, request):
        from . import v149
        out = v149.law(request.query_params.get('country'))
        out['countries'] = [{'code': k, 'law': v[1]} for k, v in v149.OT_LAW.items()]
        out['night_rules'] = v149.night_settings()   # v1.62.6 (item 24): night window of the law and the shift-worker option
        return Response(out)

    def post(self, request):
        from . import v149
        if not (c(request).admin or {'change_attendancerule', 'change_attendance'} & c(request).codes):
            raise PermissionDenied(tr('Only attendance administrators change the rules.'))
        if isinstance(request.data.get('night_rules'), dict):   # v1.62.6 (item 24): save the night rules only
            return Response({'night_rules': v149.save_night_settings(request.data['night_rules'])})
        n, L = v149.apply_law(request.data.get('rules') or None, request.data.get('country'))
        return Response({'updated': n, **L})


class OtBreakdownView(_V149):
    """GET ?year=&month=[&employee=] – my (or, for HR / the manager, an employee's) overtime calculation of the month."""
    def get(self, request):
        from . import v149
        x = c(request)
        emp_id = request.query_params.get('employee')
        e = me(request)
        if emp_id and (e is None or str(e.id) != str(emp_id)):
            if not (hr_for_employee(request, emp_id) or int(emp_id) in team_ids(request)):
                raise PermissionDenied(tr('You may not see this employee.'))
            e = _emp(emp_id)
        if e is None:
            raise PermissionDenied(tr('Your login is not linked to an employee.'))
        t = E.local(E.now()).date()
        y, m = _int(request.query_params.get('year')) or t.year, _int(request.query_params.get('month')) or t.month
        if not 1 <= m <= 12:
            return Response({'detail': tr('Month 1–12.')}, status=400)
        return Response(v149.breakdown(e, y, m))


class PunchPhotosView(_V149):
    """GET ?from=&to=&only=flagged|void – punches with a photo (kiosk photo or selfie) for HR to check;
    POST {id, action: ok|flag|void, note}."""
    def get(self, request):
        from . import v149
        from django.utils.dateparse import parse_date
        if not self.hr(request):
            raise PermissionDenied(tr('Only HR sees the punch photos.'))
        t = E.local(E.now()).date()
        a = parse_date(request.query_params.get('from') or '') or (t - timedelta(days=7))
        b = parse_date(request.query_params.get('to') or '') or t
        ids = visible_employee_ids(request)
        rows = v149.photos(ids, a, b, request.query_params.get('only') or '')
        for r in rows:   # absolute links – the SPA may run on another host than the API
            for k in ('photo', 'profile'):
                if r.get(k) and r[k].startswith('/'):
                    r[k] = request.build_absolute_uri(r[k])
        return Response({'from': a, 'to': b, 'rows': rows})

    def post(self, request):
        if not self.hr(request):
            raise PermissionDenied(tr('Only HR checks the punch photos.'))
        p = M.Punch.objects.filter(pk=request.data.get('id')).first()
        if p is None or not can_see_employee(request, p.employee_id):
            return Response({'detail': tr('Punch not found.')}, status=404)
        act, note = request.data.get('action'), (request.data.get('note') or '')[:200]
        if act == 'flag':
            p.note = ('[flagged] ' + note).strip()[:255]
            p.save(update_fields=['note'])
        elif act == 'ok':
            p.note = note[:255] if note else (p.note or '').replace('[flagged]', '').strip()
            p.save(update_fields=['note'])
        elif act == 'void':
            p.is_void, p.void_reason = True, (note or tr('Photo does not match the employee'))[:255]
            p.save(update_fields=['is_void', 'void_reason'])
            try:
                E.recompute_day(_emp(p.employee_id), p.work_date or E.local(p.ts).date())
            except Exception:
                pass
        else:
            return Response({'detail': tr('Unknown action.')}, status=400)
        return Response({'id': p.pk, 'void': p.is_void, 'flagged': (p.note or '').startswith('[flagged]'), 'note': p.note})


# ----------------------------------------------------------------------------- v1.51.0 self-service on the kiosk
class KioskEssView(TokenView):
    """POST {action: login, id, pin} → session; with X-Kiosk-Session: GET home | POST {action: payslip, id} | leave {…} | ask {…} | logout."""
    def get(self, request):
        from . import kiosk_ess as K
        try:
            k = _kiosk(request)
            e = K.from_token(k, request.META.get('HTTP_X_KIOSK_SESSION') or request.query_params.get('session'))
            return Response(K.home(k, e))
        except S.Refused as exc:
            return refused(exc)

    def post(self, request):
        from . import kiosk_ess as K
        try:
            k = _kiosk(request)
            act = request.data.get('action') or 'login'
            if act == 'login':
                e, tok = K.login(k, request.data.get('id') or request.data.get('employee_code'), request.data.get('pin'))
                return Response(K.home(k, e))
            e = K.from_token(k, request.META.get('HTTP_X_KIOSK_SESSION') or request.data.get('session'))
            if act == 'set_pin':   # v1.62.0 the employee replaces the start PIN with their own
                K.set_pin(e, request.data.get('pin'), request.data.get('pin2'))
                return Response(K.home(k, e))
            if act != 'logout' and K.must_change_pin(e):
                raise S.Refused('Choose your own PIN first.', 403)
            if act == 'payslip':
                return Response({**K.payslip(e, request.data.get('id')), 'session': K.token(k, e)})
            if act == 'leave':
                return Response({**K.request_leave(e, request.data), 'session': K.token(k, e)}, status=201)
            if act == 'check':
                from LeavePolicy.conflicts import check
                from django.utils.dateparse import parse_date
                from django.apps import apps as _a
                lt = _a.get_model('calendars', 'leave_type').objects.filter(pk=request.data.get('leave_type')).first()
                a, b = parse_date(str(request.data.get('start_date') or '')), parse_date(str(request.data.get('end_date') or ''))
                if lt is None or a is None or b is None or b < a:
                    raise S.Refused('Choose the leave type and the dates.')
                return Response({**check(e, lt, a, b, False, created_by_id=e.users_id), 'session': K.token(k, e)})
            if act == 'ask':
                return Response({**K.ask_hr(e, request.data), 'session': K.token(k, e)}, status=201)
            if act == 'logout':
                return Response({'ok': True})
            raise S.Refused('Unknown action.')
        except S.Refused as exc:
            return refused(exc)


class KioskPinsView(_V149):
    """v1.51.0 HR: kiosk PINs of the employees (staff without a ZEO login cannot set their own). GET ?q= the employees with
    has_pin / locked; POST {employee, pin} sets a PIN, {employee, unlock: true} lifts the lock after wrong PINs."""
    def get(self, request):
        from EmpManagement.models import emp_master
        if not is_hr(request):
            raise PermissionDenied(tr('Only HR sets kiosk PINs.'))
        ids = hr_employee_ids(request)
        qs = emp_master.objects.filter(is_active=True)
        if ids is not None:
            qs = qs.filter(pk__in=ids)
        q = (request.query_params.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(emp_code__icontains=q) | Q(emp_first_name__icontains=q) | Q(emp_last_name__icontains=q))
        keys = {k.employee_id: k for k in M.EmployeeKey.objects.all()}
        now = E.now()
        rows = []
        for e in qs.order_by('emp_code', 'pk')[:500]:
            k = keys.get(e.pk)
            rows.append({'id': e.pk, 'code': e.emp_code, 'name': ' '.join(x for x in (e.emp_first_name, e.emp_last_name) if x), 'has_login': bool(e.users_id),
                         'has_pin': bool(k and k.pin_hash), 'locked': bool(k and k.locked_until and k.locked_until > now)})
        return Response(rows)

    def post(self, request):
        target = request.data.get('employee')
        if not target or not hr_for_employee(request, target):
            raise PermissionDenied(tr('Only HR sets kiosk PINs.'))
        if request.data.get('unlock'):
            M.EmployeeKey.objects.filter(employee_id=target).update(failed_pins=0, locked_until=None)
            return Response({'detail': tr('PIN unlocked.')})
        try:
            S.set_pin(int(target), request.data.get('pin'))
        except S.Refused as exc:
            return refused(exc)
        # v1.62.0 a PIN typed by HR is a start PIN: the employee chooses their own at the first kiosk self-service sign-in
        M.EmployeeKey.objects.filter(employee_id=target).update(failed_pins=0, locked_until=None, pin_must_change=True)
        return Response({'detail': tr('Kiosk PIN saved – the employee chooses their own PIN at the first kiosk use.')})


class RamadanView(_V149):
    """v1.67.0 (item 25a) GET the Ramadan hours (periods per year, reduction, Ramadan times per shift, the law and its sources);
    POST {enabled, reduce_hours, periods: [{year, from, to, note}], shift_times: {shift_id: {start, end}}, exclude_category_ids} –
    attendance administrators only. Days already calculated change when they are recalculated (POST recalculate: true does the
    days of the periods up to today)."""
    def get(self, request):
        from . import v167
        if not self.hr(request):
            raise PermissionDenied(tr('Only HR sees the attendance settings.'))
        out = v167.ramadan_settings()
        try:
            from calendars.models import Shift
            from ShiftPlanner.models import ShiftRule
            rules = {x.shift_id: x for x in ShiftRule.objects.all()}
            out['shifts'] = [{'id': s.pk, 'name': s.name, 'code': (rules[s.pk].code if s.pk in rules else ''),
                              'start': s.start_time.strftime('%H:%M') if s.start_time else None,
                              'end': s.end_time.strftime('%H:%M') if s.end_time else None}
                             for s in Shift.objects.order_by('name') if s.start_time and s.end_time]
        except Exception:
            out['shifts'] = []
        return Response(out)

    def post(self, request):
        from . import v167
        if not (c(request).admin or {'change_attendancerule', 'change_attendance'} & c(request).codes):
            raise PermissionDenied(tr('Only attendance administrators change the rules.'))
        out, errors = v167.save_ramadan(request.data)
        if errors:
            return Response({'detail': tr('Please correct the marked fields.'), 'errors': errors}, status=400)
        if str(request.data.get('recalculate', '')).lower() in ('1', 'true', 'yes'):
            from EmpManagement.models import emp_master
            n, t = 0, E.today()
            for p in out['periods']:
                a, b = v167._pd(p['from']), min(v167._pd(p['to']), t)
                for e in emp_master.objects.filter(is_active=True):
                    d = a
                    while d <= b:
                        if M.AttendanceDay.objects.filter(employee_id=e.id, date=d).exists():
                            E.recompute_day(e, d, sync_calendar=False)
                            n += 1
                        d += timedelta(days=1)
            out['recalculated'] = n
        return Response(out)


# ----------------------------------------------------------------------------- v1.67.5 (bugs) ESS1 self-service punch
class EssPunchView(_V149):
    """GET my state (methods on / off, card, face registered, next punch); POST {method: barcode|face, code | descriptor,
    kind, lat, lng, photo} → the punch (own punches only)."""
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get(self, request):
        from . import ess_punch as EP
        e = me(request)
        if e is None:
            return Response({'detail': tr('Your login is not linked to an employee.')}, status=404)
        return Response(EP.status(e))

    def post(self, request):
        from . import ess_punch as EP
        e = me(request)
        if e is None:
            return Response({'detail': tr('Your login is not linked to an employee.')}, status=403)
        try:
            p, created, extra = EP.punch(request, e, str(request.data.get('method') or '').lower(), request.data)
        except (S.Refused, E.PunchError) as exc:
            return refused(exc)
        day = M.AttendanceDay.objects.filter(employee_id=e.id, date=p.work_date).first()
        return Response({'detail': tr('{0} recorded at {1:%H:%M}.', tr(dict(M.PUNCH_KINDS).get(p.resolved_kind or p.kind) or ''), E.local(p.ts)),
                         'punch': SER.PunchSerializer(p).data, 'day': SER.DaySerializer(day).data if day else None, **extra},
                        status=201 if created else 200)


class EssFaceView(_V149):
    """POST {descriptors: [[128]…], consent: true} registers my face; DELETE removes it (HR: ?employee=<id>)."""
    parser_classes = [JSONParser]

    def post(self, request):
        from . import ess_punch as EP
        e = me(request)
        target = request.data.get('employee')
        if target and (e is None or str(target) != str(e.id)):
            if not hr_for_employee(request, target):   # HR registers with the employee present (the consent is the employee's)
                raise PermissionDenied(tr('You can only register your own face.'))
            e = _emp(target)
        if e is None:
            return Response({'detail': tr('Your login is not linked to an employee.')}, status=403)
        if not EP.settings()['face']:
            return Response({'detail': tr('This way of punching is switched off by your company.')}, status=403)
        try:
            fp = EP.register(e, request.data.get('descriptors'), str(request.data.get('consent')).lower() in ('1', 'true', 'yes', 'on'), request.user)
        except S.Refused as exc:
            return refused(exc)
        return Response({'detail': tr('Your face is registered. You can now punch with your face.'), 'samples': len(fp.descriptors)}, status=201)

    def delete(self, request):
        from . import ess_punch as EP
        e = me(request)
        target = request.query_params.get('employee')
        if target and (e is None or str(target) != str(e.id)):
            if not hr_for_employee(request, target):
                raise PermissionDenied(tr('You can only remove your own face data.'))
            e = _emp(target)
        if e is None:
            return Response({'detail': tr('Your login is not linked to an employee.')}, status=403)
        EP.remove(e.id)
        return Response({'detail': tr('Your face data was removed.')})


class EssPunchSettingsView(_V149):
    """GET / PUT the company switches (HR / administrator)."""
    def get(self, request):
        from . import ess_punch as EP
        if not self.hr(request):
            raise PermissionDenied(tr('Only HR can change the attendance settings.'))
        return Response({**EP.settings(), 'faces_registered': M.FaceProfile.objects.count(), 'consent_text': tr(EP.CONSENT_TEXT)})

    def put(self, request):
        from . import ess_punch as EP
        x = c(request)
        if not (x.admin or {'change_attendancerule', 'add_attendancerule'} & x.codes):
            raise PermissionDenied(tr('Only HR can change the attendance settings.'))
        try:
            return Response(EP.save_settings(request.data))
        except S.Refused as exc:
            return refused(exc)
