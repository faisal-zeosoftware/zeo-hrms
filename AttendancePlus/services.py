# v1.67.9 (screens) item 19: dates shown dd/mm/yyyy (date-times dd/mm/yyyy HH:MM)
"""AttendancePlus services (v1.12.0): punch checks (method, IP, GPS, geofence, selfie), QR / PIN,
kiosk and device intake, bulk import and attendance corrections."""
import csv
import hashlib
import hmac
import io
import ipaddress
import logging
import time as _time
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone

from . import engine as E
from . import models as M

log = logging.getLogger(__name__)


class Refused(Exception):
    """A punch / request that must be refused – message is shown to the user."""

    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------------- network / location
def client_ip(request):
    fwd = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if fwd:
        return fwd.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '') or ''


def parse_cidrs(text):
    nets, bad = [], []
    for line in str(text or '').replace(',', '\n').splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            nets.append(ipaddress.ip_network(s, strict=False))
        except ValueError:
            bad.append(s)
    return nets, bad


def ip_allowed(employee, ip):
    rows = M.IPRestriction.objects.filter(is_active=True)
    rows = [r for r in rows if r.branch_id in (None, employee.emp_branch_id_id)]
    if not rows:
        return False, 'No allowed office networks are set up for your branch. Ask HR to add them under Attendance Plus → IP restrictions.'
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False, 'Your network address could not be read.'
    for r in rows:
        nets, _ = parse_cidrs(r.cidrs)
        if any(addr in n for n in nets):
            return True, ''
    return False, f'You can only punch from the office network (your address {ip} is not allowed).'


def validation_policy(employee):
    try:
        from calendars.utils import get_employee_attendance_validation_policy
        return get_employee_attendance_validation_policy(employee)
    except Exception:
        return None


def check_punch(employee, rule, method, *, ip='', lat=None, lng=None, photo=None, skip_ip=False):
    """Raise Refused when the rule (or the existing validation policy) does not allow this punch.
    Returns geofence_ok (True / False / None when not checked)."""
    if not E.method_allowed(rule, method):
        names = dict(M.METHODS)
        allowed = ', '.join(names.get(m, m) for m in rule.allowed_methods)
        raise Refused(f'Punching by {names.get(method, method)} is not allowed for you. Allowed: {allowed}.', 403)
    pol = validation_policy(employee)
    need_geo = rule.require_geofence or bool(pol and pol.enable_geofencing)
    need_gps = rule.require_gps or need_geo
    need_photo = rule.require_selfie or bool(pol and pol.enable_photo_capture)
    if method in ('kiosk', 'device', 'import', 'correction', 'manual'):
        need_geo = need_gps = need_photo = False
        skip_ip = True
    if rule.require_ip and not skip_ip:
        ok, msg = ip_allowed(employee, ip)
        if not ok:
            raise Refused(msg, 403)
    if need_gps and (lat in (None, '') or lng in (None, '')):
        raise Refused('Turn on location (GPS) and try again – your location is required to punch.')
    geo = None
    if lat not in (None, '') and lng not in (None, ''):
        try:
            from calendars.utils import validate_employee_geofence
            geo = bool(validate_employee_geofence(employee, lat, lng))
        except Exception:
            geo = None
    if need_geo and geo is False:
        raise Refused('You are outside the allowed work location (geofence). Move inside the site and try again.', 403)
    if need_photo and not photo:
        raise Refused('Take a selfie photo to punch – a photo is required.')
    return geo


# ----------------------------------------------------------------------------- QR / PIN
def _sig(text, n=16):
    return hmac.new(settings.SECRET_KEY.encode(), text.encode(), hashlib.sha256).hexdigest()[:n]


def employee_key(emp_id):
    k, _ = M.EmployeeKey.objects.get_or_create(employee_id=emp_id)
    return k


def employee_qr(employee):
    k = employee_key(employee.id)
    body = f'{connection.schema_name}:{employee.id}:{k.qr_version}'
    return f'ZQR1.{employee.id}.{k.qr_version}.{_sig(body)}'


def employee_from_qr(code):
    """Employee badge QR (ZQR1...) or the existing barcode number."""
    from EmpManagement.models import emp_master
    code = (code or '').strip()
    if code.startswith('ZQR1.'):
        try:
            _, emp_id, ver, sig = code.split('.')
            emp_id, ver = int(emp_id), int(ver)
        except ValueError:
            raise Refused('This QR code is not valid.')
        body = f'{connection.schema_name}:{emp_id}:{ver}'
        if not hmac.compare_digest(sig, _sig(body)):
            raise Refused('This QR code is not valid for this company.')
        k = M.EmployeeKey.objects.filter(employee_id=emp_id).first()
        if not k or k.qr_version != ver:
            raise Refused('This QR badge was cancelled. Ask HR for a new one.')
        e = emp_master.objects.filter(pk=emp_id, is_active=True).first()
        if not e:
            raise Refused('Employee not found or inactive.')
        return e
    e = emp_master.objects.filter(barcode_number=code, is_active=True).first() if code else None
    if not e:
        raise Refused('Badge / barcode not recognised.')
    return e


def site_qr(kiosk, at=None):
    step = max(10, kiosk.site_qr_seconds or 30)
    win = int((at or _time.time()) // step)
    body = f'{connection.schema_name}:site:{kiosk.id}:{win}'
    return f'ZSITE1.{kiosk.id}.{win}.{_sig(body)}', step - int((at or _time.time()) % step)


def kiosk_from_site_qr(code):
    try:
        _, kid, win, sig = (code or '').strip().split('.')
        kid, win = int(kid), int(win)
    except ValueError:
        raise Refused('This site QR code is not valid. Scan the code shown on the kiosk screen.')
    k = M.Kiosk.objects.filter(pk=kid, is_active=True, show_site_qr=True).first()
    if not k:
        raise Refused('This site QR code is not active.')
    step = max(10, k.site_qr_seconds or 30)
    cur = int(_time.time() // step)
    if win not in (cur, cur - 1):
        raise Refused('The site QR code has expired. Scan the code on the screen again.')
    body = f'{connection.schema_name}:site:{k.id}:{win}'
    if not hmac.compare_digest(sig, _sig(body)):
        raise Refused('This site QR code is not valid.')
    return k


def set_pin(emp_id, pin):
    pin = str(pin or '').strip()
    if not pin.isdigit() or not 4 <= len(pin) <= 8:
        raise Refused('The PIN must be 4 to 8 digits.')
    k = employee_key(emp_id)
    k.pin_hash = make_password(pin)
    k.save(update_fields=['pin_hash', 'updated_at'])


def employee_from_pin(code, pin):
    from EmpManagement.models import emp_master
    e = emp_master.objects.filter(emp_code__iexact=str(code or '').strip(), is_active=True).first()
    k = M.EmployeeKey.objects.filter(employee_id=e.id).first() if e else None
    if not e or not k or not k.pin_hash or not check_password(str(pin or ''), k.pin_hash):
        raise Refused('Employee code or PIN is wrong.', 403)
    return e


# ----------------------------------------------------------------------------- devices
ZK_STATUS = {'0': 'in', '1': 'out', '2': 'break_out', '3': 'break_in', '4': 'in', '5': 'out'}


def employee_for_pin(pin):
    from calendars.models import EmployeeMachineMapping
    from EmpManagement.models import emp_master
    m = EmployeeMachineMapping.objects.filter(machine_code=str(pin).strip()).select_related('employee').first()
    if m:
        return m.employee
    return emp_master.objects.filter(emp_code__iexact=str(pin).strip()).first()


def device_seen(device, ip=''):
    M.Device.objects.filter(pk=device.pk).update(last_seen=timezone.now(), last_ip=ip or device.last_ip)


def _kind_of(device, status):
    s = str(status).strip() if status is not None else ''
    if s in ('in', 'out', 'break_out', 'break_in', 'lunch_out', 'lunch_in'):
        return s
    if device is not None and device.use_status_keys and s in ZK_STATUS:
        return ZK_STATUS[s]
    return 'auto'


def _keep(device, pin, when, status, reason, detail='', ts=None):
    """v1.106.13 (QA 7/16) a punch that cannot be saved yet is kept (UnmatchedPunch) instead of being dropped"""
    from django.db import IntegrityError, transaction as _tx
    txt = (when.strftime('%Y-%m-%d %H:%M:%S') if isinstance(when, datetime) else str(when or '').strip())[:40]
    try:
        with _tx.atomic():
            row, made = M.UnmatchedPunch.objects.get_or_create(device=device, pin=str(pin or '').strip()[:64], time_text=txt,
                                                               defaults={'ts': ts, 'status_key': str(status or '')[:20], 'reason': reason,
                                                                         'detail': str(detail or '')[:255]})
            if not made:
                M.UnmatchedPunch.objects.filter(pk=row.pk).update(seen=row.seen + 1, reason=reason, detail=str(detail or '')[:255])
        return True
    except IntegrityError:
        return True
    except Exception:   # noqa: BLE001 – the table is not migrated yet: the old behaviour (counted)
        log.exception('unmatched punch not kept')
        return False


def _keep_many(device, items):
    """v1.107.2 (QA 7/16) the punches of PINs no employee has, kept in a few statements: one by one, 3,000 lines of a device with 400
    unknown PINs took 19 s – longer than a device waits, so it sent the batch again and again. Returns how many are kept."""
    from django.db.models import F as _F
    rows = {}
    for pin, when, status, ts in items:
        txt = (when.strftime('%Y-%m-%d %H:%M:%S') if isinstance(when, datetime) else str(when or '').strip())[:40]
        rows[(str(pin or '').strip()[:64], txt)] = (ts, str(status or '')[:20])
    try:
        old = {}
        keys = list(rows)
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for pk, pin, txt in M.UnmatchedPunch.objects.filter(device=device, pin__in={k[0] for k in part}, time_text__in={k[1] for k in part}) \
                    .values_list('pk', 'pin', 'time_text'):
                old[(pin, txt)] = pk
        new = [M.UnmatchedPunch(device=device, pin=pin, time_text=txt, ts=ts, status_key=st, reason='no_employee')
               for (pin, txt), (ts, st) in rows.items() if (pin, txt) not in old]
        M.UnmatchedPunch.objects.bulk_create(new, batch_size=500, ignore_conflicts=True)
        if old:
            M.UnmatchedPunch.objects.filter(pk__in=list(old.values())).update(seen=_F('seen') + 1, reason='no_employee', detail='')
        return len(items)
    except Exception:   # noqa: BLE001 – one by one, as before
        log.exception('unmatched punches kept one by one')
        return sum(int(_keep(device, pin, when, status, 'no_employee', ts=ts)) for pin, when, status, ts in items)


def device_punches(device, rows, ip=''):
    """rows: [(pin, local datetime text / datetime, status_key or kind)] → result counts. Idempotent.
    v1.106.13 (QA 7/16): a punch of a PIN no employee has, with a time that cannot be read, or that fails is kept (UnmatchedPunch) and
    saved later – before it was counted and dropped while the device was told "OK", so it was lost. The punches kept for this device
    are tried again first (their employee or PIN mapping may exist now)."""
    out = {'received': 0, 'saved': 0, 'duplicates': 0, 'unknown_employee': 0, 'kept': 0, 'errors': []}
    # v1.106.16 (QA 7/16 again) the waiting punches are looked at once every 10 minutes per device (and at once when a PIN mapping or
    # an employee is saved) – with 400 unknown PINs waiting every push looked up all 400 (2 s for 20 punches); the PIN of each line is
    # looked up once per push (3000 lines took 26 s, a device gives up waiting and sends the batch again)
    try:
        from django.core.cache import cache
        flag = f'attplus-replay-{getattr(connection, "schema_name", "")}-{device.pk}'
        if cache.add(flag, 1, 600) is not False:
            out['saved_earlier'] = replay_unmatched(device=device)
    except Exception:   # noqa: BLE001
        log.exception('replay of unmatched punches')
    touched = set()
    pins = {}
    nobody = []
    for pin, when, status in rows:
        out['received'] += 1
        key = str(pin).strip()
        if key not in pins:
            pins[key] = employee_for_pin(pin)
        e = pins[key]
        try:
            ts = when if isinstance(when, datetime) else datetime.strptime(str(when).strip()[:19], '%Y-%m-%d %H:%M:%S')
        except ValueError:
            out['errors'].append(f'bad time "{when}" for {pin}')
            out['kept'] += int(_keep(device, pin, when, status, 'bad_time', f'bad time "{when}"'))
            continue
        ts = E.as_aware(ts)
        if not e:
            out['unknown_employee'] += 1
            nobody.append((pin, when, status, ts))   # v1.107.2 kept together after the loop
            continue
        try:
            p, created = E.add_punch(e, ts, _kind_of(device, status), 'device', device=device, device_ref=device.serial_number, ip=ip,
                                     verified_by='device', check=False, recompute=False)
        except Exception as exc:
            out['errors'].append(f'{pin}: {exc}')
            out['kept'] += int(_keep(device, pin, when, status, 'error', str(exc), ts=ts))
            continue
        if created:
            out['saved'] += 1
            touched.add((e.id, p.work_date))
        else:
            out['duplicates'] += 1
    if nobody:
        out['kept'] += _keep_many(device, nobody)
    for emp_id, day in touched:
        E.recompute_day(emp_id, day)
    if out['saved']:
        M.Device.objects.filter(pk=device.pk).update(punches_received=F('punches_received') + out['saved'])
    device_seen(device, ip)
    return out


def replay_unmatched(device=None, pins=None, limit=2000):
    """v1.106.13 the kept punches whose employee can be found now are saved (their work days recomputed). Returns how many.
    One look-up per PIN (not per punch), so a device push stays quick when many punches of unknown PINs wait."""
    try:
        qs = M.UnmatchedPunch.objects.filter(saved_at__isnull=True, ts__isnull=False)
        if device is not None:
            qs = qs.filter(device=device)
        if pins is not None:
            qs = qs.filter(pin__in=[str(x).strip() for x in pins if str(x or '').strip()])
        waiting = list(qs.values_list('pin', flat=True).distinct()[:500])
    except Exception:   # noqa: BLE001 – not migrated yet
        return 0
    n, touched = 0, set()
    for pin in waiting:
        e = employee_for_pin(pin)
        if not e:
            continue
        for u in qs.filter(pin=pin).select_related('device').order_by('ts', 'pk')[:limit]:
            try:
                p, created = E.add_punch(e, u.ts, _kind_of(u.device, u.status_key), 'device', device=u.device,
                                         device_ref=u.device.serial_number if u.device_id else '', verified_by='device', check=False,
                                         recompute=False, note='Kept until the employee was found (v1.106.13)')
            except Exception as exc:   # noqa: BLE001
                M.UnmatchedPunch.objects.filter(pk=u.pk).update(reason='error', detail=str(exc)[:255])
                continue
            M.UnmatchedPunch.objects.filter(pk=u.pk).update(saved_at=timezone.now(), punch_id=p.pk, detail=f'saved for {e.emp_code}')
            if created:
                n += 1
                touched.add((e.id, p.work_date))
                if u.device_id:
                    M.Device.objects.filter(pk=u.device_id).update(punches_received=F('punches_received') + 1)
    for emp_id, day in touched:
        E.recompute_day(emp_id, day)
    return n


def serial_elsewhere(sn, here=None):
    """v1.106.13 (QA 7/16) the company that has this device serial number already (other than this one) – a device sends no company,
    so two companies with one serial number meant the punches of one went to the other"""
    from django_tenants.utils import get_tenant_model, schema_context
    from django.db import connection
    here = here or getattr(connection, 'schema_name', '')
    sn = str(sn or '').strip()
    if not sn:
        return None
    for schema in get_tenant_model().objects.exclude(schema_name__in=('public', here)).values_list('schema_name', flat=True):
        if 'template' in schema:
            continue
        try:
            with schema_context(schema):
                if M.Device.objects.filter(serial_number__iexact=sn).exists():
                    return schema
        except Exception:   # noqa: BLE001
            continue
    return None


def parse_attlog(text):
    """ZKTeco ADMS ATTLOG body: PIN \t YYYY-MM-DD HH:MM:SS \t status \t verify \t workcode ..."""
    rows = []
    for line in (text or '').splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split('\t') if '\t' in line else line.split()
        if len(parts) >= 3 and len(parts[1]) == 10 and ':' in parts[2]:   # date and time split by a space
            parts = [parts[0], f'{parts[1]} {parts[2]}'] + parts[3:]
        if len(parts) < 2:
            continue
        rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ''))
    return rows


def find_schema_for_serial(sn):
    """ADMS devices cannot send ?schema= – find the company that registered this serial number.
    v1.106.13 (QA 7/16): works without the cache (Redis down: the device was told "Device not registered"); the company template is
    never a device's company."""
    from django_tenants.utils import get_tenant_model, schema_context
    from django.core.cache import cache
    key = f'attplus-sn-{sn}'
    try:
        hit = cache.get(key)
    except Exception:   # noqa: BLE001 – the cache is down: look in the companies
        hit = None
    if hit:
        return hit
    try:   # v1.107.2 (QA 7/16) a device no company registered was looked for in every company on each of its calls (every ~10 s)
        if cache.get(f'attplus-sn-none-{sn}'):
            return None
    except Exception:   # noqa: BLE001
        pass
    for schema in get_tenant_model().objects.exclude(schema_name='public').order_by('pk').values_list('schema_name', flat=True):
        if 'template' in schema:
            continue
        try:
            with schema_context(schema):
                if M.Device.objects.filter(serial_number=sn).exists():
                    try:
                        cache.set(key, schema, 3600)
                    except Exception:   # noqa: BLE001
                        pass
                    return schema
        except Exception:
            continue
    try:
        cache.set(f'attplus-sn-none-{sn}', 1, 120)
    except Exception:   # noqa: BLE001
        pass
    return None


UNKNOWN_KEY = 'attplus-unknown-devices'


def note_unknown_device(sn, ip='', lines=0, schema=''):
    """v1.107.2 (QA 7/16 – punches from unknown devices). A ZKTeco device whose serial number no company registered (or a registered
    device switched off) is told "Device not registered" and keeps its punches: it sends them all again once it is registered (the
    handshake asks from the start). Before, nobody could see that such a device was calling – its people's punches were missing and
    nobody knew why. Each such device is noted (serial number, address, first / last call, calls, punch lines offered) for 30 days and
    listed on Attendance › Devices (GET /attendance-plus/api/devices/unknown/)."""
    sn = str(sn or '').strip()[:64]
    if not sn:
        return
    from django.core.cache import cache
    from django.utils import timezone as _tz
    try:
        d = cache.get(UNKNOWN_KEY) or {}
        now = _tz.now().isoformat(timespec='seconds')
        e = d.get(sn) or {'serial_number': sn, 'first_call': now, 'calls': 0, 'punch_lines': 0}
        first_today = e.get('last_call', '')[:10] != now[:10]
        e.update(last_call=now, ip=str(ip or '')[:45], calls=int(e.get('calls') or 0) + 1, punch_lines=int(e.get('punch_lines') or 0) + int(lines or 0))
        if schema:
            e['company'] = schema   # a device of a company that is switched off there
        d[sn] = e
        if len(d) > 200:
            d = dict(sorted(d.items(), key=lambda kv: kv[1].get('last_call', ''))[-200:])
        cache.set(UNKNOWN_KEY, d, 30 * 86400)
        if first_today:
            log.warning('device %s (%s) calls but is not registered: %s punch line(s) waiting on it', sn, ip, e['punch_lines'])
    except Exception:   # noqa: BLE001
        log.warning('device %s calls but is not registered (not noted: %s)', sn, ip)


def unknown_devices(schema=None, cloud=False):
    """the unknown devices to show a company: on a server of one company every one; on a shared server (ZEO Cloud) only those switched
    off in this company (another company's device is not shown)"""
    from django.core.cache import cache
    try:
        d = cache.get(UNKNOWN_KEY) or {}
    except Exception:   # noqa: BLE001
        return []
    known = set(M.Device.objects.filter(serial_number__in=list(d), is_active=True).values_list('serial_number', flat=True))
    rows = [e for sn, e in d.items() if sn not in known and (not cloud or e.get('company') == schema)]
    return sorted(rows, key=lambda e: e.get('last_call', ''), reverse=True)


def forget_unknown_device(sn):
    from django.core.cache import cache
    try:
        cache.delete(f'attplus-sn-none-{sn}')
        cache.delete(f'attplus-sn-{sn}')
        d = cache.get(UNKNOWN_KEY) or {}
        if sn in d:
            d.pop(sn)
            cache.set(UNKNOWN_KEY, d, 30 * 86400)
    except Exception:   # noqa: BLE001
        pass


# ----------------------------------------------------------------------------- bulk import
IMPORT_HEADERS = ['employee_code', 'date', 'time', 'type']


def read_rows(upload):
    name = (getattr(upload, 'name', '') or '').lower()
    data = upload.read()
    if name.endswith(('.xlsx', '.xls')):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        head = [str(h or '').strip().lower().replace(' ', '_') for h in next(it, [])]
        return [dict(zip(head, r)) for r in it if any(v not in (None, '') for v in r)]
    text = data.decode('utf-8-sig', errors='replace')
    rdr = csv.DictReader(io.StringIO(text))
    return [{(k or '').strip().lower().replace(' ', '_'): v for k, v in r.items()} for r in rdr]


_IN_KEYS = ('actual_in', 'in', 'time_in', 'check_in', 'in_time', 'clock_in', 'first_in', 'punch_in')
_OUT_KEYS = ('actual_out', 'out', 'time_out', 'check_out', 'out_time', 'clock_out', 'last_out', 'punch_out')
_CODE_KEYS = ('employee_code', 'emp_code', 'emp_id', 'employee_id', 'code', 'employee_no', 'staff_no')


def expand_daily(rows):
    """v1.26.0 – a daily sheet (one row per employee and day with in / out times, e.g. a device export or the
    'Attendance_Daily' sheet) becomes punch rows (in + out). Punch files (employee_code, date, time, type) pass unchanged."""
    out = []
    for r in rows:
        r = {str(k or '').strip().lower().replace(' ', '_').replace('(', '').replace(')', ''): v for k, v in r.items()}
        code = next((r[k] for k in _CODE_KEYS if r.get(k) not in (None, '')), '')
        if r.get('time') not in (None, '') or not any(r.get(k) not in (None, '') for k in _IN_KEYS + _OUT_KEYS):
            r['employee_code'] = code
            out.append(r)
            continue
        for keys, kind in ((_IN_KEYS, 'in'), (_OUT_KEYS, 'out')):
            v = next((r[k] for k in keys if r.get(k) not in (None, '')), None)
            if v in (None, ''):
                continue
            d = r.get('date')
            if isinstance(v, datetime):
                d, v = v.date(), v.strftime('%H:%M:%S')
            elif isinstance(v, str) and len(v.strip()) > 8 and (' ' in v.strip() or 'T' in v):
                try:
                    dt = datetime.fromisoformat(v.strip().replace('T', ' ')[:19])
                    d, v = dt.date(), dt.strftime('%H:%M:%S')
                except ValueError:
                    pass
            out.append({'employee_code': code, 'date': d, 'time': v, 'type': kind})
    return out


def _flex_date(d):
    if isinstance(d, datetime):
        return d.date()
    if hasattr(d, 'year'):
        return d
    s = str(d or '').strip()[:19]
    for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d %b %Y', '%d-%b-%Y'):
        try:
            return datetime.strptime(s if fmt != '%Y-%m-%d' else s[:10], fmt).date()
        except ValueError:
            continue
    raise ValueError(s)


def import_punches(rows, commit=False, user_id=None, allowed_ids=None, on_row=None, on_day=None):
    """v1.79.1: inside the run memo (PayrollManagement.perf) – the shift plan, rules and calendars are read once, not for every
    punch (an import adds punches; it changes none of these); on_row(i) is called after every row (the background count)."""
    try:
        from PayrollManagement.perf import payroll_cache
    except Exception:   # noqa: BLE001
        import contextlib
        payroll_cache = contextlib.nullcontext
    days = [] if on_day is not None else None
    with payroll_cache():
        out = _import_punches(rows, commit, user_id, allowed_ids, on_row, days)
    if days:   # v1.79.1 the import is a background job: the days are worked out in it (after the memo – they read the new punches), with the count
        todo = sorted(days)
        for i, (emp_id, day) in enumerate(todo, 1):
            try:
                E.recompute_day(emp_id, day)
            except Exception:
                log.exception('recompute %s %s', emp_id, day)
            on_day(i, len(todo))
        if out:
            out[0]['note'] = f'{len(todo):,} employee-days recalculated.'
    return out


def _with_gap_days(touched, emps, allowed_ids):
    """F21 fix: an imported month also covers the days that have no punch at all – absences and leave days – for every
    active employee of the branches in the file, from the first to the last date of the file (not after today, not before
    joining). Without this an absence stayed 'not marked' and payroll paid it."""
    if not touched:
        return touched
    import datetime as _dt
    d0, d1 = min(d for _, d in touched), min(max(d for _, d in touched), E.today())
    branches = {e.emp_branch_id for e in emps.values() if e.id in {i for i, _ in touched}}
    from EmpManagement.models import emp_master
    out = set(touched)
    for e in emp_master.objects.filter(is_active=True, emp_branch_id__in=branches).only('id', 'emp_joined_date'):
        if allowed_ids is not None and e.id not in allowed_ids:
            continue
        d = max(d0, e.emp_joined_date or d0)
        while d <= d1:
            out.add((e.id, d))
            d += _dt.timedelta(days=1)
    return out


def _import_punches(rows, commit=False, user_id=None, allowed_ids=None, on_row=None, days=None):
    from EmpManagement.models import emp_master
    rows = expand_daily(rows)   # v1.26.0
    emps = {c.upper(): e for c, e in ((x.emp_code, x) for x in emp_master.objects.all().only('id', 'emp_code', 'emp_branch_id'))}
    out, seen = [], set()
    kinds = {'in': 'in', 'clock in': 'in', 'out': 'out', 'clock out': 'out', 'break out': 'break_out', 'break in': 'break_in',
             'break_out': 'break_out', 'break_in': 'break_in', 'lunch out': 'lunch_out', 'lunch in': 'lunch_in',
             'lunch_out': 'lunch_out', 'lunch_in': 'lunch_in', '': 'auto', 'auto': 'auto'}
    touched = set()
    for i, r in enumerate(rows, start=2):
        code = str(r.get('employee_code') or r.get('emp_code') or '').strip()
        res = {'row': i, 'employee_code': code, 'date': str(r.get('date') or '')[:10], 'time': str(r.get('time') or ''),
               'type': str(r.get('type') or '').strip().lower(), 'errors': [], 'status': 'ok'}
        e = emps.get(code.upper()) if code else None   # v1.26.0: one query for all employees
        if not e:
            res['errors'].append('Employee code not found.')
        elif allowed_ids is not None and e.id not in allowed_ids:
            res['errors'].append('This employee is not in your branches.')
        ts = None
        try:
            d = _flex_date(r.get('date'))   # v1.26.0: also dd/mm/yyyy and date-times
            t = r.get('time')
            if hasattr(t, 'hour'):
                t = t.strftime('%H:%M:%S')
            t = str(t).strip()
            t = datetime.strptime(t, '%H:%M:%S' if t.count(':') == 2 else '%H:%M').time()
            ts = E.aware(d, t)
            if ts > E.now():
                res['errors'].append('The time is in the future.')
        except (ValueError, TypeError):
            res['errors'].append('Date must be YYYY-MM-DD or DD/MM/YYYY and time HH:MM.')
        kind = kinds.get(res['type'])
        if kind is None:
            res['errors'].append('Type must be in, out, break out, break in, lunch out, lunch in or empty.')
        if e and ts:
            key = (e.id, ts)
            if key in seen:
                res['errors'].append('Same employee and time twice in the file.')
            seen.add(key)
            if not res['errors'] and M.Punch.objects.filter(employee_id=e.id, ts=ts).exists():
                res['status'] = 'duplicate'
        if res['errors']:
            res['status'] = 'error'
        elif commit and res['status'] == 'ok':
            p, created = E.add_punch(e, ts, kind, 'import', user_id=user_id, check=False, recompute=False)
            touched.add((e.id, p.work_date))
            res['status'] = 'imported' if created else 'duplicate'
        out.append(res)
        if on_row is not None:
            on_row(res)
    touched = _with_gap_days(touched, emps, allowed_ids)   # F21: the days without a punch (absence, leave) are worked out too
    if commit:   # v1.107.14 (H5): the first punch may now be earlier – the day absences count from is read again
        try:
            E._since_cache.clear()
        except Exception:   # noqa: BLE001
            pass
    if days is not None:   # v1.79.1 worked out by import_punches, in the job
        days.extend(touched)
        return out
    if len(touched) > 300:   # v1.26.0: a month for a whole company – recalculate the days in the background
        import threading
        from django.db import close_old_connections, connection as _c
        schema, todo = _c.schema_name, sorted(touched)

        def _bg():
            close_old_connections()
            try:
                _c.set_schema(schema)
                for emp_id, day in todo:
                    try:
                        E.recompute_day(emp_id, day)
                    except Exception:
                        log.exception('recompute %s %s', emp_id, day)
            finally:
                close_old_connections()
        threading.Thread(target=_bg, daemon=True).start()
        if out:
            out[0]['note'] = f'{len(todo)} employee-days are being recalculated in the background.'
    else:
        for emp_id, day in touched:
            E.recompute_day(emp_id, day)
    return out


# ----------------------------------------------------------------------------- corrections
def _parse_dt(v, day=None):
    if v in (None, ''):
        return None
    if isinstance(v, datetime):
        return E.as_aware(v)
    s = str(v).strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return E.as_aware(datetime.strptime(s[:19] if fmt.endswith('%S') else s[:16], fmt))
        except ValueError:
            pass
    if day is not None:
        for fmt in ('%H:%M:%S', '%H:%M'):
            try:
                return E.aware(day, datetime.strptime(s, fmt).time())
            except ValueError:
                pass
    raise Refused(f'"{v}" is not a valid date and time (use YYYY-MM-DD HH:MM).')


def new_correction(employee, data, user, by_hr=False, attachment=None):
    rule = E.rule_for(employee)
    try:
        day = E.as_date(data.get('date'))
    except Exception:
        raise Refused('Pick the date to correct (YYYY-MM-DD).')
    if day > E.today():
        raise Refused('You cannot correct a future date.')
    if not by_hr and rule.correction_window_days and (E.today() - day).days > rule.correction_window_days:
        raise Refused(f'Corrections must be requested within {rule.correction_window_days} days. Ask HR to correct older dates.')
    kind = data.get('kind') or 'missing_punch'
    if kind not in dict(M.CorrectionRequest.KINDS):
        raise Refused('Pick a correction type.')
    pin = _parse_dt(data.get('proposed_in'), day)
    pout = _parse_dt(data.get('proposed_out'), day)
    if pin and pout and pout <= pin:
        pout += timedelta(days=1)
        if pout - pin > timedelta(hours=20):
            raise Refused('The clock-out time must be after the clock-in time.')
    if kind in ('missing_punch', 'wrong_time', 'forgot') and not pin and not pout:
        raise Refused('Give the correct clock-in and / or clock-out time.')
    reason = str(data.get('reason') or '').strip()
    if len(reason) < 3:
        raise Refused('Write the reason for the correction.')
    if M.CorrectionRequest.objects.filter(employee_id=employee.id, date=day, status__in=('manager', 'hr')).exists():
        raise Refused('There is already a correction waiting for approval for this date.')
    if not by_hr and rule.correction_max_per_month:
        n = M.CorrectionRequest.objects.filter(employee_id=employee.id, date__year=day.year, date__month=day.month) \
            .exclude(status='cancelled').count()
        if n >= rule.correction_max_per_month:
            raise Refused(f'You can request at most {rule.correction_max_per_month} corrections a month.')
    has_mgr = bool(employee.emp_reporting_manager_id) and employee.emp_reporting_manager_id != getattr(user, 'id', None)
    status = 'manager' if has_mgr else 'hr'
    cr = M.CorrectionRequest.objects.create(
        employee_id=employee.id, branch_id=employee.emp_branch_id_id, date=day, kind=kind, proposed_in=pin,
        proposed_out=pout, reason=reason, attachment=attachment, waive_penalty=str(data.get('waive_penalty')).lower() in ('1', 'true', 'yes'),
        status=status, created_by_id=getattr(user, 'id', None))
    if status == 'manager':
        _notify_user(employee.emp_reporting_manager, 'Attendance correction to approve',
                     f'{_name(employee)} asked to correct attendance on {day:%d/%m/%Y}.')
    elif not rule.correction_needs_hr and not has_mgr:
        pass
    return cr


def _name(e):
    return ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x) or e.emp_code


def _notify_user(user, title, message):
    if not user:
        return
    try:
        from zeo.module_helpers import notify
        notify(user=user, title=title[:100], message=message, notification_type='attendance')
    except Exception:
        pass


def manager_decide(cr, user, approve, note=''):
    from EmpManagement.models import emp_master
    if cr.status != 'manager':
        raise Refused('This correction is not waiting for the manager.')
    e = emp_master.objects.get(pk=cr.employee_id)
    rule = E.rule_for(e)
    cr.manager_user_id = user.id
    cr.manager_at = timezone.now()
    cr.manager_note = note or ''
    if not approve:
        cr.status = 'rejected'
        cr.save()
        _notify_user(e.users, 'Attendance correction rejected', f'Your manager rejected the correction for {cr.date:%d/%m/%Y}. {note}')
        return cr
    if rule.correction_needs_hr:
        cr.status = 'hr'
        cr.save()
        return cr
    cr.save()
    return apply_correction(cr, user)


def hr_decide(cr, user, approve, note=''):
    from EmpManagement.models import emp_master
    if cr.status != 'hr':
        raise Refused('This correction is not waiting for HR.')
    e = emp_master.objects.get(pk=cr.employee_id)
    cr.hr_user_id = user.id
    cr.hr_at = timezone.now()
    cr.hr_note = note or ''
    if not approve:
        cr.status = 'rejected'
        cr.save()
        _notify_user(e.users, 'Attendance correction rejected', f'HR rejected the correction for {cr.date:%d/%m/%Y}. {note}')
        return cr
    cr.save()
    return apply_correction(cr, user)


def _snapshot(emp_id, day):
    ps = M.Punch.objects.filter(employee_id=emp_id, work_date=day, is_void=False).order_by('ts')
    d = M.AttendanceDay.objects.filter(employee_id=emp_id, date=day).first()
    return {
        'punches': [{'id': p.id, 'ts': p.ts.isoformat(), 'kind': p.kind, 'source': p.source} for p in ps],
        'day': ({'status': d.status, 'first_in': d.first_in and d.first_in.isoformat(), 'last_out': d.last_out and d.last_out.isoformat(),
                 'worked_minutes': d.worked_minutes, 'late_minutes': d.late_minutes, 'early_minutes': d.early_minutes} if d else None),
    }


def _put_punch(emp_id, ts, kind, cr, user):
    old = M.Punch.objects.filter(employee_id=emp_id, ts=ts).first()
    if old:
        old.is_void, old.void_reason, old.kind, old.work_date, old.correction = False, '', kind, cr.date, cr
        old.save(update_fields=['is_void', 'void_reason', 'kind', 'work_date', 'correction'])
        return old
    return M.Punch.objects.create(employee_id=emp_id, ts=ts, kind=kind, resolved_kind=kind, source='correction',
                                  work_date=cr.date, correction=cr, verified_by='approval', created_by_id=user.id,
                                  note=f'Correction #{cr.id}')


@transaction.atomic
def apply_correction(cr, user):
    """Final approval: write the punches (source = correction), keep the old ones as void history,
    recompute the day and waive the late / early penalty when asked."""
    from EmpManagement.models import emp_master
    e = emp_master.objects.get(pk=cr.employee_id)
    rule = E.rule_for(e)
    cr.original = _snapshot(e.id, cr.date)
    current = E.compute(e, cr.date, rule)
    sh = E.shift_info(e, cr.date, rule)
    new_in = cr.proposed_in or current.get('first_in') or (sh or {}).get('start')
    new_out = cr.proposed_out or current.get('last_out') or ((sh or {}).get('end') if cr.kind in ('on_duty', 'wfh') else None)
    if not new_in:
        raise Refused('There is no clock-in time to use – edit the request with the correct times.')
    M.Punch.objects.filter(employee_id=e.id, work_date=cr.date, is_void=False, kind__in=('in', 'out', 'auto')) \
        .update(is_void=True, void_reason=f'Replaced by correction #{cr.id}')
    _put_punch(e.id, new_in, 'in', cr, user)
    if new_out:
        _put_punch(e.id, new_out, 'out', cr, user)
    cr.status = 'approved'
    cr.save()
    rec = E.recompute_day(e, cr.date, rule)
    if cr.waive_penalty:
        rec.penalty_waived = True
        rec.save(update_fields=['penalty_waived'])
    try:   # v1.107.2 (QA 4/16) the corrected day changes the late / early count of the period
        from calendars.utils import recount_penalties
        recount_penalties(e, cr.date)
    except Exception:   # noqa: BLE001 – the correction stands; the penalties are as they were
        import logging
        logging.getLogger(__name__).exception('late / early penalties not recounted for %s %s', e.pk, cr.date)
    try:
        from Chatter.models import Message
        Message.objects.create(model='AttendancePlus.correctionrequest', object_id=str(cr.id), author=user,
                               body=f'Approved. Attendance on {cr.date} now {rec.status} '
                                    f'({rec.worked_minutes // 60}h {rec.worked_minutes % 60}m). Old punches kept as void history.')
    except Exception:
        pass
    _notify_user(e.users, 'Attendance correction approved', f'Your attendance for {cr.date:%d/%m/%Y} was corrected.')
    return cr
