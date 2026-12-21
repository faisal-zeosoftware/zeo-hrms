"""
Record panel API (all under /chatter/api/, company chosen with ?schema= like every other API).

A record is addressed by the screen's list API (`endpoint`, e.g. /organisation/api/Department/) and
its id. The endpoint is resolved to its view, so the model and the access rules are exactly the
ones of that screen: whoever can open the record can see and add notes, activities and files.

GET    record/?endpoint=&id=            everything for one record (history, notes, files, activities, fields)
POST   notes/                           {endpoint, id, body, attachment_ids}
DELETE notes/<pk>/                      own note (admins: any)
POST   attachments/                     multipart: endpoint, id, file [, field]
GET    attachments/<pk>/download/
DELETE attachments/<pk>/
POST   activities/                      {endpoint, id, activity_type, summary, note, due_date, assigned_to, page}
PATCH  activities/<pk>/                 {state: done|cancelled|open, feedback, due_date, summary, note, assigned_to}
GET    todo/?scope=mine|created|all     the user's activities (To-do)
GET    users/                           users of the company (to assign activities)
GET/POST/PUT/DELETE fields/             form designer: extra fields of a screen (?screen=<endpoint>)
GET    fields/screens/                  screens that can get extra fields
PUT    values/                          {endpoint, id, values: {name: value}, create: true on a new record}
POST   values/check/                    {endpoint, id?, values} – check before the screen saves (v1.12.0)
GET    values/?endpoint=&ids=1,2        extra field values for list columns and export
GET/PUT layout/dashboard/?name=main     dashboard designer (per user)
GET/PUT layout/list/?key=               column chooser and last view (per user)
GET    orgchart/                        employees with their manager, by the user's rights
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import datetime
import mimetypes
import re

from django.db import connection, transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.urls import resolve, Resolver404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Activity, Attachment, DashboardLayout, FieldDef, FieldValue, FormLayout, ListLayout, Message, RecordLog, FIELD_TYPES
from .tracking import model_key

MAX_FILE = 25 * 1024 * 1024
TYPE_NAMES = dict(FIELD_TYPES)


# ---------------------------------------------------------------- record resolution & access
class Rec:
    def __init__(self, endpoint, view, model, obj_id, obj):
        self.endpoint, self.view, self.model, self.id, self.obj = endpoint, view, model, str(obj_id), obj
        self.key = model_key(model)


def _clean_endpoint(endpoint):
    path = '/' + str(endpoint or '').split('?')[0].strip('/') + '/'
    path = re.sub(r'/\d+/$', '/', path)   # a detail URL was given
    return path


# v1.22.0: the add-on apps (CRM, Property, Maintenance, HSE, Projects) say who may open their records:
# 'App.Model' → fn(request, queryset) → the rows of that queryset the user may open (roles, branches, own records)
MODEL_SCOPES = {}


def register_scope(model, fn):
    MODEL_SCOPES[model._meta.label] = fn


def _view_of(request, endpoint):
    path = _clean_endpoint(endpoint)
    try:
        match = resolve(path)
    except Resolver404:
        # v1.67.15 (checklist scan): a screen that only has a detail URL (…/components/<id>/, e.g. Salary components' accrual
        # settings) – resolve the address as given
        full = '/' + str(endpoint or '').split('?')[0].strip('/') + '/'
        try:
            match = resolve(full)
        except Resolver404:
            return path, None
    cls = getattr(match.func, 'cls', None) or getattr(match.func, 'view_class', None)
    if cls is None:
        return path, None
    try:
        view = cls(**(getattr(match.func, 'view_initkwargs', None) or {}))   # v1.22.0: e.g. the kit app of a register view
    except TypeError:
        view = cls()
    view.request = request
    view.format_kwarg = None
    view.args, view.kwargs = (), dict(match.kwargs or {})   # v1.22.0: e.g. the register kind of the add-on apps
    view.action = 'retrieve'
    return path, view


def model_of(request, endpoint):
    from AccessControl.access import view_model
    path, view = _view_of(request, endpoint)
    if view is None:
        return path, None, None
    model = view_model(view)
    if model is None:
        try:
            model = view.get_serializer_class().Meta.model
        except Exception:
            model = None
    if model is None:   # v1.22.0: screens of the add-on apps (APIViews) name their model themselves
        try:
            fn = getattr(view, 'zeo_model_for', None)
            model = fn(view.kwargs) if callable(fn) else getattr(view, 'zeo_model', None)
        except Exception:
            model = None
    return path, view, model


def visible(request, view, model, ids):
    """The ids (as strings) of `ids` the user may open on this screen."""
    from AccessControl.access import scope_queryset
    ids = [i for i in ids if str(i).strip()]
    if not ids:
        return set()
    try:
        qs = model._default_manager.filter(pk__in=ids)
    except (ValueError, TypeError):
        return set()
    own = MODEL_SCOPES.get(model._meta.label)   # v1.22.0: add-on screens apply their own rights (roles, branches, own records)
    if own is not None and not is_admin(request):
        try:
            return {str(pk) for pk in own(request, qs).values_list('pk', flat=True)}
        except Exception:
            return set()
    if own is not None:
        return {str(pk) for pk in qs.values_list('pk', flat=True)}
    try:
        qs = scope_queryset(request, view, qs)
    except Exception:
        return set()
    return {str(pk) for pk in qs.values_list('pk', flat=True)}


def get_record(request, endpoint, obj_id):
    path, view, model = model_of(request, endpoint)
    if model is None or obj_id in (None, ''):
        return None, Response({'detail': 'This screen has no record panel.'}, status=status.HTTP_400_BAD_REQUEST)
    if str(obj_id) not in visible(request, view, model, [obj_id]):
        return None, Response({'detail': 'Record not found or you do not have access to it.'}, status=status.HTTP_404_NOT_FOUND)
    obj = model._default_manager.filter(pk=obj_id).first()
    return Rec(path, view, model, obj_id, obj), None


def is_admin(request):
    from AccessControl.access import ctx
    try:
        return ctx(request).admin
    except Exception:
        return bool(getattr(request.user, 'is_superuser', False))


def has_code(request, *codes):
    from AccessControl.access import ctx
    try:
        c = ctx(request)
        return c.admin or any(x in c.codes for x in codes)
    except Exception:
        return False


def _uname(u):
    if u is None:
        return ''
    try:
        from EmpManagement.models import emp_master
        e = emp_master.objects.filter(users=u).only('emp_first_name', 'emp_last_name').first()
        if e:
            return ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x).strip() or u.username
    except Exception:
        pass
    return (u.get_full_name() if hasattr(u, 'get_full_name') else '') or getattr(u, 'username', '') or getattr(u, 'email', '')


_name_cache = {}


def uname(u):
    if u is None:
        return ''
    key = (connection.schema_name, u.pk)
    if key not in _name_cache:
        _name_cache[key] = _uname(u)
        if len(_name_cache) > 2000:
            _name_cache.clear()
    return _name_cache[key]


# ---------------------------------------------------------------- serialisers (plain dicts)
def att_json(a, request=None):
    return {'id': a.id, 'name': a.name, 'size': a.size, 'mime': a.mime, 'field': a.field,
            'uploaded_by': uname(a.uploaded_by), 'uploaded_by_id': a.uploaded_by_id, 'at': a.uploaded_at,
            'url': f'/chatter/api/attachments/{a.id}/download/'}


def msg_json(m):
    from .collab import plain
    return {'id': m.id, 'body': plain(m.body), 'raw': m.body, 'author': uname(m.author) or m.from_name or m.from_email, 'author_id': m.author_id,
            'at': m.created_at, 'attachments': [att_json(a) for a in m.attachments.all()],
            # v1.45.0 note / message / e-mail reply, who it went to
            'kind': m.kind, 'subject': m.subject, 'recipients': m.recipients or [], 'from_email': m.from_email,
            # v1.46.0 threads
            'parent_id': m.parent_id, 'reactions': {k: {'n': len(v), 'users': [uname_id(x) for x in v[:20]], 'ids': v} for k, v in (m.reactions or {}).items() if v},
            'resolved': m.resolved, 'resolved_by': uname(m.resolved_by) if m.resolved_by_id else '', 'resolved_at': m.resolved_at}


def uname_id(uid):
    from django.contrib.auth import get_user_model
    u = get_user_model().objects.filter(pk=uid).first()
    return uname(u) if u else ''


def act_json(a, today=None):
    today = today or _zt_today()
    due = a.due_date
    when = 'overdue' if a.state == 'open' and due < today else 'today' if a.state == 'open' and due == today else 'planned' if a.state == 'open' else a.state
    return {'id': a.id, 'model': a.model, 'object_id': a.object_id, 'record_label': a.record_label, 'screen': a.screen,
            'page': a.page, 'activity_type': a.activity_type, 'type_label': dict(Activity.TYPES).get(a.activity_type, a.activity_type),
            'summary': a.summary, 'note': a.note, 'due_date': a.due_date, 'when': when,
            'days': (due - today).days, 'assigned_to': a.assigned_to_id, 'assigned_to_name': uname(a.assigned_to),
            'created_by': uname(a.created_by), 'created_by_id': a.created_by_id, 'created_at': a.created_at,
            'state': a.state, 'done_at': a.done_at, 'done_by': uname(a.done_by), 'feedback': a.feedback}


def log_json(l, hide=frozenset()):
    ch = l.changes
    if hide and isinstance(ch, dict):
        ch = {k: v for k, v in ch.items() if k not in hide and k.removesuffix('_id') not in hide}
    return {'id': l.id, 'action': l.action, 'changes': ch, 'user': l.user_name or uname(l.user), 'at': l.at,
            'ip': l.ip, 'path': l.path, 'method': l.method}


def hidden_in_history(request, model, obj):
    """v1.107.14 (QA 6/16 on 1.107.13) the fields of this record hidden from the user – the register's restricted fields (a purchase
    order's prices for store staff) and Settings › Field access: the record's history listed their old and new values"""
    out = set()
    try:
        from AccessControl.fieldaccess import for_model
        out |= set(for_model(model, request)[0] or ())
    except Exception:   # noqa: BLE001
        pass
    try:
        from zeo.appkit.engine import REGISTRY, hidden_set
        for a in REGISTRY.values():
            for r in a.regs.values():
                if r.model is model:
                    out |= set(hidden_set(r, request, obj))
    except Exception:   # noqa: BLE001
        pass
    return frozenset(out)


def def_json(d):
    return {'id': d.id, 'screen': d.screen, 'model': d.model, 'name': d.name, 'label': d.label, 'field_type': d.field_type,
            'type_label': TYPE_NAMES.get(d.field_type, d.field_type), 'options': d.options or [], 'required': d.required,
            'section': d.section, 'order': d.order, 'help_text': d.help_text, 'default': d.default,
            'show_in_list': d.show_in_list, 'active': d.active, 'rules': d.rules or {}}


# ---------------------------------------------------------------- record panel
def _owner(key):
    try:
        from DataTools.onedesign import owner_of
        return owner_of(key)
    except Exception:
        return None


EMP_KEY = 'EmpManagement.emp_master'


def emp_own_fields(emp_id, ess=False):
    """v1.105.2 Settings › Form designer (employee form): its fields as the record panel shows them ('ecf:<name>') and the employee's
    values. Before, the new employee page (v1.19.0) showed none of them – they could be designed but not filled in."""
    try:
        from EmpManagement.models import Emp_CustomField, Emp_CustomFieldValue
        from DataTools.forms import field_meta
        from DataTools.fieldrules import visible_on
    except Exception:   # noqa: BLE001
        return [], {}
    meta = field_meta('employee')
    fields, types = [], {}
    for c in Emp_CustomField.objects.all():
        if not (c.emp_custom_field or '').strip():
            continue   # a definition without a name (old data)
        m = meta.get(c.emp_custom_field, {})
        rules = dict(m.get('rules') or {})
        if m.get('alias_of') or (ess and not visible_on(rules, 'ess')):
            continue
        t = c.data_type or 'text'
        opts = [] if t == 'checkbox' else list(c.dropdown_values or c.radio_values or (c.checkbox_values if t == 'multiselect' else None) or [])
        if t in ('dropdown', 'radio', 'multiselect') and not opts:
            t = 'text'   # an old field without options: any text (as the value check)
        types[c.emp_custom_field] = t
        fields.append({'id': -c.pk, 'name': 'ecf:' + c.emp_custom_field, 'label': c.emp_custom_field, 'field_type': t, 'options': opts,
                       'required': bool(m.get('mandatory')), 'section': m.get('section') or '', 'order': m.get('order', c.pk * 10),
                       'help_text': m.get('help_text') or '', 'placeholder': m.get('placeholder') or '', 'default': rules.get('default') or '',
                       'rules': rules, 'active': True, 'show_in_list': visible_on(rules, 'list'), 'own': True,
                       'read_only': bool(ess and rules.get('ess_read_only'))})
    fields.sort(key=lambda f: (f['order'] or 0, f['label']))
    vals = {}
    for v in Emp_CustomFieldValue.objects.filter(emp_master_id=emp_id, emp_custom_field__in=list(types)):
        t, x = types[v.emp_custom_field], v.field_value
        if x in (None, ''):
            continue
        if t == 'multiselect':
            x = [i.strip() for i in str(x).split(',') if i.strip()]
        elif t == 'checkbox':
            x = str(x).strip().lower() in ('yes', 'true', '1', 'y', 'on')
        elif t == 'date' and re.match(r'^\d{2}-\d{2}-\d{4}$', str(x)):
            d_, m_, y_ = str(x).split('-')
            x = f'{y_}-{m_}-{d_}'
        vals['ecf:' + v.emp_custom_field] = x
    return fields, vals


def save_emp_own(request, emp_id, values):
    """v1.105.2 store the employee form designer's values sent by the record panel ({'ecf:<name>': value}); [] or the problems"""
    from django.core.exceptions import ValidationError as DjVE
    from EmpManagement.models import Emp_CustomField, Emp_CustomFieldValue
    from DataTools.forms import field_meta
    from DataTools.fieldrules import visible_on
    names = {c.emp_custom_field: c for c in Emp_CustomField.objects.all()}
    meta, ess = field_meta('employee'), is_ess(request)
    errors = []
    with transaction.atomic():
        for k, v in values.items():
            name = str(k)[4:]
            if name not in names:
                continue
            if isinstance(v, list):
                v = ', '.join(str(i) for i in v)
            elif isinstance(v, bool):
                v = 'Yes' if v else 'No'
            rules = (meta.get(name) or {}).get('rules') or {}
            if ess and (rules.get('ess_read_only') or not visible_on(rules, 'ess')):
                continue   # kept up to date by HR: an employee's own page never changes it
            row = Emp_CustomFieldValue.objects.filter(emp_master_id=emp_id, emp_custom_field=name).first() or \
                Emp_CustomFieldValue(emp_master_id=emp_id, emp_custom_field=name, created_by=request.user)
            row.field_value = None if v in (None, '') else str(v)
            try:
                row.save()
            except DjVE as e:
                d = getattr(e, 'message_dict', None) or {'field_value': e.messages}
                errors += [str(x) for xs in d.values() for x in (xs if isinstance(xs, (list, tuple)) else [xs])]
            except Exception as e:   # noqa: BLE001  a check of the serializer kind
                det = getattr(e, 'detail', None)
                errors.append(' '.join(str(x) for xs in (det.values() if isinstance(det, dict) else [det or e]) for x in (xs if isinstance(xs, (list, tuple)) else [xs])))
        if errors:
            transaction.set_rollback(True)
    return errors


def _history(request, rec, q):
    hide = hidden_in_history(request, rec.model, rec.obj)
    out = []
    for l in RecordLog.objects.filter(**q).select_related('user')[:300]:
        x = log_json(l, hide)
        if hide and l.action == 'updated' and isinstance(l.changes, dict) and l.changes and not x['changes']:
            continue   # only hidden fields changed
        out.append(x)
    return out


class RecordView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rec, err = get_record(request, request.query_params.get('endpoint'), request.query_params.get('id'))
        if err:
            if err.status_code == 400:   # v1.17.0 (audit M12): a screen without a record panel – an empty panel, not an error in the console
                return Response({'panel': False, 'model': None, 'id': request.query_params.get('id'), 'label': '', 'history': [], 'notes': [],
                                 'attachments': [], 'activities': [], 'fields': [], 'values': {}, 'owner': None,
                                 'admin': is_admin(request), 'me': request.user.id})
            return err
        q = dict(model=rec.key, object_id=rec.id)
        label = str(rec.obj)[:255] if rec.obj is not None else ''
        page = str(request.query_params.get('page') or '')[:255]
        from . import collab as C, social as SO   # v1.45.0 followers, star, tags, recently viewed
        try:
            C.auto_followers(rec, label, page)
            SO.seen(request.user, rec, label, page)
        except Exception:
            import logging
            logging.getLogger(__name__).exception('followers / recent')
        defs = list(FieldDef.objects.filter(model=rec.key, active=True))
        vals = {v.field_id: v.value for v in FieldValue.objects.filter(field__in=defs, object_id=rec.id)}
        acts = Activity.objects.filter(**q).exclude(state='cancelled').select_related('assigned_to', 'created_by', 'done_by')
        own_f, own_v = (emp_own_fields(rec.id, is_ess(request)) if rec.key == EMP_KEY else ([], {}))
        return Response({
            'model': rec.key, 'id': rec.id, 'label': str(rec.obj)[:255] if rec.obj is not None else '',
            'history': _history(request, rec, q),
            'notes': [msg_json(m) for m in Message.objects.filter(**q).select_related('author').prefetch_related('attachments')[:300]],
            'attachments': [att_json(a) for a in Attachment.objects.filter(**q).select_related('uploaded_by')],
            'activities': [act_json(a) for a in acts],
            'fields': [def_json(d) for d in defs],
            'values': {d.name: vals.get(d.id) for d in defs},
            'owner': _owner(rec.key),   # v1.16.0: the form's own designer (employee forms, assets), else null
            'own_fields': own_f,   # v1.105.2 the employee form designer's fields on the employee page ('ecf:<name>')
            'own_values': own_v,
            'admin': is_admin(request),
            'me': request.user.id,
            # v1.45.0
            'followers': C.followers_json(rec.key, rec.id),
            'following': C.is_following(rec.key, rec.id, request.user),
            'starred': SO.is_starred(request.user, rec.key, rec.id),
            'tags': SO.tags_of(rec.key, [rec.id]).get(rec.id, []),
        })


class NotesView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        rec, err = get_record(request, request.data.get('endpoint'), request.data.get('id'))
        if err:
            return err
        body = str(request.data.get('body') or '').strip()
        ids = [i for i in (request.data.get('attachment_ids') or []) if str(i).isdigit()]
        if not body and not ids:
            return Response({'detail': 'Write a note or attach a file.'}, status=status.HTTP_400_BAD_REQUEST)
        # v1.45.0: kind 'message' = Send message (to the followers, by e-mail too); 'note' = Log note (internal, notifies @mentions)
        from . import collab as C
        kind = 'message' if request.data.get('kind') == 'message' else 'note'
        mentions = C.mention_ids(body, request.data.get('mention_ids') or [])
        mentions = sorted(_company_users(request).filter(pk__in=mentions).values_list('pk', flat=True)) if mentions else []   # v1.73.19 (item 6): this company only
        label = str(rec.obj)[:255] if rec.obj is not None else ''
        parent = None
        if str(request.data.get('parent') or '').isdigit():   # v1.46.0 a reply in a thread
            parent = Message.objects.filter(pk=request.data['parent'], model=rec.key, object_id=rec.id).first()
            if parent is None:
                return Response({'detail': 'The note you reply to is not on this record.'}, status=status.HTTP_400_BAD_REQUEST)
            parent = parent.parent or parent   # one level of replies, like a thread
        m = Message.objects.create(model=rec.key, object_id=rec.id, body=body[:20000], author=request.user, kind=kind,
                                   subject=str(request.data.get('subject') or '')[:200], mentions=mentions, record_label=label,
                                   page=str(request.data.get('page') or '')[:255], parent=parent)
        if parent is not None:
            if parent.resolved:
                Message.objects.filter(pk=parent.pk).update(resolved=False, resolved_by=None, resolved_at=None)
            try:
                C.notify_reply(m, parent, request.user)
            except Exception:
                import logging
                logging.getLogger(__name__).exception('reply notification')
        if ids:
            m.attachments.set(Attachment.objects.filter(id__in=ids, model=rec.key, object_id=rec.id))
        extra = request.data.get('emails') or []
        if isinstance(extra, str):
            extra = re.split(r'[,;\s]+', extra)
        try:
            C.auto_followers(rec, label, m.page)   # v1.62.1: also when the message comes without opening the panel (API, mobile)
            C.follow(rec.key, rec.id, user=request.user, reason='author', label=label, page=m.page)
            C.deliver(m, request.user, extra if kind == 'message' else ())
        except Exception:
            import logging
            logging.getLogger(__name__).exception('message delivery')
        return Response(msg_json(m), status=status.HTTP_201_CREATED)


class NoteReactView(APIView):
    """v1.46.0 POST notes/<pk>/react/ {endpoint, id, emoji} – add or take back a reaction."""
    permission_classes = [IsAuthenticated]
    EMOJIS = ('👍', '✅', '❤️', '🎉', '👀', '🙏')

    def post(self, request, pk):
        rec, err = get_record(request, request.data.get('endpoint'), request.data.get('id'))
        if err:
            return err
        m = Message.objects.filter(pk=pk, model=rec.key, object_id=rec.id).first()
        if m is None:
            raise Http404
        e = str(request.data.get('emoji') or '')
        if e not in self.EMOJIS:
            return Response({'detail': 'Choose one of ' + ' '.join(self.EMOJIS)}, status=status.HTTP_400_BAD_REQUEST)
        r = dict(m.reactions or {})
        users = list(r.get(e, []))
        if request.user.id in users:
            users.remove(request.user.id)
        else:
            users.append(request.user.id)
        r[e] = users
        m.reactions = {k: v for k, v in r.items() if v}
        m.save(update_fields=['reactions'])
        return Response(msg_json(m))


class NoteResolveView(APIView):
    """v1.46.0 POST notes/<pk>/resolve/ {endpoint, id, resolved} – close or reopen a thread."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        rec, err = get_record(request, request.data.get('endpoint'), request.data.get('id'))
        if err:
            return err
        m = Message.objects.filter(pk=pk, model=rec.key, object_id=rec.id, parent__isnull=True).first()
        if m is None:
            raise Http404
        on = str(request.data.get('resolved', True)).lower() not in ('0', 'false', 'no')
        m.resolved, m.resolved_by, m.resolved_at = on, (request.user if on else None), (timezone.now() if on else None)
        m.save(update_fields=['resolved', 'resolved_by', 'resolved_at'])
        return Response(msg_json(m))


class NoteDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request, pk):
        m = Message.objects.filter(pk=pk).first()
        if m is None:
            raise Http404
        if m.author_id != request.user.id and not is_admin(request):
            return Response({'detail': 'You can only delete your own notes.'}, status=status.HTTP_403_FORBIDDEN)
        m.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AttachmentsView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        rec, err = get_record(request, request.data.get('endpoint'), request.data.get('id'))
        if err:
            return err
        files = request.FILES.getlist('file')
        if not files:
            return Response({'detail': 'Choose a file.'}, status=status.HTTP_400_BAD_REQUEST)
        out = []
        for f in files:
            if f.size > MAX_FILE:
                return Response({'detail': f'“{f.name}” is larger than 25 MB.'}, status=status.HTTP_400_BAD_REQUEST)
            a = Attachment.objects.create(model=rec.key, object_id=rec.id, file=f, name=f.name[:255], size=f.size,
                                          mime=(f.content_type or mimetypes.guess_type(f.name)[0] or '')[:120],
                                          field=str(request.data.get('field') or '')[:100], uploaded_by=request.user)
            out.append(att_json(a))
        return Response(out, status=status.HTTP_201_CREATED)


def _att_access(request, a):
    from django.apps import apps
    # the user must be able to open the record the file belongs to
    try:
        model = apps.get_model(a.model)
    except Exception:
        return False
    if is_admin(request):
        return True
    own = MODEL_SCOPES.get(model._meta.label)   # v1.22.0 add-on records
    if own is not None:
        try:
            return own(request, model._default_manager.filter(pk=a.object_id)).exists()
        except Exception:
            return False
    from AccessControl.access import scope_queryset

    class _V:  # scope rules only need the model
        zeo_scope = True
    try:
        return scope_queryset(request, _V(), model._default_manager.filter(pk=a.object_id)).exists()
    except Exception:
        return False


class AttachmentDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        a = Attachment.objects.filter(pk=pk).first()
        if a is None or not _att_access(request, a):
            raise Http404
        try:
            fh = a.file.open('rb')
        except (FileNotFoundError, OSError):   # v1.107.10 (QA 6/16) the file is gone from the disk (media/ not copied): 404, not a server error
            raise Http404
        resp = FileResponse(fh, as_attachment=request.query_params.get('inline') != '1', filename=a.name)
        return resp

    def delete(self, request, pk):
        a = Attachment.objects.filter(pk=pk).first()
        if a is None or not _att_access(request, a):
            raise Http404
        if a.uploaded_by_id != request.user.id and not is_admin(request):
            return Response({'detail': 'You can only delete files you attached.'}, status=status.HTTP_403_FORBIDDEN)
        a.file.delete(save=False)
        a.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _company_users(request):
    from UserManagement.models import CustomUser
    schema = connection.schema_name
    # members of the company, plus the user asking (a global admin may not be a member)
    return CustomUser.objects.filter(Q(tenants__schema_name=schema) | Q(pk=request.user.pk), is_active=True).distinct()


def _parse_date(v):
    if isinstance(v, datetime.date):
        return v
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y'):
        try:
            return datetime.datetime.strptime(str(v)[:10], fmt).date()
        except (TypeError, ValueError):
            continue
    return None


class ActivitiesView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        rec, err = get_record(request, request.data.get('endpoint'), request.data.get('id'))
        if err:
            return err
        d = request.data
        summary = str(d.get('summary') or '').strip()
        due = _parse_date(d.get('due_date')) or _zt_today()
        atype = d.get('activity_type') or 'todo'
        if atype not in dict(Activity.TYPES):
            return Response({'detail': 'Unknown activity type.'}, status=status.HTTP_400_BAD_REQUEST)
        who = d.get('assigned_to') or request.user.id
        user = _company_users(request).filter(pk=who).first()
        if user is None:
            return Response({'detail': 'Choose a user of this company.'}, status=status.HTTP_400_BAD_REQUEST)
        a = Activity.objects.create(model=rec.key, object_id=rec.id, record_label=str(rec.obj)[:255] if rec.obj else '',
                                    screen=rec.endpoint, page=str(d.get('page') or '')[:255], activity_type=atype,
                                    summary=summary or dict(Activity.TYPES)[atype], note=str(d.get('note') or '')[:5000],
                                    due_date=due, assigned_to=user, created_by=request.user)
        if user.pk != request.user.pk:   # v1.73.19 (item 6): the person given the activity is told in the bell (only the inbox listed it)
            try:
                from .collab import _bell
                _bell(user, f'{uname(request.user)} assigned you: {a.summary}'[:200], f'{a.record_label} – due {due:%d/%m/%Y}'
                      + (f'\n{a.note[:250]}' if a.note else ''), a.page, a.model, a.object_id)
            except Exception:   # noqa: BLE001
                pass
        return Response(act_json(a), status=status.HTTP_201_CREATED)


class ActivityDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        a = Activity.objects.filter(pk=pk).first()
        if a is None:
            raise Http404
        if request.user.id not in (a.assigned_to_id, a.created_by_id) and not is_admin(request):
            return Response({'detail': 'Only the assignee or the person who planned it can change this activity.'}, status=status.HTTP_403_FORBIDDEN)
        d = request.data
        if 'state' in d:
            st = d.get('state')
            if st not in dict(Activity.STATES):
                return Response({'detail': 'Unknown state.'}, status=status.HTTP_400_BAD_REQUEST)
            a.state = st
            a.done_at = timezone.now() if st == 'done' else None
            a.done_by = request.user if st == 'done' else None
        if 'feedback' in d:
            a.feedback = str(d.get('feedback') or '')[:5000]
        if 'summary' in d and str(d.get('summary')).strip():
            a.summary = str(d['summary']).strip()[:255]
        if 'note' in d:
            a.note = str(d.get('note') or '')[:5000]
        if 'due_date' in d:
            due = _parse_date(d.get('due_date'))
            if due:
                a.due_date = due
        if 'activity_type' in d and d['activity_type'] in dict(Activity.TYPES):
            a.activity_type = d['activity_type']
        if 'assigned_to' in d:
            u = _company_users(request).filter(pk=d.get('assigned_to')).first()
            if u is None:
                return Response({'detail': 'Choose a user of this company.'}, status=status.HTTP_400_BAD_REQUEST)
            a.assigned_to = u
        a.save()
        if a.state == 'done':  # done activities also show in the record's notes, like Odoo
            txt = f'Activity done: {a.get_activity_type_display()} – {a.summary}' + (f'\n{a.feedback}' if a.feedback else '')
            Message.objects.create(model=a.model, object_id=a.object_id, body=txt, author=request.user)
        return Response(act_json(a))


class TodoView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        scope = request.query_params.get('scope', 'mine')
        qs = Activity.objects.select_related('assigned_to', 'created_by', 'done_by')
        if scope == 'created':
            qs = qs.filter(created_by=request.user)
        elif scope == 'all' and is_admin(request):
            pass
        else:
            qs = qs.filter(assigned_to=request.user)
        state = request.query_params.get('state', 'open')
        if state != 'any':
            qs = qs.filter(state=state)
        today = _zt_today()
        rows = [act_json(a, today) for a in qs.order_by('due_date', 'id')[:1000]]
        mine = Activity.objects.filter(assigned_to=request.user, state='open')
        return Response({'results': rows, 'counts': {
            'overdue': mine.filter(due_date__lt=today).count(), 'today': mine.filter(due_date=today).count(),
            'planned': mine.filter(due_date__gt=today).count()}})


    def post(self, request):
        """v1.47.0 quick create: a to-do for me (or a colleague of the company) that belongs to no record."""
        d = request.data
        summary = str(d.get('summary') or '').strip()
        if not summary:
            return Response({'detail': 'Write what is to be done.'}, status=status.HTTP_400_BAD_REQUEST)
        due = _parse_date(d.get('due_date')) or _zt_today()
        who = request.user
        if d.get('assigned_to') and str(d.get('assigned_to')) != str(request.user.id):
            who = _company_users(request).filter(pk=d.get('assigned_to')).first()
            if who is None:
                return Response({'detail': 'Choose a user of this company.'}, status=status.HTTP_400_BAD_REQUEST)
        typ = d.get('activity_type') if d.get('activity_type') in dict(Activity.TYPES) else 'todo'
        a = Activity.objects.create(model='personal', object_id=str(who.id), record_label='Personal', screen='', page='/main-sidebar/todo',
                                    activity_type=typ, summary=summary[:255], note=str(d.get('note') or '')[:5000], due_date=due,
                                    assigned_to=who, created_by=request.user)
        if who.id != request.user.id:
            try:
                from . import collab as C
                C._bell(who, f'To-do from {uname(request.user)}: {a.summary}', a.note[:300], a.page, 'personal', a.id)
            except Exception:
                pass
        return Response(act_json(a), status=status.HTTP_201_CREATED)


class UsersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response([{'id': u.id, 'name': uname(u), 'username': u.username} for u in _company_users(request).order_by('username')])


# ---------------------------------------------------------------- form designer (extra fields)
SLUG = re.compile(r'[^a-z0-9_]+')


def _slug(label):
    s = SLUG.sub('_', str(label).strip().lower()).strip('_')
    return (s or 'field')[:90]


def _check_def(data):
    t = data.get('field_type') or 'text'
    if t not in TYPE_NAMES:
        return 'Choose a field type.'
    if not str(data.get('label') or '').strip():
        return 'Give the field a name.'
    if t in ('dropdown', 'multiselect', 'radio'):
        opts = [str(o).strip() for o in (data.get('options') or []) if str(o).strip()]
        if not opts:
            return 'Add at least one option.'
        if len({o.lower() for o in opts}) != len(opts):
            return 'Options must be different from each other.'
    return None


class FieldScreensView(APIView):
    """Screens that can get extra fields: every list API the app loads that creates records."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        counts = {}
        for d in FieldDef.objects.filter(active=True):
            counts[d.screen] = counts.get(d.screen, 0) + 1
        return Response({'counts': counts})


class FormLayoutView(APIView):
    """v1.39.0: the arrangement of a screen's form (drag and drop in the form layout designer). GET ?screen= → {layout, can_design};
    PUT {screen, data} saves it for the company; DELETE ?screen= puts the form back as built."""
    permission_classes = [IsAuthenticated]

    def _can(self, request):
        return has_code(request, 'add_fielddef', 'change_fielddef', 'view_emp_customfield', 'add_emp_customfield')

    def get(self, request):
        screen = request.query_params.get('screen') or ''
        row = FormLayout.objects.filter(screen=screen).first() if screen else None
        return Response({'screen': screen, 'layout': row.data if row else None, 'can_design': self._can(request),
                         'updated_at': row.updated_at if row else None})

    def put(self, request):
        if not self._can(request):
            return Response({'detail': 'You may not change the form layout.'}, status=status.HTTP_403_FORBIDDEN)
        screen = str(request.data.get('screen') or '')[:255]
        data = request.data.get('data') or {}
        if not screen or not isinstance(data, dict) or not isinstance(data.get('blocks', []), list):
            return Response({'detail': 'screen and data.blocks are required.'}, status=status.HTTP_400_BAD_REQUEST)
        blocks = []
        for b in data.get('blocks', [])[:400]:
            if not isinstance(b, dict) or not str(b.get('key') or ''):
                continue
            blocks.append({'key': str(b['key'])[:200], 'width': str(b.get('width') or '')[:10], 'hidden': bool(b.get('hidden'))})
        sections = [{'before': str(x.get('before') or '')[:200], 'title': str(x.get('title') or '')[:80]}
                    for x in (data.get('sections') or [])[:60] if isinstance(x, dict) and x.get('title')]
        # v1.105.2 tabs: a tab starts at a field ('before') and has a name; the fields before the first one are on the first tab
        tabs = [{'before': str(x.get('before') or '')[:200], 'title': str(x.get('title') or '')[:60]}
                for x in (data.get('tabs') or [])[:20] if isinstance(x, dict) and str(x.get('title') or '').strip() and x.get('before')]
        first_tab = str(data.get('first_tab') or '')[:60]
        _, model = model_of(request, screen)[0::2] if screen else (None, None)
        row, _ = FormLayout.objects.update_or_create(screen=screen, defaults={'data': {'blocks': blocks, 'sections': sections, 'tabs': tabs, 'first_tab': first_tab},
                                                                               'model': model_key(model) if model else '', 'updated_by': request.user})
        return Response({'screen': screen, 'layout': row.data, 'can_design': True})

    def delete(self, request):
        if not self._can(request):
            return Response({'detail': 'You may not change the form layout.'}, status=status.HTTP_403_FORBIDDEN)
        FormLayout.objects.filter(screen=request.query_params.get('screen') or '').delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class FieldsView(APIView):
    permission_classes = [IsAuthenticated]

    def _can_design(self, request):
        return has_code(request, 'add_fielddef', 'change_fielddef', 'view_emp_customfield', 'add_emp_customfield')

    def get(self, request):
        screen = request.query_params.get('screen')
        path, view, model = model_of(request, screen) if screen else (None, None, None)
        qs = FieldDef.objects.all()
        if screen:
            if model is None:   # v1.67.19: an empty answer, not a 400 in the console on every load (payroll run, accruals …)
                return Response({'model': None, 'screen': screen, 'can_design': False, 'types': [], 'fields': [], 'unsupported': True,
                                 'detail': 'This screen cannot get extra fields.'})
            qs = qs.filter(model=model_key(model))
        if request.query_params.get('active') == '1':
            qs = qs.filter(active=True)
        out = {'model': model_key(model) if model else None, 'screen': path,
               'can_design': self._can_design(request), 'types': [{'value': k, 'label': v} for k, v in FIELD_TYPES],
               'fields': [def_json(d) for d in qs]}
        if model is not None:
            # v1.16.0: forms with their own designer (employee forms, assets) – the panel opens that designer instead
            from DataTools.onedesign import owner_of, owner_message
            o = owner_of(model_key(model))
            if o:
                out['owner'] = o
                out['owner_message'] = owner_message(model_key(model))
                out['can_design'] = self._can_design(request) or has_code(request, 'add_assetcustomfield', 'change_assetcustomfield')
        return Response(out)

    def post(self, request):
        if not self._can_design(request):
            return Response({'detail': 'You do not have permission to design forms.'}, status=status.HTTP_403_FORBIDDEN)
        d = request.data
        path, view, model = model_of(request, d.get('screen'))
        if model is None:
            return Response({'detail': 'This screen cannot get extra fields.'}, status=status.HTTP_400_BAD_REQUEST)
        # v1.16.0: one designer per form – employee forms and assets are designed in their own designer
        from DataTools.onedesign import owner_of, owner_message, model_field_duplicate
        if owner_of(model_key(model)):
            return Response({'detail': owner_message(model_key(model)), 'owner': owner_of(model_key(model))}, status=status.HTTP_409_CONFLICT)
        msg = _check_def(d)
        if msg:
            return Response({'detail': msg}, status=status.HTTP_400_BAD_REQUEST)
        cap = model_field_duplicate(model, d.get('label'))
        if cap:
            return Response({'detail': f'“{str(d.get("label")).strip()}” is already a field of this screen ({cap}). Use that field instead of adding an extra one.'},
                            status=status.HTTP_400_BAD_REQUEST)
        from DataTools.fieldrules import clean_rules
        rules, rmsg = clean_rules(_rules_in(d), d.get('field_type') or 'text')
        if rmsg:
            return Response({'detail': rmsg}, status=status.HTTP_400_BAD_REQUEST)
        dmsg = _check_default(d, rules)
        if dmsg:
            return Response({'detail': dmsg}, status=status.HTTP_400_BAD_REQUEST)
        key = model_key(model)
        name = _slug(d.get('name') or d.get('label'))
        if FieldDef.objects.filter(model=key, name=name).exists() or FieldDef.objects.filter(model=key, label__iexact=str(d['label']).strip()).exists():
            return Response({'detail': f'A field called “{d["label"]}” already exists on this screen.'}, status=status.HTTP_400_BAD_REQUEST)
        last = FieldDef.objects.filter(model=key).order_by('-order').first()
        f = FieldDef.objects.create(
            screen=path, model=key, name=name, label=str(d['label']).strip()[:150], field_type=d.get('field_type') or 'text',
            options=[str(o).strip() for o in (d.get('options') or []) if str(o).strip()], required=bool(d.get('required')),
            section=str(d.get('section') or '').strip()[:100], order=int(d.get('order') or ((last.order + 10) if last else 10)),
            help_text=str(d.get('help_text') or '')[:255], default=str(d.get('default') or '')[:255],
            show_in_list=bool(d.get('show_in_list', True)), rules=rules, created_by=request.user)
        return Response(def_json(f), status=status.HTTP_201_CREATED)

    def put(self, request):
        """Update one field ({id, ...}) or re-order many ({order: [id, id, ...]})."""
        if not self._can_design(request):
            return Response({'detail': 'You do not have permission to design forms.'}, status=status.HTTP_403_FORBIDDEN)
        d = request.data
        if isinstance(d.get('order'), list):
            for i, pk in enumerate(d['order']):
                FieldDef.objects.filter(pk=pk).update(order=(i + 1) * 10)
            return Response({'ok': True})
        f = FieldDef.objects.filter(pk=d.get('id')).first()
        if f is None:
            raise Http404
        from DataTools.onedesign import owner_of, owner_message
        if owner_of(f.model) and not (set(d.keys()) <= {'id', 'active'} and not d.get('active')):
            # v1.16.0: a field of a form with its own designer can only be switched off here (the migration moves it)
            return Response({'detail': owner_message(f.model), 'owner': owner_of(f.model)}, status=status.HTTP_409_CONFLICT)
        merged = {**def_json(f), **{k: v for k, v in d.items() if k != 'id'}}
        msg = _check_def(merged)
        if msg:
            return Response({'detail': msg}, status=status.HTTP_400_BAD_REQUEST)
        if FieldDef.objects.filter(model=f.model, label__iexact=str(merged['label']).strip()).exclude(pk=f.pk).exists():
            return Response({'detail': f'A field called “{merged["label"]}” already exists on this screen.'}, status=status.HTTP_400_BAD_REQUEST)
        from DataTools.fieldrules import clean_rules
        rules, rmsg = clean_rules(_rules_in(merged), merged.get('field_type') or 'text')
        if rmsg:
            return Response({'detail': rmsg}, status=status.HTTP_400_BAD_REQUEST)
        dmsg = _check_default(merged, rules)
        if dmsg:
            return Response({'detail': dmsg}, status=status.HTTP_400_BAD_REQUEST)
        # a new type / fewer options / new rules: list the records whose stored value no longer fits
        bad = _affected(f, merged, rules)
        if bad and str(d.get('confirm')).lower() not in ('true', '1', 'yes'):
            return Response({'detail': f'{len(bad)} record(s) have a value that does not fit the changed field. '
                                       f'Save again with confirm to keep the change; those values stay as they are until the records are edited.',
                             'affected': bad[:200], 'affected_count': len(bad), 'needs_confirm': True},
                            status=status.HTTP_409_CONFLICT)
        f.rules = rules
        f.label = str(merged['label']).strip()[:150]
        f.field_type = merged['field_type']
        f.options = [str(o).strip() for o in (merged.get('options') or []) if str(o).strip()]
        f.required = bool(merged.get('required'))
        f.section = str(merged.get('section') or '').strip()[:100]
        f.order = int(merged.get('order') or f.order)
        f.help_text = str(merged.get('help_text') or '')[:255]
        f.default = str(merged.get('default') or '')[:255]
        f.show_in_list = bool(merged.get('show_in_list'))
        f.active = bool(merged.get('active', True))
        f.save()
        out = def_json(f)
        if bad:
            out['affected'] = bad[:200]
            out['affected_count'] = len(bad)
        return Response(out)

    def delete(self, request):
        if not self._can_design(request):
            return Response({'detail': 'You do not have permission to design forms.'}, status=status.HTTP_403_FORBIDDEN)
        f = FieldDef.objects.filter(pk=request.query_params.get('id')).first()
        if f is None:
            raise Http404
        f.delete()  # values go with it
        return Response(status=status.HTTP_204_NO_CONTENT)


def _rules_in(d):
    """Rules sent as {"rules": {...}} or as top-level keys (min, max, regex …)."""
    from DataTools.fieldrules import RULE_KEYS
    r = dict(d.get('rules') or {}) if isinstance(d.get('rules'), dict) else {}
    for k in RULE_KEYS:
        if k in d and k != 'default':
            r[k] = d.get(k)
    r.pop('default', None)   # extra fields keep their default in FieldDef.default
    return r


class _Probe:
    """A field definition as clean_value needs it, from designer input (nothing saved)."""
    def __init__(self, data, rules, required=False):
        self.label = str(data.get('label') or data.get('name') or 'Field').strip()
        self.field_type = data.get('field_type') or 'text'
        self.options = [str(o).strip() for o in (data.get('options') or []) if str(o).strip()]
        self.required = required
        self.rules = rules


def _check_default(data, rules):
    dv = data.get('default')
    if dv in (None, ''):
        dv = (rules or {}).get('default')
    if dv in (None, '') or (data.get('field_type') or 'text') in ('file', 'employee'):
        return None
    _, err = clean_value(_Probe(data, rules), dv)
    return f'Default value – {err}' if err else None


def _affected(f, merged, rules):
    """Stored values of field f that would not pass the changed definition."""
    probe = _Probe(merged, rules)
    if (probe.field_type == f.field_type and probe.options == list(f.options or []) and (rules or {}) == (f.rules or {})):
        return []
    out = []
    for v in FieldValue.objects.filter(field=f).exclude(value=None).only('object_id', 'value')[:5000]:
        if v.value in ('', []):
            continue
        _, err = clean_value(probe, v.value)
        if err:
            out.append({'object_id': v.object_id, 'value': _show(v.value), 'error': err})
    return out


EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
PHONE = re.compile(r'^[+0-9 ()\-]{6,20}$')
URL = re.compile(r'^(https?://)?((?:[^\s/$.?#:]+\.)+(?:[^\W\d_]{2,}|xn--[a-z0-9-]+)|localhost)(:\d{1,5})?([/?#][^\s]*)?$', re.I)   # v1.70.7: a domain with a dot ("zeo" is not a web link)
COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')


def clean_value(f, v):
    """Check and normalise a value for a designer field. Returns (value, error).
    v1.12.0: also applies the field's rules (lowest / highest, length, pattern) and a required
    Yes / No field must be ticked."""
    val, err = _clean_typed(f, v)
    if err:
        return val, err
    t = getattr(f, 'field_type', 'text')
    if t == 'checkbox' and getattr(f, 'required', False) and val is False:
        return None, f'{f.label} must be ticked.'
    rules = getattr(f, 'rules', None) or {}
    if rules and val is not None:
        from DataTools.fieldrules import check_rules
        msg = check_rules(f.label, t, val, rules)
        if msg:
            return None, msg
    return val, None


def _clean_typed(f, v):
    empty = v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)
    if empty:
        return (None, f'{f.label} is required.') if f.required else (None, None)
    t = f.field_type
    try:
        if t in ('text', 'textarea'):
            return str(v)[:10000], None
        if t == 'integer':
            s = str(v).replace(',', '').strip()
            if not re.match(r'^-?\d+$', s):
                raise ValueError
            return int(s), None
        if t in ('decimal', 'currency', 'percent'):
            n = float(str(v).replace(',', '').replace('%', '').strip())
            if n != n or n in (float('inf'), float('-inf')):
                raise ValueError
            if t == 'percent' and not 0 <= n <= 100:
                return None, f'{f.label}: enter a percentage between 0 and 100.'
            return round(n, 2 if t == 'currency' else 4), None
        if t == 'rating':
            n = int(str(v).strip())
            return (n, None) if 1 <= n <= 5 else (None, f'{f.label}: choose 1 to 5 stars.')
        if t == 'date':
            d = _parse_date(v)
            return (d.isoformat(), None) if d else (None, f'{f.label}: enter a date.')
        if t == 'datetime':
            s = str(v).strip().replace(' ', 'T')
            return datetime.datetime.fromisoformat(s[:19]).strftime('%Y-%m-%dT%H:%M'), None
        if t == 'time':
            s = str(v).strip()
            if not re.match(r'^\d{1,2}:\d{2}(:\d{2})?$', s):
                raise ValueError
            h, m = s.split(':')[:2]
            return datetime.datetime.strptime(f'{int(h):02d}:{m}', '%H:%M').strftime('%H:%M'), None
        if t == 'checkbox':
            if isinstance(v, bool):
                return v, None
            s = str(v).strip().lower()
            if s in ('1', 'true', 'yes', 'y', 'on'):
                return True, None
            if s in ('0', 'false', 'no', 'n', 'off'):
                return False, None
            return None, f'{f.label}: choose Yes or No.'
        if t in ('dropdown', 'radio'):
            opts = {o.lower(): o for o in f.options or []}
            o = opts.get(str(v).strip().lower())
            return (o, None) if o else (None, f'{f.label}: choose one of {", ".join(f.options)}.')
        if t == 'multiselect':
            items = v if isinstance(v, list) else [x for x in re.split(r'[;,]', str(v)) if x.strip()]
            opts = {o.lower(): o for o in f.options or []}
            out = []
            for x in items:
                o = opts.get(str(x).strip().lower())
                if not o:
                    return None, f'{f.label}: “{x}” is not one of the options.'
                if o not in out:
                    out.append(o)
            if not out:
                return (None, f'{f.label} is required.') if f.required else (None, None)
            return [o for o in f.options if o in out], None
        if t == 'email':
            s = str(v).strip()
            return (s, None) if EMAIL.match(s) else (None, f'{f.label}: enter a valid e-mail address.')
        if t == 'phone':
            s = str(v).strip()
            return (s, None) if PHONE.match(s) else (None, f'{f.label}: enter a valid phone number.')
        if t == 'url':
            s = str(v).strip()
            return (s, None) if URL.match(s) else (None, f'{f.label}: enter a valid web link.')
        if t == 'color':
            s = str(v).strip()
            return (s, None) if COLOR.match(s) else (None, f'{f.label}: choose a colour.')
        if t == 'employee':
            from EmpManagement.models import emp_master
            if isinstance(v, dict):   # v1.67.19 (field check): the form sends the picked employee as {id, code, name}
                v = v.get('id') or v.get('code') or ''
            e = emp_master.objects.filter(Q(pk=v) if str(v).isdigit() else Q(emp_code__iexact=str(v).strip())).first()
            return ({'id': e.id, 'code': e.emp_code, 'name': ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)}, None) if e else (None, f'{f.label}: employee not found.')
        if t == 'file':
            if isinstance(v, dict) and v.get('id'):
                a = Attachment.objects.filter(pk=v['id']).first()
                if a is not None and getattr(f, 'model', None) and a.model != f.model:
                    a = None   # v1.105.2 only a file of this screen's records (not the id of a file of another screen)
                return ({'id': a.id, 'name': a.name}, None) if a else (None, f'{f.label}: the file was not found.')
            return None, f'{f.label}: upload a file.'
    except (TypeError, ValueError):
        return None, f'{f.label}: “{v}” is not a valid {TYPE_NAMES.get(t, t).lower()}.'
    return v, None


def is_ess(request):
    """True for a self-service employee (no back-office rights in this company)."""
    from AccessControl.access import ctx
    try:
        c = ctx(request)
        return not (c.admin or c.codes)
    except Exception:
        return False


def check_values(request, model_label, obj_id, values, partial=True, create=False, obj=None, check_only=False):
    """Validate designer values for a record without saving. Returns (errors, {FieldDef: clean value})."""
    from DataTools.fieldrules import show_if_ok, visible_on
    defs = {d.name: d for d in FieldDef.objects.filter(model=model_label, active=True)}
    by_label = {d.label.lower(): d for d in defs.values()}
    stored = {}
    if obj_id not in (None, ''):
        stored = {v.field_id: v.value for v in FieldValue.objects.filter(field__in=defs.values(), object_id=str(obj_id))}
    given = {}
    for k, v in (values or {}).items():
        f = defs.get(k) or by_label.get(str(k).lower())
        if f is not None:
            given[f] = v
    defaulted = set()
    if create:   # defaults of a new record (v1.12.0: applied on the server too)
        for f in defs.values():
            if f not in given and f.default not in (None, '') and f.field_type not in ('file', 'employee'):
                given[f] = f.default
                defaulted.add(f)
    # values the "show only if" conditions look at: the record, what is stored, what is sent
    current = {}
    if obj is not None:
        for fld in obj._meta.concrete_fields:
            current[fld.name] = getattr(obj, fld.attname, None)
    for f in defs.values():
        if f.id in stored:
            current[f.name] = stored[f.id]
            current[f.label] = stored[f.id]
    for f, v in given.items():
        current[f.name] = v
        current[f.label] = v
    ess = is_ess(request)
    errors, clean = [], {}
    for f, v in given.items():
        shown = show_if_ok(f.rules, current)
        if ess and ((f.rules or {}).get('ess_read_only') or not visible_on(f.rules, 'ess')) and f not in defaulted:
            val, err = clean_value(f, v)
            if (val if not err else v) != stored.get(f.id) and not (val in (None, '', []) and stored.get(f.id) in (None, '', [])):
                errors.append(f'{f.label} is kept up to date by HR; you cannot change it.')
            continue
        if check_only and f.field_type == 'file' and isinstance(v, dict) and v.get('pending'):
            clean[f] = v   # chosen in the form, uploaded right after the record is saved
            continue
        val, err = clean_value(f, v)
        if err and not shown and val is None and (v is None or v == '' or v == []):
            err = None   # hidden by its condition: not required
        if err:
            errors.append(err)
        else:
            clean[f] = val
    if not partial or create:
        for f in defs.values():
            if not f.required or not show_if_ok(f.rules, current):
                continue
            have = clean.get(f) if f in clean else stored.get(f.id)
            if f in given and f not in clean:
                continue   # already reported
            if have in (None, '', []) or (f.field_type == 'checkbox' and have is False):
                if ess and ((f.rules or {}).get('ess_read_only') or not visible_on(f.rules, 'ess')):
                    continue
                errors.append(f'{f.label} is required.' if f.field_type != 'checkbox' else f'{f.label} must be ticked.')
    return errors, clean


def save_values(request, model_label, obj_id, values, partial=True, create=False, obj=None):
    """Validate and store designer values for a record. Returns a list of error messages."""
    errors, clean = check_values(request, model_label, obj_id, values, partial=partial, create=create, obj=obj)
    if errors:
        return errors
    for f, val in clean.items():
        old = FieldValue.objects.filter(field=f, object_id=str(obj_id)).first()
        old_val = old.value if old else None
        if old_val == val:
            continue
        FieldValue.objects.update_or_create(field=f, object_id=str(obj_id), defaults={'value': val, 'updated_by': request.user})
        _log_value(request, model_label, obj_id, f, old_val, val)
    return []


def _kit_regs(model):
    """v1.105.2 the registers of the apps (app kit) that show this record type"""
    try:
        from zeo.appkit.engine import REGISTRY
    except Exception:   # noqa: BLE001
        return []
    return [r for a in REGISTRY.values() for r in a.regs.values() if r.model is model]


def can_write(request, rec):
    """May the user change this record's extra fields? Admin, add_/change_ rights on the model, or their own record."""
    from AccessControl.access import ctx, emp_path, user_fields
    c = ctx(request)
    if c.admin:
        return True
    regs = _kit_regs(rec.model)
    if regs:
        # v1.105.2 a screen of the apps: its own rule – the app's roles, the View / Add / Change ticks, own records, the state
        # (before, only the Add / Change ticks counted, so a Sales manager could not fill the extra fields of an order they may edit)
        try:
            if rec.obj is None:
                return any(r.can_create(request) for r in regs)
            return any(r.can_edit(rec.obj, request) for r in regs)
        except Exception:   # noqa: BLE001
            return False
    if c.model_right('change', rec.model) or c.model_right('add', rec.model):   # v1.105.2 with its app (Sales and Purchase "order" …)
        return True
    if rec.obj is None:
        return False
    ep = emp_path(rec.model)
    if ep is not None and c.emp is not None:
        q = {'pk': rec.obj.pk, **({ep: c.emp} if ep else {'pk': c.emp.pk})}
        if rec.model._default_manager.filter(**q).exists():
            return True
    for uf in user_fields(rec.model):
        if getattr(rec.obj, f'{uf}_id', None) == request.user.id:
            return True
    return False


def _show(v):
    if isinstance(v, dict):
        return v.get('name') or v.get('code') or str(v)
    if isinstance(v, list):
        return ', '.join(map(str, v))
    if isinstance(v, bool):
        return 'Yes' if v else 'No'
    return v


def _log_value(request, model_label, obj_id, f, old, new):
    from .tracking import current_request
    req = current_request()
    meta = getattr(req, 'META', {}) if req is not None else {}
    RecordLog.objects.create(model=model_label, object_id=str(obj_id), action='updated',
                             changes={f'x_{f.name}': {'label': f.label, 'old': _show(old), 'new': _show(new)}},
                             user=request.user, user_name=uname(request.user)[:150],
                             ip=(meta.get('HTTP_X_FORWARDED_FOR') or meta.get('REMOTE_ADDR') or '').split(',')[0][:64],
                             path=(getattr(req, 'path', '') or '')[:255], method=getattr(req, 'method', '') or '')


class ValuesView(APIView):
    permission_classes = [IsAuthenticated]

    def put(self, request):
        rec, err = get_record(request, request.data.get('endpoint'), request.data.get('id'))
        if err:
            return err
        if not can_write(request, rec):
            return Response({'detail': 'You do not have permission to change this record.'}, status=status.HTTP_403_FORBIDDEN)
        create = str(request.data.get('create')).lower() in ('true', '1')
        vals_in = dict(request.data.get('values') or {})
        own = {k: vals_in.pop(k) for k in [k for k in vals_in if str(k).startswith('ecf:')]}
        if own and rec.key == EMP_KEY:   # v1.105.2 the employee form designer's fields, from the employee page
            errors = save_emp_own(request, rec.id, own)
            if errors:
                return Response({'detail': ' '.join(errors), 'errors': errors}, status=status.HTTP_400_BAD_REQUEST)
        errors = save_values(request, rec.key, rec.id, vals_in,
                             partial=not (request.data.get('full') or create), create=create, obj=rec.obj)
        if errors:
            return Response({'detail': ' '.join(errors), 'errors': errors}, status=status.HTTP_400_BAD_REQUEST)
        defs = FieldDef.objects.filter(model=rec.key, active=True)
        vals = {v.field.name: v.value for v in FieldValue.objects.filter(field__in=defs, object_id=rec.id).select_related('field')}
        return Response({'values': vals})

    def get(self, request):
        path, view, model = model_of(request, request.query_params.get('endpoint'))
        if model is None:
            return Response({'fields': [], 'values': {}})
        key = model_key(model)
        defs = list(FieldDef.objects.filter(model=key, active=True))
        ecf = []
        if model._meta.model_name == 'emp_master':   # employee custom fields of the employee form designer
            try:
                from EmpManagement.models import Emp_CustomField
                ecf = list(Emp_CustomField.objects.values_list('emp_custom_field', flat=True))
            except Exception:
                ecf = []
        acf = []
        if key == 'OrganisationManager.asset':   # v1.16.0: asset custom fields (the asset form's one designer)
            try:
                from OrganisationManager.models import AssetCustomField
                acf = list(AssetCustomField.objects.all())
            except Exception:
                acf = []
        if not defs and not ecf and not acf:
            return Response({'fields': [], 'values': {}})
        ids = [i for i in str(request.query_params.get('ids') or '').split(',') if i.strip()][:5000]
        ok = visible(request, view, model, ids)
        out = {}
        for v in FieldValue.objects.filter(field__in=defs, object_id__in=list(ok)).select_related('field'):
            out.setdefault(v.object_id, {})[v.field.name] = _show(v.value)
        from DataTools.fieldrules import visible_on
        ess = is_ess(request)
        fields = []
        for d in defs:
            j = def_json(d)
            j['show_in_list'] = bool(d.show_in_list) and visible_on(d.rules, 'list')
            j['show_in_export'] = visible_on(d.rules, 'export')
            if ess and not visible_on(d.rules, 'ess'):
                for row in out.values():
                    row.pop(d.name, None)
                continue
            fields.append(j)
        if ecf:
            # v1.12.0: employee custom fields with their real type, options and "show on" settings
            from EmpManagement.models import Emp_CustomField, Emp_CustomFieldValue
            from DataTools.forms import field_meta
            meta = field_meta('employee')
            hidden = set()
            for c in Emp_CustomField.objects.all():
                m = meta.get(c.emp_custom_field, {})
                rules = m.get('rules') or {}
                if (ess and not visible_on(rules, 'ess')) or m.get('alias_of'):   # v1.16.0: merged fields are not shown twice
                    hidden.add(c.emp_custom_field)
                    continue
                fields.append({'name': 'ecf:' + c.emp_custom_field, 'label': c.emp_custom_field, 'field_type': c.data_type or 'text',
                               'options': c.dropdown_values or c.radio_values or [], 'show_in_list': visible_on(rules, 'list'),
                               'show_in_export': visible_on(rules, 'export'), 'active': True, 'section': m.get('section', ''),
                               'order': m.get('order', c.pk * 10), 'required': bool(m.get('mandatory'))})
            for v in Emp_CustomFieldValue.objects.filter(emp_master_id__in=list(ok)).values('emp_master_id', 'emp_custom_field', 'field_value'):
                if v['emp_custom_field'] not in hidden:
                    out.setdefault(str(v['emp_master_id']), {})['ecf:' + v['emp_custom_field']] = v['field_value']
        if acf:
            from OrganisationManager.models import AssetCustomFieldValue
            from DataTools.onedesign import asset_meta, asset_field_json
            meta = asset_meta()
            names = {}
            for c in acf:
                j = asset_field_json(c, meta)
                if j['alias_of']:
                    continue
                names[c.id] = c.custom_field
                fields.append({'name': 'acf:' + c.custom_field, 'label': c.custom_field, 'field_type': j['type'], 'options': j['options'],
                               'show_in_list': visible_on(j['rules'], 'list'), 'show_in_export': visible_on(j['rules'], 'export'),
                               'active': True, 'section': j['section'], 'order': j['order'], 'required': j['required']})
            for v in AssetCustomFieldValue.objects.filter(asset_id__in=list(ok), custom_field_id__in=list(names)).values('asset_id', 'custom_field_id', 'field_value'):
                out.setdefault(str(v['asset_id']), {})['acf:' + names[v['custom_field_id']]] = v['field_value']
        return Response({'fields': fields, 'values': out})


class ValuesCheckView(APIView):
    """v1.12.0: check extra field values before the screen saves its record (nothing is stored).
    POST values/check/ {endpoint, id (empty for a new record), values: {name: value}}
    -> 200 {ok: true, values: {name: clean value}} or 400 {detail, errors}"""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        endpoint, obj_id = request.data.get('endpoint'), request.data.get('id')
        obj = None
        if obj_id not in (None, ''):
            rec, err = get_record(request, endpoint, obj_id)
            if err:
                return err
            key, obj = rec.key, rec.obj
        else:
            path, view, model = model_of(request, endpoint)
            if model is None:
                return Response({'detail': 'This screen cannot get extra fields.'}, status=status.HTTP_400_BAD_REQUEST)
            key = model_key(model)
        create = obj_id in (None, '')
        errors, clean = check_values(request, key, obj_id if not create else None, request.data.get('values') or {},
                                     partial=not create, create=create, obj=obj, check_only=True)
        if errors:
            return Response({'detail': ' '.join(errors), 'errors': errors}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'ok': True, 'values': {f.name: v for f, v in clean.items()}})


# ---------------------------------------------------------------- per-user layouts
class DashboardLayoutView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        l = DashboardLayout.objects.filter(user=request.user, dashboard=request.query_params.get('name', 'main')).first()
        return Response({'hidden': l.hidden if l else [], 'order': l.order if l else []})

    def put(self, request):
        name = request.query_params.get('name', 'main')
        hidden = [str(x)[:60] for x in (request.data.get('hidden') or [])][:200]
        order = [str(x)[:60] for x in (request.data.get('order') or [])][:200]
        DashboardLayout.objects.update_or_create(user=request.user, dashboard=name[:40], defaults={'hidden': hidden, 'order': order})
        return Response({'hidden': hidden, 'order': order})


class ListLayoutView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        l = ListLayout.objects.filter(user=request.user, key=request.query_params.get('key', '')[:255]).first()
        return Response(l.data if l else {})

    def put(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        ListLayout.objects.update_or_create(user=request.user, key=request.query_params.get('key', '')[:255], defaults={'data': data})
        return Response(data)


# ---------------------------------------------------------------- organisation chart
class OrgChartView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from EmpManagement.models import emp_master
        from AccessControl.access import scope_queryset

        class _V:
            zeo_scope = True
            self_service_actions = ('list',)   # everyone may see the company's structure (names and roles only)
        qs = emp_master.objects.filter(is_active=True) if hasattr(emp_master, 'is_active') else emp_master.objects.all()
        qs = scope_queryset(request, _V(), qs).select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_reporting_manager')
        emps = list(qs)
        by_user = {}
        for e in emp_master.objects.exclude(users=None).only('id', 'users'):
            by_user[e.users_id] = e.id
        dotted, seconded = {}, {}
        try:   # v1.58.0 matrix reporting: functional (dotted-line) manager and active assignments per employee
            from ZeoHR import matrix as MX
            from ZeoHR.models import MatrixLink
            from Translations.i18n import tr as _tr
            ids = [e.id for e in emps]
            for m in MatrixLink.objects.filter(employee_id__in=ids):
                if MX.matrix_link(m.employee_id) is not None and by_user.get(m.functional_manager_id):
                    dotted[m.employee_id] = {'manager': by_user[m.functional_manager_id], 'area': m.area}
            for a in MX.active_on(ids):
                where = a.project.title if a.project_id else (a.department.dept_name if a.department_id else (a.host_branch.branch_name if a.host_branch_id else ''))
                seconded.setdefault(a.employee_id, []).append({'kind': _tr(a.get_kind_display()), 'where': where, 'percent': MX.pct(a.percent),
                                                               'manager': by_user.get(a.manager_id) if a.manager_id else None})
        except Exception:
            pass
        out = []
        for e in emps:
            mgr = by_user.get(e.emp_reporting_manager_id) if getattr(e, 'emp_reporting_manager_id', None) else None
            if mgr is None and getattr(e, 'emp_reports_to_id', None):   # v1.26.0: Reports to (employee), e.g. from the bulk upload
                mgr = e.emp_reports_to_id
            photo = None
            try:
                photo = e.emp_profile_pic.url if e.emp_profile_pic else None
            except Exception:
                photo = None
            out.append({'id': e.id, 'code': e.emp_code, 'name': ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x),
                        'designation': str(e.emp_desgntn_id) if e.emp_desgntn_id_id else '',
                        'department': str(e.emp_dept_id) if e.emp_dept_id_id else '',
                        'branch': str(e.emp_branch_id) if e.emp_branch_id_id else '',
                        # v1.107.2 (security test): the company e-mail – the personal one went to every colleague ("names and roles only")
                        'email': getattr(e, 'emp_company_email', '') or '', 'photo': photo,
                        'manager': mgr if mgr != e.id else None,
                        'dotted': dotted.get(e.id), 'assignments': seconded.get(e.id, [])})
        return Response(out)
