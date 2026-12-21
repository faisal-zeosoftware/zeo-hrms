from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from dateutil.relativedelta import relativedelta
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Avg, Count, Q
from django.utils import timezone

import logging

from zeo.module_helpers import notify
from .models import Certificate, Course, Nomination, ParticipantResult, TrainingBond, TrainingNeed, TrainingSession


log = logging.getLogger(__name__)


def plus_hook(name, *args, **kwargs):
    """Calls LearningPlus.services.<name> when the LearningPlus app is installed (attendance sheet, skills ...)."""
    if not apps.is_installed('LearningPlus'):
        return None
    from LearningPlus import services as plus
    fn = getattr(plus, name, None)
    return fn(*args, **kwargs) if fn else None


def ld_users(employee=None):
    """L&D / HR users of this company (group right change_nomination), limited to the employee's branch
    when they have branch access set; company administrators when nobody holds the right."""
    from django.db import connection
    from tenant_users.tenants.models import UserTenantPermissions
    schema = connection.schema_name
    utps = (_company_perms().filter(groups__permissions__codename='change_nomination', profile__is_active=True,
                                                 profile__tenants__schema_name=schema).select_related('profile').distinct())
    users = [p.profile for p in utps]
    branch = getattr(employee, 'emp_branch_id_id', None) if employee is not None else None
    if branch and users:
        from OrganisationManager.models import UserBranchAccess
        out = []
        for u in users:
            allowed = set(UserBranchAccess.objects.filter(user=u).values_list('branch', flat=True))
            if not allowed or branch in allowed:
                out.append(u)
        users = out
    if not users:
        from ZeoCloud.companyadmin import admin_q   # v1.67.7 (admin) administrators of THIS company (was the shared flag)
        users = [p.profile for p in _company_perms().filter(admin_q(schema), profile__is_active=True,
                                                                          profile__tenants__schema_name=schema).select_related('profile').distinct()]
    seen, out = set(), []
    for u in users:
        if u.id not in seen:
            seen.add(u.id)
            out.append(u)
    return out


def leave_clash(employee, session):
    if not apps.is_installed('calendars'):
        return None
    try:
        Leave = apps.get_model('calendars', 'employee_leave_request')
    except LookupError:
        return None
    clash = Leave.objects.filter(employee=employee, status='approved', start_date__lte=session.end_date,
                                 end_date__gte=session.start_date).first()
    return clash


@transaction.atomic
def nominate(session, employee, nominated_by='manager', reason='', need=None, user=None, allow_clash=False, is_ld=False):
    if session.status not in ('published', 'draft'):
        raise ValidationError("Nominations are closed for this session.")
    # L&D / HR may add late or retroactive nominations (e.g. recording attendance after a session)
    if session.nomination_deadline and _zt_today() > session.nomination_deadline and not is_ld:
        raise ValidationError("The nomination deadline has passed.")
    if Nomination.objects.filter(session=session, employee=employee).exists():
        raise ValidationError(f"{employee} is already nominated for this session.")
    clash = leave_clash(employee, session)
    if clash and not allow_clash:
        raise ValidationError(f"{employee} has approved leave from {clash.start_date} to {clash.end_date}.")
    nom = Nomination.objects.create(
        session=session, employee=employee, nominated_by=nominated_by, reason=reason, need=need, created_by=user,
        bond_required=session.bond_required,
        manager_status='approved' if nominated_by in ('manager', 'hr', 'auto') else 'pending')
    if need:
        need.status = 'nominated'
        need.save(update_fields=['status'])
    if nom.manager_status == 'pending':
        notify(user=employee.emp_reporting_manager, title="Training nomination", notification_type='learning',
               message=f"{employee} asked to attend {session.course.title} ({session.code}).")
    return nom


def _try_confirm(nom):
    if nom.manager_status != 'approved' or nom.ld_status != 'approved':
        return
    if nom.bond_required and not nom.bond_accepted_on:
        nom.seat_status = 'pending'
        return
    taken = nom.session.nominations.filter(seat_status='confirmed').exclude(pk=nom.pk).count()
    nom.seat_status = 'confirmed' if taken < nom.session.seats else 'waitlist'


def _open_level(nom, level):
    """v1.107.3 (QA 8/16 follow-up): a level is decided once; a cancelled / rejected nomination is not approved afterwards."""
    if level not in ('manager', 'ld'):
        raise ValidationError("level must be 'manager' or 'ld'.")
    if nom.seat_status == 'cancelled' or 'rejected' in (nom.manager_status, nom.ld_status):
        raise ValidationError("This nomination is rejected or cancelled – nominate again if needed.")
    if getattr(nom, f'{level}_status') != 'pending':
        raise ValidationError("The manager has already decided this nomination." if level == 'manager' else "L&D has already decided this nomination.")


@transaction.atomic
def approve(nom, level, user=None):
    nom = type(nom).objects.select_for_update().get(pk=nom.pk)
    _open_level(nom, level)
    if level == 'manager':
        nom.manager_status = 'approved'
    else:
        if nom.manager_status != 'approved':
            raise ValidationError("Manager approval is needed first.")
        nom.ld_status = 'approved'
    _try_confirm(nom)
    nom.save()
    if level == 'manager' and nom.ld_status == 'pending':
        # second level: tell L&D / HR the nomination is waiting for them
        for u in ld_users(nom.employee):
            notify(user=u, title="Nomination awaiting L&D approval", notification_type='learning',
                   message=f"{nom.employee} - {nom.session.course.title} ({nom.session.code}) was approved by the manager and needs L&D approval.")
    if nom.bond_required and nom.ld_status == 'approved' and not hasattr(nom, 'bond'):
        TrainingBond.objects.create(employee=nom.employee, course=nom.session.course, session=nom.session, nomination=nom,
                                    amount=nom.session.effective_cost or 0, start_date=nom.session.end_date)
        notify(employee=nom.employee, title="Training bond", notification_type='learning',
               message=f"Please accept the training bond for {nom.session.course.title} to confirm your seat.")
    if nom.seat_status == 'confirmed':
        notify(employee=nom.employee, title="Training confirmed", notification_type='learning',
               message=f"Your seat in {nom.session.course.title} on {nom.session.start_date} is confirmed.")
    return nom


@transaction.atomic
def reject(nom, level, reason, user=None):
    if not (reason or '').strip():
        raise ValidationError("A reason is required.")
    nom = type(nom).objects.select_for_update().get(pk=nom.pk)
    _open_level(nom, level)
    setattr(nom, 'manager_status' if level == 'manager' else 'ld_status', 'rejected')
    nom.seat_status, nom.rejection_reason = 'cancelled', reason
    nom.save()
    _promote_waitlist(nom.session)
    notify(employee=nom.employee, title="Training nomination rejected", notification_type='learning',   # v1.107.3: the employee is told why
           message=f"Your nomination for {nom.session.course.title} ({nom.session.code}) is rejected: {reason}")
    return nom


def _promote_waitlist(session):
    free = session.seats - session.nominations.filter(seat_status='confirmed').count()
    for w in session.nominations.filter(seat_status='waitlist').order_by('created_at', 'pk')[:max(free, 0)]:
        w.seat_status = 'confirmed'
        w.save(update_fields=['seat_status'])


@transaction.atomic
def accept_bond(bond, user=None):
    if bond.status != 'pending':
        raise ValidationError("This bond is not pending acceptance.")
    bond.status, bond.accepted_on = 'active', timezone.now()
    bond.save()
    if bond.nomination:
        bond.nomination.bond_accepted_on = bond.accepted_on
        _try_confirm(bond.nomination)
        bond.nomination.save()
    return bond


@transaction.atomic
def close_session(session, user=None):
    if session.status in ('completed', 'cancelled'):
        raise ValidationError("Session already closed.")
    if session.end_date and session.end_date > _zt_today():   # v1.106.13 (QA 13) the certificates are dated the last day of the session
        from Translations.i18n import tr
        raise ValidationError(tr('The session ends on {0} – close it on or after that day (its certificates would be issued on a day still to come).',
                                 f'{session.end_date:%d/%m/%Y}'))
    issued = failed = 0
    course = session.course
    try:  # date-wise attendance sheet (LearningPlus) -> attendance % on each result
        with transaction.atomic():
            plus_hook('sync_attendance', session.id)
    except Exception:
        log.exception('attendance sheet sync failed for %s', session.code)
    passed_noms = []
    for nom in session.nominations.filter(seat_status='confirmed').select_related('employee'):
        result, _ = ParticipantResult.objects.get_or_create(nomination=nom)
        result.evaluate()
        result.save()
        if result.passed:
            expiry = session.end_date + relativedelta(months=course.certificate_validity_months) if course.certificate_validity_months else None
            Certificate.objects.get_or_create(
                employee=nom.employee, session=session,
                defaults={'course': course, 'title': course.title, 'issued_on': session.end_date, 'expiry_date': expiry,
                          'issued_by': course.provider or 'Internal', 'certificate_number': f"{session.code}-{nom.employee.emp_code}"})
            TrainingNeed.objects.filter(employee=nom.employee, course=course).exclude(status__in=('completed', 'cancelled')).update(status='completed')
            passed_noms.append(nom)
            issued += 1
        else:
            TrainingNeed.objects.get_or_create(
                employee=nom.employee, course=course, status='identified',
                defaults={'need': f"Repeat: {course.title}", 'source': 'compliance', 'priority': 'high',
                          'source_reference': f"Not passed in {session.code}"})
            failed += 1
    session.status = 'completed'
    session.save(update_fields=['status'])
    skills = 0
    try:  # skills gained by the participants who passed (LearningPlus course skills)
        with transaction.atomic():
            for nom in passed_noms:
                skills += plus_hook('skills_from_course', nom.employee_id, course, source='course', ref=session.code) or 0
    except Exception:
        log.exception('skill update failed for %s', session.code)
    return {'certificates_issued': issued, 'not_passed': failed, 'skills_updated': skills}


def expiry_scan(days=60):
    """Creates compliance needs for certificates expiring within `days` (run daily via celery beat or manually)."""
    limit = _zt_today() + relativedelta(days=days)
    created = 0
    for cert in Certificate.objects.filter(expiry_date__isnull=False, expiry_date__lte=limit, course__isnull=False).select_related('employee', 'course'):
        newer = Certificate.objects.filter(employee=cert.employee, course=cert.course, issued_on__gt=cert.issued_on).exists()
        if newer:
            continue
        _, was = TrainingNeed.objects.get_or_create(
            employee=cert.employee, course=cert.course, source='compliance', status='identified',
            defaults={'need': f"Renew: {cert.title} (expires {cert.expiry_date})", 'priority': 'high',
                      'target_date': cert.expiry_date})
        created += int(was)
    return created


def summary():
    today = _zt_today()
    certs = Certificate.objects.all()
    # renewed (superseded) certificates are history, not compliance items
    renewed_ids = [c.id for c in certs.filter(course__isnull=False).select_related('course') if c.superseded]
    certs = certs.exclude(id__in=renewed_ids)
    results = ParticipantResult.objects.all()
    return {
        'needs_open': TrainingNeed.objects.exclude(status__in=('completed', 'cancelled')).count(),
        'needs_by_source': list(TrainingNeed.objects.values('source').annotate(count=Count('id')).order_by('-count')),
        'sessions_upcoming': TrainingSession.objects.filter(start_date__gte=today, status__in=('published', 'draft')).count(),
        'sessions_completed': TrainingSession.objects.filter(status='completed').count(),
        'certificates_valid': certs.filter(Q(expiry_date__isnull=True) | Q(expiry_date__gt=today + relativedelta(days=60))).count(),
        'certificates_expiring': certs.filter(expiry_date__gte=today, expiry_date__lte=today + relativedelta(days=60)).count(),
        'certificates_expired': certs.filter(expiry_date__lt=today).count(),
        'bonds_active': TrainingBond.objects.filter(status='active').count(),
        'pass_rate': round(results.filter(passed=True).count() * 100 / results.exclude(passed__isnull=True).count(), 1) if results.exclude(passed__isnull=True).exists() else None,
        'avg_feedback': results.aggregate(v=Avg('feedback_rating'))['v'],
        'training_cost': float(sum(((s.effective_cost or 0) * s.confirmed_count() for s in
                                    TrainingSession.objects.filter(status='completed').select_related('course')), 0)),
    }



def _company_perms():   # v1.22.0: only the users of the open company (see AccessControl.access.company_perms)
    from AccessControl.access import company_perms
    return company_perms()
