# v1.67.9 (screens) item 19: dates shown dd/mm/yyyy (date-times dd/mm/yyyy HH:MM)
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
"""v1.47.0 – navigation and the social side of the product:

* search()        global search (Ctrl+K): employees and the records of every active app, with the user's rights
* quick_creates() what the user may create from the '+' button (records of the active apps)
* wall()          birthdays, work anniversaries, new joiners and announcements with reactions and comments
* team_hub()      the manager's "My team" page: who is in / out today, approvals, documents, goals, celebrations, 1:1s
* RELEASES        the release notes of the "What's new" panel
"""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .models import OneOnOne, UserFlag, WallComment, WallReaction

WALL_EMOJIS = ['👍', '❤️', '🎉', '👏', '🎂', '🙏']


# ------------------------------------------------------------------ helpers
def my_emp(user):
    from EmpManagement.models import emp_master
    if user is None or not getattr(user, 'pk', None):
        return None
    return emp_master.objects.filter(users=user).select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id').first()


def emp_name(e):
    if not e:
        return ''
    return ' '.join(x for x in (e.emp_first_name, e.emp_last_name) if x) or e.emp_code


def photo(e):
    try:
        return e.emp_profile_pic.url if e.emp_profile_pic else None
    except Exception:
        return None


def emp_page(eid):
    return f'/main-sidebar/sub-sidebar/employee-details/{eid}/details'


def active_emps():
    from EmpManagement.models import emp_master
    qs = emp_master.objects.all()
    if any(f.name == 'is_active' for f in emp_master._meta.fields):
        qs = qs.filter(Q(is_active=True) | Q(is_active__isnull=True))
    return qs


def branch_emps(request):
    """Active employees of the branches the user works in (everyone for a company admin)."""
    from AccessControl.access import allowed_branches
    qs = active_emps()
    try:
        b = allowed_branches(request)
    except Exception:
        b = []
    if b is not None:
        me = my_emp(request.user)
        qs = qs.filter(Q(emp_branch_id__in=b) | Q(pk=me.pk if me else 0)) if b else qs.filter(pk=me.pk if me else 0)
    return qs


def kit_apps():
    """The kit apps (CRM, Property, Maintenance, Assets, People, Masters …) active in the company."""
    try:
        from zeo.appkit.engine import REGISTRY
    except Exception:
        return []
    out = []
    for a in REGISTRY.values():
        try:
            if a.activated():
                out.append(a)
        except Exception:
            continue
    return out


# ------------------------------------------------------------------ global search
def _emp_scope(request, qs):
    from AccessControl.access import scope_queryset

    class _V:
        zeo_scope = True
    return scope_queryset(request, _V(), qs)


def search_employees(request, q, limit=8):
    qs = active_emps()
    cond = Q()
    for part in q.split():
        cond &= (Q(emp_code__icontains=part) | Q(emp_first_name__icontains=part) | Q(emp_last_name__icontains=part)
                 | Q(emp_personal_email__icontains=part) | Q(emp_company_email__icontains=part) | Q(emp_mobile_number_1__icontains=part))
    try:
        qs = _emp_scope(request, qs.filter(cond))
    except Exception:
        return []
    qs = qs.select_related('emp_dept_id', 'emp_desgntn_id')
    rows = list(qs.order_by('emp_first_name', 'emp_code', 'pk')[:limit])
    exact = [e for e in rows if (e.emp_code or '').lower() == q.lower()]
    rows = exact + [e for e in rows if e not in exact]
    return [{'type': 'employee', 'group': 'Employees', 'title': emp_name(e), 'number': e.emp_code,
             'subtitle': ' · '.join(x for x in (e.emp_code, str(e.emp_desgntn_id) if e.emp_desgntn_id_id else '',
                                               str(e.emp_dept_id) if e.emp_dept_id_id else '') if x),
             'page': emp_page(e.id), 'photo': photo(e), 'icon': 'person'} for e in rows]


def search_records(request, q, per_reg=4, limit=90, per_app=6):
    # v1.107.2 (QA 2/16) every app gets its turn: the search stopped at 30 records, so a common word ("test", "office")
    # filled the list from CRM, the first app, and the records of Garage, Assets, Property … were never found
    from zeo.appkit.engine import field_of, value
    out = []
    for a in kit_apps():
        n_app = 0
        for r in a.regs.values():
            if len(out) >= limit:
                return out
            if n_app >= per_app:
                break
            try:
                if r.child_of or not r.can_open(request):
                    continue
                fields = list(dict.fromkeys(list(r.search or ()) + ([r.title] if isinstance(r.title, str) else [])))
                cond = Q()
                for s_ in fields:
                    base = s_.split('__')[0]
                    f = field_of(r.model, base)
                    if f is None:
                        continue
                    if getattr(f, 'is_relation', False) and '__' not in s_:
                        continue
                    if f.get_internal_type() not in ('CharField', 'TextField', 'EmailField', 'SlugField') and '__' not in s_:
                        continue
                    cond |= Q(**{s_ + '__icontains': q})
                if not cond:
                    continue
                rows = list(r.scope(request).filter(cond)[:min(per_reg, per_app - n_app)])
            except Exception:
                continue
            n_app += len(rows)
            for obj in rows:
                try:
                    t, tl = value(r, obj, r.title)
                    title = str(tl if tl else (t if t is not None else obj.pk))
                    sub = ''
                    if r.subtitle:
                        sv, sl = value(r, obj, r.subtitle, not r.show_restricted(request, obj))
                        sub = str(sl if sl is not None else (sv if sv is not None else ''))
                    num = getattr(obj, 'number', '') or ''
                except Exception:
                    continue
                st = obj.get_status_display() if hasattr(obj, 'get_status_display') else ''
                out.append({'type': 'record', 'group': a.title, 'app': a.title, 'kind': r.kind, 'label': r.label, 'id': obj.pk,
                            'title': title, 'number': num if num != title else '',
                            'subtitle': ' · '.join(x for x in (r.label, sub, st) if x),
                            'page': f'{a.page}r/{r.kind}/{obj.pk}', 'endpoint': f'/{a.slug}/api/r/{r.kind}/', 'icon': 'description'})
    return out


def search(request, q):
    q = ' '.join(str(q or '').split())[:80]
    if len(q) < 2:
        return {'q': q, 'results': []}
    res = search_employees(request, q) + search_records(request, q)
    ql = q.lower()
    # v1.106.16 (console QA) a record's number can be a number (Decimal) – it crashed the search (500)
    res.sort(key=lambda x: (0 if str(x.get('number') or '').lower() == ql or str(x['title']).lower() == ql else
                            1 if str(x['title']).lower().startswith(ql) else 2))
    return {'q': q, 'results': res}


# ------------------------------------------------------------------ quick create
def quick_creates(request):
    out = []
    for a in kit_apps():
        for r in a.regs.values():
            try:
                if r.child_of or r.create == 'none' or not r.can_create(request):
                    continue
            except Exception:
                continue
            out.append({'app': a.title, 'kind': r.kind, 'label': r.label, 'group': r.group, 'page': f'{a.page}r/{r.kind}', 'new': True})
    me = my_emp(request.user)
    return {'employee_id': me.id if me else None, 'records': out}


# ------------------------------------------------------------------ company wall
def _celebrations(emps, today, back=3, ahead=7):
    d_from, d_to = today - timedelta(days=back), today + timedelta(days=ahead)
    out = []
    for e in emps:
        for kind, d0 in (('bday', e.emp_date_of_birth), ('anniv', e.emp_joined_date)):
            if not d0:
                continue
            for y in range(d_from.year, d_to.year + 1):
                try:
                    d = d0.replace(year=y)
                except ValueError:
                    d = d0.replace(year=y, day=28)
                if d_from <= d <= d_to and (kind == 'bday' or y > d0.year):
                    years = y - d0.year
                    out.append({'item': f'{kind}:{e.id}:{y}', 'kind': kind, 'date': d, 'employee_id': e.id, 'employee': emp_name(e),
                                'photo': photo(e), 'designation': str(e.emp_desgntn_id) if e.emp_desgntn_id_id else '',
                                'title': (f'Happy birthday, {emp_name(e)}!' if kind == 'bday' else
                                          f'{emp_name(e)} – {years} year{"s" if years != 1 else ""} with us'),
                                'years': years if kind == 'anniv' else None, 'today': d == today})
    return out


def _joiners(emps, today, days=30):
    out = []
    for e in emps.filter(emp_joined_date__gte=today - timedelta(days=days), emp_joined_date__lte=today):
        out.append({'item': f'join:{e.id}', 'kind': 'join', 'date': e.emp_joined_date, 'employee_id': e.id, 'employee': emp_name(e),
                    'photo': photo(e), 'designation': str(e.emp_desgntn_id) if e.emp_desgntn_id_id else '',
                    'department': str(e.emp_dept_id) if e.emp_dept_id_id else '',
                    'title': f'Welcome {emp_name(e)}', 'today': e.emp_joined_date == today})
    return out


def my_announcements(request, n=20):
    from OrganisationManager.models import Announcement
    now = timezone.now()
    me = my_emp(request.user)
    if me is not None:
        from OrganisationManager.announcements import announcements_for
        qs = announcements_for(me)
    else:
        qs = (Announcement.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gte=now))
              .filter(Q(schedule_at__isnull=True) | Q(schedule_at__lte=now)).order_by('-is_sticky', '-created_at'))
    return list(qs.select_related('created_by')[:n])


def item_ok(request, item):
    """Is this a wall item the user can see (and react to)?"""
    kind, _, rest = str(item or '').partition(':')
    if kind == 'ann':
        return rest.isdigit() and any(a.id == int(rest) for a in my_announcements(request, 200))
    if kind in ('bday', 'anniv', 'join'):
        eid = rest.split(':')[0]
        return eid.isdigit() and branch_emps(request).filter(pk=int(eid)).exists()
    return False


def comments_allowed(item):
    if not item.startswith('ann:'):
        return True
    from OrganisationManager.models import Announcement
    a = Announcement.objects.filter(pk=item.split(':')[1]).first()
    return bool(a and a.allow_comments)


def social(items, user):
    """Reactions {emoji: {n, mine}} and comments of the wall items."""
    keys = [i['item'] for i in items]
    reacts, comments = {}, {}
    for r in WallReaction.objects.filter(item__in=keys).select_related('user'):
        d = reacts.setdefault(r.item, {}).setdefault(r.emoji, {'n': 0, 'mine': False, 'users': []})
        d['n'] += 1
        d['mine'] = d['mine'] or r.user_id == user.id
        d['users'].append(uname(r.user))
    for c in WallComment.objects.filter(item__in=keys).select_related('user'):
        comments.setdefault(c.item, []).append(comment_json(c, user))
    for i in items:
        i['reactions'] = reacts.get(i['item'], {})
        i['comments'] = comments.get(i['item'], [])
    return items


def uname(u):
    from .views import uname as _u
    return _u(u)


def comment_json(c, user=None):
    return {'id': c.id, 'item': c.item, 'body': c.body, 'author': uname(c.user), 'author_id': c.user_id, 'at': c.at,
            'mine': bool(user and c.user_id == user.id)}


def wall(request):
    today = _zt_today()
    emps = branch_emps(request).select_related('emp_desgntn_id', 'emp_dept_id')
    items = _celebrations(list(emps), today) + _joiners(emps, today)
    for a in my_announcements(request):
        items.append({'item': f'ann:{a.id}', 'kind': 'ann', 'date': timezone.localtime(a.created_at).date() if a.created_at else today,
                      'at': a.created_at, 'title': a.title, 'message': a.message, 'sticky': a.is_sticky, 'author': uname(a.created_by),
                      'comments_allowed': a.allow_comments, 'has_attachment': bool(a.attachment), 'id': a.id, 'today': False})
    order = {'ann': 2, 'bday': 0, 'anniv': 0, 'join': 1}

    def key(i):   # today's celebrations first, sticky announcements next, then the newest first
        return (0 if i.get('today') else 1, 0 if i.get('sticky') else 1, -i['date'].toordinal(), order[i['kind']])
    items.sort(key=key)
    return {'today': today, 'emojis': WALL_EMOJIS, 'items': social(items, request.user)}


def notify_celebrant(item, user, text, emoji=False):
    """A wish on a birthday / anniversary / welcome goes to the bell of that employee."""
    kind, _, rest = item.partition(':')
    if kind not in ('bday', 'anniv', 'join'):
        return
    from EmpManagement.models import emp_master
    e = emp_master.objects.filter(pk=rest.split(':')[0]).select_related('users').first()
    if e is None or not e.users_id or e.users_id == user.id:
        return
    try:
        from . import collab as C
        what = {'bday': 'your birthday', 'anniv': 'your work anniversary', 'join': 'your first days'}[kind]
        C._bell(e.users, f'{uname(user)} {"reacted" if emoji else "wrote"} on {what}', text[:200], '/main-sidebar/wall', 'Chatter.wall', item)
    except Exception:
        pass


# ------------------------------------------------------------------ my team
def team_members(user, include_indirect=False):
    from EmpManagement.models import emp_master
    me = my_emp(user)
    q = Q(emp_reporting_manager=user)
    if me is not None:
        q |= Q(emp_reports_to=me)
    ids = set(active_emps().filter(q).exclude(pk=me.pk if me else 0).values_list('id', flat=True))
    if include_indirect:
        from DashboardManagement.services import team_ids
        ids |= set(team_ids(user))
        frontier = list(ids)
        for _ in range(6):   # Reports to (employee) chains too
            new = set(active_emps().filter(emp_reports_to_id__in=frontier).values_list('id', flat=True)) - ids
            if not new:
                break
            ids |= new
            frontier = list(new)
    if me is not None:
        ids.discard(me.pk)
    return emp_master.objects.filter(pk__in=ids).select_related('emp_dept_id', 'emp_desgntn_id', 'emp_branch_id')


def is_manager_of(request, emp):
    from .views import is_admin
    if is_admin(request):
        return True
    return team_members(request.user, include_indirect=True).filter(pk=emp.pk).exists()


def oo_json(o, viewer_is_manager=True):
    d = {'id': o.id, 'employee_id': o.employee_id, 'employee': emp_name(o.employee), 'manager': uname(o.manager), 'manager_id': o.manager_id,
         'date': o.date, 'agenda': o.agenda, 'notes': o.notes, 'actions': o.actions or [], 'shared': o.shared,
         'open_actions': sum(1 for a in (o.actions or []) if not a.get('done')), 'updated_at': o.updated_at}
    if viewer_is_manager:
        d['private_note'] = o.private_note
    return d


def team_hub(request, include_indirect=False):
    from DashboardManagement import services as S
    user = request.user
    today = _zt_today()
    emps = list(team_members(user, include_indirect))
    ids = [e.id for e in emps]
    out = {'today': today, 'headcount': len(ids), 'working_day': S.is_working_day(today), 'indirect': include_indirect}
    st = S.today_status(team_members(user, include_indirect), today) if ids else {'att': {}, 'present': [], 'late': [], 'on_leave': [],
                                                                                   'leave_rows': {}, 'not_punched': []}
    upcoming = {}
    for l in S.leave_on(ids, today + timedelta(days=1), today + timedelta(days=14), statuses=('approved', 'pending')).order_by('start_date'):
        upcoming.setdefault(l.employee_id, l)
    docs = {}
    # v1.106.16 (security test on 1.106.15): a manager without HR rights saw the passport and Emirates ID NUMBERS of the team
    # here; the type and the expiry are what the manager needs – the number only for HR (employee document rights) / admins
    try:
        from AccessControl.access import ctx as _zctx
        _c = _zctx(request)
        _see_numbers = bool(_c.admin or any(q.startswith('EmpManagement.') and 'emp_documents' in q for q in _c.qcodes))
    except Exception:   # noqa: BLE001
        _see_numbers = False
    try:
        from DashboardManagement.documents import current_documents
        for d in current_documents(ids, today):
            if d['days'] is not None and d['days'] <= 60:
                _n = d['number'] or ''
                _n = _n if _see_numbers or not _n else '•••' + str(_n)[-3:]
                docs.setdefault(d['employee_id'], []).append({'type': d['type'], 'number': _n, 'expiry': d['expiry'], 'days': d['days']})
    except Exception:
        pass
    goals = {}
    try:
        from django.apps import apps as A
        GS = A.get_model('PerformanceManagement', 'GoalSheet')
        Cy = A.get_model('PerformanceManagement', 'AppraisalCycle')
        cyc = Cy.objects.filter(status__in=('active', 'calibration')).order_by('-period_from').first()
        if cyc and ids:
            for r in S.team_goals(ids, cyc)['rows']:
                goals[r['employee_id']] = r
            out['goal_cycle'] = cyc.name
    except Exception:
        pass
    last_oo, next_oo = {}, {}
    for o in OneOnOne.objects.filter(employee_id__in=ids).order_by('date'):
        if o.date <= today:
            last_oo[o.employee_id] = o.date
        elif o.employee_id not in next_oo:
            next_oo[o.employee_id] = o.date
    cel = {}
    for c in _celebrations(emps, today, back=0, ahead=30):
        cel.setdefault(c['employee_id'], c)
    members = []
    for e in emps:
        a = st['att'].get(e.id)
        lv = st['leave_rows'].get(e.id)
        if lv is not None:
            state, label = 'out', f"On leave{(' – ' + lv.leave_type.name) if lv.leave_type_id else ''} until {lv.end_date:%d/%m/%Y}"
        elif a is not None:
            late = e.id in st['late']
            t = getattr(a, 'check_in_time', None) or getattr(a, 'check_in', None)
            state, label = ('late' if late else 'in'), (('Late – in at ' if late else 'In since ') + (t.strftime('%H:%M') if hasattr(t, 'strftime') else str(t or '')[:5])).strip()
        elif e.id in st['not_punched']:
            state, label = 'missing', 'Not in yet'
        else:
            state, label = 'off', 'Day off' if not out['working_day'] else 'Not in yet'
        g = goals.get(e.id)
        up = upcoming.get(e.id)
        c = cel.get(e.id)
        members.append({'id': e.id, 'code': e.emp_code, 'name': emp_name(e), 'photo': photo(e), 'page': emp_page(e.id),
                        'designation': str(e.emp_desgntn_id) if e.emp_desgntn_id_id else '', 'department': str(e.emp_dept_id) if e.emp_dept_id_id else '',
                        'state': state, 'state_label': label,
                        'next_leave': {'from': up.start_date, 'to': up.end_date, 'status': up.status,
                                       'type': up.leave_type.name if up.leave_type_id else 'Leave'} if up else None,
                        'documents': docs.get(e.id, []),
                        'goals': {'n': g['goals'], 'progress': g['progress'], 'at_risk': g['at_risk'], 'done': g['done']} if g else None,
                        'last_1on1': last_oo.get(e.id), 'next_1on1': next_oo.get(e.id),
                        'celebration': {'kind': c['kind'], 'date': c['date'], 'years': c.get('years')} if c else None})
    rank = {'out': 2, 'missing': 0, 'late': 1, 'in': 3, 'off': 4}
    members.sort(key=lambda m: (rank[m['state']], m['name'].lower()))
    out['members'] = members
    out['counts'] = {k: sum(1 for m in members if m['state'] == k) for k in ('in', 'late', 'out', 'missing', 'off')}
    try:   # v1.58.0 matrix reporting: people for whom this user is the functional manager or the manager of an assignment
        from ZeoHR.matrix import dotted_reports
        direct = {m['id'] for m in members}
        out['dotted'] = [{'id': e.id, 'code': e.emp_code, 'name': emp_name(e), 'photo': photo(e), 'page': emp_page(e.id), 'relation': rel,
                          'designation': str(e.emp_desgntn_id) if e.emp_desgntn_id_id else '', 'department': str(e.emp_dept_id) if e.emp_dept_id_id else ''}
                         for e, rel in dotted_reports(user) if e.id not in direct]
    except Exception:
        out['dotted'] = []
    try:
        out['approvals'] = S.summarize_approvals(S.pending_approvals(user))
    except Exception:
        out['approvals'] = {'total': 0, 'by_module': [], 'items': []}
    out['documents'] = sorted([dict(d, employee=m['name'], employee_id=m['id']) for m in members for d in m['documents']], key=lambda d: d['days'])
    out['celebrations'] = sorted([dict(m['celebration'], employee=m['name'], employee_id=m['id']) for m in members if m['celebration']],
                                 key=lambda c: c['date'])
    out['upcoming_leave'] = sorted([dict(m['next_leave'], employee=m['name'], employee_id=m['id']) for m in members if m['next_leave']],
                                   key=lambda l: l['from'])
    out['one_on_ones'] = [oo_json(o) for o in OneOnOne.objects.filter(employee_id__in=ids).select_related('employee', 'manager')[:10]]
    return out


# ------------------------------------------------------------------ flags and release notes
def flags(user):
    return {f.key: f.value for f in UserFlag.objects.filter(user=user)}


def set_flag(user, key, value):
    key = str(key or '').strip()[:80]
    if not key:
        return None
    f, _ = UserFlag.objects.update_or_create(user=user, key=key, defaults={'value': value if value is not None else {}})
    return f


RELEASES = [
    {'version': '1.107.24', 'date': '2026-12-28', 'title': 'Reading that changes nothing, and checked final settlements', 'items': [   # v1.107.24 = 1.107.23 + Priority 4 round 1 (README-UPDATE 274)
        ('history', 'Reading no longer saves employee details', 'Opening Employee history saved the employment details of employees with a confirmation date typed on the Job form on every visit, even when nothing changed. Only real changes are saved now.'),
        ('calculate', 'Unused leave working on the final settlement', 'The working of the unused leave line showed the day rate rounded (128.33 × 28.61 = 3,671.62 did not multiply out). It now shows the rate used (128.3333).'),
        ('fact_check', 'More automatic tests', 'New tests check loans, fixed deposits and final settlements against figures worked out by hand, and that opening every list and report twice changes nothing.'),
    ]},
    {'version': '1.107.23', 'date': '2026-12-27', 'title': 'Faster report screens, scheduled jobs that run once, and security updates', 'items': [   # v1.107.23 = 1.107.22 + Priority 3 round 1 (README-UPDATE 273)
        ('speed', 'Report screens open faster', 'The attendance, leave, leave balance, leave approval, employee and general report screens rebuilt their report on every visit and read each employee one by one. They now open in about 2 seconds (the attendance report took 6), and the attendance calendar reads its days in one go.'),
        ('filter_alt', 'Report filters without errors', 'Some filters of the attendance, leave balance, leave approval, employee and document report screens failed with a server error (a list or a record in a column, a second report of the same name). They now work, and a duplicate name gets a message.'),
        ('build', 'Preventive maintenance runs once', 'When the daily maintenance job ran a second time on the same day, it made more work orders for plans that were far behind. Past occurrences beyond the catch-up are now skipped and noted on the plan.'),
        ('support_agent', 'Complaints escalate once a day', 'A complaint past its deadline was escalated again each time the daily job ran. It now moves up one level at most once a day and stops at the top level.'),
        ('autorenew', 'Contract renewals catch up', 'A contract set to renew that had lapsed for several terms was renewed one term per day. All the missed terms are now renewed in one run.'),
        ('security', 'Security updates', 'The server components (the web framework, the PDF library and the SQL formatter) and the screen libraries were updated to versions with the known security faults fixed. An unused spreadsheet library was removed.'),
        ('monitor_heart', 'System health opens faster', 'The system health page looked up the scheduled job list twice on every visit. It now does it once per server start, so the page opens in about 2 seconds.'),
        ('science', 'Demo interest accruals', 'A demo company accrued loan or deposit interest on the day it was made, so its reversal was dated the next day. The demo now accrues at the last month end.'),
    ]},
    {'version': '1.107.22', 'date': '2026-12-27', 'title': 'Stock documents with long operation codes, packing rules, emirate rules and share link limits', 'items': [   # v1.107.22 = 1.107.21 + Priority 2 round 2 (README-UPDATE 272)
        ('inventory_2', 'Long operation codes', 'A stock document of an operation whose code has 13 characters or more (such as the pick and put-away operations Manufacturing makes) could not be saved: "A text is longer than its field allows". Document numbers can now be up to 40 characters.'),
        ('package_2', 'Packing rules that stopped documents', 'A packing rule with a material that is not a stock item, or that is tracked by serial number, made every delivery or issue of its operation fail. Such a rule is now refused, and an old one no longer stops the document.'),
        ('gavel', 'UAE rules by emirate', 'An emirate rule kept "no increase in the first 2026 years", so a renewal with a higher rent was always refused. The numbers of the rule are now checked (at most 10 years, 365 days, 24 months, % between 0 and 100) and the message says where to change them.'),
        ('link', 'Share links keep their limits', 'In 1.107.21 a document share link lost its recipient and its download limit. Both are kept again.'),
    ]},
    {'version': '1.107.21', 'date': '2026-12-27', 'title': 'Business flows checked end to end: retentions in the books, lines of a sent-back order, approvals', 'items': [   # v1.107.21 = 1.107.20 + Priority 2 round 1 (README-UPDATE 271)
        ('account_balance', 'Retentions go to the retention accounts', 'In a company whose chart had no retention account, the retention held from a sales invoice came off the sales revenue, and on a supplier bill it went to the expense. The retention receivable and retention payable accounts are now made the first time and used.'),
        ('receipt_long', 'Supplier bills with a retention', 'A purchase order with a retention could not be billed ("OS, a sales tax – choose a purchase tax"). The retention line of the bill now carries no VAT code, as it is outside the scope of VAT.'),
        ('edit_note', 'Lines of your own draft order', 'A buyer or salesperson could add lines to an order he raised but not change or remove them, so a purchase order sent back by the manager could not be corrected. Whoever may change the order may now change and remove its lines.'),
        ('verified_user', 'Resubmitting an approval', "Any user of the company could submit someone else's rejected approval request again. Only the person who submitted it, or someone who may change the record, can do it now."),
        ('currency_exchange', 'Payments in another currency', 'Allocating a payment in one currency to an invoice in another said "At most 63.00 INR is open". The message now shows both currencies and the open amount in the payment currency.'),
        ('link', 'Share links of 0 days', 'A document share link asked for 0 days was made for 7 days. It is now refused: a link is valid for 1 to 90 days.'),
    ]},
    {'version': '1.107.20', 'date': '2026-12-26', 'title': 'Signature links for outside signers, closed links, and encashment rounding', 'items': [   # v1.107.20 = 1.107.19 + Priority 1 round 2 (README-UPDATE 270)
        ('draw', 'Outside signers can sign', 'The e-mail to an outside signer (a candidate, a supplier) carried a link with no address and no page behind it, so the document could not be signed. The link now opens a signing page that needs no sign-in.'),
        ('link_off', 'Closed signature links show nothing', 'A cancelled, declined or expired signature link still showed the document and let it be downloaded. It now shows only that the link is closed.'),
        ('payments', 'Leave encashment rounded like the payslip', 'An encashment amount ending in half a fils was sometimes rounded down. It is now rounded half up, as on the payslip.', ('hrms',)),
    ]},
    {'version': '1.107.19', 'date': '2026-12-26', 'title': 'Priority 1 points tested for the first time: overtime hours and night rate, signatures, uploads, lists and Ask ZEO', 'items': [   # v1.107.19 = 1.107.18 + Priority 1 retest of the untested points (README-UPDATE 269)
        ('timer', 'Overtime: weekends are not planned hours', "For an employee without a shift plan, the planned hours of the month counted every Saturday and Sunday (up to 248 hours in a month instead of about 160). The overtime hourly rate – basic ÷ planned hours – came out lower than the law allows. Weekend days of the attendance rule's hours are now off, as attendance counts them.", ('hrms',)),
        ('dark_mode', 'Night overtime at the night rate', 'An overtime line of the type "Night OT" was paid at the normal rate (1.25). It is now paid at the night rate of the attendance rule, the overtime policy or the law (at least 1.50).', ('hrms',)),
        ('draw', 'A signed document stays signed', 'The e-mailed signature link could decline a document already signed or expired, and send new codes for it. Only a document waiting for its signature can be signed or declined.'),
        ('car_repair', 'Garage: one check-in and one hand-over signature', "Signing again through the customer's link replaced the signature already given. The first signature now stays."),
        ('upload_file', 'Web archives are not uploaded', 'Files .mht and .mhtml (web pages saved with their scripts) were accepted as attachments and documents. They are refused like web pages.'),
        ('list', 'Lists with an odd "limit"', "A list asked for with a limit below 1 or not a number (limit=-5) answered with a server error. The limit is now kept between 1 and the list's maximum."),
        ('support_agent', 'Ask ZEO: invoices in Arabic', '"كيف أصدر فاتورة؟" (how do I issue an invoice?) was answered with the work-permit guide, and a guide was offered for one shared action word only. Invoices, quotations, orders, notes and receipts are understood in Arabic, and a guide must match more than "issue".'),
    ]},
    {'version': '1.107.18', 'date': '2026-12-21', 'title': 'Priority 1 retest, round 2: no amount below 0 kept on a journal or stock line', 'items': [   # v1.107.18 = 1.107.17 + Priority 1 retest round 2 (README-UPDATE 268)
        ('account_balance', 'Journal lines: amounts are positive', 'A journal line kept a debit or a credit below 0 until the entry was posted. It is now refused when the line is saved: "Amounts are positive – use the other column."'),
        ('inventory_2', 'Stock lines: no unit cost below 0', 'A goods receipt line kept a unit cost below 0 and was refused only at posting, with "enter the unit cost". The unit cost and the cost amount of a stock line are now 0 or more when the line is saved.'),
    ]},
    {'version': '1.107.17', 'date': '2026-12-20', 'title': 'Priority 1 checks: numbers when users save at once, requests that wait for approval, payroll runs kept, departments checked', 'items': [   # v1.107.17 = 1.107.16 + Priority 1 QA fixes (README-UPDATE 267)
        ('pin', 'Job openings added at the same moment', 'HR users adding job openings at the same moment got the same number and all but one an error. Job openings, manpower requisitions and offers are now numbered one save at a time, like courses and training sessions.'),
        ('verified', 'Leave, loan and advance requests wait for their approval', 'A request sent with the status "Approved" was saved approved – its approval steps and the leave rules (balance, overlap, documents) never ran. A new request is always waiting for approval, and the status changes only by approving, rejecting, pausing or closing it.', ('hrms',)),
        ('calculate', 'A new loan: instalment and balance from the amount', 'A new loan kept an instalment or a balance sent with it (a balance of −5, an instalment of 9,999 on 3,000 over 6 months). They are now always the amount divided by the months and the full amount.', ('hrms',)),
        ('event_busy', 'Leave days come from the dates', 'A leave request sent with −3 days for 2 days was saved with −3 and counted as −3 days waiting. The days of a leave counted in days are always worked out from its dates.', ('hrms',)),
        ('lock', 'An approved or paid payroll run cannot be deleted', 'An approved or paid payroll run could be deleted through the API with all its payslips, though the screen offers Delete only before approval. It is refused now; a pending or processed run is deleted as before (Recalculate).'),
        ('apartment', 'Expenses: a department of this company', 'An expense or a cost centre was saved with a department that does not exist (−1) and then counted under no department. Only a department of the company is taken.', ('hrms',)),
    ]},
    {'version': '1.107.16', 'date': '2026-12-20', 'title': 'Eleven QA rounds on 1.107.14: store staff, final settlements, payroll by two users at once, past-day ageing, cheques and Arabic', 'items': [   # v1.107.16 = 1.107.15 + eleven QA patches on 1.107.14 (README-UPDATE 266)
        ('visibility_off', 'Store staff see no prices – on screen or printed', 'A storekeeper opening a purchase or sales order saw "NaN" where the prices are hidden, and the pro-forma, commercial invoice, proposal and "Print as…" still printed every price. The hidden columns are left out and those prints are refused.'),
        ('apps', 'Launcher: only apps you can open', 'A storekeeper no longer sees POS in the app launcher – it was offered because of its shortcut to Inventory stock counts, and then said "You have no access to this app".', ('pos', 'inventory')),
        ('payments', 'Payroll users of this company only', 'The payroll checks count the administrators and payroll users of the open company only. On a server with several companies the approver could not release a salary payment.'),
        ('group', 'Two payroll users at the same moment', 'Two users marking salaries paid, pressing the same settlement step or adding the same leaver at once no longer lose a payment journal, pay twice or make two exits.'),
        ('verified', 'Final settlements can be approved with two payroll users', 'When nobody but the person who prepared a settlement may approve it, that person approves it after somebody else checked it – the settlement no longer waits for ever.'),
        ('how_to_reg', 'Who does the next settlement step', 'A final settlement waiting to be checked, approved or paid names the people who may do it.'),
        ('person_remove', 'Final settlements', 'A payroll run made before the exit was approved paid the leaver to the month end – the settlement now shows the days paid after the last working day and asks to process that run again; a run already paid has them deducted.'),
        ('event_busy', 'Leavers paid by the same part-month rule', 'The answer to "how a joiner or leaver is paid for a part month" (setup step 9, Payroll controls) now also sets how the final settlement pays the last month, so a leaver gets the same amount as from the payroll run.'),
        ('payments', 'Pay out a salary advance', 'Advance requests have a Pay out button: the day and the bank reference are kept and the journal (salary advances / bank) is made. The payroll run flags an advance recovered but not paid out, as it does for loans.'),
        ('account_balance', 'Loan and advance payouts reach the books', 'The journal of a loan or salary advance paid out goes into ZEO Accounting at once, like the payroll and settlement journals – it waited as "Ready to post".'),
        ('feedback', 'Every rejection says why', 'A rejected loan keeps the reason on the loan, and My requests shows the reason of a rejected expense report.', ('hrms',)),
        ('account_balance', 'Reversals and the ageing of a past day', 'A reversal cannot be dated before the entry it reverses, and a receipt or payment reversed later still counts in the ageing of the days before its reversal, as in the ledger.'),
        ('event_busy', 'Post-dated cheques clear on their date', 'Cheque cleared refuses a date before the cheque date or still to come; a held cheque clears by itself on its date.'),
        ('group_add', 'Rights for an invited user', 'Assign permissions › New gives groups to a user who accepted an invitation to the company; it no longer says the user already has groups.'),
        ('history', 'The history panel follows the record', "After Return, Return to the supplier or another action that opens the record it made, the panel shows that record's history and notes, not the order's."),
        ('translate', 'More of the screens in Arabic', 'PDF buttons, totals titles and proposal buttons are in Arabic, and the language menu shows each language in its own words.'),
        ('query_stats', 'Leave balance report', '"Taken this year" no longer counts leave approved for next year, and the figures open the rows they add up – also for employees without a department.', ('hrms',)),
        ('event_available', 'Back from leave on time', 'A leave that ends on a Friday with the employee back on Monday shows "Back – on time": only the working days missed count as late.', ('hrms',)),
        ('event_busy', 'Leave form: one message, not two', 'When Send is pressed before the check below has answered, the reason it was not sent is shown once (in red below), not twice.', ('hrms',)),
        ('event_available', 'Leave of employees who joined more than 5 years ago', 'With "Calculate from the joining date", leave is calculated for the last 5 years at most. Step 11 of the setup guide now names the employees who joined before that, so HR adds the leave they earned before it in Leave balances.'),
        ('badge', 'MOHRE person ID that is not 14 digits', 'Go live tells a missing person ID apart from one that is not 14 digits, and names the employees to check on the labour card.'),
        ('receipt_long', 'Return by the short receipt number', 'At the till a receipt is found by the number printed at its end, also "1" for receipt 000001.'),
        ('point_of_sale', 'Cashier without a POS role', 'A cashier whose login has no POS role is warned on the cashier record – the till said only "No access".'),
        ('build', 'Maintenance work orders', "An asset's category is used on its work order; an item from the item master gives the cost line its description and rate; a rating outside 1 to 5 is refused."),
        ('chat', 'Clearer messages', 'An opportunity stage of another pipeline is named in the message; bookings, shifts, downtime and time off whose end is not after the start now say so plainly.'),
        ('backup', 'Restore only when ZEO is stopped', 'restore_company --stopped refuses while gunicorn or Celery still use the database, before changing anything.'),
        ('verified_user', 'Security self-check: store staff in Sales', 'security_selfcheck now also checks that store staff see only the sales orders to deliver of their warehouses, without prices or the printed order.', ('sales',)),
    ]},
    {'version': '1.107.15', 'date': '2026-12-20', 'title': 'Ten QA rounds on 1.107.14: store staff printing, statement drill-downs, garage, air tickets, leave grants, currencies and approvals', 'items': [   # v1.107.15 = 1.107.14 + ten QA patches on 1.107.14 (README-UPDATE 265)
        ('visibility_off', 'Hidden amounts are left out, not "NaN"', 'A user who may not see prices – store staff opening a sales or purchase order, a user without price rights – saw "NaN" for the total, margin, invoiced amount, cost and every line price. Now the hidden amounts are left out of the details and the lines show "–".'),
        ('print', 'No prices printed for store staff', 'A storekeeper who delivers sales orders or receives purchase orders cannot print or e-mail the order with its prices (Print as…, commercial invoice, pro-forma, proposal); the order page shows "(restricted)" instead of the amounts, and a credit hold gives its reason without the customer\'s overdue amount.'),
        ('lock', 'Lists only for the people who use them', "The open purchase orders of Document capture and the rates of trainers are shown only to the users who work with them, and the address in e-mail links is always the server's own or a trusted one."),
        ('groups', 'Line managers see their team in approvals', 'A line manager without the employee-list right sees their own team in the Employee filter of Leave, Loan, Advance, Payslip, Resignation and Encashment approvals.'),
        ('event_available', 'Yearly leave from the start of the leave year', 'Yearly entitlements granted at go-live, such as 90 days of sick leave, are dated from the start of the leave year or the joining month, so earlier sick leave is accepted.'),
        ('account_tree', 'Statement figures open the ledger', 'An amount of the P&L or the balance sheet opens the general ledger of that account for the period, like the trial balance. A stock quantity or value opens the item’s stock ledger.'),
        ('list_alt', 'No two reports with one name', 'Fifteen pairs of reports had the same name in the report centre and the dashboard designer. The record lists are now called "… – records", and the two Bradford factor reports say which period they cover.'),
        ('dashboard', 'Dashboard cards: no total of a percent', 'A dashboard card no longer offers "Total Margin %" or totals of rates, ratios, averages or prices.'),
        ('table_view', 'VAT, TDS and TCS in the report builder', 'The report builder writes VAT, TDS, TCS, TRN, IBAN and other abbreviations in capitals (it wrote Vat, Tds, Tcs).'),
        ('inventory_2', 'Stock turnover at the cost of sales', 'Stock KPIs take the goods customers returned off the cost of goods, as the P&L does.'),
        ('receipt_long', 'Sales by item to the cent', 'The cost in Sales by item is added up line by line to the cent, as the order and the P&L (1,372.73, not 1,372.730001).'),
        ('account_balance', 'Receipts, job costing and assets', 'A posted receipt or payment with money on account can be allocated to an invoice (+ Add); a job cost GL account must be in the chart of accounts; two revaluations of one asset posted at once no longer give a wrong surplus.'),
        ('car_repair', 'Job cards take the customer of the vehicle', 'Choose the vehicle and save – the customer is the vehicle\'s owner. Suggested work understands "80,000 km" and close words such as "squeaking" or "brakes".'),
        ('request_quote', 'AMC billing lines in date order', 'Billing and collections lists the planned AMC lines by their date.'),
        ('add_circle', 'New records from a drop-down', 'A policy made with "+ Create new" in an empty drop-down is now chosen (Save no longer says it is required), and the air ticket policy list offers "+ Create new" again when it already has policies.'),
        ('sort_by_alpha', 'Lists in name order', 'The lists of a "+ Create new" form (country and others) are in name order – India is between Iceland and Indonesia.'),
        ('flight', 'Air ticket taken', 'An entitlement whose ticket is approved shows nothing left (used = the full amount) and is no longer offered for a new request.', ('payroll',)),
        ('swap_horiz', 'Transfers: new reporting manager', 'The list shows code and name, and the employee being moved is not offered as their own manager.', ('hrms',)),
        ('decimal_increase', 'Prices with 3 decimals on order lines', 'The lines of quotations, orders and bills now show a unit price of 7.125 as 7.125. Before, they showed 7.13, while the receive-and-bill table and the PDF said 7.125. Amounts in KWD, OMR and BHD keep their third decimal there too.'),
        ('receipt_long', 'My payslips: every year with a payslip', 'The year list on My payslips now includes each year that has a payslip. Before, a January payslip approved in December could not be opened until the new year, because the list offered this year and the three before only.', ('hrms',)),
        ('currency_exchange', 'Foreign currencies off: no foreign-currency documents', 'With Accounting › Features › Foreign currencies off, an invoice or bill cannot be put in USD (its Currency field or Change the Currency) – it says to switch the feature on first, instead of stopping later at an exchange rate there is no screen for.'),
        ('percent', 'VAT return: "VAT payable"', 'The VAT return shows the amount to pay as "VAT payable" instead of "Due", which read like a date.'),
        ('group', 'Setup guide wording', 'The Users step says "1 employee has no e-mail" and "1 sign-in link sent" in the singular, and no longer adds "0 employees … skipped".', ('hrms',)),
    ]},
    {'version': '1.107.14', 'date': '2026-12-20', 'title': 'Twenty QA rounds on 1.107.13: payroll with two users, store staff, reports, VAT, leave, letters and messages', 'items': [   # v1.107.14 = 1.107.13 + twenty QA patches on 1.107.13 (README-UPDATE 264)
        ('payments', 'Payroll with two users and employee logins', 'Employee logins with payroll rights count as payroll users. With two payroll users a run and a final settlement can be finished: the preparer never approves and the approver does not pay. The last step is called Mark as paid.'),
        ('event_available', 'Leave from go-live and the joining date', 'Sick leave is granted from the first day, "Calculate from the joining date" credits every new employee from the joining month, and the final settlement counts leave to the last working day.'),
        ('request_quote', 'Advances, loans and salary templates', 'One advance a month goes by its Requested on month. A loan deducted but not paid out is flagged in the run, loans can be withdrawn or applied for from My Loans, and salary templates show their branch.'),
        ('local_shipping', 'Store staff deliver and receive without prices', 'Store staff open the sales orders to deliver and the purchase orders to receive of their own warehouses, without prices, totals, invoices or the printed order.'),
        ('history', 'Hidden fields stay hidden', 'A field hidden from a user no longer shows in the record history, the printed record, the audit log or the employee history.'),
        ('account_tree', 'Reports: drill-down, periods and exports', 'Trial balance figures open the ledger, the period stays when you go back, totals keep their decimals, exports name the company and the period, and the Sales home counts by order date.'),
        ('percent', 'VAT audit file and check reports', 'The VAT audit file shows each amount and its VAT on one row. Integrity check, Negative stock and Bills that did not match say when everything ties, and PDF-only buttons make the PDF at once.'),
        ('public', 'Payroll outside the UAE and your currency', "Companies outside the UAE run payroll without the UAE rules, make their country's salary file under Payments, and see their own currency on every screen."),
        ('receipt_long', 'Expenses, assets, bank and credit notes', "Rejected expense reports keep their amount; fixed assets, bank statements, kits and counts are corrected; a credit note says the most that can be credited before VAT; amounts follow the company currency's decimals."),
        ('description', 'HR letters and Ask ZEO in your language', "HR letters are numbered without gaps and made in the reader's language, and Ask ZEO names the leave types in Arabic."),
        ('mail', 'Sign-in e-mails and links', 'Sign-in codes and login e-mails go even when company e-mails are off, links in workflow e-mails open the record, and every way of giving access can be chosen.'),
        ('error_outline', 'Clearer messages', "A refused save shows the server's reason, payroll and expense messages say what to do, and the Setup guide lists your HR users."),
        ('backup', 'Backups and performance', 'A backup that is not encrypted says so, and a refused request gives its real reason.'),
    ]},
    {'version': '1.107.13', 'date': '2026-12-13', 'title': 'Three more 1.107.9 test rounds: receiving, credit control, advances, company mail server and expense approvals', 'items': [   # v1.107.13 = 1.107.12 + three more QA patches on 1.107.9 (README-UPDATE 263)
        ('local_shipping', 'Storekeepers open the orders they receive', 'An Inventory storekeeper or manager sees the purchase orders to be received, their lines and the receipts under Purchase › To receive and Receipts. Receive is the only action they get.'),
        ('credit_score', "Credit control on the order's own date", 'A back-dated sales order is judged on the balance and overdue days as they stood on its date, not on today.'),
        ('fact_check', 'Accounting and CRM corrections', 'The maker of a journal entry is not offered Approve or Reject, a draft receipt shows what is still unallocated, Delete names the record, a converted lead keeps its closing date and value, and the duplicate warning points to its button.'),
        ('payments', 'Advances, HR letters and times', 'An advance has a Requested on date that decides its payroll month, an issued HR letter keeps its own number, and time boxes read 1800 as 18:00 and mark an impossible time.'),
        ('mail', "The company's own mail server", 'A company with its own active mail server sends its e-mails through it, with its own sender and the right SSL or TLS for the port; password links carry the address users really open.'),
        ('receipt_long', 'Expenses, imports, leave and users', 'Rejecting an expense report needs a reason and Cancel no longer approves it; an employee import updates existing employees; employees land on Home; a month credited already says so; Leave rules is back in the menu; Users › Delete works.'),
    ]},
    {'version': '1.107.12', 'date': '2026-12-13', 'title': 'Eighteen QA rounds on 1.107.9 merged: payroll release, go-live leave, e-mail, VAT, rights and speed', 'items': [   # v1.107.12 = 1.107.11 + eighteen QA patches on 1.107.9 (README-UPDATE 262)
        ('payments', 'Payslips reach employees when the run is approved', 'With no payslip approval (a new company), employees saw the payslip of a run still being checked, including the go-live trial. Now My payslips, the app, Ask ZEO and the dashboard show a payslip once its run is approved or paid, and the phone notice is sent then.'),
        ('event_available', 'Go-live leave without made-up encashments', '"Calculate from the joining date" credits the balances at once, closes the leave years before ZEO without encashment requests, skips years before an employee joined, and names employees with more than 60 days of annual leave so HR checks them.'),
        ('mark_email_read', 'Sign-in links and the test e-mail always go', 'Sign-in links are sent even while the company\'s e-mails are still switched off; the test e-mail goes out and says when the other e-mails are off; with no mail server the step says so instead of "sent".'),
        ('receipt_long', 'The right VAT code on every document', 'A customer invoice refuses a purchase tax code and a supplier bill a sales code; an item marked Exempt brings EX to quotations and orders; imported goods on a bill take IM.'),
        ('account_balance', 'Receipts, payments and refunds', 'Register Payment refuses more than the open amount unless the rest is kept on account; a credit or debit note can be refunded from the note; Bank / cash lists only bank and cash journals.'),
        ('analytics', 'Reports that match the books', 'Sales reports use the cost of the goods delivered, ageing and statements on a past date match the customer account, and opening a report or dashboard never creates a financial year.'),
        ('inbox', 'Every approval reaches its approver', 'Goal sheets, training nominations, requisitions and air ticket entitlements open from Inbox › Approvals; expense reports have an approval chain; a manager sees requests waiting for them in every branch.'),
        ('lock', 'Rights followed everywhere', 'Sales reports follow "own orders", inventory reports follow warehouse rights, functional managers follow branches, hidden fields stay hidden on the employee page, and the sign-in page answers a wrong e-mail and a wrong password the same way.'),
        ('speed', 'Faster sign-in and app opening', 'User rights, the inbox badge and the bell answer in milliseconds, Confirmations opens three times faster, and the server no longer refuses part of the calls a page sends at sign-in.'),
        ('point_of_sale', 'POS corrections', "An item at 0.00 needs a supervisor, the till shows the VAT the register posts, tips are on the X and Z reports, a cashier takes the employee's login, and a receipt is found by its short number."),
        ('engineering', 'Payroll in seven countries', "The Bahrain SIO and India PF wage ceilings, overtime that must match the employee's rest days and holidays, a warning before Mark as paid when employees are missing from the WPS file, and a new run that opens on the month after the last one."),
        ('link', 'Linked records open', 'Customers, opportunities, invoices and other linked records open from record pages and orders, and search-or-choose lists search every record, not only the first 500.'),
        ('support_agent', 'Support visits, trials and laptop screens', "When the customer ends Adept's support access the visit returns to the console, Reactivate turns trial licences into paid ones, and the top bar fits 1366–1700 px screens."),
        ('translate', 'Arabic everywhere', 'Terms that sat outside the Arabic pack are loaded, and the sign-in page, app banners, notices and console are in Arabic.'),
    ]},
    {'version': '1.107.11', 'date': '2026-12-13', 'title': 'Every menu checked by clicking it, and UAE e-invoicing through Adepxa 1.8', 'items': [   # v1.107.11 = 1.107.9 + the Adepxa update (1.107.10) + the navigation check of every app
        ('summarize', '"Reports" goes back to the app\'s reports', 'The Reports link above a report opens the Reports home of the app you are in – it opened the HR reports from Accounting, Sales and every other app.'),
        ('arrow_back', 'Back returns to the list you came from', 'Back on a record opens the same list with its filter (Credit notes, Receipts, Supplier bills …) – it opened every invoice and bill, or moved the menu to another section.'),
        ('title', 'Lists named as in the menu', 'Customer invoices, Credit notes, Supplier bills, Debit notes, Post-dated cheques and Transfers show their own name instead of "Invoices and Bills" or "Receipts and Payments".'),
        ('report', 'Report an incident again', 'HSE › Report incident / near miss opens the form every time – after the form was closed, the next click did nothing.'),
        ('add_box', 'New from a card, more than once', 'A form opened from a home card or quick link opens again on the next click after it was closed.'),
        ('receipt_long', 'UAE e-invoicing through Adepxa 1.8', 'Buyer details with emirate codes, legal registration, B2C and export marking, HS codes, VAT categories from Accounting, discount and advance lines, credit note reasons and the held / excluded statuses go to Adepxa.'),
    ]},
    {'version': '1.107.9', 'date': '2026-12-13', 'title': 'Three QA rounds merged: click-through QA, the 5-user HR and payroll test and the 5-user industry tests', 'items': [   # v1.107.9 = 1.107.8 + three team patches on 1.107.1 (README-UPDATE 259)
        ('how_to_reg', 'Manager approval by default', 'A new company sends leave, loans, advance salary and air tickets to the reporting manager, and to HR when there is none. Small companies can choose No Approval for Every Request in the setup guide.', ('hrms',)),
        ('event_available', 'Opening leave balances', 'At go-live, choose to import the balances of the old system or to calculate them from each joining date. Employees missing from the import are listed by name.', ('hrms',)),
        ('person_add', 'Leave balance for new employees at once', 'A new employee gets the leave balance within a minute, without waiting for the nightly job.', ('hrms',)),
        ('fingerprint', 'We do not record attendance', 'A company without devices or attendance entry can say so in the setup guide: nobody is marked absent for a missing punch, and the days already calculated are corrected.', ('hrms',)),
        ('assignment_turned_in', 'Final settlement without false absences', 'The final settlement counts only recorded absences, and leave waiting for encashment is not paid twice.', ('hrms',)),
        ('account_balance', 'WPS file name the banks expect', 'The SIF file is named with the 13-digit employer ID and the date and time.', ('hrms',)),
        ('apps', 'Only the apps you can open', 'The app launcher shows an app only when you may open one of its screens, and you land in the app where you have the most rights.'),
        ('upload_file', 'Import template with your own values', "The sample row of the employee template uses your company's own country, nationality and most used values.", ('hrms',)),
        ('schedule', 'Overtime hourly rate in Payroll controls', 'Payroll controls › Overtime hourly rate: MOHRE basic ÷ 30 ÷ 8, × 12 ÷ 365, days or working days of the month, planned shifts or fixed hours. A payroll rule with its own overtime basis keeps it; nothing changes until you choose.', ('hrms',)),
        ('lock_person', 'Payroll safeguards', 'Nobody revises their own salary or approves their own payslip or request; salaries of a run not yet approved cannot be marked paid; a run becomes Paid when every salary is paid.', ('hrms',)),
        ('domain', 'Branches without a branch permission row', 'A user with no branch permission row works in their own branch (HR users in every branch their rights allow) instead of seeing none.', ('hrms',)),
        ('description', 'Letters, loans and leave', 'Leavers get experience letters, approved letter requests wait in HR Letters, the salary certificate shows the salary once, loans start in the pay-out month, an ended leave can still be cancelled.', ('hrms',)),
        ('storefront', 'Trading and retail', 'Payment terms and price books on partners, Units of measure and Item categories in the menus, the emirate as a list, "price includes VAT" tax codes, and POS shifts post the VAT printed on the receipts.'),
        ('account_tree', 'Journals, restaurants, manufacturing and settings', 'Journals follow their ZEO Flow approval and Duplicate copies the lines; a paid bill frees its table; service orders become Invoiced; the BOM roll-up uses the standard cost; empty times and bank journals save in every app.'),
    ]},
    {'version': '1.107.8', 'date': '2026-12-13', 'title': "Payroll and leave fixes from five company tests, and fixes from entering a company by hand", 'items': [   # v1.107.8 = 1.107.2 + the 1.107.3 fixes + the 1.107.7 patches
        ('schedule', 'Overtime rate from your own rule', 'Payroll rules › Overtime rate from: basic only, or basic plus the components you tick, over the month\'s planned hours or a fixed days × hours. Weighted overtime hours keep 4 decimals.'),
        ('approval', 'A new branch joins the approvals', 'A branch added later joins the payslip, loan, advance, air ticket, document, asset, resignation and late-in approvals of the branch it copies; the setup guide warns about a branch with no payslip approval.'),
        ('event_available', 'Late leave and overtime go to the first open month', 'Leave or overtime for a month whose salary is already processed offers to add it to the salary of the first month not yet processed.'),
        ('payments', 'Formulas and loans', 'A formula driven by absence, unpaid leave, late or overtime is given to every employee of its branch; Load Defaults makes formula components you can edit and adds "Absent days (manual)"; a loan asks for its "Paid out on" date.'),
        ('fact_check', 'Setup guide', 'Company administrators open the HR setup guide; step 9 asks how part months are paid; Mark as completed lists only open checks; a category that falls under the default leave policy is named.'),
        ('people', 'No second partner with the same name', 'A CRM account, project customer or tenant with the name of an existing business partner warns first; Projects › Customers takes a partner typed in full.'),
        ('event', 'Dates as dd/mm/yyyy everywhere', 'The job, probation and designer date boxes use ZEO\'s date field; changing the confirmation date moves "Probation ends" and "Confirmed on" with it.'),
        ('sync', 'Saving with colleagues at the same moment', 'No more "deadlock" or "code already used" when people save at the same time; dropdowns show records made a minute ago; long credit warnings no longer stop an order being confirmed.'),
    ]},
    {'version': '1.107.2', 'date': '2026-12-05', 'title': "The QA teams' round on 1.107.1 merged: security, sign-up and support consent, approvals, money in 3 decimals, imports and exports, reports, background jobs, countries, phones and self service", 'items': [   # v1.107.2 = 1.107.1 + 14 team patches (QA 1–8, 10, 11, 13–16)
        ('lock', 'A record waiting for approval is locked', 'A bill, invoice, payment, journal, stock document or custom record sent for approval cannot be changed, deleted or posted until it is decided; nobody decides their own overtime, encashment, nomination or requisition, and the employee is told the decision (QA 8).'),
        ('verified_user', 'Sign-up and support access with your consent', 'A new ZEO Cloud sign-up confirms the e-mail with a code and accepts the terms; Adept support opens your company only while an administrator allows it, and you see every page it opened. Subscription › Export all data gives every company as one file (QA 11).'),
        ('domain', 'Security checked again', 'Single sign-on keeps to its own domain, wrong sign-ins are counted per network address, secret formulas stay with the people named, hidden fields stay out of exports; security_selfcheck checks 25 protections (QA 6).'),
        ('phonelink_lock', 'A lost phone is signed out for good', 'Ending a sign-in from the browser, by an administrator or with a new password also switches off the phone\'s fingerprint unlock and notifications; the app asks for an update when it is too old (QA 16).'),
        ('payments', 'Three decimals for KWD, OMR and BHD', 'Items, maintenance, property, assets and CRM keep amounts in 3 decimals; manufacturing costs, retention and late fees, POS tips and loan pauses checked (QA 4).'),
        ('upload_file', 'Imports and exports you can trust', 'Testing an import saves nothing, a row already imported is refused, all-or-nothing files, day/month or month/day read from the file, suggested columns for Tally, Zoho, QuickBooks and Sage; lists export every row as CSV, Excel exports carry real dates, loans and leave openings start in the right month (QA 9).'),
        ('insert_chart', 'Reports and dashboards checked again', 'Reports read their rows in a fixed order, custom reports keep to your field rights, totals in the currency\'s decimals, group rows no longer add up percentages, opening a report saves nothing, wide reports print in the background (QA 12).'),
        ('account_balance', 'Processes post where they should', 'Assets and Accounting connect by themselves, POS has accounts of its own, expense claims and paid settlements make their journals, group sales are eliminated in full (QA 3).'),
        ('delete_forever', 'Nothing deleted that others use', 'A record that other records use, or one that is posted or in progress, is no longer deleted in any app – the message says where it is used; a partner with an old TRN can be changed again (QA 5).'),
        ('webhook', 'Partners down, nothing lost', 'Webhooks wait for a receiver that is down, mailboxes and online stores are read again after a failure, one receipt per online payment, unknown attendance devices listed (QA 7).'),
        ('speed', 'A fair share of a shared server', 'One company\'s long reports and jobs wait their turn; a company can be restored from last night\'s backup on its own; a new company is made in about 40 seconds (QA 10).'),
        ('schedule', 'Background jobs and on-premise servers', 'Scheduled jobs retry after a short outage and run on the company\'s day; on-premise licences are tied to the server, activate online and announce a new version; remote support only with the client\'s consent (QA 15).'),
        ('qr_code_2', 'Countries and industries', 'Saudi invoices and POS receipts carry the ZATCA QR, the Mudad file in Saudi Arabia and the bulk CSV of each Gulf country, the India e-invoice fields; service and restaurant demo companies are complete (QA 13).'),
        ('badge', 'Self service, Developer and Ask ZEO', 'Leave encashment, compensatory days and Back from leave in My requests, more approvals on the phone; ZEO Developer rights to build or only run scripts; the Ask ZEO agent in HSE and Projects (QA 14).'),
        ('search', 'Every screen and button', 'Search everything finds records of every app, console pages answer at once, Help & support keeps your subject and files, more fields are announced to screen readers (QA 2).'),
        ('content_copy', 'Updates and Duplicate', 'Duplicate keeps codes right, an update no longer stops where core-app migrations were made locally, and the system check of a new installation is clean (QA 1).'),
    ]},
    {'version': '1.107.1', 'date': '2026-12-05', 'title': "The QA teams' second round on 1.106.15 merged: security, setup, processes, calculations, APIs, country rules, reports, speed, screens and Help & support", 'items': [   # v1.107.1 = 1.107.0 + the 15 team patches on 1.106.15 (QA 1–16)
        ('block', "Screen actions need the screen's right", 'Bulk uploads (employees, salary structures, leave openings, bank details, documents), air-ticket allocation, bulk payslip confirm / approve and sample workflows can no longer be run by a login without the right.'),
        ('history', 'Audit log by rights', 'Users who may read the audit log but are not administrators see only the record types they may open; API keys, webhooks and rights changes only for administrators; secrets are never logged or shown.'),
        ('receipt_long', 'VAT codes of your country on sales', "A sales line in Saudi Arabia, Oman, Bahrain or India takes the company's own VAT code (KSA-SR 15 %) instead of being refused."),
        ('mail', 'Request e-mails say what and whose', 'The e-mails a company gets for its nine HR requests (general, document, leave, late in, loan, salary advance, air ticket, asset, resignation) now name the request number, the employee, the type and the reason; the approver no longer reads "Your general request has been created", and a rejection gives its reason. Existing companies: zeo_fix_1_107_1_mail --apply (only templates nobody changed).'),
        ('document_scanner', 'The scan goes with the record', 'A supplier invoice, customer PO or quote read with Document Capture is attached to the bill, order or request it makes, so it is in that record’s folder and the partner’s folder of the Document Center, ready to copy as a managed document and approve.'),
        ('event', 'Depreciation by exact days', 'With the "by days" convention the amount is worked out on the exact days (10 days of a 36-month life on 12,000 is 109.51, not 110.00 from 0.33 months); the months shown on the run stay at 2 decimals.'),
        ('timer', 'Time and cost of every question', 'Settings › Ask ZEO shows how long each answer took and what it cost with the AI, plus the average answer time.'),
        ('timer', 'A slow partner never holds the screen', 'While a screen waits, all calls to other systems (Odoo, Zoho, REST, e-invoicing, gateways, webhooks) share 15 seconds; a slower partner gets "no answer within … seconds" and the work goes on in the background. Odoo XML-RPC calls, mail and the bank\'s SFTP had no limit at all.'),
        ('currency_exchange', 'The company currency in every app', 'A company in Saudi Arabia, Qatar, Oman, Kuwait, India … has its own currency in Accounting, Sales, Purchase, Inventory, POS and the other apps (they were in AED).'),
        ('fact_check', 'Report totals checked against the books', "Trial balance, P&L, balance sheet, ageing, stock, VAT, payroll and leave were added up again from the transactions on two years of data. A leave balance kept on another branch's copy of a leave type is on the Leave balance report again, and the stock value of a branch is its own warehouses' value."),
        ('cloud_upload', 'Bring a company from your own server', 'A company on an on-premise ZEO server comes into ZEO Cloud – in the shared cloud or in your own database: its data, files, users, roles and settings, checked row by row. Adept does it for you.'),
        ('cloud_sync', 'Moving a company to its own database', 'A company with records of people who have left it (activities, approvals) or records linked to a role now moves to an own database (Premium) and back; before, the move stopped and the company stayed in the shared cloud.'),
        ('speed', 'Screens open faster', 'Screens are loaded when you first open them: the app sent at sign-in is half the size and the first load is about a third faster.'),
        ('payments', 'Payroll a third faster', 'A payroll run of 500 employees takes about 50 seconds instead of 70, with the same payslips and the same change history.'),
        ('title', 'Captions in Title Case', 'Labels, buttons, column headers, headings, tabs, menus and tooltips are in Title Case, with one spelling everywhere (E-mail, Payslip, Timesheet) and 71 misspelt captions corrected.'),
        ('support_agent', 'Help & support', 'Raise a ticket to the ZEO Books support team from the ? menu: subject, app, priority, description and screenshots. Follow it and reply on the same screen.'),
    ]},
    {'version': '1.107.0', 'date': '2026-12-05', 'title': 'Refer & Earn and the Partner Program, and a fuller ZEO Cloud console', 'items': [   # v1.107.0 console improvements + Refer & Earn / Partner Program
        ('redeem', 'Refer & Earn', 'Anyone can ask for a referral link on the Refer & Earn page. A company that signs up with the link gets a discount on its first year; the referrer earns a share of what the company pays in its first year.'),
        ('handshake', 'Partner Program', 'Consultants and resellers apply on the partner page. Approved partners have a Partner portal: their link, deal registration, their customers, trials ending and renewals due, and what they have earned.'),
        ('payments', 'Payouts and statements', 'The console keeps every reward and margin, waits 30 days for refunds, lists what is ready to pay, and sends Excel statements.'),
        ('monitor_heart', 'Console: server health and failed jobs', 'Disk, database, the company template, workers, e-mail and own databases at a glance; a failed sign-up or company creation can be tried again without the customer signing up again.'),
        ('notifications_active', 'Console: alerts, trials and the log', 'Adept is told about sign-ups, failed jobs, trials ending and invoices due; a trials list with extend and e-mail; a log of every change made in the console.'),
        ('travel_explore', 'Console: customer tools', 'Why a customer cannot create a company or database, trial switches per customer, e-mail the owner, export the customer list, void or refund an invoice, merge duplicate countries and keep or drop removed databases.'),
    ]},
    {'version': '1.106.16', 'date': '2026-12-04', 'title': 'Create company: every app can be chosen', 'items': [   # v1.106.16 – live report: a new company could not be created
        ('add_business', 'Create company offers every app', 'Choose company › Create company lists HR, Accounting, Sales, Purchase, Inventory and the other apps; before, only six apps were offered, so an account with HR only could tick nothing and could not create a company.'),
        ('science', 'Try every app during the free trial', 'During the free trial any app can be used in any company of the account, not only the apps chosen at the sign-up.'),
        ('edit_note', 'The full company form for every account', 'Account owners create companies with the full form: country, currency, timezone, apps by kind of business, starting setup, sample data, financial year, address and logo – and the database it goes in when there are several.'),
        ('add_business', 'Create company at any time', 'The company menu in the top bar has Create company, and "All companies and databases" shows the list even when the app opens your company by itself.'),
        ('storage', 'Create database', 'Choose a company › Create database next to Create company: own databases on Premium, and on every plan during the free trial.'),
    ]},
    {'version': '1.106.15', 'date': '2026-12-04', 'title': 'Licences for every app, numbering that restarts every financial year, and safer packages', 'items': [   # v1.106.15 = 1.106.14 + QA 16/16 (remaining system checks) merged
        ('workspace_premium', 'Every app checks its licence', 'Accounting, Sales, Purchase, Inventory, Manufacturing, POS, Garage, Job Costing and Documents now follow their licence like the other apps.'),
        ('lock', 'An app not in your plan stays closed', 'An app that is not in the plan or licence cannot be opened through the menu, a link or the API; an app whose licence ended stays readable (view, export, print).'),
        ('shield', 'Licence checks fail safe', 'If the licence or subscription cannot be checked for a moment, changes are refused and you are asked to try again, instead of going through unchecked.'),
        ('restart_alt', 'Numbering every financial year', 'Settings › Document numbering › "Restart numbering every financial year": INV-2026-00001; the year follows the date of the document. On for new companies.'),
        ('security_update_good', 'Safer packages', 'Pillow, pypdf, Django REST framework, paramiko, oauthlib and certifi updated to versions without known security issues.'),
        ('cleaning_services', 'Tidier code', 'An unused formula function and 16 unused screen calls to addresses that do not exist were removed.'),
    ]},
    {'version': '1.106.14', 'date': '2026-12-04', 'title': 'The QA rounds of 1.106.12 merged: security, APIs, performance, calculations, data, business processes, reports, setup and demo data, workflows, Self service and every screen', 'items': [   # v1.106.14 = 1.106.13 + the teams' QA rounds of 1.106.12 (and the 1.106.10 field check) merged
        ('domain_disabled', 'One company never opens another', 'A new administrator made with setup_zeo for a second company administers that company only; before, it became a system administrator of every company on the server.'),
        ('admin_panel_settings', 'Nobody gives themselves rights', 'A login can no longer add itself to Company administrators or widen its own branches; someone who manages rights hands out only the rights they have.'),
        ('mark_email_read', 'The e-mail code is checked by the server', 'A sign-in from a new device, network or country gets no tokens before the e-mail code; the code alone never signs in and is sent only after the password.'),
        ('lock_reset', 'Password reset and sign-in say less', 'One answer for an unknown e-mail or a wrong password; wrong reset codes lock the account; the self-service reset needs the e-mailed code itself.'),
        ('groups', 'Managers see their own people', 'The AI assistants show a manager only their direct reports and keep payroll, candidates and salary budgets for HR; HR users limited to branches see those branches.'),
        ('badge', 'HR pages for HR users', "Self-service employees' records, the attendance summary and the shift requests of other branches are no longer shown to users of other apps."),
        ('lan', 'Addresses inside the server refused', 'Webhooks, gateways, connectors, calendars, single sign-on and Developer scripts cannot call the server itself, its network or the cloud metadata address.'),
        ('mail_lock', 'E-mail templates print only what they should', 'E-mail templates use the safe print engine: no password hash, codes or debug output, whatever the template says.'),
        ('cloud_off', 'Database down: "try again", nothing half-saved', 'When ZEO cannot reach its database every screen, API call and time clock gets a clear "try again in a minute" (503) – it was a 400 with the database\'s own error text, and integrations stopped trying.'),
        ('memory', 'Works without Redis', 'If the Redis cache stops, ZEO works on from the database – sign-in, screens and devices kept failing before.'),
        ('fingerprint', 'Device punches of an unknown PIN are kept', 'A ZKTeco or JSON device punch whose PIN no employee has is kept ("Waiting" on Attendance devices) and saved as soon as the machine mapping or the employee is added. It was dropped.'),
        ('devices_other', 'One device, one company', 'A device serial number already used by another company on the server is refused.'),
        ('sms', 'WhatsApp / SMS sent again', 'A message the gateway did not take (down or busy) is sent again after 1, 5, 30 minutes, 2 and 6 hours.'),
        ('webhook', 'Webhooks after a restart', 'A webhook delivery interrupted by a restart is sent by the next run of the job.'),
        ('account_balance', 'Bank WPS file only when it can be paid', 'The SIF / bank file is downloaded only for an approved run with employees in it and the employer ID and routing code filled in (the preview shows everything before).'),
        ('rule', 'API: amounts and tax codes checked', 'Orders, quotations and items sent through API v1 refuse negative prices, discounts over 100 % and tax codes ZEO does not have; a known customer sent as a supplier gets the supplier role; quotations are no longer listed as sales orders.'),
        ('vpn_key', 'API keys', 'Allowed addresses can be networks (10.0.0.0/24) and are checked; an expiry in the past or a self-service user is refused; a key cannot manage keys, webhooks or integrations; unknown API addresses answer in JSON; payslips give the currency code (AED).'),
        ('shield', "No calls to the server's own metadata address", "Webhooks, REST connections and SMS gateways cannot point at the server's link-local / cloud metadata address (on ZEO Cloud: nor its private network)."),
        ('chat', 'Integration errors in plain words', 'Odoo, Zoho, REST, webhook, SMS and e-invoicing failures say what happened ("the connection was refused …", "a web page instead of data") instead of technical text; an e-invoice refused by the connector marks the invoice rejected.'),
        ('speed', 'HR lists and reports are faster', 'The employee list, leave requests, leave reports and the home screen run far fewer database queries; the POS sales mix report is about three times faster.'),
        ('cloud_off', 'Works while Redis is stopped', 'If the Redis cache stops, ZEO keeps answering (a little slower) instead of failing every page.'),
        ('storage', 'Clear message when the database is down', 'While the database cannot be reached, ZEO says so and asks to try again in a minute, instead of showing a technical error.'),
        ('lock', 'Backups readable only by the server user', 'Backup files are now created so that only the ZEO server user can read them; the restore steps are in INSTALL.md section 9.'),
        ('calculate', 'Half-up rounding everywhere', 'Amounts are rounded half up (0.125 → 0.13) in every app, and in the currency decimals of the company (3 for KWD, OMR and BHD).'),
        ('receipt_long', 'Unknown VAT codes and discounts over 100 % refused', 'A sales or purchase line with a VAT code that does not exist, or a discount % above 100, is refused; a quotation cannot be valid until a day before its date.'),
        ('lock_clock', 'Two users at the same instant', 'When two people post, cancel or approve the same record at the same moment, it is done once; the second is told to refresh.'),
        ('apartment', 'Voided Property bills leave the books', 'A Property bill voided by a cancelled sale or a changed or ended lease reverses its entry in Accounting; earlier receipts are posted too.'),
        ('format_list_numbered', 'Location numbering used', "Leave and other requests take the series of the employee's location when location numbering is set up."),
        ('notifications_active', 'Alerts by e-mail', 'Errors and red health checks can be e-mailed to the server administrators (ZEO_ALERT_EMAILS); a /health/ address for uptime monitors.'),
        ('schedule', 'Provisions every day', "Payroll provisions run every day, so each company's provisions are made on its own 1st of the month."),
        ('currency_exchange', 'Exchange rates', 'An exchange rate must be more than 0 and for a currency in Accounting › Currencies.'),
        ('inventory_2', 'Asset depreciation rules', 'A depreciating asset needs a useful life, a declining rate of 0 to 100 %, a start not before the purchase date and accumulated depreciation not above the cost.'),
        ('point_of_sale', 'POS quantity 0 and negative payments', 'A POS line with quantity 0 no longer sells 1; a sale cannot be paid with a negative amount (a refund is a return).'),
        ('percent', 'Commission plans', 'Plan percentages are 0 to 100, slabs go up and only the last slab is open.'),
        ('apartment', 'Rent of part months', 'Rent for a part month is whole months at the yearly rate ÷ 12 plus the remaining days ÷ 365.'),
        ('work_history', 'One gratuity figure', 'The gratuity report, the payroll accrual and the end of service now use the same daily wage (End of service settings › Gratuity daily wage).'),
        ('schedule', 'Overtime, loans, leave salary and settlement', 'Overtime hours are 0 to 24 a day; loan instalments round half up; the leave salary preview refuses negative days and days above the balance; a last working day before the joining date gets a clear message.'),
        ('account_balance_wallet', 'Customer and supplier balances from every app', 'The partner card, the Receivable column, the credit available and the statement now count the invoices, bills and payments of Accounting (and of Sales and Purchase used without Accounting), not only Property and Projects.'),
        ('storefront', 'Sales and Purchase work without Accounting', 'Used alone with Settings, Sales makes its own tax invoice and Purchase keeps the supplier bill; Record payment makes its journal, so switching Accounting on later gives the right balances.'),
        ('inventory_2', 'Switching Inventory on links the items', 'At the first switch-on of Inventory the goods made before track their stock, so deliveries and receipts move it.'),
        ('shopping_cart', 'Purchase: supplier when ordering, dates, services', 'Make purchase orders asks for the supplier of items without one; a receipt or delivery cannot be dated before its order; a line without an item is a service, billed and invoiced as ordered.'),
        ('menu_book', 'Default purchase account 5100 Purchases', 'A bill line without an item account went to 6000 Salaries and wages; it goes to 5100 Purchases.'),
        ('engineering', 'Job quotations numbered like Sales', 'A quotation made from an estimate gets SQ- only; confirmed, it gets its SO- number.'),
        ('tag', 'Property receipts PRC-, credit notes PCN-, orders PPO-', 'They had the same numbers as Accounting receipts and credit notes and Purchase orders.'),
        ('badge', 'HR setup: category and WPS person ID', 'The category can be given to a new employee with a salary; go-live warns when employees paid by bank have no MOHRE person ID.'),
        ('lock_open', 'Setup gate and company template', 'An app opens as soon as its masters are added; the company template is no longer listed among your companies.'),
        ('receipt_long', 'Credit notes in the ageing', 'Customer and supplier ageing, open items and statements include credit notes and other documents with a negative total, so they equal the receivable and payable accounts.'),
        ('credit_score', 'Credit control for the whole company', "Credit exposure, customers near the limit and beyond the credit days list every customer who owes, with the invoices of its contacts; under a branch they list the branch's customers with the whole company's figures, as a credit limit is for the whole company."),
        ('construction', 'A claim cannot go below zero', 'A Job Costing claim whose retention, advance recovered and contra-charges are more than its work is refused before it is invoiced.'),
        ('account_balance', 'Leases and schedules keep off control accounts', 'A lease or a prepayment, accrual or deferred revenue schedule cannot post to the customer, supplier, VAT or stock accounts, so the ageing, the VAT return and the stock value stay equal to their accounts.'),
        ('filter_alt', 'Branch filters add up', 'Job Costing, Property (NOI, portfolio, deposits), the stock ledger, the fixed-asset schedule and depreciation forecast, utility consumption, company card spending, profit and loss by branch and the lists of HR cases and renewals add up to the whole company over every branch and "No branch".'),
        ('info', 'Reports say when the branch does not apply', "A report for the whole company (price lists, units, set-up, corporate tax …) says so when a branch is chosen, instead of looking like the branch's figures."),
        ('dataset', 'Sample data agrees with the books', "The sample contract currency, claim contra-charges, leases and recurring journals no longer put the demo company's ledger off its reports."),
        ('format_list_numbered', 'Numbering for Sales, Purchase and the industry apps', "Sales, Purchase, Manufacturing, Garage, POS and Job Costing have their series in Settings › Document numbering, and a location's own series reaches them in every branch."),
        ('warehouse', 'The warehouse receives and delivers', 'An Inventory storekeeper receives purchase orders and delivers sales orders (with the view right of Purchase or Sales).'),
        ('account_balance', 'Accounting checks', 'Credit and debit notes of an invoice together are at most its total; an asset is revalued once its cost is in the books; the loss allowance, a letter of credit, a lease and a fixed deposit take accounts of their kind; only cash is counted; a stock journal is in its branch.'),
        ('point_of_sale', 'Till and stock values', 'A shift is closed with the cash counted; a standard cost revalues only stock on standard costing, from the value it is held at.'),
        ('apartment', 'Property checks', 'Credit notes of a bill are at most what is left of it; a short lease with many payments is split by days; a recurring charge ending before its next billing is refused.'),
        ('school', 'Training certificates on time', 'A training session is closed on or after its last day, so its certificates are never dated ahead.'),
        ('dataset', 'Demo companies of both sizes', 'A Simple and a Heavy demo company of the same industry side by side; a refresh keeps each at its size.'),
        ('event_available', 'Demo dates inside the period', 'Everything that happened is inside the demo months and never after today; birth, joining and ID dates follow the year; the books of the demo add up.'),
        ('mark_email_unread', 'Failed e-mails are recorded', 'When the mail server refuses an e-mail, ZEO keeps it (subject, recipient, reason – the last 50) in Settings › E-mail configuration, and the administrators get one notice an hour while e-mails keep failing. Before, it was only in the server log.'),
        ('rule', 'Automation: a failed step is shown on the run', 'A rule step that failed with "continue on error" (an e-mail the mail server refused) now writes the error on the run and counts in the rule\'s errors; before, the run looked fine.'),
        ('notifications', 'Approver notices name the employee', 'The notice of a general request or an asset request to its approver says whose request it is (for example "A general request Bank letter of Ali Hassan … is waiting for your approval"); an asset request no longer says "Your AssetRequest" to the manager.'),
        ('event_available', 'Leave in a second branch', 'Employees of a branch added after the leave setup see and request their own Annual, Sick and Casual leave (they had none).'),
        ('approval', 'Approvals as chosen in the setup guide', 'General, document and asset request types made after the setup guide follow the approver chosen there – they were approved by nobody.'),
        ('feedback', 'Why a request was rejected', "My requests (web and phone) shows the approver's reason next to a rejected request."),
        ('mark_email_read', 'Developer e-mails only when the script succeeds', 'A script that stops with an error no longer leaves its e-mails or notifications sent.'),
        ('block', 'Protected records start no scripts', 'A script "when a record is created / changed" on payroll and other protected records is refused when it is saved (it never ran).'),
        ('payments', 'AI agent: expenses paid from the bank need approval above the limit', "An expense the AI agent drafts that is paid from the bank or cash counts as money: above the user's limit it waits for another administrator."),
        ('psychology', 'Ask ZEO understands who you ask about', '"Show me the payslip of …" answers about that person (or says you may not see it) instead of your own payslip; requests to delete are answered plainly.'),
        ('translate', 'Your own words go to the AI', 'The company\'s AI gets the question as you typed it (spelling guesses such as "productive" → "product" are only for the built-in answers); a new AI provider answers at once.'),
        ('accessibility_new', 'Every field and icon button has a name', 'Screen readers now say the name of every field and icon button – taken from the label next to it, its column, its first choice or its icon – on every screen.'),
        ('keyboard', 'Keyboard focus always visible', 'The field or button reached with Tab is always marked, also on the screens that hid it.'),
        ('contrast', 'Easier to read', 'Small grey texts that were too light (section titles of the side menu, empty lists, notes) are darker.'),
        ('menu_open', 'The same menu on every page of an app', "Attendance pages showed only part of the Attendance menu; every page of an app now shows the app's whole menu, and an app opened from the main menu, the app list or search keeps its own menu."),
        ('search', 'Search finds the screen you typed', 'A screen typed by its exact name is the first result (Punches no longer opens Missing punches).'),
        ('content_copy', 'Duplicate keeps the customer', "Duplicating an invoice, sales order or reward keeps the customer or item; the supplier's bill number, an asset's barcode, RFID tag and serial number start empty on the copy."),
        ('business', 'Contacts stay under a company', 'The Company of a contact offers only company partners, and a company with contacts can no longer be made an individual.'),
        ('event_note', 'Leave types by branch', 'Where two leave types have the same name, the branch is shown next to it.'),
        ('domain_disabled', 'No company template in the list', 'The company template is no longer offered in Choose a company.'),
        ('download', 'Import templates download', 'Download the template of Salary history import, Recoveries and Pay splits gave a sign-in error; the template now downloads.'),
        ('bug_report', 'Clear messages instead of errors', "Reports asked without dates, the employee report and duplicate values now answer with a message (the employee's name instead of a number)."),
        ('contact_page', 'Contacts save again', "A contact's company is chosen from the company partners; a contact whose company became a person later can be saved again."),
        ('car_repair', 'Garage service packages save', 'The service packages of the starter set name their labour operation – they can be opened, changed and saved.'),
        ('local_shipping', 'POS stock requests reach Inventory', 'Send to Inventory makes the material requisition with its date and number (it always failed).'),
        ('content_copy', 'Duplicate a repair', 'POS › Repairs › Duplicate keeps the item as described.'),
        ('upload_file', 'Import', "User branch access can be imported; a task's stage is found in its own project; a dropdown's values can be written as a list; the values shown are this company's logins only."),
        ('key', 'Copy the licence details', 'Settings › Licence › Copy works where the browser does not allow the clipboard, and says "Copied" only when it was.'),
    ]},
    {'version': '1.106.13', 'date': '2026-12-03', 'title': 'Simpler to start: basic features in every app, one Features page, Get started instead of pop-ups', 'items': [   # v1.106.13 user request 3 Dec: "very user friendly"
        ('toggle_on', 'One Features page', 'Settings › Features: the features of every app in one place – switch them on per app, search all apps, or go back to the basics.'),
        ('rocket_launch', 'Get started instead of pop-ups', 'The set-up of each app is a Get started card on the home page and a small bar in the app; it no longer opens over the page you are on.'),
        ('home', 'Your business opens first', 'After signing in, the company’s main app opens (Sales for trading, POS for a shop, Accounting for Accounting only); HR when it is the only app.'),
        ('visibility_off', 'Only what you use', 'Without HR there is no My team or Company wall; Accounting home leaves out post-dated cheques when they are off and ratios that have no figures yet.'),
        ('edit_note', 'Shorter forms', 'A company with one branch or one warehouse has it filled in on new forms; pharma track and trace shows only with lots and serial numbers.'),
        ('beach_access', 'Basic leave types', 'A new company gets the leave types of the UAE labour law plus casual and compensatory leave; the rest (marriage, Umrah, short leave …) are one click away in the setup guide.'),
        ('account_balance', 'Accounting basics', 'Every new company with Accounting starts with bank reconciliation and, in the GCC, post-dated cheques.'),
        ('new_releases', 'No old release notes for new users', 'A new user starts at the current version; What’s new opens with the next update.'),
    ]},
    {'version': '1.106.12', 'date': '2026-12-03', 'title': "Twelve teams' checks of 1.106.10 merged: dates, negative amounts and PDFs, past-date ageing, currencies, Arabic, leave, sample data, Self service, approvals, Ask ZEO, menus and the template copy", 'items': [   # v1.106.12 = 1.106.11 + the twelve teams' 1.106.10 → 1.106.11 merged
        ('event_busy', 'Dates that do not exist are refused', 'A date such as 31/02 or month 13 in a list, dashboard, report or form is refused with a clear message instead of a server error.'),
        ('remove_circle_outline', 'Amounts and factors cannot be negative', 'Values, weights, rates, limits and gift card amounts cannot be below 0; a unit factor must be more than 0.'),
        ('picture_as_pdf', 'Long notes print', 'A PDF of a record with very long notes or text prints instead of failing.'),
        ('palette', 'Colours checked', 'A colour must be a colour code such as #0f8b8d; a proposal or document with a wrong colour still prints.'),
        ('category', 'CRM industry checked', 'Pipelines, templates, segments and lead connectors take only an industry of CRM; industry number fields refuse values that are too large.'),
        ('event', 'Ageing and statements on a past date', 'Customer and supplier ageing and statements as of a past date show what was open on that day, so they add up to the ledger balance of that date.'),
        ('assignment_return', 'Returns dated after their invoice', 'A sales or purchase return can no longer be dated before its order or invoice (bill); the sample data follows the same rule.'),
        ('filter_alt', 'CRM acquisition by branch', 'New customers won are counted once, in the branch of their first won deal, so the branches add up to the company.'),
        ('event_repeat', 'Monthly and quarterly activities', 'Mark done on a CRM activity that repeats every month or quarter makes the next one at the same time of day.'),
        ('speed', 'Faster Manufacturing scheduling', 'Schedule with materials, finite scheduling and Capacity planning read the calendars once instead of for every day.'),
        ('receipt_long', 'Qatar and Kuwait tax country', 'A company in Qatar or Kuwait gets its own country as tax country, so the UAE VAT return is not offered.'),
        ('rule', 'HR can review profile changes again', 'The review panel of a profile change request showed nothing and had no Approve / Reject – the requested values were not sent (1.106.10).'),
        ('receipt', 'Payslip year and month', 'The payslip list again sends the year and month of each payslip.'),
        ('task_alt', 'Approved at once – said so', 'In a company with no approval set up, a leave or request is approved as it is made: the message now says so instead of "sent for approval".'),
        ('lock', 'Approvals of a record kept private', 'An employee no longer sees the approval requests of a record that is not his (notes, comments, amounts) in the workflow panel of a record.'),
        ('shield', 'Salary payments kept from the AI', 'With "Keep salaries from the AI" on, the salary payment entries 1.106.10 makes in the books no longer show their amounts to the AI.'),
        ('payments', 'Bulk salary changes find the component', '"Raise Basic Salary by 5 %" finds the Basic component by its name, its code or a name without "salary".'),
        ('rule', 'The right answer for your rights', '"Add a new customer" by a user who may not open Customers says so; "my advance request" opens your own request first.'),
        ('checklist', 'Guided payroll and leave form', 'Guided payroll shows one current step before the run is made; the leave form says each problem once.'),
        ('toggle_off', 'Commission statements only with commissions on', 'Sales › Reports › Commission statements was shown with Sales teams and commissions switched off and said "You have no access". It now shows when the feature is on.'),
        ('info', 'A switched-off list says so', 'A list whose feature is switched off said "You have no access to this list"; it now says which feature to switch on and where.'),
        ('storage', 'New companies in seconds: PostgreSQL setting', 'fast_install now says when PostgreSQL max_locks_per_transaction is too small to copy the company template (each new company was then made with every migration, an hour or more), and INSTALL.md has the setting.'),
        ('apartment', 'Property sample data has its buildings', 'With Owners switched off (a new company), the sample buildings, units and leases are made without an owner – before, they were left out with the owner and the leases were refused.'),
        ('event', 'Retainer revenue on the invoice day', "Job Costing: a retainer period billed before it ends is counted in the job on the invoice day, not on the period's last day still to come."),
        ('bolt', 'Company template in seconds', 'The template new companies are copied from is made from this version in under a minute; fast_install marks it with its version; setup_zeo and fast_install check the PostgreSQL lock setting first and say what to set.'),
        ('currency_exchange', 'Purchase lines in another currency', 'A line of a dollar order with no exchange rate for the order date now says which rate to enter – it was a server error.'),
        ('translate', 'Arabic font and Accounting in Arabic', 'The Arabic font and the icons load with the nginx settings of the package; the Accounting home, VAT 201 and the warehouse columns are in Arabic.'),
        ('event_available', 'Leave from the first joining date', "A new company's first leave accrual goes back to the earliest joining date (up to 5 years) – before only 12 months, and older leave requests were refused for a balance of 0."),
        ('groups', 'Projects customers from business partners', 'Each business partner is copied on its own; an e-mail Projects does not accept is left out instead of stopping the whole list.'),
        ('tag', 'Codes of a new company', 'A company copied from the ready template gets its own code suffix (SAL-ADE, not SAL-ZEO). Run zeo_fix_1_106_11 once after the update.'),
        ('precision_manufacturing', 'Bills of materials', 'A bill used only by draft production orders, or still without components, can be completed.'),
        ('fact_check', 'Smaller fixes', 'Self-service leave for a login without an employee record, readable names in the import help sheet, "1 employee" wording and the setup message.'),
    ]},
    {'version': '1.106.11', 'date': '2026-12-03', 'title': 'Bulk upload, user rights, reports and user groups checked again on 1.106.10', 'items': [   # v1.106.11 = 1.106.10 + the fix of the repeated check
        ('upload_file', 'Import templates keep the columns a screen needs', 'The import template of User branch access lost its User column in 1.106.10 and every row was refused; a column is now left out only when the screen does not need it (the employee template still leaves out Users and Face encoding).'),
    ]},
    {'version': '1.106.10', 'date': '2026-12-03', 'title': "Ten teams' checks of 1.106.9 merged: dashboards, sample data, bulk test, every screen and setting, Ask ZEO, menus, Self service, ZEO Developer and approvals", 'items': [   # v1.106.10 = 1.106.9 + the ten teams' 1.106.9 / 1.106.10 merged
        ('fact_check', 'Ten team checks in one version', 'The checks of 2 December by ten teams are merged into one version with the bulk upload and user rights checks of 1.106.9.'),
        ('account_balance', 'Dashboards add up to the books', 'Customers owe and We owe suppliers take off open credit and debit notes; branch filters add up to the company with a "No branch" choice; sales analyses take off returns.'),
        ('groups', 'Role groups of every app', 'The role groups of Sales, Purchase, Inventory, Manufacturing, Garage, Job Costing, POS and Documents can be given in Assign permissions; HR Manager no longer holds the rights of the trading apps.'),
        ('receipt_long', 'VAT 201 by emirate, salaries paid in the books', "An invoice takes its branch's emirate; a paid payroll run also enters the salary payment. Run post_salary_payments and zeo_fix_1_106_9 once after the update."),
        ('apps', 'Menus open the same way every time', 'The app launcher opens the app; a page stays in the app you are in after a refresh; + New starts with the kind of the list you are on.'),
        ('shield', 'Ask ZEO keeps salaries private', 'With "Keep salaries from the AI" on, no salary amount goes to the company\'s AI; a question about an employee you may not see says so.'),
        ('badge', 'Self service completed', 'Withdraw leave from My requests, ready-made request types, asset requests approved by the manager, letters with their own reference, payslips by year; Arabic checked.'),
        ('alt_route', 'Approvals and escalations', '"Everyone must approve" levels work; deadlines run from the start of a level; loan, advance, air ticket and asset escalations use their own workflow; approvals waiting for you are in your Inbox.'),
        ('extension', 'ZEO Developer in every app', 'Scripts run the actions of a record, add buttons on the records of every app and see what a change changed.'),
        ('tune', 'Settings save and switch off', 'Number choices and empty choices of settings are saved; a screen of a switched-off feature says where to switch it on.'),
        ('dataset', 'Sample data without refusals', 'Sample data leaves out what the company has not switched on and links Projects customers to the business partner of the same name; demo POS shifts close and their stock agrees with the books.'),
        ('speed', 'Faster', 'Your rights are read once a minute and in one query; the company list, capacity planning and sample data are much faster.'),
    ]},
    {'version': '1.106.9', 'date': '2026-12-02', 'title': 'Bulk upload checked on every screen with several branches and two years of records, user rights, reports and user groups', 'items': [   # v1.106.9 bulk upload, user rights, reports, user groups
        ('upload_file', 'Branch in every bulk upload', 'The Branch column of every list of the apps (orders, leads, assets, properties …) takes the branch name or code – before, the branch was not found and the rows were refused.'),
        ('badge', 'Names instead of numbers', 'Columns that asked for a database number (branch, employee, department, designation, course, session, shift, country …) take the name or code.'),
        ('apartment', 'Branch on property records', 'Buildings, owners, tenants / buyers and commissions have their Branch field again, on the screen and in the bulk upload; asset locations keep their branch.'),
        ('rule', 'Clear refusals', 'A refused row says which value is missing or already taken, in words (e.g. "This employee + leave type exists already") instead of database column names.'),
        ('table_rows', 'Tables inside a record', 'Approval levels and other tables inside a record can be uploaded as a list; screens that only read forms (nationalities) can be uploaded too; "created by" is filled.'),
        ('person_search', 'Users of this company only', 'A user column of a bulk upload finds the logins of this company only.'),
        ('lock', 'Read-only roles read only', 'A viewer or auditor of an app no longer adds partners, items, material requisitions, budget transfers, material requests or petty cash top-ups; a cash count needs an Accounting role.'),
        ('upload_file', 'The import window keeps its list', 'Upload chosen a moment after opening Import no longer refuses every row with "This list cannot be imported" (Sales › Orders and other lists that refresh themselves).'),
        ('admin_panel_settings', 'Demo companies for system administrators', 'A company administrator makes one demo company of one industry; all 14 at once, Refresh and Remove are for system administrators – a company administrator could delete or remake the demo companies other users were working in.'),
        ('family_restroom', 'Family, job history, qualifications', 'The company administrator and HR with the right see these lists for the employees of their branches (they showed none).'),
    ]},
    {'version': '1.106.8', 'date': '2026-12-01', 'title': 'Sample data in a new company, the Property gap review, CRM, Sales and Projects as one, Job Costing and Manufacturing gaps closed, the trading apps checked end to end, HR and payroll checked end to end', 'items': [   # v1.106.7 (was 1.106.6 before the trading team's 1.106.6 came) = this line's 1.106.5 + the Property, CRM/Projects, Job Costing and Manufacturing teams' 1.106.5
        ('dataset', 'Sample data in your new company', 'When you create a company or sign up for a trial, choose No sample data, Simple sample data (last month and this month) or Full sample data (the last 6 months): sample customers, suppliers, items, transactions and staff for the apps you chose are added to the company itself.'),
        ('percent', 'Progress with a percentage', 'The progress bar of the new company goes on while the sample data is added, with the share done and what is being added.'),
        ('label', 'Full demo', 'The administrator\'s demo companies are now Simple demo and Full demo.'),
        ('move_down', 'Leases taken over at go-live', 'A lease that started before ZEO: tick "Running lease taken over", give the date the rent is paid up to and the deposit held. The earlier instalments show as paid and nothing of them goes to Accounting.'),
        ('summarize', 'Owner statements: only the owner\'s money', 'Fees billed to a tenant are the company\'s income – they are no longer paid out to the owner with their VAT.'),
        ('logout', 'Terminate early', 'The unit stays under notice until it is handed back, the move-out is planned, the cheques of the cancelled instalments are returned and a penalty can be billed.'),
        ('gavel', 'UAE rules by emirate', 'The rent increase rule, the notice of new terms, the eviction notice and the transfer fee of each emirate (Setup › UAE rules by emirate), and the rental index rents kept in ZEO.'),
        ('policy', 'Anti-money laundering on sales', 'KYC and sanctions screening before a sale is signed, cash or virtual-asset payments from AED 55,000 and PEP buyers in an AML register for the FIU report (Settings › Property).'),
        ('account_balance', 'Trust account and online payments', 'The owners\' money can go through its own bank account; a payment provider can confirm a paid bill by itself; direct debit mandates.'),
        ('luggage', 'Holiday homes', 'A calendar link for the booking channels and the import of their calendars, the guests\' registration, the bedrooms in the Tourism Dirham, and a Tourism Dirham report.'),
        ('receipt_long', 'Credit notes with VAT', 'A credit note now carries the VAT of the bill it credits; a cancelled facility booking voids its fee.'),
        ('menu', 'Every Property list on the menu', 'Lease registrations, legal cases, holiday home bookings, facilities, utility accounts and rent earned have their own menu option.'),
        ('pin', 'One tax-invoice number', 'Accounting, Sales and Projects billing no longer give out the same invoice number; each takes the next number no other app used. "manage.py invoice_number_check" lists old duplicates.'),
        ('receipt_long', 'Projects invoices in Accounting', 'With ZEO Accounting on, a Projects invoice is made in Accounting at once (its number, VAT and income account); payments are receipts there, and receipts made in Accounting show in Projects.'),
        ('block', 'No double billing', 'A project made from a Sales order cannot be invoiced again in Projects beyond the contract: the Sales invoices count.'),
        ('trending_up', 'Values before VAT', 'Opportunity values, won value, customer lifetime value and contract values are before VAT – targets and commissions were 5 % too high.'),
        ('request_quote', 'Quotation in Sales', 'An opportunity makes its quotation in Sales (CRM quotations only when switched on); sending moves the stage to Proposal and confirming wins it.'),
        ('sync_alt', 'CRM orders go to Sales', 'An accepted CRM quotation makes the Sales order at once, confirmed; delivery and invoice update the CRM order, and its manual status buttons are hidden.'),
        ('payments', 'Commissions on invoices and payroll', 'CRM commission plans can pay on invoiced or collected value; approved CRM commissions are paid by payroll (sales_commission_amount) like Sales commissions.'),
        ('person_search', 'One business partner', 'A Projects customer is picked from the business partners; a second partner with the same name, e-mail or TRN is refused. A won CRM customer becomes a Projects customer.'),
        ('support_agent', 'Complaints and service', 'A CRM complaint opens a Projects support ticket; the CRM account shows its Projects customer, tickets, AMC contracts and projects.'),
        ('verified', 'Warranty from the sale', 'Items sold with a warranty become the customer\'s equipment in Projects, so a ticket on them is covered by the warranty.'),
        ('construction', 'Project types for every business', 'Supply and installation, installation, fit-out, service, study and other – IT types only for IT companies; Make project in Sales also with the Projects app.'),
        ('trending_down', 'Loss contracts', 'The loss provision is only the part of the expected loss not already in revenue and cost – the P&L shows the expected loss exactly.'),
        ('currency_exchange', 'Foreign-currency purchases', 'Purchase orders and bills in USD (or any currency) reach the job in the company currency at their rate; the budget check converts too.'),
        ('receipt_long', 'Bills entered in Accounting', 'A supplier bill entered in Accounting with the job\'s project now reaches the job cost.'),
        ('precision_manufacturing', 'Deployments in the books', 'Equipment and staff deployed at a daily cost are journalled each month (job cost with the project, against a recovery account).'),
        ('fact_check', 'Safer invoicing', 'No invoice without VAT when the VAT code is missing; the real reason is shown (e.g. a missing exchange rate); no orders on a closed job; dashboard margin fixed.'),
        ('undo', 'Return components', 'Components issued and not used go back to stock from work in progress at the cost they were issued at, with their lots and serial numbers – on the production order, or with "Return the unused components first" when closing.'),
        ('block', 'Stop the order', 'An order with materials or time but nothing made is stopped: the components back to stock, the time and overhead taken back, the order cancelled – nothing stays in work in progress.'),
        ('replay', 'Undo output', 'A quantity reported as made by mistake goes back into work in progress at the order\'s cost; report the right quantity or return the components.'),
        ('straighten', 'Components in another unit', 'A component line may be typed in another unit – 250 g of a powder kept in kg is 0.25 kg.'),
        ('alt_route', 'Shared routings', 'Operations kept once in a routing and used by several bills of materials; a change to the routing is costed again in every bill.'),
        ('price_check', 'Actual cost of the output', 'An option: at closing, the normal production variance of the output still in stock goes into its stock value (FIFO and average items).'),
        ('table_rows', 'Line tables in the actions', 'Receive, bill, release, quality check, landed bills, tenders, deliver, pack, ship, call-off, transfers, issue materials and job openings show the lines to fill – no more {line id: qty} text.'),
        ('account_balance', 'Stock journals posted at once', 'With ZEO Accounting on, every stock journal is entered in the ledger as it is made; the stock account always equals the stock value.'),
        ('inventory_2', 'Goods track stock', 'A new goods item tracks its stock while Inventory is on, and an item that moves in Inventory is a stock item in Purchase and Sales too.'),
        ('warehouse', 'The only warehouse is the default', 'With one warehouse, Purchase and Sales take it as their default – no "Choose the warehouse" on the first receipt or delivery.'),
        ('straighten', "The item's unit on the line", 'Purchase and Sales lines take the unit of the item.'),
        ('price_check', 'No line without a price', 'A sales order with a line without a price (and not free of charge) is not confirmed; Accounting says "The total is 0" instead of "Add the lines".'),
        ('paid', 'Supplier bills follow their payments', 'A supplier bill made in Accounting shows what was paid of it and when it was paid in full.'),
        ('assignment_return', 'Returns that make sense', 'Supplier returns find billed and closed orders; returns and shipping notices fill their lines and show the item names; the returns panel and button hide while returns are off.'),
        ('do_not_disturb_on', 'Closing with goods not invoiced', 'Cancel / close warns when delivered goods are not invoiced and asks to confirm it.'),
        ('request_page', 'Credit note from Sales', 'An invoiced sales order gives a credit note without goods coming back (a price adjustment, allowance or claim).'),
        ('point_of_sale', 'Cleaner till', 'Rent, fees, charges and asset models are not offered at the till; the shift summary is numbered POSI- / POSC-, not the next INV- / CN-.'),
        ('verified_user', 'Your first payroll', 'A company with one payroll user approves and pays its own run and final settlement; with more users the screen says who must approve. Payroll controls are always in the menu.'),
        ('toggle_on', 'Salary lines are paid', 'A new salary line is active unless you switch it off, and a run with an employee without a basic salary shows "No basic salary".'),
        ('account_balance', 'Payroll in ZEO Accounting', 'Payroll, final settlement and provision journals use the accounts of the ZEO chart (salaries and wages, salaries payable, pension payable) and are entered in the ledger – the payroll when the run is paid.'),
        ('elderly', 'Pension on the final salary', "A UAE national's final settlement deducts the GPSSA share (and ILOE) from the last salary, as the payslip does."),
        ('credit_score', 'Loans for every employee', 'HR records a loan for an employee without a login.'),
        ('account_balance_wallet', 'Bank details and WPS', 'The IBAN is enough on a bank account; the MOHRE person code is on the labour card; the WPS file leaves out an IBAN with wrong check digits and says why.'),
        ('event_available', 'Leave before you save', 'The leave form shows the days, the balance after approval or why the request is refused while you fill it.'),
        ('bolt', 'Shortcuts that open the form', 'Add salary, Add bank and Start exit on the employee page open the form for that employee.'),
        ('visibility_off', 'Only what is switched on', 'Self service, the HR dashboard and the payroll run hide the screens of features that are off (air tickets, complaints, recruitment, AI auditor …).'),
        ('cleaning_services', 'Tidier lists', 'Recently viewed names the right app, the timeline shows field names in words, one nationality per country and one housing allowance for new companies.'),
    ]},
    {'version': '1.106.4', 'date': '2026-11-30', 'title': 'Four teams merged: groups of companies, every menu option on its own screen, every app wizard checked, extra fields on every screen', 'items': [   # v1.106.4 = 1.105.8 + the Garage team's 1.106.0–1.106.3 + the field-access team's 1.105.8 + the Property team's newer 1.105.4 + the rights team's 1.105.2
        ('account_balance', 'Group finance', 'Group view › Finance: cash and bank, receivables, payables, stock, revenue, profit and open orders of every company and the group total.'),
        ('sync_alt', 'Inter-company orders and bills', 'A sales order to a group company makes its purchase order there; the customer invoice makes the supplier bill. Netting and settlement between the companies.'),
        ('inventory_2', 'Master data for the group', 'Copy items, customers and suppliers, price lists, the chart of accounts, taxes and warehouses from one company to the others.'),
        ('approval', 'Group approvals and access', 'Purchase orders above a limit need the group too; give a login many companies in one step; documents of every company in one list; assets and staff costs moved between companies.'),
        ('notifications_active', 'Alerts on the group dashboard', 'ERP documents waiting for approval, overdue customer invoices and supplier bills, and items below their minimum – per company and for the group.'),
        ('approval', 'ERP approvals in the group inbox', 'Purchase and sales orders, journal entries, write-offs and credit approvals waiting for you in any company, next to the HR requests; Open goes to the document.'),
        ('manage_search', 'Drill-down on every figure', 'Click any figure of the dashboard or Finance tab to see the employees, payslips, documents, accounts, customers or orders behind it, and open each in its company.'),
        ('currency_exchange', 'Consolidate in any currency', 'Choose the currency of a consolidation run; equity at the rates of its posting dates (IAS 21) or at the closing rate.'),
        ('filter_alt', 'Filters on the Group dashboard and Finance', 'Companies, period (month, quarter, year or your dates), branch, department, currency, documents expiring within 7–90 days and invoices overdue by more than 30–90 days. The drill-down follows the same filters.'),
        ('event_busy', 'Expiring documents counted correctly', 'The dashboard figure counted every employee document; it now counts only those expired or expiring within the chosen days.'),
        ('apartment', 'All companies and databases', 'The company menu at the top has a link to the full list of companies and databases – no need to log out.'),
        ('dashboard', 'Group view', 'Below it, the Group view of each group you may open (Premium and Enterprise).'),
        ('menu', 'Filtered menu options', 'Goods receipts, Deliveries, Transfers, Stock adjustments, Sales and purchase order filters, Receipts and payments, To release / In production, POS returns and other options with a filter opened "You have no access to this list". They now open their own list.'),
        ('swap_horiz', 'From one list to the next', 'Going from Goods receipts to Deliveries (the same list with another filter) now changes the list; before, the first one stayed on screen. Only the option opened is highlighted in the menu.'),
        ('query_stats', 'Reports', 'Picking another report shows its name at once; the last report no longer stays on screen while the new one runs.'),
        ('health_and_safety', 'HSE', 'Report an incident and Report an observation each open their own form.'),
        ('fact_check', 'Every app wizard walked through', 'The set-up wizard of every app and the 15 steps of the HR guide were done as a user on a new company: HSE no longer freezes, every journal picker lists all journals, the accounts each app posts to are added and listed, the head office gets its emirate, and the standard HR lists add what they promise.'),
        ('edit_note', 'Extra fields on every screen', 'Design this form was tested on all 804 screens and every field type: the screen’s own rights decide who fills the fields, a form opened by its link keeps them, and the employee form designer’s fields show on the employee page and its family, qualification, job history and document lists.'),
        ('drag_indicator', 'Arrange fields with the extra fields', 'Arrange fields (drag and drop) works on every form and moves the extra fields among the form’s own fields; tabs can start at any field.'),
    ]},
    {'version': '1.105.8', 'date': '2026-11-29', 'title': 'Three teams merged: Purchase and Sales gaps, a simple start, ZEO Cloud approvals, foreign currencies, stock costing, assets, the archive and data export', 'items': [   # v1.105.8 = 1.105.4 + the Garage team's 1.105.4–1.105.7 + the Property team's 1.105.4 + the field-access team's 1.105.3–1.105.6
        ('storefront', 'One choice: the kind of business', 'On the new-company form, the kind of business and the industry type are now one choice: trading, retail, restaurant, manufacturing, construction, real estate, garage, services or clinic ticks its apps and gives each app its industry (a trading company gets the UAE trading chart).'),
        ('tune', 'Only the basics are switched on', 'Each business starts with the few features it cannot work without – trading: customer and supplier returns, units of measure, post-dated cheques; construction: budget control, retention, progress billing; clinic: lots and expiry. Everything else stays off until you switch it on in Settings › Features.'),
        ('category', 'The type of business', 'A second choice follows the industry: general, food or medical trading; supermarket, fashion, pharmacy or electronics shop; the kind of factory; fit-out, MEP, EPC, developer or small works; body and paint; IT, HVAC, fire and safety and the other service trades. It sets the starting data of the apps (food: lots and expiry; POS: the shop type; Job Costing and Projects: the trade).'),
        ('public', 'The rules of your country', 'The country of the company sets its chart of accounts and tax codes (UAE by industry, Saudi Arabia, Bahrain, Oman, India, or the general chart), VAT registration and the return period, the emirate of a UAE company, the financial year, and the VAT rate in Property and Job Costing.'),
        ('account_tree', 'Standard chart or only what the settings need', 'When Accounting is ticked, choose the full standard chart of your country and industry, or only the accounts the settings need – you rename and add the rest yourself.'),
        ('dataset', 'Demo data for every type of business', 'Demo data now has trading and services companies, and one industry can be any type of business: a food trader, a supermarket, a pharmacy, a chocolate factory, an MEP contractor, a body shop, an HVAC company … each with its own goods, suppliers, customers, projects and app packs. Every demo company also has the HSE of its trade: sites in its own cities, observations, incidents investigated and closed, inspections, a risk assessment, a work permit, PPE and an emergency drill.'),
        ('tune', 'One company per trial – your choice', 'Off by default: a trial owner can create several companies and databases, as before. Adept switches the limit on in console › Settings.'),
        ('verified_user', 'New databases approved by Adept', 'When the console switches approval on, a sign-up, a new company, a new database or a copy waits for Adept; the details go to the enquiry e-mail.'),
        ('hourglass_top', 'The free trial', 'Only the apps chosen at the start and no copies; one company per trial when Adept switches it on.'),
        ('content_copy', 'Test copies', 'A copy of a licensed company or database sends no e-mails, WhatsApp or SMS, and works 14 days – then it is read-only.'),
        ('category', 'Industry apps', 'Property, Garage and HSE are shown together as Industry apps – in the app switcher, Settings › Apps, the sign-up and the console.'),
        ('fact_check', 'Every screen, every footer option', 'Send message, log note, replies, reactions, activities, reminders, files and voice notes, followers, star, tags, print and history were used on 816 screens.'),
        ('star', 'The star', 'Taking the star off a record now shows it off at once (it stayed lit when other records were starred).'),
        ('location_on', 'Branch geofences', 'The footer of a geofence opens again (it gave an error).'),
        ('payments', 'Advances to suppliers', 'A down payment on a purchase order: approved, paid in Accounting and set against the bill when it comes.'),
        ('receipt_long', 'E-invoices received', "Suppliers' e-invoices (PINT AE) from your ASP or a file: the supplier found by its TRN, matched to the order and entered as the bill."),
        ('chat', 'WhatsApp and document links', 'Quotations, orders, invoices and POs sent by WhatsApp with a link: the PDF, the deliveries, accept a quotation, pay online. Suppliers answer an RFQ from their link.'),
        ('history', 'Revisions and follow-up', 'Revise a quotation or order and see what changed; reminders before a quotation expires; late purchase orders chased.'),
        ('redeem', 'Free of charge and samples', 'Bonus goods and samples at no price; samples to samples and gifts, with the VAT of a deemed supply above the yearly limit.'),
        ('trending_down', 'Depreciation over the life left', 'After a revaluation, an impairment, an addition or a new useful life, depreciation goes on from the new book value over the months left, so every asset ends at its residual value.'),
        ('sell', 'Disposals as the books have them', 'The disposal\'s book value and gain or loss are the ledger\'s; depreciation up to the sale date is charged first; a sale to a customer gets its invoice with VAT; part of an asset can be sold or scrapped.'),
        ('account_balance', 'Assets and the ledger in step', 'Categories come with their accounts; a bill line of 3 laptops makes 3 assets with their serial numbers; assets entered by hand or migrated are posted to the books; a move to another branch moves them in the books.'),
        ('health_and_safety', 'Impairment and units of use', 'Impair an asset to its recoverable amount (and reverse it); depreciate vehicles and machines by km or hours from meter readings.'),
        ('table_chart', 'Fixed-asset schedule and forecast', 'Reports › Fixed-asset schedule (the note to the financial statements) and Depreciation forecast.'),
        ('currency_exchange', 'Central Bank rates every day', 'Accounting › Exchange rate imports reads the UAE Central Bank\'s daily rates from its public page, by hand or every working day by itself (set-up: "import the UAE Central Bank rates every working day"). Rates already typed are kept unless you tick "replace".'),
        ('upload_file', 'Rates from Excel', 'Month-end, month-average, budget, customs or daily rates from an Excel or CSV file: Currency, Date, Rate type, Rate. Each row shows what happened to it.'),
        ('account_balance', 'Foreign banks reconciled in their currency', 'A bank account in EUR (or any currency) is matched and reconciled in that currency: suggestions, matching, charges entered from the statement and the reconciliation all use the statement\'s currency; the bank screen shows the balance in that currency and its AED value.'),
        ('event_repeat', 'Recurring entries in a currency', 'A recurring entry can be in a foreign currency: each month it is posted at that day\'s rate with the amount in currency kept.'),
        ('hub', 'Consolidation at the rates you enter', 'Group consolidation uses the month-end and month-average rates entered, as the revaluation does, and the daily rates only where none were entered.'),
        ('currency_exchange', 'Transfers between currencies', 'A transfer from a bank in EUR (or any currency) to a bank in another currency now takes the amount out in the first bank\'s currency; enter what the other bank received and the difference is a realised exchange gain or loss. Before, the foreign bank\'s own balance did not go down.'),
        ('receipt_long', 'Credit and debit notes at the invoice rate', 'A note on an invoice or bill in a foreign currency is at that invoice\'s rate: the VAT adjusted is the VAT charged, and the customer ageing stays tied to the ledger.'),
        ('payments', 'Paying in dirhams', 'A customer or supplier set to a foreign currency can always pay or be paid in the company currency.'),
        ('account_balance_wallet', 'Opening balances in currency', 'Opening balances of a foreign bank or foreign-currency account take the balance in that currency too, so the first revaluation is right.'),
        ('inventory_2', 'Every costing method checked', 'Average, FIFO, LIFO, standard, lot and serial were run through six months of receipts, purchases, sales, returns, transfers, landed cost, adjustments, counts, scrap, production, POS and month ends, in perpetual and in periodic accounting, against an independent calculation.'),
        ('swap_horiz', 'Transfers keep the cost order', 'A transfer between warehouses that share a cost (company or branch costing) no longer makes the moved stock look new: FIFO and LIFO issue the right stock, landed cost no longer treats moved stock as sold, and the ageing keeps the receipt dates.'),
        ('assignment_return', 'Returns at the right cost', 'Customer returns from Sales and POS come back at the cost the goods left with, and returns to the supplier leave from the receipt they came in on, in the same lots.'),
        ('qr_code_2', 'Lots and serial numbers from Purchase', 'A purchase receipt of a lot item gets a lot number by itself; serial numbers can be entered on Receive.'),
        ('account_balance', 'Periodic accounting fixed', 'Supplier bills of stock items go to Purchases (not to goods received not invoiced), the opening stock is a balance and not income, and closing a production order no longer leaves an amount in work in progress.'),
        ('rule', 'Switching made safe', 'Changing the company\'s default costing method keeps the method of items that have already moved. Perpetual and periodic can be switched only from the day after a closed period.'),
        ('inventory', 'Archive and delete', 'Settings › Archive and delete moves old history out of the live screens into the archive: fully paid invoices and bills with their payments, closed sales and purchase documents, paid payroll runs, attendance punches, change history and system logs. Restore puts everything back with the same numbers.'),
        ('folder_zip', 'Excel and documents in a ZIP', 'Every archive is a ZIP file to download: data.xlsx with a sheet per table, data.json to load it back for viewing, and files/ with the documents and attachments.'),
        ('description', 'Expired and inactive documents', 'Expired, superseded or obsolete documents past their retention date, expired employee documents, and archived customers, suppliers and inactive items that no transaction uses.'),
        ('verified_user', 'Delete safely, later', 'A delete for good needs the file downloaded, the waiting days (30 by default) and a second administrator\'s approval; the tables are then compacted so the space goes back to the disk. Nothing inside the legal lock (7 years by default) or on legal hold is taken.'),
        ('cloud_download', 'Export data', "Settings › Export data: the company's history from a date to today in one .zip, as Excel workbooks or CSV files. Accounting comes ready for import into another software (chart of accounts, contacts, items, opening balances, journals, invoices, bills, payments, trial balance), and every table of the chosen area comes app by app. Masters come in full, and transactions and their lines for the period. It is made in the background; passwords and keys are never exported."),
    ]},
    {'version': '1.105.4', 'date': '2026-11-29', 'title': 'A Reports home in every app, drill-down in every view, field access, Garage, Inventory warehouses and Property for the UAE, a workflow in every app, rights by role', 'items': [   # v1.105.4
        ('query_stats', 'A Reports home in every app', 'Accounting, Sales, Purchase, Inventory, Manufacturing, Garage, Job Costing, POS, Property, CRM, Projects, Maintenance, Assets and HSE now have the Reports home of HR: the app\'s reports by section, its reports that are in no menu, search, favourites and recently run – Reports › Reports home.'),
        ('space_dashboard', 'Dashboards in every app, and your default', 'Every app has Reports › Dashboards and its own dashboard (Accounting, Sales, Purchase, Inventory, Manufacturing, Garage, Job Costing and POS are new) – View dashboard on the app home. Design cards from any report as a number, donut, columns, bars, top list, area, line or table, and with Default make a dashboard open first – for you, or (an administrator) for everybody.'),
        ('ads_click', 'Drill-down in every view', 'Every report has the views of the lists – List, Kanban, Calendar, Graph and Pivot – and in each a bar, a point, a pivot cell, a kanban column or a calendar day shows the rows behind it; a bar of the report\'s own chart too. From the rows, a record opens as before.'),
        ('admin_panel_settings', 'Rights by role in every app', 'Each app\'s roles open only the screens, reports and actions they are given (Garage roles are new); a user allowed some branches or locations sees only theirs in every app list and report; delete is offered only to those allowed.'),
        ('visibility_off', 'Field access', 'Settings › Field access: hide a field, or show it read only, for chosen users or roles – on any screen of any app. A hidden field is not sent to them at all: not on the record, the list, the export or the API.'),
        ('pallet', 'Pallets and containers', 'Pallets, cartons and containers with their own number (SSCC-18 with your GS1 prefix, or LPN): received onto, moved, delivered and unpacked whole; scan the number to add what one holds; pallet labels.'),
        ('fact_check', 'Receipt route and quality check', 'Per warehouse: one, two (receive, put away) or three steps (receive, quality check, put away). Per item: a quality check on receipt with a sample and a checklist – held in the quality bin until passed; failed goods returned, to the damaged bin or scrapped.'),
        ('event_available', 'Available to promise', 'Projected stock by date from purchase, sales and production orders, drafts, transit and reservations: the lowest point, what can be promised now and when an item runs short.'),
        ('notification_important', 'Expiry warnings and slow stock', 'The storekeepers are told once of lots close to expiry; near-expiry, slow-moving and dead stock reports with value.'),
        ('storefront', 'Consignment at customers', 'Stock kept at a customer stays yours; the customer\'s usage (or count) is delivered from its consignment warehouse and invoiced.'),
        ('payments', 'Job costing in the books', 'Parts, technician time and sublet work sit in work in progress until the job is invoiced, then move to cost of sales; costs tagged to a job in Accounting (bills, journals, expenses) count on it.'),
        ('task_alt', 'The customer online', 'An approval link (the estimate with the inspection photos, approve line by line and sign), the customer portal, online booking, the payment link and signatures at check-in and delivery.'),
        ('engineering', 'The technician screen', 'A tablet page with the employee code and PIN: my jobs, the clock, the inspection, photos and extra work for the advisor.'),
        ('car_repair', 'More of the workshop', 'Advances, sublet orders and bills, insurance supplements with depreciation, warranty claims, comebacks, courtesy cars, tyre storage, recalls, cores and 15 new reports.'),
        ('account_tree', 'Every status moves by a button', 'Records whose status was only typed in the form now have their steps: CRM listings, Property legal cases, Inventory reservations, gift cards in Sales and POS, shipping notices, retained samples, Job Costing contracts and back-charges, POS reservations, repairs, event tickets and tax invoice requests, Maintenance assets and quotes, and 360° reviewers.'),
        ('history', 'In the history', 'Each step is offered only when it fits, to the right roles, asks for what it needs (a case number, the tax invoice number, a reason) and is written in the record\'s history.'),
        ('bolt', 'Documents in Workflows', 'Settings › Workflows can now automate the Documents app: a new document, correspondence, a signature request … can send messages, make tasks or start an approval.'),
        ('receipt_long', 'Invoices on their dates, rent earned month by month', 'Each rent instalment is a tax invoice of its due date, and the rent of your own units is earned month by month (rent-free days spread). Rent you collect for owners is the owner\'s money: it goes to "Amounts due to owners"; your fees are your income, with 5 % VAT.'),
        ('account_balance', 'Posted to Accounting by itself', 'With ZEO Accounting, Property invoices, receipts, refunds, owner payouts, commissions and vendor bills post themselves, each with its VAT box – the VAT 201 now has your rent, fees and sales.'),
        ('gavel', 'UAE rules', 'Ejari / Tawtheeq registrations, the Dubai rental index and the 90-day notice at renewal, eviction notices, DLD transfer fee, Oqood and title deed, construction-linked instalments, owners association service charges, legal cases and the tenant blacklist.'),
        ('holiday_village', 'Holiday homes, utilities and facilities', 'Short-stay bookings with the Tourism Dirham, DEWA / ADDC accounts cleared before the deposit is refunded, and residents\' facility bookings. Switch them on in Settings › Features.'),
        ('build', 'Fixed', 'The leasing fee only for units in the owner\'s agreement; the deposit applied to what the tenant owes at move-out; no settlement before the move-out date; no cheque banked before its date; leasing no longer blocked by the accounting set-up; tax invoices with the TRN and the VAT rate.'),
    ]},
    {'version': '1.105.3', 'date': '2026-11-29', 'title': 'Accounting with several branches – every report checked', 'items': [   # v1.105.3
        ('account_tree', 'Two or more branches in every report', 'Choose any branches in the top bar: the trial balance, profit and loss, balance sheet, ledgers, ageing, VAT, cash flow and your designed statements add up exactly those branches. Before, two or more branches showed the whole company.'),
        ('lock', 'Each user sees their branches', 'A user allowed some branches sees only their figures in every accounting report, and only their invoices, lines, payments, allocations, bank accounts and statements in every list. Reports of the whole company (tax returns, corporate tax, the books check) are shown when every branch is chosen.'),
        ('sync_alt', 'Inter-company by branch', 'An inter-company charge now has the branch that charges, so its income shows in that branch. Posted in both companies, reversed in both; the consolidation eliminates the inter-company accounts.'),
        ('fact_check', 'Corrections that work', 'A credit or debit note can be cancelled (its invoice opens again); an invoice whose receipt was reversed or cheque returned can be cancelled; a draft with its lines can be deleted; "Start from a template" in the report designer works; a bank account must be an asset account.'),
    ]},
    {'version': '1.105.2', 'date': '2026-11-29', 'title': 'Demo data on every screen, imports that show each line to fix, a million records', 'items': [   # v1.105.2
        ('table_view', 'Every import shows the line to fix', 'Each import tests the file first and lists every line with what to change, with Download the rows to fix (Excel). The older bulk uploads of HR (departments, designations, overtime, salary, attendance, opening balances, bank details) now show their lines the same way.'),
        ('speed', 'Tested with a million records', 'A company with 1,000,000 journal lines, stock moves and attendance days and 100,000 customers and items: every report and screen opened. Reports that took up to 10 minutes or stopped the server now take seconds – clearing accounts, data for payroll, cost to company, department cost, gratuity, sales KPIs, received not billed, deliveries, employee history.'),
        ('dataset', 'Demo data on every screen', 'The demo companies now have records on every screen of their apps – Accounting, Job Costing, POS, the Document Center, Learning, Performance, Shift planner, Workflows, Self-service and HR actions too – each made through the screen and taken through its steps: most all the way, some waiting, a few rejected.'),
        ('checklist', 'Only these apps', 'Create company › Do you want demo data? › Only these apps: tick the apps; the demo companies switch on those apps (and what they need) and get their demo data only.'),
        ('folder_zip', 'Help workbooks', 'Four Excel files for users: simple and heavy demo data to upload for every screen, a manual setup step by step, and the transactions of every screen to test by hand.'),
    ]},
    {'version': '1.105.1', 'date': '2026-11-28', 'title': 'Every app\'s files in Documents', 'items': [   # v1.105.1
        ('folder_copy', 'One place for every file', 'With Documents on, every app has its folder: Sales, Purchase, Accounting, Inventory, Manufacturing, Garage, Job Costing, POS, Maintenance, People … – inside, a folder for each kind of record and each record that has files (Sales › Quotations and orders › SO-00012). The files stay in their app and are never copied; each app\'s own rights decide who sees them.'),
        ('handshake', 'Everything about a customer or a supplier', "A business partner's folder now also shows the files of every app's documents of that partner – quotations and orders, invoices, supplier bills, leases, job cards …"),
        ('search', 'Found by search', 'Documents › Search finds these files by their name, and they open or download from there.'),
        ('web', 'Documents checked screen by screen', 'Every tab, window, action and field of Documents was opened and used. Checklists, Upload links, Templates and Signatures now have the same buttons, tables and windows as the rest of the app, and the windows (a document, a letter, signing) open below the top bar, so their close button is always in reach. Search › Field keeps the field you choose, and a quotation\'s folder is named by its quotation number.'),
    ]},
    {'version': '1.105.0', 'date': '2026-11-28', 'title': 'Documents – an app of its own', 'items': [   # v1.105.0
        ('folder_copy', 'Documents is an app', 'The Document Center is now the Documents app, with its own menu: folders, search, waiting for me, expiry and renewal, correspondence, checklists, upload links, templates, signatures, trash, overview, settings and retention. Open it from the app launcher.'),
        ('rocket_launch', 'Documents on its own', 'A company can use only Documents – no HR, Accounting or other app needed. New company › Document management only. It starts with an industry pack of document categories and its setup wizard.'),
        ('link', 'With the other apps', 'With HR, Projects, Property, Asset Management … active, their employees, projects, partners and assets get their folders, as before. Companies that had the Document Center keep it; an administrator can switch it off in Settings › Apps (the documents are kept).'),
        ('admin_panel_settings', 'Its roles', 'Documents – Administrator (categories, workflows, all folders) and Documents – Correspondence clerk, given in Settings › Users and rights.'),
    ]},
    {'version': '1.104.1', 'date': '2026-11-28', 'title': 'The whole system checked: every screen, field and action', 'items': [   # v1.104.1
        ('fact_check', 'Every screen and field checked', 'Every screen of the 17 apps was opened, every form filled and saved, and every action of every register pressed. What did not work is fixed below.'),
        ('rule', 'Table rows checked on saving', 'A table column that holds a chosen record (item, customer, co-buyer, salesperson …) takes one from its list, and a number column a number – a typed text is now a message on saving instead of an error later (quotation from an enquiry, sale contract print, purchase orders from a request, commission shares).'),
        ('calculate', 'Numbers in actions', 'Push prices to the stores (POS), firm a proposal, forecast, sequence, kanban cards and DRP (Manufacturing), import clearance (Purchase) and pro-forma amounts (Sales): a value that is not a number is a message.'),
        ('receipt', 'VAT return adjustments', 'Accounting › VAT returns: the adjustments are read by box; a value that is not a number is left out instead of stopping the return.'),
        ('science', 'Inspection plans', 'Manufacturing › Inspection plans open with any characteristics entered.'),
        ('schedule', 'Times on forms', 'A time can be typed as 9am, 9.30, 930 or 2:30 pm – POS menu times, happy hours and every other time field.'),
        ('public', 'Reports of another country', 'Statutory bonus and Minimum wage (India) opened in a company outside India say that they are for companies in India.'),
    ]},
    {'version': '1.104.0', 'date': '2026-11-27', 'title': 'One version: a simple start with a setup wizard per app, integrations, print templates and designs, proposals, pro-forma invoices', 'items': [   # v1.104.0
        ('tune', 'A simple start', 'A new company sees the basics of each app – a short menu and short forms – and switches the rest on in Settings › Apps › (app) › Features: one by one, by a preset (e.g. "B2B sales"), or all with Everything; Back to the standard turns them off again. A company that already works with an app keeps every screen it had. Bank connections is now a feature of Accounting.'),
        ('checklist', 'The wizard of the app you open', "Opening an app whose setup is not finished asks its own wizard – Accounting asks Accounting's, HR asks the HR setup guide (now under HR › Setup). The steps come one at a time: open the page that does the step, mark it done, or skip it where it can be skipped."),
        ('fact_check', 'Setup of the apps', 'Settings › Setup of the apps: every app in order with its progress and a Start the wizard button. A new company opens there after it is made.'),
        ('hub', 'Integrations', 'Settings › Integrations: connect Odoo, Zoho Books / Inventory, Business Central, Sage 300 or any software with a REST API. Choose which ZEO document goes where and from which state – an approved purchase order goes to Odoo – as a hand-off (the receipt, the bill and the payment are done there; ZEO reads back received, billed, paid) or as a copy. Customers, items and taxes are found or created there and remembered; an outbox shows what was sent, what waits and what failed (tried again by itself).'),
        ('api', 'API for other software', 'API v1 now reads the documents of every app (orders, invoices, stock, journals, production, job cards, shifts …), creates customers, suppliers, items, purchase requests and orders, quotations and work orders in ZEO, and takes the status of a document from the other system. Webhooks carry the whole document.'),
        ('apps', 'Activating apps', 'Activating an app offers the apps that complete it, basics only or every feature, and – for an app activated later – the work done before it (Accounting posts the POS shifts closed before it, from a date you choose). Deactivating says what stays open and waits until shifts are posted and documents are sent. A new company can start from a kind of business (trading, retail, restaurant, manufacturing, construction, property, garage, services, clinic, HR only).'),
        ('print', '8 print templates', 'Professional, Modern, Classic, Minimal, Spreadsheet, Elegant, Bilingual (English / Arabic) and Compact – for quotations, orders, invoices, vouchers and every other printed document. Choose the company template and colour in Masters › Settings, a template per customer / supplier, or any template with "Print as…".'),
        ('receipt_long', 'Print on every transaction screen', 'Journal vouchers, payment and receipt vouchers, deliveries, returns, stock documents, production orders, progress claims, estimates and about 70 other screens of Sales, Purchase, Accounting, Inventory, Manufacturing and Job Costing now have the PDF button and "Print as…".'),
        ('auto_awesome', 'Copy my current invoice', 'Settings › Print templates now has the quotations, sales orders, tax invoices and credit notes of Sales, the requests for quotation and purchase orders of Purchase, and the invoices, supplier bills, receipt and payment vouchers of Accounting. Upload a PDF or a photo of the invoice you print today: ZEO makes a design with its colours, header, logo side, title, columns in the same order and with the same names, bank details and closing note.'),
        ('chat', 'Tell ZEO what to change', 'Write what you want – "hide the discount column, make it green and put the bank details above the totals" – and see it in the preview; Undo goes back. With the company AI switched on for documents, any wording in English or Arabic.'),
        ('auto_stories', 'Proposal designs', 'Quotations and Job Costing estimates printed as proposals: cover, letter, about us, materials, the priced lines, programme, terms, clients and a closing page with acceptance. 60 ready designs – 5 for each of 12 industries – in Masters › Proposal designs: make a copy, change the texts and attach your pictures.'),
        ('request_quote', 'Pro-forma invoice', 'A numbered pro-forma (PI-…) of a quotation or order, between the quotation and the tax invoice – printed, sent, cancelled, and Convert to tax invoice when the customer pays or the order goes ahead. Sales › Fulfilment and billing › Pro-forma invoices.'),
        ('percent', 'The whole quotation, a percentage or an amount', 'Convert to invoice (and the pro-forma) bills the whole quotation (what is left), a percentage of it, or an amount that includes VAT or is before VAT.'),
        ('currency_exchange', 'Purchase in another currency', 'A receipt of a purchase order in EUR, GBP or USD values the stock in dirhams at the rate (before, EUR 50 was taken as AED 50); the exchange difference between the receipt and the bill is booked on the bill; a supplier return books the difference between the stock cost and the order price as a price variance; Inventory takes the daily rate of Accounting.'),
        ('receipt_long', 'Purchase: Net and VAT on bills made in Accounting', 'A supplier bill, debit note or retention bill made in Accounting from a purchase order now shows its Net (before VAT) and VAT, not 0.00. Bills already saved are corrected by the update.'),
        ('account_balance', 'Accounting: allocation on a payment without a partner', 'Allocating a document to a payment or receipt that has no customer or supplier (a transfer) now says to choose the partner first, instead of a server error.'),
        ('fact_check', 'Purchase, Sales, Inventory, Manufacturing, Job Costing checked', 'A new item made with FIFO or standard costing keeps it; impossible dates, formulas, store and catalogue addresses are messages instead of server errors; a new piece-rate month can be made; the job against the general ledger counts subcontract certificates; 47 more reports open the record of each line.'),
        ('receipt_long', 'UAE e-invoicing (Adept ASP Connector)', "Settings › Integrations › UAE e-invoicing – Adept ASP Connector: posted tax invoices and credit notes go to the connector, which checks them against the UAE rules and sends them through the company's accredited service provider; the e-invoice status and UUID come back on the invoice."),
        ('translate', 'Arabic on every screen', 'Every screen was opened in English and Arabic on the demo companies: the reports of Accounting and Inventory, their month headings, the workforce assistant, the feature switches and the new screens are in Arabic.'),
    ]},
    {'version': '1.101.2', 'date': '2026-11-27', 'title': 'Spare parts from Inventory, the AI agent on every screen, track and trace, bank connections', 'items': [   # v1.101.2
        ('inventory_2', 'Spare parts and materials from Inventory', 'Asset Management and Maintenance take their spare parts and materials from Inventory when it is on: choose the store in their Settings. Use parts on a work order is an Inventory consumption at the stock cost, Return parts / Return to the store an Inventory return at the cost it was issued at; the part shows the Inventory stock. Receipts, transfers and counts of such parts are done in Inventory. Parts without an item keep their own stock as before.'),
        ('percent', 'VAT codes with the ERP apps', "Switching on Accounting, Sales, Purchase, Inventory, POS, Garage, Manufacturing or Job Costing loads the country's tax codes, units and payment terms (before, only a CRM industry pack did – a company without CRM sold its items without VAT). For a company set up before: python manage.py seed_masters --apply."),
        ('account_balance', 'Accounting by country', "The country of the VAT returns and e-invoices follows the VAT pack installed (Saudi Arabia, Bahrain, Oman, India); the India pack has the GST 2.0 rates (5, 18 and 40 %)."),
        ('point_of_sale', 'POS', 'A receipt returned in parts refunds exactly what was paid (no 0.01 rounding); a shift is posted even when Accounting was switched on after POS (the clearing accounts are made then); the POS set-up check warns when items without a VAT code sell without VAT.'),
        ('smart_toy', 'AI agent on every screen', 'Ask ZEO\'s agent now works on the screens of every app (CRM, Property, Maintenance, Asset Management, Inventory, Purchase, Manufacturing, POS, Garage, Job Costing …): "open a work order for …", "assign WO-00012 to Ravi", "change it to urgent" – a draft card first, made by the screen\'s own API on Confirm, with your own rights on that screen.'),
        ('account_tree', 'Lots, serials and variants', 'Lot genealogy through production (made from / used in) on every lot and serial number; the serial-numbered components of a one-unit order fitted in the serial made; Manufacturing issues serial-numbered components (named, or the oldest in stock); price extras on attribute values (XL + 5.00) and "Set the variant prices"; the supplier warranty of an item dates every serial received.'),
        ('verified', 'Pharma track and trace', 'Inventory › Settings › track and trace (UAE Tatmeen, Saudi SFDA) and the GLNs: every serial number or batch of a tracked item received, delivered, sold, used, returned or scrapped is an event of the regulator\'s kind with GTIN, serial, batch and expiry – to export and mark sent; sending to the regulator is switched on after the company\'s registration.'),
        ('sync_alt', 'Bank connections', "Accounting › Bank connections: host-to-host with your bank over SFTP – the supplier payment run's bank file sent to the bank, statements and payment status files fetched every hour; the key kept encrypted and the bank's host key checked. Open Finance only through a provider licensed by the Central Bank (off until contracted)."),
    ]},
    {'version': '1.101.1', 'date': '2026-12-05', 'title': 'Inventory: delete or edit a posted transaction', 'items': [   # v1.101.1
        ('delete_sweep', 'Delete the posting · Edit (back to draft)', 'The Inventory manager can delete the posting of a stock document, or reopen it to edit, on any date and in both the perpetual and the periodic method – with the reason – once every later transaction of its items in its warehouse is deleted (the message lists them). Stock, value and the journal waiting in the Accounting outbox are as before the posting; the document keeps its number (cancelled, or a draft again). Made in Inventory only, its journal not in Accounting yet (perpetual), its closing journal not posted (periodic) – otherwise reverse it.'),
    ]},
    {'version': '1.101.0', 'date': '2026-12-04', 'title': 'Job Costing and ZEO POS from the other team (their 1.100.0 and 1.99.0) on 1.97.0', 'items': [   # v1.101.0
        ('request_quote', 'Job Costing', "Estimates, jobs, budgets and the job cost ledger; site requests, progress claims and retention, revenue by % of completion, job cash flow and loaded labour; variations, subcontracts, certificates, forecast and earned value, guarantees, site tickets; crews and daily site sheets, overtime and idle time, camp and transport, unit costing; retainers, pass-through charges, accruals, funding, manpower plan; the full dashboard and its reports; VAT on retention, every country's tax codes, India GST and TDS."),
        ('point_of_sale', 'ZEO POS', 'The point of sale for retail, restaurants and service counters: stores and registers, offline registers with the store hub, shifts with X and Z reports, promotions and loyalty; printing without a cable and barcode labels; customer and pole displays, warranties and repairs, tickets, Scan & Go and drive-through.'),
        ('merge', 'One version', 'Both apps join 1.97.0 (Manufacturing complete): the Inventory, Purchase, Projects and Accounting changes of Job Costing next to the 1.94 – 1.97 changes; India GST by a second tax account (Job Costing) next to the GST of 1.96.0.'),
    ]},
    {'version': '1.97.0', 'date': '2026-12-03', 'title': 'Manufacturing complete: shop floor screen, quality control points, split / merge / backorders, lots made, work centre calendar and resource planning', 'items': [   # v1.97.0
        ('touch_app', 'Shop floor screen', 'Operators sign in with a PIN on a tablet, see the work of their work centre, start, pause and finish the operations with a clock, and do the steps of each operation: read the instructions, check, measure within limits, take a photo, note, register a component lot. A failed check raises a quality alert; the operation is finished only when its steps are done.'),
        ('verified', 'Quality control points and alerts', 'Inspections start on their own at the purchase receipt, for each operation and for the output – every time, every n-th, at random or every n days; a blocking check stops the operation or the closing until it has passed. Quality alerts go to a quality team and move stage by stage to closed with the root cause and the actions.'),
        ('call_split', 'Split, merge and backorders', 'Split an order not started into several, merge orders of the same item into one, finish an order with what was made and a backorder for the rest (what was issued for the rest moves with it).'),
        ('qr_code_2', 'Lot and serial numbers made', 'The lot of the output by the order number, by the item code and date, or entered – with its expiry; serial numbers one per unit.'),
        ('event_busy', 'Work centre calendar, capacity per item, OEE target, MTBF / MTTR', 'Time off of the work centres and the public holidays of HR left out of the schedule and the capacity; how many units of an item a work centre does per cycle with its set-up and clean-up; the OEE target; machine reliability from the breakdowns.'),
        ('local_shipping', 'Subcontracting: components to the subcontractor', 'Send the components to the subcontractor (a transfer to its location), or buy them delivered straight to it, then use them there.'),
        ('view_timeline', 'Resource planning', 'People and equipment planned in roles on a Gantt by employee, role or project: shifts from sales orders of services, project needs and production operations; open shifts assigned automatically by role, leave, other shifts and the weekly hours; publish; planned against attendance and timesheets.'),
        ('summarize', 'New reports', 'Component allocation, machine reliability, work centre calendar, quality alerts, shop floor steps, planned against attendance, planning by role.'),
    ]},
    {'version': '1.96.1', 'date': '2026-12-01', 'title': 'Fixes from the Accounting, Sales, Purchase and Inventory test round (1.93.1) on 1.96.0', 'items': [   # v1.96.1
        ('warehouse', 'Inventory set-up can be finished', 'A new company can save its first warehouse during the Inventory set-up (the set-up gate refused it).'),
        ('local_shipping', 'Partial receipt', 'Receiving some lines of a purchase order no longer receives the other lines in full.'),
        ('straighten', 'Units on order lines', 'The Unit picker of sales and purchase lines lists the units of measure; "Optional" shows once on the sales line.'),
        ('link', 'Pickers of linked records', 'A picker that points to another register (parent account, cheque book, loan facility …) lists its records.'),
        ('account_balance', 'Accounting', 'Posting rights search works; the suggested chart of accounts follows the company\'s country (UAE by industry, Saudi Arabia, Bahrain, Oman).'),
    ]},
    {'version': '1.96.0', 'date': '2026-11-30', 'title': 'Manufacturing gaps closed, the GCC and India tax package, and the international options for warehouse, sales, purchase and manufacturing', 'items': [   # v1.96.0
        ('precision_manufacturing', 'Manufacturing: variances, subcontracting, rework, scrap', 'The production variance split into price, usage, mix, labour, overhead, subcontract, scrap and yield on their own accounts; subcontracted operations with their purchase orders; rework and disassembly orders; scrap with its reason and decision; running hours and energy; secret formulas.'),
        ('route', 'Manufacturing: steps, routing, quality, yield, planning, packs', 'Picking to the line and put-away in two steps; queue and move times, crews, overlapping and parallel steps; one bill for every variant; inspection plans, non-conformances with CAPA (serious ones in HSE), retained samples; yield holds and SPC; statistical forecast, scheduling with materials, what-if plans; nine industry packs.'),
        ('receipt_long', 'Saudi Arabia: VAT return, zakat, ZATCA phase 2', 'The ZATCA VAT return boxes; the zakat base and the zakat of the year; e-invoices stamped at posting (counter, hash chain, ECDSA signature, QR code) and cleared or reported through FATOORA once the unit is onboarded.'),
        ('flag', 'Bahrain, Oman and the minimum top-up tax', 'The NBR and Oman Tax Authority VAT returns from the books; the 15 % domestic minimum top-up tax of large groups (Pillar Two) and the corporate tax of the other GCC countries.'),
        ('currency_rupee', 'India: GST, returns, e-invoice, TDS', 'CGST and SGST within the state, IGST between states by the place of supply; GSTR-1 and GSTR-3B; the e-invoice JSON for the IRP with its IRN; TDS on bills under section 393 of the Income-tax Act 2025 and TCS on invoices.'),
        ('warehouse', 'Warehouse: waves, cross-docking, RFID, forecasting', 'Several deliveries picked in one walk (batch, zone or wave); received items straight to waiting deliveries; RFID tags (SGTIN-96) read by readers; reorder points from the demand forecast.'),
        ('sell', 'Sales: configure-price-quote, loyalty, gift cards, Amazon', 'Configured items with options, price adders and rules (and their bill of materials); loyalty points and gift cards; Amazon and other marketplace orders.'),
        ('local_shipping', 'Purchase: punch-out, vendor-managed stock, EDI', "Shop in the supplier's web catalogue; the supplier keeps our stock between min and max in the portal; orders, acknowledgements, ship notices and invoices by X12 or EDIFACT."),
        ('factory', 'Manufacturing: APS, DDMRP, kanban, MES, PLM, batch records, RoHS, ABC', 'Sequences that cut changeovers; demand-driven buffers; kanban loops; supply plans between plants; machine data and OEE; item revisions; engineer-to-order jobs; electronic batch records with Part 11 signatures; RoHS and REACH checks; activity-based costing.'),
    ]},
    {'version': '1.95.0', 'date': '2026-11-29', 'title': 'Sales, Purchase and Inventory: customer and supplier portals, supplier bills read by AI, offline scanning, online stores, special orders, shared commission, print layouts, e-mail templates, purchase types', 'items': [   # v1.95.0
        ('inventory_2', 'Special orders', "A sales order line can be bought for the customer: the purchase order is made from the sales order, the goods come into our warehouse and are reserved to the customer's order, then delivered as usual."),
        ('groups', 'Commission shared by up to 5 salespeople', 'An order can be shared with up to 4 more salespeople, each with their %; the salesperson keeps the rest and every invoice pays each one their part.'),
        ('print', 'Print layouts per customer and supplier', 'Each customer and supplier can have its own print layout – standard, compact or formal / government (English and Arabic, amount in words) – and language; "Print as…" chooses another one. The branch shows on the letterhead.'),
        ('mail', 'E-mail templates', 'Quotations, orders, invoices, credit notes, RFQs and purchase orders are e-mailed with a template of their own – subject and text with placeholders, English or Arabic – and the document attached.'),
        ('storefront', 'Customer and supplier portals', 'Customers see their orders, invoices, statement and agreed prices and accept quotations; suppliers confirm purchase orders with their delivery date, send shipping notices and invoices with the PDF. Partner › Portal login sends the login.'),
        ('document_scanner', 'Supplier bills read by AI', 'Document capture reads a supplier invoice and enters it as the bill of its purchase order: the order found from the PO number on it, the three-way match, the same invoice twice refused.'),
        ('qr_code_scanner', 'Scanning on the phone, also offline', 'The mobile app scans receipts, picking, counts and transfers into stock documents; scans made without the internet are sent when the phone is online, each one once.'),
        ('shopping_cart', 'Online stores', "WooCommerce and Shopify orders come in as sales orders; ZEO's stock and prices go out to the store."),
        ('assignment', 'Purchase types and their templates', 'Types of purchase order with their number prefix, warehouse, buyer, payment term, Incoterm, delivery, warranty, penalty and inspection terms and preset lines; each change keeps the version before.'),
    ]},
    {'version': '1.94.0', 'date': '2026-11-28', 'title': 'India GST 2.0, bank statements from Excel and PDF, supplier bank files, escrow, company cards, late fees, non-controlling interest', 'items': [   # v1.94.0
        ('receipt', 'India GST 2.0', 'The India tax list is GST 18 %, 5 %, 40 % (luxury and sin goods) and 0 % from 22 September 2025. The old 12 % and 28 % codes stay for earlier documents but are no longer offered.'),
        ('upload_file', 'Bank statements from Excel and PDF', "Import the bank's Excel file as it is, or a PDF statement: the lines, the opening and the closing balance are read and checked like a CSV, MT940 or CAMT.053 file."),
        ('account_balance', 'Supplier payment files', "A supplier payment run makes the bulk payment file in the paying bank's layout (Payroll › File layouts), remembered for each bank account; the bank's status file is read back and rejected payments are shown with the reason."),
        ('apartment', 'Escrow and trust accounts', 'An escrow or trust account names its ZEO Property project. Money leaves it only by a release against a milestone certificate, approved by another finance manager. The escrow statement compares it with what buyers paid.'),
        ('credit_card', 'Company cards', 'Each company credit card has a holder; Reports › Company card spending shows the spending by month, account and person.'),
        ('schedule', 'Late fees', 'A late fee or interest per month on overdue customer invoices after a grace period, charged on a late-fee invoice and never twice for the same days. Reports › Late fees due.'),
        ('lan', 'Non-controlling interest', "Consolidation: a company owned less than 100 % gives the outside shareholders' share of its equity and profit to the non-controlling interest."),
    ]},
    {'version': '1.93.0', 'date': '2026-11-27', 'title': 'Projects across Sales, Purchase, Manufacturing and Inventory; people on the shop floor; Garage invoices as ZEO tax invoices', 'items': [   # v1.93.0
        ('account_tree', 'Projects linked to Sales', 'A confirmed sales order makes its project: the contract value, the cost budget and the milestones come from the order. Purchase orders, production orders and stock documents made for it carry the project, and their journals carry the "Projects" dimension in Accounting. Settings › Features › Projects in each app.'),
        ('savings', 'The project cost budget', "A purchase order for a project is checked against the project's cost budget – warn (noted on the order) or block (refused), in Purchase › Settings."),
        ('query_stats', 'Project profitability', 'One report per project: contract value, invoiced, materials, services bought, production in progress, labour, expenses, margin, committed purchases and the budget left.'),
        ('engineering', 'People on the shop floor', "Capacity less the qualified operators' leave, holidays and weekends; clock on and off the operations; the labour rate from payroll and the under / over absorption; piece rate and incentives sent to Payroll › Monthly inputs after the production manager approves."),
        ('car_repair', 'Garage', 'A job is invoiced as a ZEO tax invoice when Sales invoices are made in ZEO (also the fleet invoice of the month); the balance at delivery counts what was recorded as paid; credit control warns or stops the advisor – the workshop manager can invoice anyway, a blocked customer never.'),
        ('sync_alt', 'Odoo and Zoho Books', 'A Purchase debit note goes as a vendor refund (Odoo) or vendor credit (Zoho Books); Sales and Purchase documents are always posted there.'),
    ]},
    {'version': '1.92.1', 'date': '2026-11-26', 'title': 'Bank statements match the same amount up to 2 days apart again; moving from the other version', 'items': [   # v1.92.1
        ('account_balance', 'Bank statements', '"Suggest and match" matches by itself every suggestion of 70 % or more – the same amount up to 2 days apart, or with the reference – as before 1.91.0; enter a higher % to match only the surer ones.'),
        ('sync', 'Moving from the other version', "A server that ran the other team's 1.81 – 1.83.4.2 updates moves onto ZEO Books with one command (adopt_zeo_migrations) before the usual update – nothing is lost."),
    ]},
    {'version': '1.92.0', 'date': '2026-11-26', 'title': 'Record payment on ZEO tax invoices and bills, ship to on deliveries, commission rules', 'items': [   # v1.92.0
        ('receipt_long', 'ZEO tax invoices and bills: Record payment and Send again', 'A tax invoice printed by ZEO (no Accounting) and a supplier bill entered outside ZEO Accounting now take their payments – part or all – and show when they were fully paid. A tax invoice for Odoo / Zoho Books that did not reach it can be sent again at once.'),
        ('local_shipping', 'Ship to on every delivery', 'Each delivery keeps the address it went to, as on the order when it was delivered.'),
        ('payments', 'Commission rules', 'On a commission plan: the rate of the achievement tier reached on all the month\'s sales, an accelerator above the target, a cap a month, less commission for discounts above a %, and taken back when an invoice is not paid after a number of days. An order can be shared with another salesperson for that order only. With "accrue" on, an approved statement is accrued in ZEO Accounting.'),
    ]},
    {'version': '1.91.0', 'date': '2026-11-25', 'title': 'Accounting, Sales, Purchase and Manufacturing: the full ERP scope', 'items': [   # v1.91.0 (the other team's 1.83.1 – 1.83.4.2, merged)
        ('account_balance', 'Accounting', 'Journals with approval, allocations, templates and schedules, period 13 and the month-end checklist; budget versions and control; fixed assets in the books; inter-company and consolidation; opening balances, leases, expected credit loss, parallel IFRS / local books and the statements pack; banks, cash, treasury and loans; the cash position and forecast; currencies with the partner\'s own currency.'),
        ('sell', 'Sales: prices, fulfilment and billing', 'Order types and templates, blanket orders and call-offs, price agreements with rebates, customer item codes, optional lines and the hold list; deliveries picked, packed (SSCC) and shipped in one, two or three steps with the carrier and proof of delivery, reservations and consignment stock; milestones, retention, recurring invoices, cash discounts, pro-formas and dunning letters; warranties on serial numbers, drop ship through Purchase and the Sales KPIs.'),
        ('shopping_cart', 'Purchase', 'Supplier evaluation, purchase agreements and approvals; receiving in one, two or three steps and from the shipping notice; import shipments with the landed cost; bills with retention, holds and the price variance; payment runs.'),
        ('precision_manufacturing', 'Manufacturing', 'Phantom bills, yield, co-products and substitutes; machines, operators, tools and engineering changes; MRP with forecasts and the master schedule, capacity, the finite schedule and capable to promise.'),
        ('info', 'Kept as in 1.89.0', 'One commission system – the plans, targets and statements of 1.89.0; one credit approval (blanket orders are left out of the exposure); milestone, recurring and retention invoices also without ZEO Accounting and to the Bill to customer.'),
    ]},
    {'version': '1.90.0', 'date': '2026-11-24', 'title': 'The AI agent: accounting and sales work by prompt – you check and confirm', 'items': [   # v1.90.0 (#220 stages 1–2, the other team's 1.81.0 / 1.81.1)
        ('smart_toy', 'Book, post, pay and receive by prompt', 'In the Ask ZEO panel on any screen type "Book 450 AED stationery, paid by petty cash", "Post a journal moving 2,000 from rent to prepaid", "Pay supplier X 7,500 from the bank" or "Receipt from customer Y 1,050" – or attach a supplier bill and say "Record this bill". The agent prepares it as a draft with the account and VAT; nothing is booked until you press Confirm, and Undo reverses it.'),
        ('request_quote', 'Quote to invoice by prompt', 'Type "Create a quote for Al Noor Trading: 2 x Item A at 250, 3 x Item B at 120, 5% discount", then on the order "Confirm this quote", "Make the delivery" and "Invoice it" – or attach a customer PO and say "Make a quote from this PO". Each step is a card you confirm; the Sales screen\'s numbering, prices, VAT, credit check and approvals apply.'),
        ('picture_as_pdf', 'PDF and e-mail', '"Download the PDF invoice" gives the invoice\'s own PDF. "Send it to the customer" shows the e-mail – to, from, subject, text and the PDF – and sends it from the company\'s e-mail only when you press Confirm.'),
        ('admin_panel_settings', 'Who may use the agent', 'Settings › Ask ZEO › AI agent: use the agent, create drafts, confirm, money (with a limit – 5,000 AED by default), send, download and from uploads, per user or role. Company administrators have it by default. Money above a user\'s limit waits for approval.'),
        ('history', 'Everything in the log', 'Every prompt, tool, draft, confirmation, approval, rejection and undo is kept with the user, time and screen. The agent uses only the company\'s own AI; without it, Ask ZEO keeps answering without AI.'),
        ('build', 'Fix', 'An invoice made from a sales order carries its VAT when the company\'s VAT codes are SR-S / SR-P (Sales sends the treatment SR / ZR / EX).'),
    ]},
    {'version': '1.89.0', 'date': '2026-11-23', 'title': 'Sales: payment terms, commission, credit approval, Bill to / Ship to, invoices without ZEO Accounting', 'items': [   # v1.89.0 (#191: #192, #196–#199)
        ('event_repeat', 'Payment terms that work', 'The due date follows the whole term: end of month + days, advance, post-dated cheques, split terms (30 % advance, 40 % on delivery, 30 % after 60 days) with one line per instalment in the ageing and the statement; an early-payment discount (2 % in 10 days) on the receipt; a supplier term per partner; Bills due for the payment run.'),
        ('workspace_premium', 'Salespeople, agents and commission', 'Commission plans per item, category, salesperson or team – % of sales or margin, slabs, an amount per unit, a 60 / 40 share and the team leader share; targets with a bonus; monthly statements paid by payroll (sales_commission_amount) or a supplier bill for an agent. Fix: a return now takes the commission back.'),
        ('credit_score', 'Credit approval', 'Over the credit limit or beyond the credit days + grace days: warn, hold, or ask for credit approval (the sales manager, or the credit controller far over the limit) – checked at the confirmation, the delivery and the invoice; temporary limits, credit limit requests, auto credit hold when overdue; credit exposure reports. A payment term longer than the customer\'s needs the sales manager.'),
        ('local_shipping', 'Sold to, Bill to and Ship to', 'Saved invoice, delivery and site addresses with contact and TRN; Ship to on every order (the ship-to emirate is the place of supply); with the feature on, another company can be billed; invoices keep the address they were issued with and print Bill to and Ship to side by side. Purchase: Bill from / pay to and drop-ship sites.'),
        ('swap_horiz', 'Invoices without ZEO Accounting', 'Sales › Settings › Invoices are made in: ZEO Accounting, the connected Odoo / Zoho Books (it gives the number) or ZEO Sales with the journal export; the same for supplier bills in Purchase.'),
    ]},
    {'version': '1.88.0', 'date': '2026-11-23', 'title': 'No approvals by default', 'items': [   # v1.88.0 (#203)
        ('do_not_disturb_on', 'No approval until you set it up', 'A new company starts with "No approval" for every request type: leave, late in / early out, loans, advances, air tickets, general and document requests, resignations, assets – and every type or branch added later. A request without a chain is approved as made, never refused.'),
        ('alt_route', 'Choose who approves each request type', 'Setup guide › Approvals: Keep as it is, No approval or Reporting manager per request type; "Show what changes" first – nothing changes until you apply it. Levels are added in the approval screen of the type.'),
        ('rule', 'Existing companies', 'Nothing changes by itself. The setup guide lists the request types that are refused or sent to the reporting manager for want of a chain, with "Make these No approval".'),
        ('toggle_off', 'Approval switches of the other apps', 'A new company starts with them off: CRM enquiries, asset audits, benefit enrolments, project tickets not covered by an AMC, development requests, HSE contractors, the expense policy – and new switches for purchase requests and material requisitions (off = approved when submitted).'),
    ]},
    {'version': '1.87.0', 'date': '2026-11-23', 'title': 'Leave setup in three screens and leave grants by occasion', 'items': [   # v1.87.0 (#201, #202)
        ('category', 'Three leave setup screens', 'Leave types (one page per type, its category picked or added there), Leave policies (every rule on the policy line, the company leave rules in a tab) and Leave conflicts & blackouts – the old addresses open the new screens.'),
        ('rule', 'Each setting in one place', '"Below zero", the document, the minimum service and the pay slabs are kept on the policy line only; "Move them" on Leave types moves the old settings once and lists what to check. One default policy on every save; employees without a policy are listed.'),
        ('cake', 'Leave grants by occasion', 'Birthday, wedding, work anniversary, a month or quarter without absence or late days, a company or national event, or any employee date: the days are given by themselves, once a year, to whom you choose, credited at once or after HR approves.'),
        ('payments', 'Paid or unpaid grant days', 'Each occasion and each grant (also "Add days" on the leave balance) is paid or unpaid – by default as the leave type; payroll pays or deducts the days taken from it. Days not used in time lapse.'),
    ]},
    {'version': '1.86.1', 'date': '2026-11-23', 'title': 'Fixes from the HRMS manual test', 'items': [   # v1.86.1 (HRMS manual bug report BUG-001 … BUG-011)
        ('bug_report', 'Lists up to date at once', 'A new reporting manager, a new salary assignment and overtime entered for an earlier day show at once – no page reload.'),
        ('edit', 'Salary assignments', 'Each employee row of Employee salary has Edit: every assignment, active or not, can be opened and corrected.'),
        ('verified_user', 'Approvers and approval screens', 'Approver lists show the company\'s own people only; reporting managers and named approvers see Late in / early out and Document approvals from the start.'),
        ('event_busy', 'Clearer leave message', 'An employee asking for leave on past dates is told the dates are in the past and that HR records leave already taken.'),
        ('lock', 'Sign-in code only when something is new', 'The e-mail sign-in code is asked only on a new device or browser, a new network (IP address) or a new country – a sign-in from a known place goes straight in, as in Zoho.'),
    ]},
    {'version': '1.86.0', 'date': '2026-11-23', 'title': 'Document rows on every transaction screen', 'items': [   # v1.86.0 (#222)
        ('segment', 'Sections, notes and text blocks', 'Quotations, orders, purchase orders, invoices and bills take section rows with their subtotal, notes and text blocks from a library of standard texts; drag a row to its place.'),
        ('rule', 'Optional rows and hidden prices', 'An optional row is offered but not in the total until the customer accepts it; a section can be printed without the prices of its rows.'),
        ('percent', 'Margin, unit and fast entry', 'Managers see cost and margin on each row with a minimum-margin warning; each row has its unit (boxes, cartons …) and Inventory counts it in pieces; rows are pasted from Excel or copied from another document.'),
        ('print', 'Printed documents', 'The PDF of a quotation, sales order, purchase order, tax invoice, credit note and receipt voucher prints the sections with their subtotals, the notes, the text blocks and the optional rows apart.'),
    ]},
    {'version': '1.85.0', 'date': '2026-11-23', 'title': 'Garage: the workshop app from booking to delivery', 'items': [   # v1.85.0 Garage (the other team's 1.83.0 Garage patch)
        ('car_repair', 'Job card', 'Garage › Workshop › Job cards: check-in with checklist, fuel, odometer and belongings; a stage tracker from check-in to delivery; inspection, estimate, approval, work, parts, quality check, invoice and delivery.'),
        ('fact_check', 'Digital inspection', 'Multi-point inspection green / amber / red with tyre tread; red and amber findings become proposed lines on the estimate.'),
        ('lightbulb', 'Suggested work', 'Fault codes (DTC), customer concern words and the next service due suggest labour and parts – Add suggested work puts them on the job.'),
        ('task_alt', 'Customer approval', 'The estimate goes to the customer on WhatsApp; approved and declined lines are kept; fleet contracts need no approval up to a limit.'),
        ('timer', 'Technician clock', 'Technicians are HR employees: clock on and off, sold against clocked hours (efficiency), labour cost and incentive.'),
        ('inventory_2', 'Parts and purchase', 'Parts are issued from Inventory and returned; parts not in stock become a Purchase request and the job waits for parts.'),
        ('shield', 'Insurance jobs', 'Claim, surveyor, approved amount and customer excess: one invoice to the insurer, one to the customer, in Accounting.'),
        ('local_shipping', 'Fleet contracts', 'A fleet labour rate and parts discount, and one invoice a month for all the fleet\'s jobs.'),
        ('notifications', 'Reminders and feedback', 'Next service by date and km, WhatsApp reminders, booking from a reminder, feedback and review link after delivery; 9 Garage reports in the report centre.'),
    ]},
    {'version': '1.84.1', 'date': '2026-11-23', 'title': 'ZEO Developer: script messages in Arabic, the demo workbook', 'items': [   # v1.84.1 (#218 update)
        ('translate', 'Script messages in Arabic', "The messages of a script run and of Check – errors, limits, refused names – are shown in the reader's language; the run log keeps the English text."),
        ('dataset', 'The demo workbook loads again', 'The sales commission uses its payroll category, and the approval hierarchy is switched on so the line managers approve the demo leave.'),
    ]},
    {'version': '1.84.0', 'date': '2026-11-23', 'title': 'Inventory: inter-company transfers, group stock and the archive of old movements', 'items': [   # v1.84.0 (#142)
        ('domain', 'Group companies', 'Inventory › Setup › Group companies: the customer / supplier that is another ZEO company of the group, its mark-up on cost and the warehouse its goods come into. Set it up in both companies; it works once they point at each other.'),
        ('swap_horiz', 'Inter-company sales', 'A delivery to a group company is an inter-company sale at cost + mark-up (or the transfer price typed on the line): inter-company receivable and sales, cost of sales on its own account. The group company gets the goods receipt as a draft at that price; once it posts it, the delivery shows "Received".'),
        ('inventory', 'Group stock (consolidated)', 'Reports › Group stock: quantity and value in every company of the group, the unrealised inter-company profit on stock still held and the consolidated value at group cost. Reports › Inter-company transfers lists the group cost, transfer price and profit of each transfer.'),
        ('archive', 'Archive of old movements', 'Inventory › Costing › Archive: after a stock period is closed, its movements go to the archive and each item keeps a balance brought forward with its quantity, value and age. Valuation, ageing, the stock ledger and the clearing accounts from that day on are checked to be exactly as before; Reports › Archived movements shows the old movements.'),
    ]},
    {'version': '1.83.1', 'date': '2026-11-23', 'title': 'Accounting: dimensions, reporting hierarchies, group and local charts', 'items': [   # v1.83.1 (#149, #148, #146)
        ('category', 'Dimensions on every ledger line', 'Accounting › Setup › Dimensions: up to six – branch, department, cost centre, project, employee (filled from ZEO by themselves) or your own lists – with levels (Branch → Region, Department → Division). Per account a dimension is required, optional or blocked, with a default; cross-validation rules check the combinations when a line is posted. Switch it on in Accounting › Setup › Features.'),
        ('account_tree', 'Reporting hierarchies', 'Accounting › Setup › Reporting hierarchies: several trees over the same accounts – IFRS, management, Arabic, VAT, corporate tax, group – with any number of levels. "Check the mapping" lists the accounts in no line; "Start from the account groups" makes a first tree.'),
        ('bar_chart', 'Reports by hierarchy and by dimension', 'Reports › Report by hierarchy (any level, columns by branch, region, department, division …) and Profit and loss by dimension. Every line is the sum of its accounts; the trial balance still closes to zero.'),
        ('tag', 'Account display and charts', 'The general ledger can show the account with its dimensions (6100-DXB-SAL). Each account can carry its group chart and local chart account, and "Automatic only" accounts are posted only from their own app. The payroll journal now keeps the branch of each line.'),
    ]},
    {'version': '1.82.0', 'date': '2026-11-23', 'title': 'Sales: combine documents, partial delivery and invoice on a line table', 'items': [   # v1.82.0 (#186–#190)
        ('merge', 'Merge quotations', 'Quotations › select quotations of one customer › Action › Merge into one order: one new quotation with all their lines (each line keeps its quotation); the originals show "merged" with the link. Switched on in Sales › Setup.'),
        ('local_shipping', 'Deliver together', 'Select confirmed orders of one customer and one warehouse › Deliver together: one delivery note, each line still counted on its own order. Mixing customers or warehouses is refused with the reason.'),
        ('receipt_long', 'One invoice for many', 'Select orders – or deliveries – of one customer › One invoice: one Accounting invoice with the order number on each line; each order shows as invoiced.'),
        ('table_rows', 'Partial delivery and invoice', 'Deliver and Invoice show a table per line – ordered, done, remaining and the quantity now. Over-delivery and over-invoicing are refused with the reason.'),
    ]},
    {'version': '1.80.7', 'date': '2026-11-23', 'title': 'Ask ZEO answers Accounting, Sales, Purchase, Inventory, Manufacturing and People without AI', 'items': [   # v1.80.7 (#219, the other team's 1.80.4)
        ('account_balance', 'Accounting, Sales, Purchase, Inventory, Manufacturing', 'Ask "Trial balance", "Bank balance", "VAT payable this quarter", "Sales this month by customer", "Open purchase orders to receive", "Stock value by warehouse" or "Production this month" – Ask ZEO answers from the reports, with your rights and branches, without AI. "Is accounting ready?" (and sales, purchase, inventory, manufacturing) lists what is still to set up.'),
        ('groups', 'People', 'Open grievances, pending HR letters, warnings issued this year and who is on notice – and how to give an employee a warning.'),
        ('lock', 'Roles of the accounting apps', 'The Accounting, Sales, Purchase and Manufacturing roles now carry their rights: a user given one of these roles can use the app and its reports (before, only administrators could).'),
    ]},
    {'version': '1.80.6', 'date': '2026-11-23', 'title': 'ZEO Developer full check', 'items': [   # v1.80.6 (#218)
        ('code', 'ZEO Developer reaches every app', "Scripts read and write Accounting, Sales, Purchase and Manufacturing too (15 apps). Accounting, Sales and Purchase records made by a script wait for an administrator's approval; periods, period locks and posting rights are never changed by a script."),
        ('verified_user', 'Safer scripts', 'A script never sees the logins or the list of companies of other companies on the server, and the setup guide and the setup of each app apply to scripts as on the screen.'),
        ('build', 'Fixes found by the full check', 'Records with an empty file (payslips, leave requests) are read without an error; daily and monthly scripts run at the company\'s hour; e["code"] works for employees; the import preview tells "same" from "changed"; Ask ZEO reads "with a reminder 2 days before …", writes scripts on a CRM lead, and undoes all of a change or nothing.'),
    ]},
    {'version': '1.80.5', 'date': '2026-11-22', 'title': 'Your own employee record and a tidy top bar', 'items': [   # v1.80.5 (#213, top bar)
        ('badge', 'Your employee record', 'Setup guide › step 11: create your own employee record or pick your row after the upload – it is linked to your user, no second login. Needed to apply for leave, approve as a manager and see your payslips; go-live waits for it.'),
        ('link', 'Same e-mail, same user', 'An employee added with the e-mail of a user of this company is linked to that user instead of getting a second login.'),
        ('view_week', 'Top bar on one line', 'The company and app names stay on one line (full name on hover); on narrower screens the user name and the Logout word give way to their icons – nothing is cut off.'),
    ]},
    {'version': '1.80.4', 'date': '2026-11-22', 'title': 'Change wizard for leave policies and salary templates', 'items': [   # v1.80.4 (#210)
        ('event_note', 'Leave policy changes', 'Leave policies and Leave setup: changing the days a year (or adding / removing a leave type) of a policy that has employees shows the current and new balance per employee and asks how the balance is treated – keep, adjust for the rest of the year or recalculate the year. The answer is posted as leave adjustment lines.'),
        ('request_quote', 'Salary template changes', 'Salary templates: adding or ending items of a template with employees shows the items added and ended and the gross now and with the change per employee, and asks from which day – never a day already paid. The month with the day inside it is shared by days.'),
        ('calculate', 'Total salary in Employee transfer', 'Employee transfer › Total salary: enter the total and it is split into the amounts by the template\'s rules (the new template, or the employee\'s own).'),
    ]},
    {'version': '1.80.3', 'date': '2026-11-22', 'title': 'Ask ZEO: the company\'s words and what you can ask without AI', 'items': [   # v1.80.3 (#214)
        ('spellcheck', 'Spelling corrected', 'Ask ZEO corrects misspelt words by itself ("wich pasports expir this month") against its question words and your departments, branches, salary components and leave types – names are kept as typed – and shows how it read the question.'),
        ('menu_book', 'The company\'s words', 'Settings › Ask ZEO › Vocabulary: add the words your people use – "headcount" means "how many employees", the company\'s spelling, or a formula word for the formula writer – and try a question to see how it is read. No AI connection.'),
        ('help_center', 'What can I ask?', 'Ask ZEO lists, per app switched on, the questions it answers from ZEO itself without AI – HR, leave and attendance, payroll, CRM, projects, property, maintenance, assets and HSE.'),
    ]},
    {'version': '1.80.2', 'date': '2026-11-22', 'title': 'Payroll rules: working week from the weekend calendar, pay frequency', 'items': [   # v1.80.2 (#217)
        ('date_range', 'Working week from the weekend calendar', 'A payroll rule paying on "Working days" counts the days of the weekend calendar of its branch or category – no second working week to keep in step. The rule shows the days off.'),
        ('event_repeat', 'Pay frequency on the rule', 'Payroll › Setup › Payroll rules: Pay frequency – monthly, weekly, every two weeks or twice a month for the rule\'s categories; the periods are run in Pay calendars and the monthly run leaves those employees out.'),
    ]},
    {'version': '1.80.1', 'date': '2026-11-22', 'title': 'Ask ZEO in the formula writer and Load defaults', 'items': [   # v1.80.1 (#211, #205)
        ('auto_awesome', 'Ask ZEO in the formula writer', 'Salary components › Write formula › Ask ZEO – works offline, no AI connection: build a sentence ("HRA amount is 25 % of Basic"), type it in words in English or Arabic (spelling is corrected: "deucut unpaid leve at basci devided by 30" → Basic ÷ 30 × unpaid leave days), or choose a ready formula; it shows the formula in words and tests it on an employee.'),
        ('playlist_add_check', 'Load defaults', 'Payroll › Setup › Payroll rules or Salary templates › Load defaults: a checklist of the payroll rules (Office staff: cut-off 25th, paid 28th; Labour: cut-off 28th, paid 1st of next month), salary components and templates (Office 1 400 / 350 / 300 / balance; Labour 60 % of total / 25 % of Basic / 200 / balance). Untick what you do not need, change names, dates and amounts, add a copy – nothing is made twice.'),
    ]},
    {'version': '1.80.0', 'date': '2026-11-22', 'title': 'Change wizard: current and new figures before any change', 'items': [   # v1.80.0 (#210)
        ('compare_arrows', 'Current and new figures', 'Employee transfer now shows, before saving, the salary lines now and after the change with gross, deductions, net, basic (gratuity base), daily rates and the overtime pay per hour, and per leave type the policy, days a year, the balance and the year-end balance.'),
        ('quiz', 'Recalculation questions', 'When the leave policy changes it asks: keep the balance, adjust for the rest of the leave year, or recalculate the whole year; the answer is posted as leave adjustment lines with the reason. When paid salary days are affected it asks whether to pay the difference as arrears.'),
        ('preview', 'Preview is compulsory', 'A change is saved only after a preview with the same answers – nobody saves figures they have not seen.'),
        ('lock', 'No direct changes', 'Branch, department, designation and category of an employee with salary, leave or payslips are changed only with the wizard; the employee record shows a Change… link instead.'),
    ]},
    {'version': '1.79.9', 'date': '2026-11-22', 'title': 'Salary templates and one template per employee', 'items': [   # v1.79.9 (#208, #207)
        ('account_tree', 'Salary templates in the new look', 'Payroll › Setup › Salary templates: each template with its salary components and their defaults; Change, Copy (rename and adjust), Delete; its employees.'),
        ('person_pin', 'One salary template per employee', 'Giving an employee a second template is refused with the template they are on; tick Change template to move them (their amounts are kept). Employees already on two templates are listed with Keep one, and the payroll leaves them out until one is kept.'),
        ('calculate', 'A total salary split by the template', 'A default can be a fixed amount, a % of Basic, a % of the total salary or the balance of the total: type a total of 3 000 and Basic 1 400, HRA 350 and the balance 1 250 are filled in (New employee › Salary; Try a total on the template).'),
        ('extension', 'Salary components', 'Salary items are called Salary components again everywhere – menu, screens, reports and messages.'),
    ]},
    {'version': '1.79.8', 'date': '2026-11-22', 'title': 'Payroll rules: whole-month salary and a cut-off for leave and overtime', 'items': [   # v1.79.8 (#209)
        ('calendar_month', 'Salary and WPS for the whole month', 'A payroll rule with a cut-off day can pay the whole month – salary, joiners, leavers and the WPS file from the 1st to the last day – while leave, overtime and absences count only up to the cut-off; what comes after it goes to next month\'s payslip.'),
        ('event', 'A pay date per group', 'Each payroll rule has its pay day in the same or the next month (office staff on the 28th, labour on the 1st of the next month); a payroll run takes its payment date from it.'),
        ('schema', 'Payroll rules in the new look', 'Payroll › Setup › Payroll rules: one row per group with what it means in words – "November: salary 01/11 – 30/11 · leave and overtime 26/10 – 25/11 · paid 28/11"; Payroll rules come first in Setup.'),
        ('checklist', 'Setup guide, step 9', 'The cut-off day shows only for a custom cut-off; Salary and WPS, the pay date\'s month and this month in words are set there too.'),
    ]},
    {'version': '1.79.7', 'date': '2026-11-21', 'title': 'Dashboards and salary components', 'items': [   # v1.79.7
        ('dashboard', 'Dashboards use the whole screen', 'A dashboard now fills the full width of the page, with the menu open or folded – no blank band on the right on wide screens.'),
        ('insights', 'A clear message when there is no data', 'A chart or table card with nothing to show for its period says "No data yet" instead of an empty space.'),
        ('visibility_off', 'Only the apps you use', 'Cards of an app that is not switched on in the company are left out of the dashboard (they stay listed while you customize it).'),
        ('functions', 'Variable salary components without a formula', 'Choosing Variable no longer opens the formula writer by itself: without a formula the amount is entered each month on Monthly inputs; press Write formula when you need one.'),
    ]},
    {'version': '1.79.6', 'date': '2026-11-21', 'title': 'Head office and branches of customers and suppliers', 'items': [   # v1.79.6
        ('account_tree', 'Branches under a head office', 'A customer or supplier company whose Company is another company is a branch of that head office. Each branch keeps its own invoices, bills and balance.'),
        ('payments', 'One payment from the head office', 'A receipt or payment of the head office can settle the invoices and bills of all its branches; each branch is cleared, the rest stays on account with the head office. A branch pays only its own.'),
        ('description', 'Statements consolidated or branch-wise', 'Customer and supplier statements, ledgers and ageing: each branch, the head office consolidated (with a Branch column) or branch-wise (a subtotal per branch) – on screen, printed and e-mailed.'),
        ('credit_score', 'One credit limit for the group', 'The head office\'s credit limit covers its branches together, and a head office on credit hold stops its branches\' sales orders.'),
    ]},
    {'version': '1.79.5', 'date': '2026-11-20', 'title': 'ZEO Books', 'items': [   # v1.79.5 the product is ZEO Books
        ('menu_book', 'ZEO Books', 'The product is now ZEO Books: the new logo on the sign-in page, the top bar, the company list, the sign-up and the mobile app; e-mails, payslips, prints and downloads say ZEO Books.'),
        ('login', 'A new sign-in page', 'Every app by group – ERP (Accounting, Sales, Purchase, Inventory, Manufacturing), Operations, HR and payroll – next to a bolder sign-in form, in English and Arabic; the language choice on every screen size.'),
        ('mark_email_unread', 'E-mails of a company on or off', 'Settings › E-mail configuration › Send e-mails from this company. A new company starts with it off until an administrator switches it on; sign-in, password and invitation e-mails always go.'),
        ('admin_panel_settings', 'Console administrator', 'The ZEO Cloud console sends its requests and alerts to the address in the server settings; a console login can be made with one command.'),
    ]},
    {'version': '1.79.4', 'date': '2026-11-20', 'title': 'Accounting reports, year end and document capture', 'items': [   # v1.79.4 = the three 1.79.2 patches merged
        ('receipt_long', 'Customer and supplier ledgers and statements', 'Accounting › Customers / Suppliers: the ledger of every transaction and the statement of open items with the post-dated cheques under them; in the company or the transaction currency; print and e-mail.'),
        ('design_services', 'Financial report designer', 'Accounting › Reports › Designed statements: lay out a P&L or balance sheet to the customer\'s format – lines, formulas, columns (last year, budget, variance, % of sales) – and run it as a report.'),
        ('account_tree', 'Reports as a tree of account groups', 'Trial balance, Profit and loss and Balance sheet open as a tree – type › account group › account – with counts and subtotals; open a group to see its accounts.'),
        ('hub', 'Profit and loss by cost centre and by branch', 'Accounting › Reports › Analysis: a column for each cost centre or branch, the lines without one, and the total.'),
        ('stacked_line_chart', 'This year against last year by cost centre and branch', 'The month, quarter and half-year comparison with variance and variance % for each cost centre or branch.'),
        ('account_tree', 'Trial balance by account group', 'Every account under its account group, and a summary with one line per group.'),
        ('stacked_line_chart', 'Month, quarter and half year against last year', 'Accounting › Reports › Analysis: every account and the profit lines for each month, quarter, half year and the year – this year, last year, variance and variance %.'),
        ('calendar_view_month', 'Profit and loss by month', 'Accounting › Reports › Analysis: every income and expense account with a column for each month and the total.'),
        ('compare_arrows', 'Compared with last year', 'Profit and loss and the balance sheet against the same period one year earlier, with the change and change %.'),
        ('stacked_bar_chart', 'Budget against actual by month', 'Budget, actual and variance per account, cost centre and month – and by branch through the cost centres.'),
        ('percent', 'Financial ratios', 'Liquidity, profitability, leverage and efficiency ratios (current ratio, margins, return on equity, receivable and payable days …) against last year.'),
        ('autorenew', 'Rotations that change shift', 'A rotating pattern can have blocks – 6 days on shift A, 2 off, 6 on B, 2 off, 6 on C, 2 off – repeating by itself.'),
        ('balance', 'Leave balance after', 'Leave requests show the balance after the request rounded to 2 decimals (was 15.869999999999997).'),
        ('event_available', 'Year end, year start and locks', 'Post into a closed year (finance manager), reopen the latest year, a year starting on any day, period locks per module and posting rights per user.'),
        ('document_scanner', 'Document capture', 'Sales and Purchase: read an enquiry, customer PO, supplier quote or request (PDF, Excel, photo, e-mail) and make the quotation, order, RFQ or PO; match %, item pictures, match by photo, new item; supplier price lists from documents.'),
    ]},
    {'version': '1.79.3', 'date': '2026-11-20', 'title': 'Accounting and Inventory with a million rows', 'items': [   # v1.79.3
        ('account_balance', 'Every ledger line in the reports', 'General ledger, Journal register and VAT audit file show every line of the period – a million lines open in about 30 seconds (before: the first 20,000 only).'),
        ('inventory_2', 'Every stock movement', 'The stock ledger shows every movement (before: the first 30,000); stock movement summary, ageing, KPIs and the integrity check work out a million movements in seconds.'),
        ('download', 'Export every row of a list', 'Excel of a long list (journal entries, invoices, stock documents) has every row, written in the background with the count; a notice downloads it if you left (before: the first 20,000).'),
        ('list', 'Documents with many lines', 'A stock document or entry with more than 300 lines shows "Showing 300 of 375" and Show more.'),
    ]},
    {'version': '1.79.2', 'date': '2026-11-19', 'title': 'Long reports in the background', 'items': [   # v1.79.2
        ('hourglass_top', 'Long reports never time out', 'A report that takes more than 20 seconds to prepare goes on in the background: "Preparing the report…", it opens when ready, and a notice opens it if you left the page.'),
        ('fact_check', 'Test on leave opening balances', 'The leave balance import has Test: green, or red with each line of your file and what to fix, and the rows to fix as Excel.'),
        ('upload_file', 'Departments, designations, categories', 'Their Bulk upload opens the list Import – the same Test, rows to fix and background as every other list.'),
        ('view_list', 'Long lists open', 'A list of thousands of rows – leave balances of 1,000 employees – opens instead of freezing the window.'),
    ]},
    {'version': '1.79.1', 'date': '2026-11-19', 'title': 'Large uploads and long reports', 'items': [   # v1.79.1 fixes
        ('upload_file', 'Large uploads do not hang', 'A file of more than 200 rows is checked and imported in the background: the window shows "1,240 of 5,000 rows", can be closed, and a notice says when it is done. Stop and Continue; one Undo for the whole file.'),
        ('speed', 'Faster imports', 'Employee imports are about twice as fast (the rights and the leave types are looked up once per file, not for every row).'),
        ('fingerprint', 'Big punch files', 'A punch file of more than 1,000 lines is checked and saved in the background with the count.'),
        ('summarize', 'Long reports open at once', 'A report of more than 2,000 rows shows 100 rows a page with search and sort over every row; Excel and CSV of every row.'),
        ('picture_as_pdf', 'PDF of long reports', 'A long report is printed in the background in parts and joined into one file with "Page x of y" through it – a report of 1,500 pages works.'),
        ('fact_check', 'Test before you import', 'Every upload has Test: green when every row is correct; red with each line of your file and what to fix, and Download the rows to fix (Excel). Nothing is saved until you import.'),
        ('inventory_2', 'Import in the new apps', 'The lists of Inventory, Accounting, Sales, Purchase, Manufacturing and the other apps can be imported from Excel – items, customers, suppliers, warehouses, accounts, bills of materials …'),
        ('cloud_sync', 'Every screen\'s own upload', 'Large files on monthly inputs, opening balances, salary history, roster, identity and organisation details, equipment, assets and opening stock are also tested and imported in the background.'),
    ]},
    {'version': '1.79.0', 'date': '2026-11-19', 'title': 'Manufacturing', 'items': [   # v1.79.0 new app
        ('precision_manufacturing', 'The Manufacturing app', 'Bills of materials, production orders and their costs on the shared items, with Inventory for the stock. Switch it on in Settings › Apps.'),
        ('account_tree', 'Bills of materials', 'Components with scrap %, operations on work centres, versions; the cost per unit rolled up from the components and the operations.'),
        ('factory', 'From release to close', 'Release copies the bill; issue the materials or let the output take them (backflush); report time and output; close books the production variance.'),
        ('calculate', 'Real production cost', 'Materials, labour, machine and overhead in work in progress; output to stock at the planned cost; the difference as a variance in Accounting.'),
        ('point_of_sale', 'Make to order', 'A confirmed Sales order becomes production orders for what is not in stock.'),
        ('event_note', 'Planning', 'What to make for the open sales orders and the reorder points, and the components to buy – production orders and a purchase request in one step.'),
    ]},
    {'version': '1.78.0', 'date': '2026-11-19', 'title': 'Purchase', 'items': [   # v1.78.0 new app
        ('shopping_cart', 'The Purchase app', 'Purchase orders, receipts and supplier bills on the shared suppliers and items. Switch it on in Settings › Apps.'),
        ('request_quote', 'Requests and quotations', 'Departments raise purchase requests (also from the reorder list of Inventory); ask several suppliers for quotes, compare them line by line and award the best.'),
        ('approval', 'Approvals by amount', 'Orders above an amount wait for the purchase manager, above a second amount also for the finance manager.'),
        ('inventory', 'Receive in parts', 'Partial receipts through Inventory with what is still to come; late deliveries on the home page.'),
        ('rule', 'Three-way match', 'The supplier bill is checked against what was ordered and received, within your price and quantity tolerances, before it goes to Accounting.'),
        ('assignment_return', 'Supplier returns', 'Goods out of stock and a debit note against the bill in one step.'),
        ('speed', 'Supplier prices and performance', 'Each supplier\'s prices by quantity and lead time, the best one proposed; on-time deliveries and days to receive per supplier.'),
    ]},
    {'version': '1.77.0', 'date': '2026-11-19', 'title': 'Sales', 'items': [   # v1.77.0 new app
        ('point_of_sale', 'The Sales app', 'Quotations that become sales orders, deliveries, invoices and returns on the shared customers and items. Switch it on in Settings › Apps.'),
        ('sell', 'Prices that apply themselves', 'The customer\'s price book, volume discounts, special prices and promotions by item, category, customer, quantity and dates.'),
        ('approval', 'Credit control and approvals', 'Orders over the credit limit or with overdue invoices are held; big discounts or amounts wait for the sales manager.'),
        ('local_shipping', 'Deliver and invoice in parts', 'Partial deliveries through Inventory with backorders; invoices by what was delivered or ordered, down payments deducted on the final invoice – in Accounting.'),
        ('assignment_return', 'Returns', 'Goods back to stock and a credit note against the invoice in one step.'),
        ('paid', 'Teams and commissions', 'Sales teams with their commission %, earned when invoiced or when the customer pays.'),
        ('handshake', 'From CRM', 'A CRM quotation or sales order becomes a Sales order with its lines.'),
    ]},
    {'version': '1.76.0', 'date': '2026-11-19', 'title': 'Accounting', 'items': [   # v1.76.0 new app
        ('account_balance', 'The Accounting app', 'A complete general ledger: chart of accounts (UAE, IFRS), journals, journal entries that are never edited (reversed to correct), financial years and periods, lock date. Switch it on in Settings › Apps.'),
        ('receipt_long', 'Invoices and bills', 'Customer invoices and credit notes, supplier bills and debit notes with VAT per line and the place of supply; duplicate supplier invoices refused; register a payment from the invoice.'),
        ('payments', 'Receipts, payments and cheques', 'Allocated to invoices and bills, payments on account, post-dated cheques held until their date and cleared automatically, returned cheques, transfers between bank accounts.'),
        ('account_balance_wallet', 'Bank reconciliation', 'Bank statement lines matched with the books by amount, date and reference; bank charges booked from the line.'),
        ('percent', 'VAT 201', 'The VAT return boxes from the books: standard-rated supplies by emirate, reverse charge on imported services, zero rated, exempt, imported goods, blocked input tax; filed returns clear the VAT accounts.'),
        ('gavel', 'Corporate tax', '9 % above AED 375,000 of taxable income, the accounts\' treatment (entertainment 50 %, fines, exempt income), small business relief to 2029, free-zone setting; the tax entry.'),
        ('currency_exchange', 'Foreign currencies', 'Invoices, payments and banks in USD, EUR …; realised differences on payment, month-end revaluation reversed the next day.'),
        ('summarize', 'Financial statements', 'Trial balance, general ledger, profit and loss, balance sheet, cash flow, customer and supplier ageing, budget against actual, VAT audit file, integrity check.'),
        ('move_to_inbox', 'One set of books for every app', 'Payroll, Inventory, Property and the other apps post their journals into these books – stock value and the GL tie.'),
        ('description', 'E-invoicing ready', 'Invoice type, UUID and the PINT AE (UBL) file for your accredited service provider – mandatory from 1 January 2027 for revenue of AED 50 million or more.'),
    ]},
    {'version': '1.75.1', 'date': '2026-11-19', 'title': 'Large payrolls and HR features', 'items': [   # v1.75.1
        ('hourglass_top', 'Large payrolls in the background', 'A payroll of hundreds or thousands of employees is calculated in the background, saved in batches of 100: the screen never hangs and other users keep working.'),
        ('groups', 'Live count of the calculation', 'The run shows "Calculating 500 of 5,000 employees" with the employee being calculated, the speed and the time left – leave the page and get a notice when it is finished.'),
        ('play_circle', 'Continue a stopped calculation', 'If a calculation stops, the payslips already made are kept; "Continue calculation" calculates only the employees still without a payslip.'),
        ('toggle_on', 'HR features', 'HR settings › HR features: a new company starts with the standard HR screens and no approval set-up – requests are approved as they are made. Switch on the approval hierarchy, devices, shifts, advanced payroll and the rest when you need them.'),
    ]},
    {'version': '1.75.0', 'date': '2026-11-19', 'title': 'Inventory', 'items': [   # v1.75.0 new app
        ('warehouse', 'The Inventory app', 'Warehouses and bins, goods receipts, deliveries, transfers, stock counts, scrap, internal use, returns and opening stock on the shared item master. Switch it on in Settings › Apps.'),
        ('swap_vert', 'Operation types, bins and put-away', 'Each warehouse has its operation types (Receipts, Deliveries, Internal transfers …) with their own numbers, bins by zone, aisle, rack and shelf, put-away rules for goods coming in, and FEFO / FIFO picking of lots for goods going out.'),
        ('calculate', 'Costing your way', 'Moving average, FIFO, standard cost, by lot or by serial number – per item – with one cost per company, branch or warehouse. LIFO only for management reports (not IFRS).'),
        ('sailing', 'Landed cost', 'Freight, duty, insurance and clearing added to the goods received – by value, quantity, weight, volume or by hand. The part on stock already sold goes to cost of sales.'),
        ('account_balance', 'Stock in the books', 'Perpetual: a journal for every movement that changes stock value, at once or at day end. Periodic: the month-end closing stock JV. Back-dated movements are corrected by the cost adjustment; period close; Inventory ↔ GL reconciliation.'),
        ('summarize', 'Reports that tie', 'At any date the stock value, the stock ledger closing, the ageing total and the GL are the same – per item, per warehouse and in all. Clearing accounts, movement summary, KPIs, ABC, integrity check.'),
        ('tune', 'Adjustments and accounts as Sage 300', 'Quantity, cost or both adjustments with a preview; the item cost is read-only in Masters while Inventory is on. Account sets per item with warehouse overrides and category accounts.'),
        ('lock_clock', 'Cut-off and negative stock', 'Block, warn or allow negative stock per company, warehouse or item; the later documents a back-dated posting changes are shown first; soft and hard close; the month-end valuation kept with the close.'),
        ('qr_code_scanner', 'Scan, print, count', 'Barcode / QR / GS1 scanning on every document, labels and printed documents in English and Arabic, count plans with blind and cycle counts.'),
        ('category', 'Lots, variants, packaging, consignment', 'Lots and serial numbers with expiry, trace and recall; items in sizes and colours with grid entry; cartons and pallets; supplier consignment; kits; reorder planning; two-step transfers; drop ship.'),
        ('toggle_on', 'Only what you need', 'Inventory › Setup › Features: a new company starts with the standard features – switch on lots, bins, variants, consignment and the rest when you need them, one by one or with a preset.'),
    ]},
    {'version': '1.73.25', 'date': '2026-11-18', 'title': 'Open points closed', 'items': [   # v1.73.25 (pending A8, A9, E)
        ('event', 'Expected Ramadan dates', 'Attendance › Ramadan hours offers the expected Ramadan of the coming year (from the expected Eid al-Fitr) – add it with one click and confirm it with the announcement.'),
        ('translate', 'Country leave setup in Arabic', 'The leave rules, the law and the points not loaded show in Arabic in Leave › Policies › Load the country’s standard setup.'),
        ('verified_user', 'Rights of HSE, Maintenance and Assets checked', 'Every register of the three apps checked with users without the app’s roles; one server error fixed (HSE handovers).'),
    ]},
    {'version': '1.73.24', 'date': '2026-11-18', 'title': 'WPS by visa branch', 'items': [   # v1.73.24
        ('account_balance', 'WPS file by visa branch', 'Payroll › Payroll controls: the WPS establishment of an employee can be his visa branch (Employee › Visa location) instead of his working branch. The WPS screen has a Visa branch filter and makes every establishment\'s SIF file in one ZIP.'),
        ('filter_alt', 'Visa branch filter on the salary reports', 'Every payroll report – and leave encashment, overtime, final settlements and recoveries – can be run for the employees of one or more visa branches; the PDF and the e-mail follow the filter.'),
    ]},
    {'version': '1.73.23', 'date': '2026-11-18', 'title': 'Country leave setup and nationalisation', 'items': [   # v1.73.23 (items 154, 156, 157)
        ('event_available', 'Leave setup per country', 'Saudi Arabia, Qatar, Oman, Bahrain, Kuwait and India: Leave › Policies › Load the country’s standard setup adds the leave types of the labour law (sick pay tiers, maternity, paternity, marriage, bereavement, Hajj, iddah …) and a Standard staff policy with the law minimums.'),
        ('flag', 'Nationalisation quota and the return ticket', 'Payroll extras shows your country’s programme – Saudisation (Nitaqat), Qatarisation, Omanisation, Bahrainisation, Kuwaitisation – against the whole workforce, and what your labour law says about the ticket home at the end of employment.'),
        ('savings', 'Nafis and the GPSSA share', 'From September 2026 employers pay the full GPSSA employer share for Nafis Emiratis (the payroll already does). A Nafis share of the employee’s contribution can be entered in Payroll › Legal rates.'),
    ]},
    {'version': '1.73.22', 'date': '2026-11-18', 'title': 'India payroll by state', 'items': [   # v1.73.22 (item 153)
        ('account_balance', 'Professional tax by state', "The branch's state picks the slabs: Maharashtra (women up to ₹ 25,000 exempt, ₹ 300 in February), Karnataka, Andhra Pradesh, Telangana, West Bengal, Gujarat and Tamil Nadu (half-yearly). Other states: add their rows in Payroll › Statutory schemes."),
        ('volunteer_activism', 'Labour Welfare Fund', 'Deducted in its months: Maharashtra, Gujarat and West Bengal in June and December; Karnataka, Andhra Pradesh and Tamil Nadu in December – the employer share is hidden on the payslip.'),
        ('savings', 'Statutory bonus and minimum wage', 'A monthly employer provision of 8.33 % – 20 % on basic + DA up to ₹ 7,000 or the state minimum wage (employees up to ₹ 21,000); two new reports: Statutory bonus (India) for the accounting year and Minimum wage check (India).'),
    ]},
    {'version': '1.73.21', 'date': '2026-11-18', 'title': 'Arabic dashboards and clearer approval notices', 'items': [   # v1.73.21
        ('translate', 'Dashboards in Arabic', 'Home, the report dashboards and the self-service dashboard: the leave types, document types, holidays and nationalities ZEO sets up, the tile lines ("Total …", "vs … before"), the dashboard names, the donut centre and the dates show in Arabic.'),
        ('notifications', 'Approval notices', 'The person who decides is told "A loan request Personal Loan of Bikash Thapa (Document No: …) is waiting for your approval" for every kind of request (was "Your LoanRequest …"). Notices written before are reworded the same way.'),
    ]},
    {'version': '1.73.20', 'date': '2026-11-17', 'title': 'Select all and Unselect all in every list of choices', 'items': [   # v1.73.20
        ('domain', 'Company and branches menu', 'The branch list of your company has Select all and Unselect all: Unselect all unticks every branch so you tick only the ones to work in (nothing changes until you tick one).'),
        ('checklist', 'Select all / Unselect all', 'Every drop-down where you tick several choices – branches, departments, categories, designations, employees – has Select all and Unselect all at the top. They act on the choices the list shows (after a search).'),
        ('list', 'List boxes too', 'The same two buttons under every list box with several choices (payroll run branches and departments, leave setup, self-service officers …) and in the new forms, from two choices.'),
    ]},
    {'version': '1.73.19', 'date': '2026-11-17', 'title': 'Approvals, notifications, prints and dashboards checked', 'items': [   # v1.73.19 item 5 approval hierarchy
        ('person_off', 'Approver left the company', 'A step for a closed login goes to the branch HR manager, then company HR, then a company administrator – it no longer waits for ever.'),
        ('block', 'Never your own request', 'An employee named as approver of his own request: the step goes to the next person in line.'),
        ('done_all', 'Asked once', 'The same person on two levels approves once – the later level takes his earlier decision.'),
        ('layers_clear', 'A level with nobody', 'General, document and resignation requests, loans, advances, air tickets, assets and late-in: a level with no approver goes to HR – it was approved by itself.'),
        ('trending_up', 'Escalated steps', 'After escalation only the new approver decides; the old step can no longer be approved.'),
        ('group', 'Delegation', 'A step can be delegated only to an active user of the company.'),
        ('rule', 'No approval set-up made behind your back', 'A request type without approval levels goes to the reporting manager every time – ZEO no longer saves "No approval" for it after the first request.'),
        ('inbox', 'Every approval in the Inbox', 'Inbox › Approvals now lists the leave, requests, loans, advances, air tickets, assets and resignations waiting for you – Open goes to the approval page.'),
        ('assignment_ind', 'Told when given a to-do', 'A to-do or activity someone gives you also rings the bell; @mentions and to-dos reach only users of this company.'),
        ('mail', 'E-mail templates filled in', 'Every placeholder of the template screens is filled (document number, request type, reason, names), also in the subject; the template of the employee\'s branch is used.'),
        ('print', 'Arabic prints in Arabic', 'Print in Arabic uses the Arabic or bilingual design when no Arabic default is chosen; a letter asked for in Arabic prints with the Arabic design and the designation in Arabic.'),
        ('dashboard', 'Dashboards = their reports', 'Every dashboard number equals the report it opens; gratuity and leave liability on the Management dashboard come from those reports; the Leave balance report shows every type of an employee of a second branch.'),
        ('schedule', 'Scheduled jobs in System health', 'Settings › System health › Scheduled jobs: how many ran on time, and which failed, are late or not found.'),
        ('notifications', 'Your own notices in the bell', 'The bell lists your own notices – an administrator no longer gets every employee\'s "your leave was approved".'),
        ('visibility_off', 'Your approvals only', 'The grouped list of leave approvals shows only the requests you approve.'),
    ]},
    {'version': '1.73.18', 'date': '2026-11-17', 'title': 'Demo data, GCC rules and checked business apps', 'items': [   # v1.73.18 the team's demo data and 1.73.4 re-test, items 147, 155, 283, 289
        ('dataset', 'Do you want demo data?', 'Create company asks: no demo, Simple demo (1 month) or Heavy demo (6 months) – the time each takes is shown.'),
        ('public', 'All industries or one', '10 demo companies in the UAE, Saudi Arabia, Qatar, Oman, Bahrain, Kuwait and India – or one company of the industry you choose.'),
        ('autorenew', 'Always the latest months', 'The data ends today; Choose a company › Refresh demo data makes it again with new dates, Remove deletes the demo companies.'),
        ('upload_file', 'Large imports in parts', 'A large file is imported 200 rows at a time – the row numbers stay those of the file and Undo takes back the whole file.'),
        ('fact_check', 'Business apps checked field by field', 'CRM, Property, HSE, Maintenance and Assets: negative costs, prices and quantities and end dates before start dates are refused.'),
        ('account_balance', 'Kuwait PIFSS by tiers', 'Kuwaitis of a Kuwait branch: employee 10.5 % up to KWD 1,500 and 8 % above, employer 11.5 %, wage 230 – 2,750.'),
        ('savings', 'Oman Social Protection Fund', 'Omanis of an Oman branch: employee 8 %, employer 13.5 % – 14.5 % from 19/07/2026 with sick leave; ceiling OMR 3,000.'),
        ('dark_mode', 'Ramadan hours by country', 'A branch in Saudi Arabia, Qatar, Oman or Bahrain: at most 6 hours of work a day in Ramadan; Kuwait 36 hours a week.'),
        ('gavel', 'Checked in two sources', 'Kuwait resignation shares confirmed; India TDS named for the Income-tax Act 2025 (slabs unchanged).'),
    ]},
    {'version': '1.73.17', 'date': '2026-11-17', 'title': 'API for AI tools: proposals you approve', 'items': [   # v1.73.17 Ask ZEO A9
        ('smart_toy', 'AI tools propose', 'An AI tool with an API key (modules, reports, workflow or settings scope) proposes a change in plain words; ZEO keeps it as a draft.'),
        ('fact_check', 'You approve', 'Settings › Ask ZEO › Waiting for approval: each draft with its before and after – Approve or Reject. A key can never approve.'),
        ('history', 'Logged and undoable', 'Every proposal says which API key made it and who approved it; an applied change can be undone.'),
        ('hub', 'MCP connector', 'tools/mcp/zeo_mcp.py connects AI tools that speak MCP to ZEO (read with API v1, propose changes). Guide: tools/mcp/README.md.'),
    ]},
    {'version': '1.73.16', 'date': '2026-11-17', 'title': "Time zones: your day, your branch's day", 'items': [   # v1.73.16
        ('schedule', 'Your own time zone', 'Language menu › Time zone: automatic (your branch, else the company) or a zone you choose – "today" on the server is your day.'),
        ('public', "Each branch's day", "Attendance and leave of a Riyadh or Bangalore branch follow that branch's time zone (the branch › Registration and site details › Timezone)."),
        ('event_repeat', "Jobs on the company's day", "Daily jobs (reminders, accruals) use the company's day – not the server's UTC day, which was yesterday between 00:00 and 04:00."),
        ('lock_clock', 'Access checked safely', 'If the server is too slow to check your access, the page is not opened: "Couldn\'t check your access" with Try again.'),
    ]},
    {'version': '1.73.15', 'date': '2026-11-17', 'title': 'Setup by screens: imports and new companies', 'items': [   # v1.73.15 = the team's 1.73.4 (fresh-install walkthrough of 1.73.3)
        ('event', 'Financial year', 'Create company and Company save the financial year start you choose – 01/01 was saved as 31/12 of the year before.'),
        ('hourglass_top', 'New companies', 'A company still being created is listed with its progress and opens when it is ready.'),
        ('upload_file', 'More imports', 'Air ticket rules, assign weekends, shifts, expense category limits, increment bands, assets, asset allocations, late in / early out requests, timesheets and skill levels from a file; large imports no longer stop with "Request was throttled".'),
        ('link', 'Import links', 'A nomination or other record without a code that is not found is reported as not found, not linked to another record.'),
        ('work_history', 'Compensatory work requests', 'A screen to approve the compensatory work requests – each approved request credits the day.'),
    ]},
    {'version': '1.73.14', 'date': '2026-11-17', 'title': 'App homes, default dashboards and self-service', 'items': [   # v1.73.14 = the team's 1.73.3 -> 1.73.6
        ('dashboard', 'Default dashboards', 'Company, HR, Payroll, CRM, Property, Maintenance, Assets, HSE and Projects dashboards are made once for the apps you use.'),
        ('touch_app', 'Click to see the records', 'A click on a bar, slice or row opens the records behind it – search, export, open the full report; a date filter for the whole dashboard.'),
        ('palette', 'New app homes', 'CRM, Property, Maintenance and Assets homes with a themed banner, KPI tiles and View dashboard.'),
        ('person', 'Self-service hero', 'Home › My dashboard: your photo, role, service years, manager, quick actions and live tiles.'),
    ]},
    {'version': '1.73.13', 'date': '2026-11-17', 'title': '"+ Create new …" in master drop-downs', 'items': [   # v1.73.13 = the team's 1.73.5 create from drop-down
        ('add_circle', 'Create a missing master from the drop-down', 'A department, leave type, customer or project you need is missing? Choose "+ Create new …" at the end of the drop-down.'),
        ('verified_user', 'Same checks and rights', "The record is saved through the master's own screen rules – its checks, rights and numbering."),
        ('block', 'Not for people or branches', 'Employees, users, companies and branches are added on their own screens.'),
    ]},
    {'version': '1.73.12', 'date': '2026-11-17', 'title': 'Fixes from the full manual test (10 employees, 3 payrolls)', 'items': [   # v1.73.12 = the team's 1.73.2 fixes
        ('flight', 'Air ticket allocations', 'A pending allocation now has Approve / Reject, so the employee can request the ticket.'),
        ('lock_open', 'No more false "No access"', 'A slow rights check no longer locks approvers (e.g. Resignation approvals) out for the session.'),
        ('mail', 'Resignation approved e-mail', 'The employee now gets the "Resignation approved" e-mail.'),
        ('payments', 'Final settlement by finance', 'The Payroll Manager group can check and pay final settlements.'),
        ('badge', 'Smaller fixes', 'Salary assignment form starts empty; undoing an employee import frees the codes; no duplicate GPSSA component; clearer approval set-up message.'),
    ]},
    {'version': '1.73.11', 'date': '2026-11-17', 'title': 'Document Center: industry packs', 'items': [   # v1.73.11 DMS phase 6
        ('domain', 'Industry packs', 'Ready categories, checklists and letter templates for 23 kinds of business – construction, healthcare, schools, logistics, hotels and more.'),
        ('fact_check', 'Only adds what is missing', 'Installing never changes or removes what the company has; templates come as drafts to read and publish.'),
        ('badge', 'The UAE papers', 'Trade licence, establishment card, Ejari tenancy, VAT and corporate tax, passport, visa, Emirates ID, labour contract and work permit.'),
    ]},
    {'version': '1.73.10', 'date': '2026-11-17', 'title': 'Document Center: scans read (OCR) and search in words', 'items': [   # v1.73.10 DMS phase 5
        ('document_scanner', 'Scans are read', 'Photos and scanned PDFs are read on the server, in English and Arabic, so their words can be searched.'),
        ('manage_search', 'Search in words', 'Ask "Khalid\'s passport" or "expired trade licences": categories, employees, dates and the words in the files are understood.'),
        ('auto_awesome', 'Answers with your AI', 'When the company\'s AI is on for Documents, it answers from the documents found and names them.'),
    ]},
    {'version': '1.73.9', 'date': '2026-11-17', 'title': 'Document Center: checklists, upload links, templates and e-signature', 'items': [   # v1.73.9 DMS phase 4
        ('checklist', 'Document checklists', 'The documents each employee, project or partner must have – the folder shows what is missing, expired or to review.'),
        ('upload_file', 'Upload links', 'Ask a candidate, supplier or tenant for documents: they upload through a link into the right folder; you accept or reject.'),
        ('draw', 'Templates and e-signature', 'Controlled templates make PDFs with the record\'s details; send any document for signature inside or outside the company.'),
    ]},
    {'version': '1.73.8', 'date': '2026-11-17', 'title': 'Leave setup on one page, more leave rules, anniversary credit and leave grants', 'items': [   # v1.73.8
        ('tune', 'Leave setup on one page', 'Leave › Leave setup: one page per leave type – basics, days by policy, who & when, special rules – and Check my setup.'),
        ('rule', 'More leave rules', 'Windows to ask, days in a row, gap and how often, not next to another leave, marital status, designations and exceptions, a balance cap, restricted holidays, over the balance as unpaid.'),
        ('card_giftcard', 'Anniversary credit and grants', 'Extra days on the service anniversary (e.g. 10 days after 1 year), leave years from the joining date, leave grants with a reason, and four new leave reports.'),
    ]},
    {'version': '1.73.7', 'date': '2026-11-16', 'title': 'Payroll and leave categories, reports by category, no day paid twice', 'items': [   # v1.73.7
        ('label', 'Payroll and leave categories', 'Payroll › Payroll categories and Leave › Leave categories: the system ones plus your own; what each counts for (gratuity, pension, leave salary, WPS).'),
        ('view_column', 'Reports by category', 'Payroll and leave reports show one column per category – every Basic item in one Basic column – or one per item.'),
        ('health_and_safety', 'Safer payroll', 'Basic is every Basic item added up; no day is paid twice; a category change can switch the salary template; a health check before each run.'),
    ]},
    {'version': '1.73.6', 'date': '2026-11-16', 'title': 'Document Center: expiry and renewal, retention, legal hold and correspondence', 'items': [   # v1.73.6 DMS phase 3
        ('event_repeat', 'Expiry and renewal', 'Reminders 90, 60, 30, 15 and 7 days before a document expires go to its renewal owner and up to a named user when nothing is done; Renew files the new copy and replaces the old one.'),
        ('inventory_2', 'Retention and legal hold', 'Retention counts from the date the category says; at its end the document comes up for review. Legal hold stops disposal; every disposal is kept in a register with its certificate.'),
        ('mail', 'Correspondence register', 'Incoming and outgoing letters get IN / OUT numbers, are assigned with a reply-by date, approved before dispatch and linked to their replies and scanned documents.'),
    ]},
    {'version': '1.73.5', 'date': '2026-11-16', 'title': 'Ask ZEO: apps tried in the test company, print layouts and spoken SOPs', 'items': [   # v1.73.5
        ('science', 'Test company first', 'When the company has a test company, Ask ZEO offers to make the app there first; confirm the live one when it works.'),
        ('print', 'Print layout and settings', 'Apps made by Ask ZEO get an A4 print layout, and the preview shows their numbering and who may add and see records.'),
        ('record_voice_over', 'Spoken SOPs and code modules', 'The spoken words of an SOP video are read too; on own servers Ask ZEO drafts full code modules for a developer to review.'),
    ]},
    {'version': '1.73.4', 'date': '2026-11-16', 'title': 'Ask ZEO builds apps from SOPs and writes scripts', 'items': [   # v1.73.4 (A10, A11, A14, A15)
        ('description', 'App from an SOP', 'Attach an SOP (PDF, Word, text, photo or short video) and ask Ask ZEO to make the app: fields, approvals and reminders – preview, confirm, undo.'),
        ('functions', 'Calculated fields and tables', 'Apps built by Ask ZEO can have calculated fields, rate-table lookups, tables of rows, links to records and QR / barcodes.'),
        ('code', 'Scripts written by the AI', '"Write a script that …" – the AI writes a ZEO Developer script, tests it on sample data and saves it only after you read and confirm it.'),
    ]},
    {'version': '1.73.3', 'date': '2026-11-16', 'title': 'Ask ZEO and self-service fixes', 'items': [   # v1.73.3 (Ask ZEO test 1.73.2 + ESS test fixes merged)
        ('psychology', 'Ask ZEO', 'Better answers on CRM, assets, GCC and India questions; reports and dashboards built from a sentence (preview, confirm, undo); apps with any approver role and in Arabic.'),
        ('groups', 'CRM assignment', 'New leads and escalations go to the CRM roles, not to HR or administrators; amounts in the enquiry are read for assignment rules.'),
        ('person', 'Self-service', 'Withdraw a request nobody has acted on; tickets need the dates; limits on advances, expenses and short leave; requests without a workflow go to the reporting manager.'),
        ('lock', 'Rights', 'Employees no longer change attendance records, company objectives or HR-only pages.'),
    ]},
    {'version': '1.73.2', 'date': '2026-11-16', 'title': 'Same screen rules in HR, payroll and shifts', 'items': [   # v1.73.2 (1.73 screen rules – HR and payroll leftovers)
        ('filter_alt', 'One branch filter', 'Payroll runs, bulk final settlement and shift reports follow the branch chosen in the top bar.'),
        ('delete', 'Delete on pending records', 'Pending resignations and requests can be deleted from the list; decided ones are kept and the screen says why.'),
        ('edit_note', 'Row actions', 'Rosters and employee availability have Edit / Delete on each row and one "+ New"; overtime policy rows stay on one line.'),
        ('toggle_on', 'Active filter', 'Projects › Customers uses the same Active only / Inactive only filter as the other lists.'),
    ]},
    {'version': '1.73.1', 'date': '2026-11-16', 'title': 'CRM: industries, customer 360°, marketing and AI', 'items': [   # v1.73.1 (CRM 1.67.27 – 1.67.31 merged)
        ('category', 'Industry packs', '24 industry packs add the fields, pipelines and reports each industry needs; add the industries in CRM › Setup.'),
        ('groups', 'Customer 360° and onboarding', 'Enquiries, customer profiles, onboarding checklists, contracts, complaints, commissions and CRM documents.'),
        ('campaign', 'Marketing', 'Lead connectors, conversations, e-mail inboxes, templates, segments and campaign sends.'),
        ('auto_awesome', 'CRM AI', 'E-mail drafts, summaries, lead qualification, forecasts and deal analysis – reviewed by authorised users.'),
        ('build', 'Fixes', 'New companies keep every migration, and standard permission groups give their rights again.'),
    ]},
    {'version': '1.73.0', 'date': '2026-11-16', 'title': 'Same screen rules in Projects and HSE', 'items': [   # v1.73.0 (pending 158)
        ('edit', 'Edit and Delete on every row', 'Projects › Customers, AMC contracts, Renewals, Tickets and Projects, and HSE › Incidents, BBS observations and Corrective actions have Edit and Delete on each row, and Delete selected for ticked rows.'),
        ('block', 'Used records are kept', 'A customer already used is made inactive instead of deleted; contracts, tickets, projects and HSE records with work on them are not deleted – the message says what uses them.'),
        ('filter_alt', 'One branch filter', 'The dashboards of Projects, CRM, Property, Maintenance, Assets and HSE follow the branches ticked in the top bar – also for administrators – instead of a Branch drop-down of their own.'),
    ]},
    {'version': '1.70.9', 'date': '2026-11-16', 'title': 'HSE industry packs in Arabic', 'items': [   # v1.70.9 (open point of 1.70.2)
        ('translate', 'Checklists, permits and talks in Arabic', 'The content of the 15 HSE industry packs – checklist lines, permit checks, hazards and controls, toolbox talks – shows in Arabic, also in packs already installed.'),
    ]},
    {'version': '1.70.8', 'date': '2026-11-16', 'title': 'Files of the other apps in the Document Center', 'items': [   # v1.70.8 (pending: linked files)
        ('folder_shared', 'One place for a record\'s files', "An employee's folder shows the leave documents, letters, receipts, payslips, handovers and more; a project's folder its task and ticket files – by source, never copied, with each app's rights."),
        ('content_copy', 'Copy to Document Center', 'Make a managed document (versions, approval, distribution) from any of them; search finds them by name or source.'),
    ]},
    {'version': '1.70.7', 'date': '2026-11-16', 'title': 'Document Center fields', 'items': [   # v1.70.7 (pending: Document Center fields like the form designer)
        ('dynamic_form', 'The 20 field types', "A category's own fields get the form designer's types – amount, Yes / No, multi-select, employee, file, rating and more – with help text, default value, hidden / read-only and order."),
        ('note_add', 'Fields of every document and of folders', 'Document Center › Settings › Fields: fields on every document whatever its category, and folder fields in every folder\'s details. "Add field" and "Arrange fields" in the document window.'),
        ('manage_search', 'Search and export by field', 'Search by a field\'s value, and export the found documents to Excel with a column per field.'),
    ]},
    {'version': '1.70.6', 'date': '2026-11-16', 'title': "Today's date on the screens", 'items': [   # v1.70.6 (found in the 1.70.5 tests: the UTC day)
        ('today', 'Your own day, also after midnight', "The screens took today's date from the UTC clock, so between 00:00 and 04:00 in the UAE they showed yesterday. Punch map, the app forms, HSE due dates, Projects and Expenses now use your own calendar day."),
        ('event_available', 'Dates you pick stay the same', 'A date chosen in a calendar is sent as that day, never the day before.'),
    ]},
    {'version': '1.70.5', 'date': '2026-11-16', 'title': 'Document date and posting date', 'items': [   # v1.70.5 (pending: GL documents with both dates)
        ('event', 'Two dates on every journal', 'Accounting journals show the document date (payslip month, invoice, receipt …) and the posting date. The posting date starts as the document date and can be changed until the journal is posted.'),
        ('lock', 'Books closed up to', 'Settings of the accounting integration: no journal is posted on or before the date you close; a journal dated there is held until you change its posting date.'),
        ('rule', 'Right dates from the apps', 'Property bills use their invoice date (not the due date), vendor bills the supplier\'s invoice date, commissions the approval date; recoveries keep their own date; depreciation runs have a posting date.'),
        ('filter_alt', 'Filter by either date', 'Accounting journals: filter by document or posting date, and list the journals posted in a different period than their document.'),
    ]},
    {'version': '1.70.4', 'date': '2026-11-16', 'title': 'Ask ZEO', 'items': [   # v1.70.4 = Ask ZEO built as 1.71.0 – 1.74.0 on 1.67.26 (their four entries in one)
        ('construction', 'A custom module from a sentence', 'Ask "Create a vehicle request module with vehicle type (car, van or bus), from date, to date and purpose, approved by the line manager then HR": the fields and the Blueprint (states and moves) are shown first and made when you confirm.', ('hrms', 'settings')),
        ('add_box', 'Add fields to a module', 'Ask "Add a field driver needed (yes/no) to the vehicle request module" – existing records keep their data; Undo puts the old design back.', ('hrms', 'settings')),
        ('account_tree', 'Setup, data and development in one place', 'Setup checks and changes, client files loaded into the data workbook, and custom modules – all as a preview to confirm, recorded "via Ask ZEO" and undone in one click.', ('hrms', 'projects', 'settings')),
        ('search', 'Explain any record by its number', 'Ask "explain WO-00012" or "status of TKT-00045": the record of any app you may open, its main fields, status and last steps, with the link.', ('hrms', 'projects', 'settings')),
        ('fact_check', 'Is the app ready?', 'Ask "Is CRM ready?" or "Check the HSE setup": activation, the industry pack review, roles and the setup lists, each with the link that fixes it.', ('hrms', 'projects', 'settings')),
        ('inbox', 'What is waiting for me', 'Ask "What is waiting for me?": the work lists of Projects, CRM, Property, Maintenance, Assets and HSE in one table.', ('hrms', 'projects')),
        ('menu_book', 'Guides for every app', 'Rent billing and collection, permits to work, asset counts, preventive maintenance, the sales pipeline and project delivery – step by step with the screens.', ('hrms', 'projects')),
        ('smart_toy', 'Your company\'s own AI', 'Connect the company\'s own AI key in Settings › AI settings (the provider is chosen there); Ask ZEO then answers free questions, writes, translates and reads files. Figures still come from ZEO.', ('hrms', 'settings')),
        ('description', 'Answers from your policies', 'Add the handbook, policies and SOPs in Settings › Ask ZEO; answers name the document and the section, and each document says who may read it.', ('hrms', 'settings')),
        ('upload_file', 'Load setup and data files', 'Upload a client file: Ask ZEO maps its columns to the data workbook, shows the first rows and loads it after you confirm.', ('hrms',)),
        ('help', 'Product and scope questions', 'Ask how ZEO does something or how to implement a requirement; the answer comes from the ZEO guides, with the screens to use.', ('hrms', 'projects', 'settings')),
        ('mail', 'Monthly summary e-mail', 'On the 1st of the month: payroll changes and why, expiring documents, absence and overtime outliers.', ('hrms', 'settings')),
        ('forum', 'Ask ZEO', 'Ask in English or Arabic: your data with your own rights, where and how to do things in ZEO, explanations of payslips, leave, settlements and gratuity – AI assistants › Ask ZEO.', ('hrms', 'projects', 'settings')),
        ('fact_check', 'Checks before go-live and before approval', 'Ask "Am I ready to go live?", "Check data quality" (IBAN, Emirates ID, duplicates, documents) or "Check the payroll before approval".', ('hrms',)),
        ('playlist_play', 'Guided payroll', 'Say "Run payroll": inputs, preview, calculate, pre-check, approval, WPS file and payslips, one confirmed step at a time.', ('hrms',)),
        ('undo', 'Every change shown first, and undone in one click', 'Ask ZEO shows a preview; nothing changes before you confirm. Changes are recorded "via Ask ZEO" – Settings › Ask ZEO.', ('hrms', 'settings')),
    ]},
    {'version': '1.70.3', 'date': '2026-11-16', 'title': 'ZEO Developer', 'items': [   # v1.70.3 (ZEO Developer handoff, made as 1.74.0 on 1.67.26)
        ('code', 'Developer mode', 'Settings › Developer mode (company administrators): the Developer menu with rate tables, Python scripts with a code editor, test on sample data and versions, triggers by hand, on records of any app, daily or monthly.'),
        ('functions', 'Formulas, lookups and child tables in custom modules', 'Custom module fields: formula, lookup, child table, link to any record, QR code and barcode; show when / required when; LOOKUP() in rate tables.'),
        ('verified_user', 'Safe actions with approval', 'Scripts send e-mails and to-dos, make leave requests and expense claims at once; payroll inputs, deductions, journals and money records wait for another administrator.'),
        ('inventory_2', 'Reports, print layouts and packages', 'Reports and print layouts for custom modules, scheduled calculations, and packages to move modules between companies (imported scripts arrive switched off).'),
    ]},
    {'version': '1.70.2', 'date': '2026-11-15', 'title': 'HSE: PPE, emergency, equipment and contractors', 'items': [   # v1.70.2 (HSE scope patch 1.67.27)
        ('checkroom', 'PPE management', 'HSE › PPE, emergency & equipment: the PPE catalogue with stock and sizes, the PPE matrix (which PPE each job needs), issue to employees and contractor workers, "I received it", return, replace and replace-by dates.', ('hse',)),
        ('emergency', 'Emergency management', 'Emergency plans approved by the HSE manager, the emergency team (wardens, first aiders), assembly points, emergency equipment with inspections, and drills with evacuation times and actions.', ('hse',)),
        ('construction', 'Safety equipment and contractors', 'Lifting gear, scaffolds and harnesses with green / yellow / red tags and certificates; contractor workers cleared to work, and a contractor HSE score A–D per period.', ('hse',)),
        ('grid_on', 'Risk matrix size and 15 industry packs', 'Choose a 3×3, 4×4 or 5×5 risk matrix; HAZID and HAZOP assessments; site risk class and emergency contacts; packs for mining, logistics, hotels, facilities management, agriculture, food, ports, aviation, telecom, utilities, waste, cleaning, laboratories, shipyards and data centres.', ('hse',)),
    ]},
    {'version': '1.70.1', 'date': '2026-11-15', 'title': 'Document Center', 'items': [   # v1.70.1 (DMS SOP phases 1 and 2)
        ('folder_shared', 'One folder tree for the company', 'Documents › Document Center: a folder for every employee, project, business partner, building, asset, HSE site and CRM account (made and named from the record), General for company folders and My folders for each user. Users create their own folders where they have the right.'),
        ('admin_panel_settings', 'Folder rights', 'Give users, permission groups, branches, departments or everyone a preset (viewer, contributor, reviewer, approver, manager) or single rights; subfolders inherit them unless you switch it off. Employees always see their own folder.'),
        ('history', 'Versions, approval and distribution', 'Every new file is a version (1.0, 1.1, 2.0) with compare and restore. A category with a workflow sends documents through review and approval before they are published; published documents are locked. Send documents to people with a read acknowledgement, or share a link outside that expires.'),
        ('notifications_active', 'Document expiry alerts fixed', 'Alerts now use the current documents of active employees (also passport, visa, Emirates ID), follow their branches and departments, tell once when a document enters the window and once when it expires, and send each alert\'s own summary to its users.', ('hrms',)),
    ]},
    {'version': '1.70.0', 'date': '2026-11-15', 'title': 'GCC and India country rules', 'items': [   # v1.70.0 (pending items 142 – 151)
        ('public', 'End of service by the branch\'s country', 'Saudi Arabia and Kuwait on the full wage with their resignation shares, Bahrain with the SIO fund from 01/03/2024, Oman old / new law and the savings scheme from 19/07/2027, Qatar on the basic, India with the Labour Codes (fixed term after 1 year, the 50 % wages rule). Nationals covered by their pension get no gratuity.', ('hrms',)),
        ('account_balance', 'GOSI, SIO and Oman savings contributions', 'GOSI on basic + housing with the new-entrant rates from 03/07/2024; the Bahrain SIO end-of-service contribution (4.2 % / 8.4 %); the Oman savings scheme (9 %) from 19/07/2027.', ('hrms',)),
        ('event', 'Settlement due dates and deduction limits', 'Final settlement due in 7 / 14 days (Saudi Arabia) or 2 working days (India); deduction limit 50 % (Saudi Arabia) or 25 % with loans 10 % (Kuwait).', ('hrms',)),
    ]},
    {'version': '1.69.0', 'date': '2026-11-15', 'title': 'Printed reports, leave statement and punch map', 'items': [   # v1.69.0 (pending item 21)
        ('print', 'Print any report', 'Every report (also the ones made with the report builder) has a Print button: a PDF on the company letterhead with the period, branches, the table as you filtered it, totals and page numbers.', ('hrms',)),
        ('receipt_long', 'Employee leave statement', 'Reports › Leave & attendance › Employee leave statement and Self service › My leave statement: one year per leave type – brought forward, earned, taken, encashed, lapsed and the balance – with Print / PDF.', ('hrms',)),
        ('map', 'Punch map', 'Attendance › Punch map: the geofences and the punches of a day on a map – inside in green, outside in red with the metres outside.', ('hrms',)),
    ]},
    {'version': '1.68.0', 'date': '2026-11-15', 'title': 'UAE payroll extras', 'items': [   # v1.68.0 (pending items 29 – 40)
        ('percent', 'Commission plans', 'Payroll › Payroll extras › Commission: tiers on sales or on the % of the target; the commission goes to the payslip as a monthly input.', ('hrms',)),
        ('redeem', 'Retention bonus with clawback', 'Paid with a chosen payroll; repaid on the final settlement (whole or pro rata) when the employee leaves within the clawback months.', ('hrms',)),
        ('room_service', 'Service charge pool', 'The service charge of a month and branch shared by points, days worked or equally.', ('hrms',)),
        ('payments', 'Ramadan / Eid advance in one go', 'Approved advances for many employees at once (fixed or % of salary), recovered in instalments.', ('hrms',)),
        ('schedule', 'Hourly and daily pay, ILOE, Emiratisation', 'Hourly / daily rates for the formulas, ILOE subscriptions, Nafis and the Emiratisation quota, GCC nationals\' pension, cost to company.', ('hrms',)),
    ]},
    {'version': '1.67.28', 'date': '2026-11-15', 'title': 'Optional connections per branch', 'items': [   # v1.67.28 (optional by-branch connections)
        ('webhook', 'Webhooks for some branches only', 'Settings › API keys and webhooks and Accounting › API and webhooks: a webhook can be limited to the records or journals of chosen branches (none ticked: every branch, as before).', ('hrms',)),
        ('forum', 'A Teams / Slack channel per branch', 'Settings › Teams and Slack: a branch can have its own channel; its events go there instead of the company channel.', ('hrms',)),
        ('account_balance', 'Odoo / Zoho per branch', 'Accounting › Posting rules and connection › Branch connections: a branch can post its journals to its own Odoo database or Zoho Books organisation; journals are then made per branch.', ('hrms',)),
    ]},
    {'version': '1.67.27', 'date': '2026-11-15', 'title': 'Reports: payroll, attendance, helpdesk and talent', 'items': [   # v1.67.27 (pending item 1.62.13)
        ('shield', 'Social security and loss of pay', 'Social security summary (GPSSA, GOSI …), Loss of pay summary and Data for payroll – the figures to check before running the payroll.', ('hrms',)),
        ('account_balance', 'Payroll liability and journal', 'What the payroll owes and to whom, the accounting lines of the payroll journals, salary withhold, DIFC DEWS and ADPF.', ('hrms',)),
        ('timelapse', 'Daily leave, hours and remote work', 'Who is on leave today, expected against worked hours, office against remote days.', ('hrms',)),
        ('support_agent', 'HR helpdesk SLA and trends', 'Every question against its answer and solution times; month by month on time % and rating.', ('hrms',)),
        ('grid_view', 'Nine-box grid and salary bands', 'Performance against potential (Performance › Nine-box grid), salaries against the grade bands, learning progress and training ratings.', ('hrms',)),
    ]},
    {'version': '1.67.26', 'date': '2026-11-15', 'title': 'People: pre-onboarding, OKR, eNPS, knowledge base, integrations', 'items': [   # v1.67.26 (pending item 1.62.12)
        ('how_to_reg', 'Pre-onboarding', 'Send the new joiner a private link before the first day: they fill their details and upload their documents; HR accepts and the details go to the employee record.', ('hrms',)),
        ('flag', 'Objectives and key results', 'Company, department and personal objectives with key results and check-ins – People › OKR tree.', ('hrms',)),
        ('sentiment_satisfied', 'eNPS survey', 'A survey of the kind eNPS asks the 0–10 question anonymously and shows the score and its trend.', ('hrms',)),
        ('menu_book', 'HR knowledge base', 'HR writes the answers once; employees search them, and the helpdesk suggests them while typing the question.', ('hrms',)),
        ('payments', 'Compensation cycles and mail merge', 'Salary reviews against a budget, approved by another person, applied from one date, with increment letters for all in one ZIP.', ('hrms',)),
        ('event', 'Calendar sync', 'Your leave, your team\'s leave, holidays and interviews in Google Calendar, Outlook or your phone.', ('hrms',)),
        ('forum', 'Teams and Slack', 'Who is out, new joiners, announcements and approved payrolls posted to a channel.', ('hrms',)),
        ('widgets', 'Custom modules and Blueprint', 'Your own registers with their states and who may move a record – no programming.', ('hrms',)),
        ('language', 'Custom domain', 'Open ZEO at your own address, e.g. hr.yourcompany.com.', ('hrms',)),
        ('analytics', 'Bradford factor report', 'Short, frequent absences weigh more – Reports › Leave & attendance.', ('hrms',)),
    ]},
    {'version': '1.67.25', 'date': '2026-11-15', 'title': 'Demo workbook', 'items': [   # v1.67.25 (pending item 1.62.9)
        ('science', 'Try ZEO with a demo company', 'Settings › Data workbook › Download the demo workbook: a fictional trading company with 14 employees and three months of leave, payroll and WPS – load it into a new, empty company.', ('hrms',)),
    ]},
    {'version': '1.67.24', 'date': '2026-11-14', 'title': 'Fixes and decisions: payroll, leave, shifts, rights', 'items': [   # v1.67.24 (pending group 1 and 2)
        ('refresh', 'Recalculate keeps the payroll run', 'Recalculate makes the payslips again in the same run – same number, same page, and the history shows each recalculation.', ('hrms',)),
        ('picture_as_pdf', 'Payslip PDF with text', 'Download and Save PDF on the payslip page give the payslip made on the server – searchable text, in English, Arabic or both.', ('hrms',)),
        ('event_available', 'Approve fewer leave days', 'The approver can approve fewer days than asked; only those days come off the balance, the other days are leave without pay.', ('hrms',)),
        ('face', 'Blink to punch', 'Punching with the face can ask for one blink – a photo held to the camera is refused (setting – switch it on once the phones have the new app).', ('hrms',)),
        ('schedule', '24-hour duties and holidays on rotations', 'A shift from 07:00 to 07:00 is a 24-hour duty; a rotation pattern can keep its shifts on public holidays.', ('hrms',)),
        ('admin_panel_settings', 'Rights', 'The Payroll Manager group holds the whole payroll month; in Projects "change project" covers the projects you manage – "change every project" is its own right.', ('hrms', 'projects')),
    ]},
    {'version': '1.67.23', 'date': '2026-11-14', 'title': 'Projects: monthly AMC hours, checklists, GCC invoices', 'items': [   # v1.67.23 (pending 270, 271)
        ('schedule', 'AMC hours for each month', 'An AMC can give its included hours for each month; the hours over a month are billed after the month with "Bill extra hours".', ('projects',)),
        ('checklist', 'Service checklists you can edit', 'Change the service checklist of an equipment category on screen – the technician\'s visit uses it; the industry pack no longer overwrites it.', ('projects',)),
        ('receipt_long', 'Invoices for the GCC', 'Tax invoices follow the company\'s country: Saudi Arabia in Arabic with the ZATCA QR code, Bahrain and Oman with their VAT, Qatar and Kuwait without VAT.', ('projects',)),
    ]},
    {'version': '1.67.22', 'date': '2026-11-14', 'title': 'Payroll open points closed', 'items': [   # v1.67.22 (pending C3, C7, C11–C14)
        ('account_balance', 'Salary payments in accounting', 'Marking salaries paid posts a journal from the paying account (bank, cash or your own method); a split salary is shown on the payslip.', ('hrms',)),
        ('dark_mode', 'Ramadan in payroll', 'The planned hours of the month count the shorter Ramadan days, and a Ramadan break can be set.', ('hrms',)),
        ('flight', 'Air tickets bought by the company', 'Record a ticket bought by a travel agency, company card or expense claim – taken from the air ticket provision first; family relations can be set.', ('hrms',)),
        ('event_repeat', 'Instalments on weekly pay', 'Loans and advances can take a share of the instalment in every weekly period.', ('hrms',)),
        ('person_off', 'Out of office checks the right', 'A colleague who cannot approve is refused; HR and the mobile app can choose "Approvals go to" with a leave request.', ('hrms',)),
        ('calendar_month', 'Monthly inputs per month', 'Figures are kept for their own month – enter next month ahead without the current payroll taking them.', ('hrms',)),
    ]},
    {'version': '1.67.21', 'date': '2026-11-14', 'title': 'Approval rules and notifications per app', 'items': [   # v1.67.21 (item 1.62.8)
        ('approval', 'Approval rules in each app', 'HR, Payroll, Projects, CRM, Property, Maintenance, Asset Management and HSE each have their own Approval rules page: the approval levels and escalation of their requests and their approval flows.'),
        ('notifications', 'Notifications in each app', 'Each app shows its e-mail templates, alerts and the rules that send e-mails or notifications – only its own.'),
        ('fact_check', 'All apps for the administrator', 'Settings › Automation › Approval rules – all apps and Notifications – all apps: one row per app, open an app or show its rules below.'),
    ]},
    {'version': '1.67.20', 'date': '2026-11-13', 'title': 'Import from every screen', 'items': [   # v1.67.20 (1.67.17 import patch merged)
        ('upload_file', 'Import on more screens', 'Customers, contacts, sites, equipment, AMC contracts, projects, tickets, stores and vans, resignations, employees and their details, salaries, air tickets, loans and expenses have an Import button with an Excel template.'),
        ('fact_check', 'Check before import', 'Check now runs the screen\'s own save and undoes it, so the rows it says are ready really import.'),
        ('task_alt', 'Mark a setup step completed', 'Every setup guide step has "Mark as completed"; the checks still open stay as warnings.'),
        ('payments', 'Payroll and leave fixes', 'Gratuity is a provision and no longer paid on the payslip; National Service Leave is for nationals only; and more fixes from the payroll and leave tests.', ('hrms',)),
    ]},
    {'version': '1.67.19', 'date': '2026-11-12', 'title': 'Every field checked', 'items': [   # v1.67.19 (field-by-field check)
        ('tune', 'Your own fields on every form', 'Fields added with "Design this form" now show and save on the newer forms and the time / approval forms too.'),
        ('schedule', 'Dates and times stay as typed', 'A date and time you type (e.g. an announcement\'s "Show from") is kept exactly, no longer 19 minutes off.'),
        ('rule', 'Clear messages', 'Too long text, a wrong e-mail or a number below 0 now gets a message instead of a server error.'),
        ('lock', 'Rights checked on every save', 'A view-only right no longer lets a user add, change or delete attendance devices, punches or records of other employees.', ('hrms',)),
        ('apps', 'Only your apps', 'Settings, the calendar, rights groups, the audit log, API keys and notifications list only what belongs to the apps your company uses.'),
    ]},
    {'version': '1.67.18', 'date': '2026-11-11', 'title': 'One branch filter and dates', 'items': [   # v1.67.18 (checklist open points F15–F17)
        ('filter_alt', 'One branch filter', 'Employees, Leavers, Employee salary, Asset register, Org chart and Daily attendance follow the branches chosen in the top bar.'),
        ('event', 'Dates as dd/mm/yyyy', 'Rosters, schedules and the Audit log show dates as dd/mm/yyyy.'),
        ('translate', 'More Arabic', 'Texts built on the screen (weekdays, counts, report columns) now show in Arabic.'),
    ]},
    {'version': '1.67.17', 'date': '2026-11-11', 'title': 'Fixes from the release checklist', 'items': [   # v1.67.17 (checklist run of 1.67.16)
        ('lock', 'Report files only for those allowed', 'A saved report file opens only for an administrator or the user it was made for; report lists show only your own files.'),
        ('group', 'Users list', 'The list of users and administrators is shown only to those who manage users.'),
        ('event', 'Holiday calendar given twice', 'The same holiday calendar cannot be given twice to the same branch, department, category or employee.'),
        ('insights', 'Service KPIs for Management', 'The Projects Management role now opens Service KPIs and the service reports.'),
        ('badge', 'Give access by branch', 'HR users limited to some branches give access only to the employees of those branches.'),
    ]},
    {'version': '1.67.16', 'date': '2026-11-11', 'title': 'Bug fixes from the 1.67.5 test report', 'items': [   # v1.67.16 (bug list 11/11)
        ('face', 'Face registered in self service', 'Faces an employee registers in My profile now show in the Face and badge register.'),
        ('more_time', 'Late in / early out and overtime', 'Employees ask for late in / early out in Self service; HR adds overtime by hand.'),
        ('request_quote', 'My requests in one place', 'Every self-service request – general, letter, advance, loan, asset, air ticket, late in, resignation – starts from My requests.'),
        ('my_location', 'Recheck and punch photos', 'A recheck shows as waiting until the employee answers; punch photos show for every punch.'),
        ('credit_score', 'Loans ready for a new company', 'Personal and Emergency loan types with a reporting-manager approval are added; "No approval" approves at once.'),
    ]},
    {'version': '1.67.15', 'date': '2026-11-10', 'title': 'Payroll fixes', 'items': [   # v1.67.15 (fixes C10, C3, C14, C11)
        ('payments', 'Held salary at exit', 'A salary still held when an employee leaves is now paid in the final settlement.'),
        ('undo', 'Rejected payslips give everything back', 'Expense reports and carried-over deductions of a rejected or deleted payslip go to the next payslip.'),
        ('account_balance', 'Saudi wage file and salary split', 'The Mudad wage protection file pays only the bank part of a split salary.'),
        ('date_range', 'Monthly inputs preview', 'The preview counts the payroll period (attendance cut-off) and shows it.'),
        ('receipt', 'Recovery journals', 'A recovery settled early or written off now makes its accounting journal.'),
    ]},
    {'version': '1.67.14', 'date': '2026-11-09', 'title': 'Field service, all industry packs and accounting', 'items': [   # v1.67.14 (service releases 2 – 5, billing connectors)
        ('category', 'All 18 industry packs', 'Every service industry now has its own equipment, AMC types, checklists, CRM pipeline and maintenance trades.'),
        ('assignment_turned_in', 'Service report on the phone', 'Technicians start the job, tick the checklist, add parts, get the customer to sign and finish. The report is e-mailed to the customer.'),
        ('local_shipping', 'Van stock and parts', 'Parts used come out of the van. AMC parts limits are checked; the rest is chargeable and can be billed from the ticket.'),
        ('insights', 'Service KPIs', 'First-time fix, SLA, preventive visits, technician use and customer rating, with reports to download.'),
        ('sync_alt', 'Invoices to accounting', 'Tax invoices and payments go to ZEO Accounting, and on to Odoo or Zoho Books when connected.'),
    ]},
    {'version': '1.67.13', 'date': '2026-11-09', 'title': 'Service, billing and planners', 'items': [   # v1.67.13 (service, billing, planners)
        ('location_on', 'Sites and equipment', 'Customers have sites with address, GPS and access notes, and equipment per site with warranty and a QR label.'),
        ('verified', 'AMC types and coverage', 'AMC contracts have a type, visits and call-outs a year, and the sites and equipment they cover. Tickets show Warranty, Covered or Chargeable with the reason.'),
        ('category', 'Industry packs', "Pick one or more service industries. IT keeps today's setup; General has every feature with simple lists."),
        ('receipt_long', 'Proforma and tax invoices', 'Milestones and AMC lines go from PI to tax invoice with VAT, payments and follow-ups. Billing and collections shows what is due.'),
        ('event_available', 'Collection planner', 'Plan collections from opening balances, CRM, projects and AMC. Follow-ups go to the To-do list; the report adds them up.'),
        ('calendar_month', 'Support planner', 'Plan support jobs by day and person. The person gets the ticket and a notice, and can open the whole job.'),
    ]},
    {'version': '1.67.12', 'date': '2026-11-09', 'title': 'Effective dates and GPSSA first insured', 'items': [   # v1.67.12 (effective)
        ('event', 'Changes from a date', 'Leave policies, leave types, overtime, gratuity, air tickets, pay structures and attendance rules can change from a set date, with a history of changes.'),
        ('account_balance', 'GPSSA old or new law', 'Enter the date an Emirati was first insured. The payroll uses the old or new pension law from that date.'),
        ('beach_access', 'First-year leave and negative balance', 'First-year leave is worked out again from the joining date. Leave types can set how far below zero a balance may go.'),
        ('flight', 'Probation and air tickets', 'The confirmation date follows the probation. End of service shows only the unused part of the air ticket.'),
    ]},
    {'version': '1.67.11', 'date': '2026-11-09', 'title': 'Loans, advances and deduction limits', 'items': [   # v1.67.11 (loans)
        ('account_balance', 'Monthly deduction limit', 'For UAE companies, total deductions in a month stop at 50% of the wage. Anything above that moves to next month, with the reason on the payslip.'),
        ('rule', 'Loan type rules', 'Loan types set the highest amount and months, who may ask, and how many open loans an employee can have.'),
        ('payments', 'Pay out, prepay, skip and write off', 'Loans can be paid out, partly prepaid, moved by a month or written off with a second approval.'),
        ('savings', 'Advance limits and settlement recovery', 'Advances have a limit, one a month and instalments. Open balances are recovered from the final settlement in a set order.'),
    ]},
    {'version': '1.67.10', 'date': '2026-11-09', 'title': 'Regression tests and payroll fixes', 'items': [   # v1.67.10 (regression)
        ('calculate', 'Payroll runs can be recalculated', 'Recalculate and Delete on a calculated payroll run work again and give back loans, advances and inputs.'),
        ('payments', 'Payslip currency', "Payslips use the company's currency, not the employee's home country."),
        ('event', 'Expiry notices', 'Document expiry notices show dates as dd/mm/yyyy.'),
        ('translate', 'Leave balances in Arabic', 'My leave › How my balances work is fully in Arabic.'),
    ]},
    {'version': '1.67.9', 'date': '2026-11-09', 'title': 'Cleaner screens across every app', 'items': [   # v1.67.9 (screens)
        ('add_box', 'One New button and row actions', 'Every register has one New button at the top right, Edit and Delete on each row, and a selection bar for several rows.'),
        ('toggle_off', 'Inactive instead of delete', 'A record that is in use cannot be deleted; make it inactive instead. Lists filter Active, Inactive or All.'),
        ('view_sidebar', 'New forms', 'Branches, company, departments, designations, categories, users, leave and document types and e-mail templates open in a side panel.'),
        ('calendar_month', 'Dates and Arabic', 'Dates show as dd/mm/yyyy everywhere, list text no longer wraps, and many more screens are fully in Arabic.'),
    ]},
    {'version': '1.67.8', 'date': '2026-11-08', 'title': 'Fixes for calendars, settlements, apps without HR and Arabic screens', 'items': [   # v1.67.8 (fixes)
        ('event_busy', 'Holiday calendars', 'A calendar in use can be made inactive instead of deleted; unused calendars can be deleted.'),
        ('receipt_long', 'Final settlement', 'Your own settlement page sits below the top bar, and the Arabic print uses Arabic wording throughout.'),
        ('apps', 'Companies without HR', 'Accounting settings, partner roles and set-up wizards follow the apps that are active, without HR errors.'),
        ('translate', 'Arabic screens and e-mails', 'Security e-mails, app settings, imports and printed dates are shown in Arabic with dd/mm/yyyy dates.'),
        ('smartphone', 'Phones and dialogs', 'The phone top bar no longer overlaps, and long dialogs scroll properly.'),
    ]},
    {'version': '1.67.7', 'date': '2026-11-08', 'title': 'Administrators per company, Arabic e-mails and Print buttons', 'items': [   # v1.67.7 (admin)
        ('admin_panel_settings', 'Administrator per company', 'The owner is administrator in every company; other users can be made administrator of one company only, and the last administrator cannot be removed.'),
        ('translate', 'E-mails in your language', 'Sign-in, sign-in code, security and payslip e-mails are sent in each person\'s language, Arabic right to left.'),
        ('print', 'Print buttons', 'Tickets, AMC contracts, permits, incidents, quotations, leases, invoices, receipts and work orders can be printed from their lists and pages.'),
    ]},
    {'version': '1.67.6', 'date': '2026-11-08', 'title': 'Company set-up, app wizards and sign-in security', 'items': [   # v1.67.6 (setup)
        ('shield_lock', 'Sign-in security', 'Each company sees only its own sign-ins and users; sign-in history of 90 days and an e-mail when a sign-in comes from a new place, address or device.'),
        ('tag', 'Numbering for every app', 'Every app with documents gets its numbering series when it is activated; existing numbers are never changed.'),
        ('print', 'Printed documents for every app', 'Tickets, AMC contracts, quotations, leases, invoices, work orders, permits and more have a default printed design.'),
        ('checklist', 'Set-up wizard for every app', 'Projects, CRM, Property, Maintenance, Asset Management, People and HSE are set up step by step before the first transaction.'),
        ('domain', 'Company and branches', 'The first branch takes the company details, logo and financial year; administrators get every branch; one branch is chosen for you.'),
    ]},
    {'version': '1.67.5', 'date': '2026-11-06', 'title': 'Bug fixes and punch from My profile', 'items': [   # v1.67.5 (bugs)
        ('mail', 'Payslip e-mail on approval', 'An approved payslip is e-mailed to the employee with its PDF; the approver sees how many were sent, skipped or failed.'),
        ('event_available', 'Leave fixes', 'Each leave type shows once per employee, maternity leave only for women, Leave Type edit and scrolling fixed, the employee list stays open in the leave request.'),
        ('schedule', 'Shift fixes', 'Create Shift Pattern scrolls on its own, and the shift pattern and employee shift lists show every record correctly.'),
        ('upload_file', 'Employee import fields', 'Title, Arabic and preferred name, card / barcode, parents, visa and work location, city and profile picture in the import file.'),
        ('qr_code_scanner', 'Barcode and face punch', 'Employees can punch in from My profile with their card barcode, the company QR or their registered face.'),
    ]},
    {'version': '1.67.4', 'date': '2026-11-06', 'title': 'Companies, sign-up, apps on their own and shared masters', 'items': [   # v1.67.1–1.67.4
        ('domain_disabled', 'Delete, deactivate and restore', 'Make a company or database inactive, or delete it with a backup download; it is kept 30 days and only the server administrator can restore it.'),
        ('progress_activity', 'Honest sign-up progress', 'The trial sign-up bar follows the real copy of the company, with time left, Try again and contact person, number and country.'),
        ('apps', 'Apps work on their own', 'HR is now an app like the others: each app brings only what it needs, for example Payroll needs HR.'),
        ('badge', 'Employee directory', 'Without HR, employees are kept in Settings › Company › Employee directory and become HR employees when HR is switched on.'),
        ('inventory_2', 'Shared partners, items and locations', 'Projects, assets, expenses, HSE and maintenance use the shared partners, items and locations, ready for Sales, Purchase, Inventory and Accounting.'),
    ]},
    {'version': '1.67.0', 'date': '2026-11-03', 'title': 'Leave, air ticket and attendance rules', 'items': [   # v1.63.0–1.67.0
        ('calendar_view_month', 'Roster grid', 'Plan a whole month of shifts in one grid – drag, patterns, copy last month, conflicts and publish.'),
        ('nights_stay', 'Ramadan hours and night shifts', 'Ramadan hours per year, rest-day chips, 24-hour shifts and night-shift window settings.'),
        ('beach_access', 'Leave rules', 'Give back or extend an approved leave, leave salary before the vacation, sandwich rule, birth date for maternity and parental leave, nursing breaks.'),
        ('flight', 'Air ticket rules', 'Family tickets and fares, monthly accrual and lapse, provision in the accounts, request and policy checks.'),
        ('call_split', 'Salary split', 'Pay one salary through two bank accounts or part in cash; the WPS file carries the WPS part.'),
        ('replay', 'Recovery schedules', 'Recover accommodation, transport, uniform or damage over months with a monthly cap.'),
    ]},
    {'version': '1.62.11', 'date': '2026-11-03', 'title': 'Payroll essentials', 'items': [   # v1.62.11
        ('account_balance', 'Payments for every method', 'WPS files per bank and exchange house, bank transfer, cheque list, cash sheet and your own methods – each file layout can be designed by the company.'),
        ('lock', 'Hold salary and lock periods', 'Hold and release salary, lock a paid month, salary revision with approval, re-hire and pay-date shift.'),
        ('event_busy', 'Out of office', 'Set automatically when an approver\'s leave is approved, a colleague per approval and leave type, and approvals given back when he is back.'),
        ('grid_on', 'Monthly inputs', 'Type days or hours for every employee in one grid or import them from Excel; opening accrued values in bulk.'),
        ('logout', 'End of service settings', 'Gratuity and leave salary options, payroll cycle and month-by-month final salary, HR entries, reset, cancel and a richer print.'),
        ('groups', 'Bulk settlement and pension schemes', 'Final settlement for many leavers at once, password-protected payslips, ADPF and DIFC DEWS per branch.'),
    ]},
    {'version': '1.62.10', 'date': '2026-11-03', 'title': 'Old screens in the new design', 'items': [   # v1.62.10
        ('dashboard_customize', 'Requests and approvals', 'Loan, advance, air ticket and asset request forms in the new design, and one review window to approve, reject or delegate.'),
        ('event_note', 'Leave balances and documents', 'Adjust balances and compensatory leave through the leave ledger; document library and expiring documents in the new design.'),
        ('schedule', 'Attendance and calendars', 'Recheck, face register, shift patterns, employee shifts, weekend and holiday calendars in the new design.'),
        ('account_tree', 'Approval levels', 'One editor for the approval levels and escalation of every request type.'),
        ('tune', 'Setup screens', 'Policies, types, document numbering, e-mail configuration, permissions and the form designers in the new design.'),
        ('check_circle', 'One confirm window', 'Every "are you sure?" question opens the same window in the new design, in English and Arabic.'),
    ]},
    {'version': '1.62.7', 'date': '2026-11-03', 'title': 'Accrue now – pay later', 'items': [   # v1.62.7
        ('savings', 'Accrue now – pay later', 'A salary component (for example on-call or shift allowance) builds up each month outside net pay and is paid in a chosen month or at the final settlement.'),
        ('account_balance_wallet', 'Balances and opening balances', 'See each employee\'s balance and its movements; enter the go-live opening balance.'),
        ('receipt_long', 'Journals and report', 'Monthly accrual to the accrual account (224005), the payout from it, and the Accrued components report.'),
    ]},
    {'version': '1.62.6', 'date': '2026-11-03', 'title': 'Working days and night rules', 'items': [   # v1.62.6
        ('date_range', 'One weekend rule', 'Roster, shift override, shift pattern, then the weekend calendar – the most specific weekend wins everywhere: attendance, leave and payroll.'),
        ('lock', 'Approved leave keeps its days', 'An approved leave is counted again only when its dates or type change, or HR recalculates it.'),
        ('event_repeat', 'Weekend change from a date', 'See the leaves a weekend change affects and choose Recalculate or Keep as approved; paid periods never change.'),
        ('help', 'What decides the working days', 'The employee record and My schedule show which rule decides each day.'),
        ('bedtime', 'Night work', 'Night work without a shift is one day; the UAE night window 22:00–04:00 and the night overtime rate for workers not on shifts, as the law says.'),
    ]},
    {'version': '1.62.5', 'date': '2026-11-03', 'title': 'Leave on days already paid', 'items': [   # v1.62.5
        ('payments', 'Salary already paid', 'A leave on days whose salary is already paid says so (for example "November salary is already paid") instead of saving silently.'),
        ('add_card', 'Add to next month\'s salary', 'HR and payroll choose Cancel or add the pay difference to the next salary – a recovery at most 20 % of the wage a month.'),
        ('event', 'Cut-off dates', 'With a cut-off such as the 25th, leave after it goes to the next payroll without a message.'),
    ]},
    {'version': '1.62.4', 'date': '2026-11-03', 'title': 'Leave fixes', 'items': [   # v1.62.4
        ('event_available', 'First-year leave right', 'Joiners at the end of a month get their 12-day credit; part months and unpaid days count in months 7 to 12; re-hired employees accrue again.'),
        ('swap_horiz', 'Branch leave types', 'Leftover days on another branch\'s leave type move to the employee\'s own branch type, with ledger lines.'),
        ('calculate', 'Exact balances', 'A full year gives exactly the yearly days; "to earn by year end" and the leave liability of past months are right; every change is in the leave ledger.'),
        ('rule', 'Approve fewer days', 'When fewer days are approved, the other days stay unpaid; 0 approved days is refused.'),
        ('logout', 'Leave and the last working day', 'No leave after the last working day; end of service uses the balance on that day, also when it is negative, and the branch annual leave type.'),
        ('timer', 'Short leave in hours', 'Apply for a few hours on one working day; approved paid short leave covers late or early minutes.'),
    ]},
    {'version': '1.62.3', 'date': '2026-11-02', 'title': 'Recommended settings, air ticket and loan fixes', 'items': [   # v1.62.3
        ('account_balance', 'GPSSA by the law of each employee', 'Nationals who joined before 31/10/2023: 5 % employee, 12.5 % employer, salary 1,000–50,000; from that date 11 %, employer 12.5 % (15 % from AED 20,000), salary 3,000–70,000 – all in Payroll › Legal rates.'),
        ('undo', 'Leave pay corrected after a closed payslip', 'Salary paid for leave days that became half or no pay later is recovered with the next payrolls, at most 20 % of the wage a month.'),
        ('shield', 'Net pay kept at 0 or above', 'Recommended: switch on in Payroll controls with deductions at most 50 % of gross; the rest is carried to next month.'),
        ('flight', 'Air tickets paid once', 'No cash payout on a ticket already approved, on another employee\'s or a pending / expired allocation; "every 2 years" respected; one open ticket paid at exit.'),
        ('task_alt', 'Final settlement closes everything', 'Paying a final settlement closes the loans, advances and air tickets it settled and makes the employee inactive.'),
        ('edit', 'Loans changed after deductions', 'A new amount or number of months recovers the rest correctly; Disbursed and In progress loans are deducted.'),
    ]},
    {'version': '1.62.2', 'date': '2026-11-02', 'title': 'Payroll, leave and end of service fixes', 'items': [   # v1.62.2
        ('payments', 'Loans and advances', 'Two loans or two advances in one month are both deducted on one line; the last instalment never takes more than the balance and closes the loan.'),
        ('restore', 'Delete or recalculate a payroll run', 'Advances, air tickets, requests, monthly inputs and leave encashments used by a deleted run come back and are paid once by the new run.'),
        ('event', 'Salary from its date', 'A salary change with a valid-from date applies from that day (split by days inside the month); arrears use the salary valid in each month.'),
        ('account_balance', 'GPSSA deducted once', 'When the statutory GPSSA scheme applies, the older pension formula component is left off the payslip and noted.'),
        ('functions', 'Formulas and pay structures', 'A formula that uses another formula gets its pro-rated amount; each employee uses their own pay structure for the days of the month.'),
        ('trending_down', 'Negative net pay', 'Payroll controls › Net pay and deductions: optionally keep net pay at 0 or above and carry the rest to next month; otherwise a warning shows.'),
        ('sick', 'Sick and maternity pay steps', 'Half-pay and no-pay days are kept by the nightly job and worked out over the whole leave year, also when leaves are approved out of order or cancelled.'),
        ('work_history', 'End of service and provisions', 'Absent days counted once, overtime with the payroll formula, air ticket provision without tickets already taken, year-end lapse on the 31/12 balance.'),
        ('swap_horiz', 'Transfer with a salary change', 'Works also for employees revised before; the new salary applies from the transfer date.'),
    ]},
    {'version': '1.62.1', 'date': '2026-11-02', 'title': 'Screens, lists and forms', 'items': [   # v1.62.1 ui
        ('format_list_bulleted', 'One way on every list', '"+ New" at the top right, Edit and Delete on each row, and a selection bar to delete or export many rows at once.'),
        ('toggle_off', 'Make inactive instead of delete', 'A record already used in transactions cannot be deleted – make it inactive: it leaves the choices for new records and stays in history. Tick several rows to make them inactive (or active again) together.'),
        ('edit_note', 'New-design forms', 'Departments, designations, categories, branches, users, leave types, document types, e-mail templates and New employee open in the new form.'),
        ('domain', 'Company and branches', 'Find a company by name, see the recent ones, tick branches – lists and reports show only the ticked branches.'),
        ('calendar_month', 'Clear values', 'Dates as dd/mm/yyyy, amounts in AED with two decimals, names instead of sign-in names, Yes / No instead of true / false.'),
        ('mark_email_read', 'Send message reaches everyone', 'Messages are e-mailed with your company\'s mail server, also to employees without a login, and each name on To: shows whether the e-mail was sent.'),
        ('content_copy', 'Copy the setup to a new branch', 'A new branch takes the calendars, leave types, approvals and salary components of the branch you choose – or nothing; an existing branch can copy another branch\'s setup again.'),
        ('add_business', 'A new company from an existing one', 'When you create a company, copy the setup of a branch of another company you administer – rename the branch and its code; leave, payroll, calendars, approvals, numbering and settings come along, never people, bank details or transactions.'),
        ('bug_report', 'Tester fixes', 'App launcher tiles, newest employees first, company logos, permission groups in words, assign weekends and holidays, Recalculate, Recheck e-mail and more.'),
    ]},
    {'version': '1.62.0', 'date': '2026-10-26', 'title': 'Security hardening and history cleaning', 'items': [
        ('cleaning_services', 'Log and history retention', 'How long inbox items, notifications, logs and the audit history are kept – preview, Clean now, a nightly job and a zip archive of the audit history removed.'),
        ('how_to_reg', 'Give access', 'Logins for employees without e-mail: a printed slip with a code, a WhatsApp / SMS code, a generated password or the kiosk – never one shared password.'),
        ('verified_user', 'Stronger sign-in', 'Short sign-in tokens, sign-out after idle time, sign-ins bound to the device, country rules and the password asked again before payroll approval, bank changes and exports.'),
        ('account_balance', 'Bank changes need a second person', 'An IBAN changed by HR waits for a second person, and the employee is told about every change.'),
        ('shield', 'Data protection', 'Masked IBAN, ID and salary numbers, export rights and row limits, watermarked PDFs, safe uploads with a virus scan, files only for users of their record.'),
        ('security', 'Security dashboard', 'Users without the authenticator, wrong passwords, sign-ins, API keys, exports and e-mails to administrators about security events.'),
        ('receipt_long', 'Invoices instead of journal vouchers', 'Property invoices, receipts and vendor bills can go to Odoo or Zoho Books as invoices, payments matched to them and bills (Accounting › Settings).'),
        ('table_view', 'Demo and test data workbook', 'Load a whole company from one Excel workbook – six months of requests, approvals, attendance, payroll and billing replayed month by month (load_workbook).'),
    ]},
    {'version': '1.61.0', 'date': '2026-10-26', 'title': 'Security, integration and scheduling', 'items': [
        ('lan', 'Networks allowed and sign-in alerts', 'Limit a company to its own networks; users get an e-mail after a sign-in from a new network and device, and answer "this was me" or "this was not me".'),
        ('api', 'API v1', 'A stable API for integrations with API keys that carry scopes – employees, organisation, leave, attendance (also punches from time clocks) and payslip totals.'),
        ('call_split', 'Split shifts and skills cover', 'Shifts in two or more parts with unpaid time between them; shifts that need skills, with the gaps and who can cover them on the roster.'),
        ('gavel', 'Legal hold, letter versions, insurer file', 'Hold an employee\'s records against deletion; every wording of a letter template is kept; the member file of a medical plan for the insurer.'),
        ('smart_toy', 'HR tickets sorted', 'New HR tickets get a suggested category and priority (built-in rules, or your external AI when switched on).'),
        ('backup', 'Backup command', 'python manage.py zeo_backup makes and checks a backup of the database and the files.'),
    ]},
    {'version': '1.59.0', 'date': '2026-10-25', 'title': 'Legal rules by date', 'items': [
        ('event', 'Statutory rates by date', 'When a contribution or tax rate changes, add the new rates from the day they start – each payroll month uses the rates of its 1st day.'),
        ('gavel', 'Legal rates', 'The GPSSA rates and salary limits ZEO uses, each with a value from a date; without one the built-in figure applies.'),
        ('history_edu', 'Gratuity law changes', 'New gratuity rules from a date in Country policies: the end of service uses the rules of the last working day.'),
        ('replay', 'Re-runs keep their month', 'A re-run of an earlier month, the provisions and the gratuity report use the rules in force on their own date.'),
    ]},
    {'version': '1.58.0', 'date': '2026-10-25', 'title': 'Assignments and matrix reporting', 'items': [
        ('swap_horiz', 'Assignments and secondments', 'An employee can work in a second branch, department, project or acting role at the same time, with a share of the time and a manager.'),
        ('call_split', 'Functional managers', 'A dotted-line manager besides the reporting manager: an approval level of its own, a Dotted line group in My team, the org chart.'),
        ('rate_review', 'Functional input in appraisals', 'The functional manager rates the employee; the reporting manager sees the input and a blended score.'),
        ('pie_chart', 'Cost split and FTE', 'Payroll cost follows the share of each assignment; a report shows who works where and the full-time equivalents by department.'),
    ]},
    {'version': '1.57.0', 'date': '2026-10-25', 'title': 'Careers page and talent pools', 'items': [
        ('public', 'Careers page', 'A public page with your open jobs and an apply form, in English and Arabic – applications arrive in the candidate pipeline.'),
        ('quiz', 'Questions on the apply form', 'Ask yes / no, number or choice questions; applications that miss a needed answer are flagged.'),
        ('rss_feed', 'Job-board feed', 'An XML and JSON feed of the open jobs for LinkedIn, Indeed, Bayt and other job sites.'),
        ('groups', 'Talent pools', 'Keep strong candidates with tags and write to them about new jobs – only those who agreed that you keep their CV.'),
    ]},
    {'version': '1.56.1', 'date': '2026-10-25', 'title': 'Release checklist fixes', 'items': [
        ('lock', 'Files need sign-in', 'Uploaded files open only for signed-in users; company logos stay public.'),
        ('admin_panel_settings', 'Tighter rights', 'A login without a right can no longer create set-up records, export other employees or list every user.'),
        ('account_tree', 'Standard approval chains', 'A new company starts with the reporting manager approving every request type.'),
        ('speed', 'Faster big lists', 'The employee list of a company with 1,280 employees opens in under a second.'),
        ('keyboard', 'Escape closes pop-ups', 'Escape closes the open pop-up on every screen.'),
    ]},
    {'version': '1.56.0', 'date': '2026-10-25', 'title': 'Setup guide', 'items': [
        ('checklist', 'Setup guide', 'A new company step by step to the first payroll: 14 steps and one optional, defaults of the country, checks before each Next, readiness check.'),
        ('tag', 'One numbering pattern', 'One pattern for every document type – type, branch, year and counter – that restarts every year or month.'),
        ('event_available', 'Mid-year go-live', 'Salary paid up to, unpaid days and gratuity start before ZEO – no second salary for a month already paid.'),
        ('mark_email_read', 'Sign-in links', 'Employees choose their own password from an e-mail link – no password in the e-mail.'),
    ]},
    {'version': '1.55.0', 'date': '2026-10-25', 'title': 'Pay calendars, off-cycle runs and arrears', 'items': [
        ('date_range', 'Pay calendars', 'Pay some employees weekly, bi-weekly or semi-monthly once the frequency is switched on in Payroll controls – each period is a normal payroll run.'),
        ('bolt', 'Off-cycle runs', 'Pay a bonus, commission, correction or final settlement outside the monthly payroll.'),
        ('history', 'Arrears', 'A salary change with an earlier effective date: the difference of every payslip since then is paid with the next payslip.'),
    ]},
    {'version': '1.54.0', 'date': '2026-10-25', 'title': 'Single sign-on and Active Directory', 'items': [
        ('key', 'Sign in with Microsoft or Google', 'Your users sign in with the account of your company – Microsoft (Office 365), Google Workspace, another OpenID Connect provider or SAML (ADFS, Okta …).'),
        ('lock', 'Password off', 'Optionally switch off the password for the users of your domain; new employees can get their self-service login at the first sign-in.'),
        ('dns', 'Active Directory', 'On-premises Active Directory: the Windows password is checked by your domain controller, directory groups give ZEO permission groups, and a nightly sync switches off accounts disabled in AD.'),
        ('sync', 'Provisioning (SCIM)', 'Microsoft Entra ID and Okta create, change and switch off ZEO logins themselves.'),
        ('smartphone', 'Phone app', 'The phone app signs in through the phone\'s browser and continues by itself.'),
    ]},
    {'version': '1.53.2', 'date': '2026-10-24', 'title': 'Documents: update the record, upload many files', 'items': [
        ('fact_check', 'Update the employee record', 'Fill from document now compares the passport, visa or Emirates ID with the employee record and saves the values you tick – the change history says which document they came from.'),
        ('drive_folder_upload', 'Upload document files', 'One zip with the scans of many employees: matched by folder and file name, read, checked by you, then imported – and undone in Import history if needed.'),
    ]},
    {'version': '1.53.1', 'date': '2026-10-24', 'title': 'Arabic for the new screens', 'items': [
        ('translate', 'Arabic', 'The screens of 1.49 to 1.53 – sign-in security, out of office, report builder, dashboards, data retention, test company, WhatsApp / SMS, helpdesk and more – and their messages in Arabic.'),
        ('link', 'CRM and Property', 'An opportunity shows the reservation made for it in Property.'),
    ]},
    {'version': '1.53.0', 'date': '2026-10-24', 'title': 'Your own reports and dashboards', 'items': [
        ('table_view', 'Report builder', 'Pick a record type, columns, filters, grouping and totals – the report opens in the report centre and can be scheduled.'),
        ('space_dashboard', 'Dashboards', 'Make dashboards from any report: numbers, bars, a line by month or a short table, private or shared.'),
        ('currency_exchange', 'Payroll in one currency', 'The group sees the payroll of every company in one currency with the exchange rates of the month.'),
        ('science', 'Test company', 'A company with your setup and none of your data, to try changes and train people – e-mails off.'),
        ('privacy_tip', 'Data retention and privacy', 'Anonymise employees who left years ago and export all the data about a person on request.'),
    ]},
    {'version': '1.52.0', 'date': '2026-10-24', 'title': 'Administration and sign-in security', 'items': [
        ('phonelink_lock', 'Authenticator app', 'Sign in with a 6-digit code from Google or Microsoft Authenticator, recovery codes, and the company can require it.'),
        ('password', 'Password rules and lock', 'Length, letters, digits, symbols, expiry and history; the sign-in locks after wrong passwords and HR unlocks it.'),
        ('devices', 'Where you are signed in', 'Every browser and phone you use, and sign out of the others at once.'),
        ('beach_access', 'Out of office', 'While you are away your approvals go to a colleague – also the ones already waiting.'),
        ('schedule_send', 'Scheduled reports', 'Any report e-mailed as Excel or CSV every day, week or month.'),
        ('webhook', 'API keys and webhooks', 'Other systems read ZEO with a key and hear about new and changed records; automations can call a webhook.'),
        ('undo', 'Undo an import', 'Imports remember how the columns of your file match, and an import can be undone.'),
        ('visibility', 'View as a user', 'Administrators see ZEO as a user to help them – read only by default and written to the audit log.'),
        ('monitor_heart', 'System health', 'Database, background jobs, scheduler, e-mail, storage, backups and licence on one page.'),
    ]},
    {'version': '1.51.0', 'date': '2026-10-24', 'title': 'Employee help and messages', 'items': [
        ('contact_support', 'Ask HR', 'Questions to HR by category with answer and solution times; replies, rating and reopening in Self service.'),
        ('event_busy', 'Leave conflicts', 'Colleagues of the same role away, department staffing and blackout periods shown before a leave is sent or approved.'),
        ('chat', 'WhatsApp and SMS', 'Approvals, decisions, payslips and HR answers through your own WhatsApp / SMS provider – optional.'),
        ('tablet', 'Self-service on the kiosk', 'Staff without a phone see payslips and leave balance, ask for leave and ask HR with their ID and PIN.'),
        ('notifications_active', 'Push with your own app', 'Use your Firebase project for push notifications and choose which ones are sent.'),
    ]},
    {'version': '1.50.0', 'date': '2026-10-24', 'title': 'Payroll planning and travel', 'items': [
        ('science', 'Payroll what-if', 'Try an increment or a new allowance on the real payroll before you apply it: the difference per employee, department and component.'),
        ('call_split', 'Cost allocation', 'Split payroll cost over projects and cost centres by percentages or timesheet hours; CSV and posting to accounting.'),
        ('document_scanner', 'Read the receipt', 'Amount, date, VAT and TRN read from the receipt photo; monthly limits, duplicates and claims that differ from the receipt are flagged.'),
        ('flight_takeoff', 'Travel requests', 'Ticket, hotel, per diem and advance in one request; the travel desk books it and the trip shows every step to the settlement.'),
        ('translate', 'English + Arabic payslip', 'Each label in both languages on the same payslip – for all payslips, or downloaded from My payslips.'),
    ]},
    {'version': '1.49.0', 'date': '2026-10-24', 'title': 'Payroll and time', 'items': [
        ('savings', 'Monthly provisions', 'Gratuity, leave salary and air-ticket liability of every employee at each month end, the change on the month before, CSV and posting.'),
        ('credit_score', 'Loans', 'Schedule of paid and planned months, top-up, new instalment, pause until a date and early settlement; My loans for employees.'),
        ('gavel', 'Overtime law of your country', 'UAE, KSA, Oman, Qatar, Kuwait and India rates on the attendance rules; employees see how their overtime was paid.'),
        ('beach_access', 'Leave balances explained', 'How each balance is earned, carried and encashed, what is still to come by the year end and carried days that expire.'),
        ('photo_camera', 'Regularisation with a proof photo', 'A reason list with photo / document and monthly limits; kiosk photos with every punch and a review page for HR.'),
        ('swap_horiz', 'Offer a shift', 'Give your shift to a colleague of the branch who takes it; the manager approves.'),
    ]},
    {'version': '1.48.0', 'date': '2026-10-24', 'title': 'HR operations', 'items': [
        ('gavel', 'Disciplinary and grievance cases', 'Investigation, show-cause notice and the written reply, hearing, decision, appeal – the warning goes to the employee timeline.'),
        ('logout', 'Exit interviews', 'Leavers answer in Self service; reasons for leaving, rehire and recommend show on the HR operations home.'),
        ('event_busy', 'Document expiry hub', 'Every expired and expiring passport, visa, ID, labour card and insurance in one page – start renewals in one click.'),
        ('account_balance', 'PRO services', 'Visas, IDs, labour cards, medicals and company licences with the usual steps of your country, fees and results.'),
        ('assignment_turned_in', 'Asset handover with e-signature', 'Issue and return of laptops, phones and tools, signed by the employee; a signed return closes the allocation.'),
    ]},
    {'version': '1.47.0', 'date': '2026-10-24', 'title': 'Find and move faster', 'items': [
        ('search', 'Search everything', 'Press Ctrl+K (or click the magnifier) to find employees, records of every app, pages and reports.'),
        ('add_circle', 'Create from anywhere', 'The + button creates a to-do, a leave request or a record of any app without hunting for the menu.'),
        ('keyboard', 'Keyboard shortcuts', 'Press ? to see them: / to search, N to create, G then H for home, G then I for the inbox.'),
        ('groups', 'My team', 'Managers get one page: who is in or out today, approvals, expiring documents, goals, birthdays and 1:1 notes.'),
        ('celebration', 'Company wall', 'Birthdays, work anniversaries, new joiners and announcements – with reactions and wishes.'),
        ('tour', 'Guided tours', 'A short walkthrough the first time you open a main page. Start it again from the help button.'),
    ]},
    {'version': '1.46.0', 'date': '2026-10-23', 'title': 'Records and collaboration', 'items': [
        ('forum', 'Threads on notes', 'Reply under a note, react with an emoji and mark the thread resolved.'),
        ('alarm', 'Remind me', 'A reminder on any record arrives in your inbox on the day.'),
        ('mic', 'Voice and photo notes', 'Record a short voice note or take a photo from the note box.'),
        ('functions', 'List totals and colours', 'Totals under the list, colour rules and editing cells in the list.'),
        ('policy', 'Audit log', 'Every change in the company in one page (Settings).'),
        ('print', 'Print any record', 'A PDF of the record with its notes and history.'),
    ]},
    {'version': '1.45.0', 'date': '2026-10-22', 'title': 'Followers, inbox and tags', 'items': [
        ('notifications', 'Follow records', 'Followers get the messages and changes of a record.'),
        ('inbox', 'Inbox', 'Messages, mentions, e-mail replies and approvals in one place.'),
        ('star', 'Starred and recent', 'Star a record to find it again from the launcher.'),
        ('sell', 'Tags', 'Colour tags on any record, filter lists by them.'),
    ]},
]
