"""v1.106.16 – check that the security fixes of the QA 6/16 rounds (1.106.13, 1.106.16) are still in the code.

Two merges of team work dropped or weakened such fixes before. Run it after every merge and on every server after an update:

    python manage.py security_selfcheck            # PASS / FAIL per guard; exit code 1 when one fails
    python manage.py security_selfcheck --roles    # also: companies' own role groups that can see a screen but
                                                   # lost one of its list actions (bulk upload, trigger) in 1.106.16

It only reads – it changes nothing.
"""
import inspect
import sys

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'v1.106.16: check that the security fixes are in place (after a merge or an update).'

    def add_arguments(self, p):
        p.add_argument('--roles', action='store_true', help="list companies' own role groups that lost a list action in 1.106.16")

    def handle(self, *a, **o):
        self.fails = 0
        checks = [
            ('Companies kept apart: setup_zeo makes a later administrator a company administrator only', self._setup_zeo),
            ('Rights tables: nobody changes their own rights, labels matched correctly', self._rights_tables),
            ('HR back-office pages need an HR right', self._backoffice),
            ('List-level actions (bulk uploads, triggers) need the screen\'s right', self._list_actions),
            ('Sign-in: the server asks for the e-mail code; the code needs the password step', self._email_code),
            ('Password reset: wrong codes counted; self-service reset needs the code', self._reset),
            ('AI assistants: managers only their team; payroll / recruitment for HR', self._ai),
            ('Shift requests: a login without an employee does not match every request', self._shift),
            ('Addresses a company enters: never this server itself (unless allowed)', self._outbound),
            ('E-mail templates: restricted engine, no password hash', self._mail),
            ('Audit log: secrets never logged; rows by rights and branch', self._audit),
            ('Manager team page: document numbers masked', self._team),
            ('Bad filter values answer 400, not 500', self._errors),
            ('Standard Payroll Manager role has its two payroll actions', self._payroll_role),
        ]
        for label, fn in checks:
            try:
                ok, why = fn()
            except Exception as e:   # noqa: BLE001
                ok, why = False, f'{type(e).__name__}: {e}'
            self._out(ok, label, why)
        if o.get('roles'):
            self._roles()
        self.stdout.write(self.style.SUCCESS('All security guards are in place.') if not self.fails else
                          self.style.ERROR(f'{self.fails} guard(s) missing – compare with RELEASE-NOTES-1.106.13 / 1.106.16 before going live.'))
        if self.fails:
            sys.exit(1)

    def _out(self, ok, label, why=''):
        if not ok:
            self.fails += 1
        self.stdout.write(f'{"PASS" if ok else "FAIL"}  {label}' + (f'  – {why}' if why and not ok else ''))

    @staticmethod
    def _src(obj):
        return inspect.getsource(obj)

    def _setup_zeo(self):
        from UserManagement.management.commands import setup_zeo
        s = self._src(setup_zeo)
        return ('--system-admin' in s and 'CompanyAdmin.objects.update_or_create' in s), 'setup_zeo has no --system-admin / company-admin path'

    def _rights_tables(self):
        from AccessControl import access as A
        from OrganisationManager.models import UserBranchAccess
        from tenant_users.permissions.models import UserTenantPermissions
        from OrganisationManager.views import permissionviewset
        ok = A.is_rights_model(UserBranchAccess) and A.is_rights_model(UserTenantPermissions) and hasattr(permissionviewset, '_beyond_own')
        return ok, 'is_rights_model / _beyond_own missing or the app label is not lower-cased'

    def _backoffice(self):
        from AccessControl import access as A
        return bool(getattr(A, 'BACKOFFICE_APPS', None)) and 'ESSUserListView' in A.BACKOFFICE_APPS, 'BACKOFFICE_APPS missing'

    def _list_actions(self):
        from AccessControl import access as A
        ok = hasattr(A, 'SELF_SERVICE_LIST_ACTIONS') and 'SELF_SERVICE_LIST_ACTIONS' in self._src(A.ZeoAccess.has_permission)
        return ok, 'ZeoAccess lets list-level actions through the self-service rule'

    def _email_code(self):
        from UserManagement import serializers as S, views as V
        ok = hasattr(S, 'email_code_needed') and "two_factor\": \"email\"" in self._src(S.CustomTokenObtainPairSerializer) \
            and 'email_ticket_ok' in self._src(V.SendOTPView) and 'email_ticket_ok' in self._src(V.VerifyOTPView)
        return ok, 'tokens are given before the e-mail code, or the code works without the password step'

    def _reset(self):
        from UserManagement import views as V
        ok = '_zeo_code_failed' in self._src(V.VerifyResetOTP) and '_ess_code_ok' in self._src(V.ESSResetPassword) \
            and 'is_2fa_verified = True' not in self._src(V.VerifyOTPView)
        return ok, 'reset codes not counted, or the self-service reset works without the code'

    def _ai(self):
        from ZeoAI import views as V
        s = self._src(V.Base.initial)
        return ('set_ids' in s and 'ATTEND, PERF' in s), 'ZeoAI Base.initial lets managers into every assistant'

    def _shift(self):
        from ShiftPlanner import views as V
        return 'me is not None' in self._src(V._visible_req), '_visible_req matches None'

    def _outbound(self):
        from django.conf import settings
        from zeo import outbound
        if str(getattr(settings, 'ZEO_ALLOW_PRIVATE_URLS', '') or '').lower() in ('1', 'true', 'yes', 'on'):
            return True, ''
        return bool(outbound.url_problem('http://127.0.0.1:8000/')), '127.0.0.1 is accepted'

    def _mail(self):
        from zeo import mailtemplate
        from UserManagement.models import CustomUser
        u = CustomUser(username='selfcheck', password='pbkdf2_sha256$selfcheck')   # not saved
        out = mailtemplate.render('{{ u.password }}|{{ u.username }}{% debug %}', {'u': u})
        return ('pbkdf2' not in out and 'selfcheck' in out), f'the password field was printed: {out[:60]}'

    def _audit(self):
        from Chatter import tracking, collab_views
        ok = tracking.SECRET_FIELD.search('key_hash') and 'ADMIN_ONLY_AUDIT' in dir(collab_views) \
            and 'emp_branch_id__in' in self._src(collab_views.AuditView)
        return bool(ok), 'secrets logged, or the audit log not limited by rights / branch'

    def _team(self):
        from Chatter import nav
        return '_see_numbers' in inspect.getsource(nav), 'team document numbers shown to managers'

    def _errors(self):
        from zeo import exceptions
        return 'bad_value' in inspect.getsource(exceptions), 'wrong filter values answer 500'

    def _payroll_role(self):
        from OrganisationManager.signals import PAYROLL_CODES
        return ('change_airticketallocation' in PAYROLL_CODES and 'add_employeeovertime' in PAYROLL_CODES), 'PAYROLL_CODES_1_106_16 missing'

    def _roles(self):
        """own groups (not the standard ones) that can VIEW a screen whose list actions need CHANGE / ADD since 1.106.16"""
        from django.contrib.auth.models import Group
        from django.urls import URLResolver, get_resolver
        from AccessControl.access import STD_ACTIONS, SELF_SERVICE_LIST_ACTIONS, emp_path, user_fields, view_model
        models = {}

        def walk(ps):
            for p in ps:
                if isinstance(p, URLResolver):
                    walk(p.url_patterns)
                    continue
                cls, acts = getattr(p.callback, 'cls', None), getattr(p.callback, 'actions', None)
                if not cls or not acts:
                    continue
                for m, act in acts.items():
                    if m in ('get', 'head', 'options') or act in STD_ACTIONS or act in SELF_SERVICE_LIST_ACTIONS \
                            or act in set(getattr(cls, 'self_service_actions', None) or ()) or getattr(getattr(cls, act, None), 'detail', None):
                        continue
                    try:
                        v = cls(); v.action = act; v.kwargs = {}
                        mdl = view_model(v)
                    except Exception:   # noqa: BLE001
                        mdl = None
                    if mdl is not None and (emp_path(mdl) is not None or user_fields(mdl)):
                        models.setdefault(mdl, set()).add(f'{cls.__name__}.{act}')
        walk(get_resolver().url_patterns)
        standard = {'HR Manager', 'Payroll Manager', 'Company administrators'}
        n = 0
        for g in Group.objects.exclude(name__in=standard).prefetch_related('permissions__content_type'):
            have = {f'{p.content_type.app_label}.{p.codename}' for p in g.permissions.all()}
            for mdl, acts in models.items():
                al, mn = mdl._meta.app_label, mdl._meta.model_name
                if f'{al}.view_{mn}' in have and f'{al}.change_{mn}' not in have:
                    n += 1
                    self.stdout.write(f'ROLE  "{g.name}" sees {mdl._meta.verbose_name} but cannot run: {", ".join(sorted(acts))} '
                                      f'(give it "change {mdl._meta.verbose_name}" if it should)')
        self.stdout.write(f'{n} role / screen pair(s) to look at.' if n else 'No own role lost a list action.')
