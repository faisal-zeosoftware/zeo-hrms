# zeo/exceptions.py

from rest_framework.views import exception_handler
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework import status

def _re_view_method(msg):
    import re
    return bool(re.match(r"^\w+\.(get|post|put|patch|delete)\(\) got an unexpected keyword argument", msg))


def _tr0(x):
    try:
        from Translations.i18n import tr
        return tr(x)
    except Exception:   # noqa: BLE001
        return x


def _body_is_object(req):
    """v1.106.17 the request's JSON body is an object (or there is no JSON body)"""
    ct = (req.META.get('CONTENT_TYPE') or '').lower()
    if 'json' not in ct:
        return True
    from rest_framework.request import Empty
    data = getattr(req, '_full_data', Empty)
    if data is not Empty:   # DRF read it already
        return isinstance(data, dict) or not data
    raw = getattr(getattr(req, '_request', req), '_body', None)   # the view read the body itself
    if raw is None:
        return True
    try:
        import json
        return not raw.strip() or isinstance(json.loads(raw), dict)
    except Exception:   # noqa: BLE001 – broken JSON
        return False
def _is_rule_error(exc):
    """v1.106.16 a business rule of a ZEO app (LedgerError, GarageError …): refused with its message, never a server error"""
    cls = type(exc)
    mod = getattr(cls, '__module__', '') or ''
    return (cls.__name__.endswith('Error') and mod.split('.')[0].startswith('Zeo') and isinstance(getattr(exc, 'message', None), str)
            and bool(exc.message))


def custom_exception_handler(exc, context):
    """
    Converts Django ValidationError to DRF ValidationError (JSON instead of HTML).
    """
    # v1.62.5 (item 19): leave on days of a payroll already made – 409 with the month, the days, the pay difference and, for HR /
    # payroll, the choice "Add to <next month> salary" (the screen sends the request again with confirm_paid_period)
    if isinstance(exc, DjangoValidationError) and getattr(exc, 'info', None) and exc.info.get('code') == 'period_paid':
        from rest_framework.views import set_rollback
        from LeavePolicy.paid_period import answer
        set_rollback()
        req = (context or {}).get('request')
        return Response(answer(exc.info, getattr(req, 'user', None)), status=status.HTTP_409_CONFLICT)

    # v1.107.10 (QA 6/16 on 1.107.9) a stored file that is no longer on the disk (media/ not copied with an update, a file removed by
    # hand): "The file is no longer on the server." (404) instead of a server error
    if isinstance(exc, FileNotFoundError):
        try:
            from Translations.i18n import tr as _tr
            msg = _tr('The file is no longer on the server.')
        except Exception:   # noqa: BLE001
            msg = 'The file is no longer on the server.'
        return Response({'detail': msg}, status=status.HTTP_404_NOT_FOUND)

    # v1.106.17 (QA 7/16 – every write endpoint sent a JSON list, a number or broken JSON): some 330 endpoints answered 500 "Server
    # error" ("'list' object has no attribute 'get'", "cannot convert dictionary update sequence …"). When the body is not a JSON
    # object and the view stumbled on it: 400 that says what to send. An endpoint that takes a list still gets its list.
    if isinstance(exc, (AttributeError, TypeError, KeyError, ValueError)) and not isinstance(exc, DjangoValidationError):
        req = (context or {}).get('request')
        if req is not None and req.method in ('POST', 'PUT', 'PATCH') and not _body_is_object(req):
            from rest_framework.views import set_rollback
            set_rollback()
            return Response({'detail': _tr0('Send the data as a JSON object: {"field": value, …}.'), 'code': 'not_an_object'},
                            status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, TypeError) and 'missing 1 required positional argument' in str(exc) and _re_view_method(str(exc).replace('missing', 'got an unexpected keyword argument')):
        # v1.106.17: PATCH / PUT on a list address whose method needs a record id (HSE areas) – 405, not 500
        return Response({'detail': 'This address does not answer this kind of request.', 'code': 'method_not_allowed'},
                        status=status.HTTP_405_METHOD_NOT_ALLOWED)
    if isinstance(exc, TypeError) and "int() argument must be a string, a bytes-like object or a real number, not 'NoneType'" in str(exc):
        from rest_framework.views import set_rollback   # v1.106.17 the record id missing in the address (…/clearance/ without the employee)
        set_rollback()
        return Response({'detail': _tr0('Give the record in the address – its id is missing.'), 'code': 'id_missing'}, status=status.HTTP_400_BAD_REQUEST)
    # v1.106.13 (security test): a filter of the address with a value of the wrong type (?employee=abc, ?branch=') answered
    # 500 "Server error" on some 80 lists – a 400 that says so (the ORM never put the value into SQL: no injection, a crash)
    if isinstance(exc, TypeError) and 'got an unexpected keyword argument' in str(exc) and _re_view_method(str(exc)):
        # v1.106.13: GET on the address of one record whose page only takes POST (…/<id>/ with a list-only get) – 405, not 500
        return Response({'detail': 'This address does not answer this kind of request.', 'code': 'method_not_allowed'},
                        status=status.HTTP_405_METHOD_NOT_ALLOWED)
    if isinstance(exc, (ValueError, TypeError)) and not isinstance(exc, DjangoValidationError):
        import re as _re
        _m = str(exc)
        if _re.search(r"invalid literal for int\(\)|(int|float)\(\) argument must be|could not convert string to float|expected a number but got|is not a valid UUID|"
                      r"invalid isoformat|does not match format|Invalid isoformat|must be a real number|Field '\w+' expected", _m):
            from rest_framework.views import set_rollback
            set_rollback()
            try:
                from Translations.i18n import tr as _t
            except Exception:   # noqa: BLE001
                def _t(x, *a):
                    return x
            return Response({'detail': _t('A value in the address or the form is not valid. Check the filters and try again.'), 'code': 'bad_value'},
                            status=status.HTTP_400_BAD_REQUEST)

    # If it's a Django ValidationError, convert it
    if isinstance(exc, DjangoValidationError):
        if hasattr(exc, "message_dict"):
            exc = DRFValidationError(exc.message_dict)
        else:
            exc = DRFValidationError(exc.messages)

    # A record still used elsewhere (protected link): a clear 400 instead of a server error (v1.7.2)
    from django.db.models.deletion import ProtectedError, RestrictedError
    if isinstance(exc, (ProtectedError, RestrictedError)):
        objs = list(getattr(exc, 'protected_objects', None) or getattr(exc, 'restricted_objects', None) or [])
        kinds = sorted({o._meta.verbose_name.title() for o in objs})
        sample = ', '.join(str(o) for o in objs[:3])
        return Response({"detail": f"This record cannot be deleted: it is still used by {len(objs)} "
                                   f"{' / '.join(kinds) or 'record'}{'s' if len(objs) != 1 else ''}"
                                   f"{' (' + sample + (', …' if len(objs) > 3 else '') + ')' if sample else ''}. "
                                   f"Change those records first, or mark this one inactive."},
                        status=status.HTTP_400_BAD_REQUEST)

    # v1.56.1 (release checklist 10 "Server reason shown"): a value the database needs but the form did not send, a duplicate or a
    # value out of range answered 500 "Server error" – now a 400 with the field named
    from django.db import IntegrityError
    if isinstance(exc, IntegrityError):
        from rest_framework.views import set_rollback
        set_rollback()
        return Response(integrity_reason(exc), status=status.HTTP_400_BAD_REQUEST)

    # v1.67.19 (field check): a text longer than its field (or a value the column cannot hold) reached the database and answered
    # 500 "Server error" (Attendance › Punches note, Projects …) – now a 400 that says so
    from django.db import DataError
    if isinstance(exc, DataError):
        from rest_framework.views import set_rollback
        set_rollback()
        try:
            from Translations.i18n import tr
        except Exception:   # noqa: BLE001
            def tr(s, *a):
                return s
        msg = str(exc)
        if 'too long' in msg:
            return Response({'detail': tr('A text is longer than its field allows – shorten it and save again.')}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'detail': tr('A value is not valid for its field (too long, too large or the wrong kind).')}, status=status.HTTP_400_BAD_REQUEST)

    # v1.106.11 (4-way test of 1.106.10): a date of the right shape that does not exist – 2026-13-01, 2026-02-31 – in the address of a
    # list, dashboard or report (?from=, ?to=, ?month=) or in a form reached Python's date() and answered 500 "Server error"; now a 400
    if isinstance(exc, ValueError) and _NO_SUCH_DATE.fullmatch(str(exc)):
        from rest_framework.views import set_rollback
        set_rollback()
        try:
            from Translations.i18n import tr
        except Exception:   # noqa: BLE001
            def tr(s, *a):
                return s
        return Response({'detail': tr('A date does not exist (for example 31/02 or month 13) – choose another date.'), 'code': 'invalid_date'},
                        status=status.HTTP_400_BAD_REQUEST)

    # v1.106.16 (QA 1/16 on 1.106.15): a business rule of one app raised inside another app's action – Accounting's LedgerError
    # ("BNK Bank is reconciled up to 28/11/2026 – date the entry after it …") from a Garage advance, a Sales or Purchase posting – was not
    # one of the errors the screen turns into its message, so it answered 500 "Server error". Any such rule error of a ZEO app (a class
    # named …Error with a message, from a Zeo… module) is now a 400 with its own words and field
    if _is_rule_error(exc):
        from rest_framework.views import set_rollback
        set_rollback()
        field = getattr(exc, 'field', None)
        data = {'detail': str(exc.message)}
        if field:
            data[field] = [str(exc.message)]
        return Response(data, status=status.HTTP_400_BAD_REQUEST)

    # Call default DRF exception handler
    response = exception_handler(exc, context)

    # v1.106.16 (QA 2/16) an ended session showed the sign-in library's words on the form ("Given token not valid for any token type");
    # the code stays (the screens renew the session with it), the words are plain and say that nothing typed is lost
    try:
        if response is not None and response.status_code == 401 and isinstance(response.data, dict) and \
                str(response.data.get('code', '')) == 'token_not_valid':
            try:
                from Translations.i18n import tr as _t2
            except Exception:   # noqa: BLE001
                def _t2(x, *a):
                    return x
            response.data = {'detail': _t2('Your session has ended. Sign in again in a new tab, then come back here and save – '
                                           'what you typed is still on this screen.'), 'code': 'token_not_valid'}
    except Exception:   # noqa: BLE001
        pass

    # If DRF couldn't handle it
    if response is None:
        if isinstance(exc, DRFValidationError):
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    # v1.106.9 "The fields employee, leave_type must make a unique set." (Django's words with the column names, seen in bulk uploads
    # and on the screens) – in plain words: "This employee + leave type exists already – change that record instead."
    try:
        if response is not None:
            response.data = _unique_set_words(response.data)
    except Exception:   # noqa: BLE001
        pass

    # v1.62.0 the reason code next to the text (session_ended, bank_change_pending, legal_hold …) – the app acts on it
    try:
        d = response.data if response is not None else None
        if isinstance(d, dict) and 'code' not in d and getattr(d.get('detail'), 'code', None):
            d['code'] = d['detail'].code
        if isinstance(d, dict) and getattr(exc, 'field', None):   # v1.62.0 a refused upload names its field
            d.setdefault('field', exc.field)
            d.setdefault(exc.field, [str(d.get('detail', ''))])
    except Exception:
        pass
    return response


import re as _re0
# v1.106.11 Python's words for a date or time that does not exist
_NO_SUCH_DATE = _re0.compile(r'month must be in 1\.\.12|day is out of range for month|year -?\d+ is out of range|hour must be in 0\.\.23|'
                             r'minute must be in 0\.\.59|second must be in 0\.\.59')
_WORDS = {'emp': 'employee', 'cntry': 'country', 'dept': 'department', 'desgntn': 'designation', 'brnch': 'branch', 'fiscal_year': 'fiscal year'}


def _unique_set_words(data):
    import re as _re
    if isinstance(data, dict):
        return {k: _unique_set_words(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_unique_set_words(v) for v in data]
    if isinstance(data, str):
        m = _re.fullmatch(r'The fields (.+) must make a unique set\.', data.strip())
        if m:
            try:
                from Translations.i18n import tr
            except Exception:   # noqa: BLE001
                def tr(s, *a):
                    return s.format(*a) if a else s
            cols = [c.strip() for c in m.group(1).split(',')]
            words = ' + '.join(_WORDS.get(_re.sub(r'_id$', '', c), _re.sub(r'_id$', '', c).replace('_', ' ')) for c in cols)
            from rest_framework.exceptions import ErrorDetail
            return ErrorDetail(tr('This {0} exists already – change that record instead.', words), code=getattr(data, 'code', 'unique'))
    return data


def _label(column):
    import re as _re
    c = _re.sub(r'_id$', '', column or '')
    return c.replace('_', ' ').strip().capitalize() or 'A value'


def integrity_reason(exc):
    """A database refusal in plain words, with the field when the database names it (PostgreSQL)."""
    import re as _re
    try:
        from Translations.i18n import tr
    except Exception:   # noqa: BLE001
        def tr(s, *a):
            return s.format(*a) if a else s
    msg = str(exc)
    m = _re.search(r'null value in column "([^"]+)"', msg)
    if m:
        f = _re.sub(r'_id$', '', m.group(1))
        return {'detail': tr('{0} is required.', _label(m.group(1))), f: [tr('This field is required.')]}
    m = _re.search(r'duplicate key value violates unique constraint "[^"]*"\s*DETAIL:\s*Key \(([^)]+)\)=\(([^)]*)\)', msg, _re.S)
    if m:
        cols = [x.strip() for x in m.group(1).split(',')]
        return {'detail': tr('{0} "{1}" is already used – choose another.', ' / '.join(_label(c) for c in cols), m.group(2)),
                _re.sub(r'_id$', '', cols[-1]): [tr('Already used.')]}
    if 'duplicate key value' in msg:
        return {'detail': tr('This record already exists.')}
    m = _re.search(r'violates check constraint "([^"]+)"', msg)
    if m:
        return {'detail': tr('A value is out of range ({0}) – check the numbers and dates.', m.group(1).replace('_', ' '))}
    m = _re.search(r'violates foreign key constraint .*Key \(([^)]+)\)=\(([^)]*)\) is not present', msg, _re.S)
    if m:
        return {'detail': tr('{0} {1} does not exist (any more).', _label(m.group(1)), m.group(2))}
    return {'detail': tr('The record could not be saved: a value is missing or not allowed.')}
