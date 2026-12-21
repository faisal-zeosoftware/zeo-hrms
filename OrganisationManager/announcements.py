"""v1.13.0 – which announcements an employee receives.

An announcement reaches an employee when
  * the employee is one of its specific employees, or
  * it has no specific employees and the employee matches every target it has
    (branches, departments, designations, categories – an empty target means "all").
An announcement without any target goes to the whole company.
Scheduled announcements appear from `schedule_at`; expired ones (`expires_at`) are hidden.
"""
from django.db.models import Count, Q
from django.utils import timezone


TARGET_RELATIONS = ('specific_employees', 'branches', 'department', 'designation', 'category')


def announcement_targets():
    """v1.16.0 (D15): {announcement id: {relation: set of target ids}} – read once (one query per relation table); a list of
    employees passes it to announcements_for for every employee."""
    from .models import Announcement
    out = {a: {r: set() for r in TARGET_RELATIONS} for a in Announcement.objects.values_list('id', flat=True)}
    for rel in TARGET_RELATIONS:
        f = Announcement._meta.get_field(rel)
        through = f.remote_field.through
        for a_id, x_id in through.objects.values_list(f.m2m_column_name(), f.m2m_reverse_name()):
            if a_id in out:
                out[a_id][rel].add(x_id)
    return out


def announcements_for(employee, include_expired=False, now=None, targets=None):
    from .models import Announcement
    now = now or timezone.now()
    # v1.16.0 (D15): the rule below was one SQL statement joining the five target tables with counts – 0.4 s per employee
    # (the employee list took ~25 s for 56 employees). Same rule, worked out from the target ids:
    #   direct   = the employee is one of the specific employees
    #   targeted = no specific employees, and for every target (branches, departments, designations, categories)
    #              the target is empty or holds the employee's value
    targets = announcement_targets() if targets is None else targets
    dims = (('branches', employee.emp_branch_id_id), ('department', employee.emp_dept_id_id),
            ('designation', employee.emp_desgntn_id_id), ('category', employee.emp_ctgry_id_id))
    ids = set()
    for a_id, t in targets.items():
        if employee.pk in t['specific_employees']:
            ids.add(a_id)
        elif not t['specific_employees'] and all(not t[rel] or (value and value in t[rel]) for rel, value in dims):
            ids.add(a_id)
    out = Announcement.objects.filter(id__in=ids)
    out = out.filter(Q(schedule_at__isnull=True) | Q(schedule_at__lte=now))
    if not include_expired:
        out = out.filter(Q(expires_at__isnull=True) | Q(expires_at__gte=now))
    return out.order_by('-is_sticky', '-created_at')


def audience(announcement):
    """Active employees an announcement reaches (for read counts)."""
    from EmpManagement.models import emp_master
    emps = emp_master.objects.filter(is_active=True)
    spec = list(announcement.specific_employees.values_list('id', flat=True))
    if spec:
        return emps.filter(id__in=spec)
    for rel, field in (('branches', 'emp_branch_id'), ('department', 'emp_dept_id'), ('designation', 'emp_desgntn_id'), ('category', 'emp_ctgry_id')):
        ids = list(getattr(announcement, rel).values_list('id', flat=True))
        if ids:
            emps = emps.filter(**{f'{field}__in': ids})
    return emps


# ------------------------------------------------------------------------------------------------ v1.107.2 (QA 8/16) sending
# The e-mail of a new announcement began "Dear <the announcement's text>,", went to whole branches (a notice for one department
# reached every employee of its branch, and one for a department only reached nobody), put every recipient's personal address in one
# To: line, and went out at once even for an announcement scheduled for next week. Now: the employees the announcement is for (the
# same rule as the screen), each their own e-mail ("Dear Ali"), a bell for each, at the time it is published; a job sends the
# scheduled ones when their time comes. Each announcement is sent once (CompanyOption 'announcements_sent').
SENT_KEY = 'announcements_sent'


def _sent_ids():
    from ZeoApps.models import CompanyOption
    o = CompanyOption.objects.filter(key=SENT_KEY).first()
    return o, set((o.value or {}).get('ids') or []) if o else set()


def _mark_sent(ids):
    from ZeoApps.models import CompanyOption
    o, have = _sent_ids()
    CompanyOption.objects.update_or_create(key=SENT_KEY, defaults={'value': {'ids': sorted(have | set(ids))[-5000:]}})


def send_announcement(a, now=None):
    """bell + e-mail (when the announcement asks for it) to everyone it is for; returns (bells, e-mails)."""
    import logging
    from django.core.mail import EmailMessage, get_connection
    from EmpManagement.utils import push_bell
    log = logging.getLogger(__name__)
    now = now or timezone.now()
    if a.schedule_at and a.schedule_at > now:
        return 0, 0
    if a.expires_at and a.expires_at < now:
        return 0, 0
    bells = mails = 0
    conn = None
    for e in audience(a).select_related('users', 'emp_branch_id'):
        name = f"{e.emp_first_name or ''} {e.emp_last_name or ''}".strip() or 'colleague'
        if e.users_id:
            push_bell(e.users, f'New announcement: {a.title}', title='Announcement', branch=e.emp_branch_id, source=a)
            bells += 1
        to = (e.emp_company_email or e.emp_personal_email or getattr(e.users, 'email', '') or '').strip()
        if not (a.send_email and to):
            continue
        try:
            conn = conn or get_connection()
            body = (f"Dear {name},\n\n{a.message}\n\n"
                    + (f"This announcement is shown until {timezone.localtime(a.expires_at):%d/%m/%Y}.\n\n" if a.expires_at else '')
                    + "Regards,\nHR")
            m = EmailMessage(('[Important] ' if a.is_sticky else '') + f'Announcement: {a.title}', body, None, [to], connection=conn)
            if a.attachment:
                try:
                    m.attach_file(a.attachment.path)
                except Exception:   # noqa: BLE001 – the file is in the app; the e-mail goes without it
                    pass
            m.send(fail_silently=True)
            mails += 1
        except Exception:   # noqa: BLE001
            log.exception('announcement e-mail')
    return bells, mails


def send_due(ids=None):
    """the announcements whose time has come and that were not sent yet (all, or the ids given)"""
    from .models import Announcement
    o, done = _sent_ids()
    now = timezone.now()
    if o is None and ids is None:
        # first run after the update: what was published before is not sent again
        _mark_sent(Announcement.objects.filter(Q(schedule_at__isnull=True) | Q(schedule_at__lte=now)).values_list('id', flat=True))
        return 0
    qs = Announcement.objects.filter(Q(schedule_at__isnull=True) | Q(schedule_at__lte=now)).exclude(id__in=done)
    if ids is not None:
        qs = qs.filter(id__in=ids)
    n, sent = 0, []
    for a in qs:
        send_announcement(a, now)
        sent.append(a.pk)
        n += 1
    if sent:
        _mark_sent(sent)
    return n


def remind_unread(a):
    """a bell to everyone the announcement is for who has not opened it; returns the number reminded"""
    from EmpManagement.utils import push_bell
    from .models import AnnouncementView
    read = set(AnnouncementView.objects.filter(announcement=a).values_list('employee_id', flat=True))
    n = 0
    for e in audience(a).exclude(id__in=read).select_related('users', 'emp_branch_id'):
        if e.users_id:
            push_bell(e.users, f'Reminder – please read the announcement "{a.title}".', title='Announcement', branch=e.emp_branch_id, source=a)
            n += 1
    return n
