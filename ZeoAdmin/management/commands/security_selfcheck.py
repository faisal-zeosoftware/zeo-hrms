"""v1.106.16 – check that the security fixes of the QA 6/16 rounds (1.106.13, 1.106.16, 1.107.2) are still in the code.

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
            # v1.107.2 (security test on 1.107.1)
            ('Single sign-on: a domain of another company\'s logins cannot be taken; directory sync only changes own logins', self._sso),
            ('Sign-in: wrong sign-ins counted per address (password spraying)', self._spray),
            ('Django admin: only from the server itself, wrong passwords counted; the API takes no Django session', self._djadmin),
            ('E-mail template addresses and the attendance report only for the rows of the login', self._rows),
            ('Secret formulas: hidden in the detail of a bill; changed only by the people named', self._secret),
            ('Users: a system administrator changed only by one; the employee link by a company administrator', self._users),
            ('Sign out everywhere / End sign-ins also sign out the phones', self._phones),
            ('Outside links: document links expire; the calendar link stops with the login', self._links),
            ('Location rights: own location access and location control not changed by a limited user', self._locations),
            # v1.107.10 (security test on 1.107.9, done as users on the screens)
            ('Sign-in: an unknown e-mail locks like a real login (no way to learn which e-mails are logins)', self._ghost),
            ('Sales reports and dashboard: a salesperson with own orders only sees only their own', self._sales_own),
            ('Inventory reports and dashboard: a storekeeper sees only the warehouses of their warehouse rights', self._wh_own),
            ('Functional managers, functional reviews, labour rates, employee costs: by the employee\'s branch', self._emp_branch),
            ('Field access on the employee page, the employee list and the employee reports', self._fa_emp),
            # v1.107.14 (security test on 1.107.13)
            ('Store staff in Purchase: orders of their warehouses only, no prices, totals, bills or printed order', self._store_po),
            ('Store staff in Sales: orders to deliver of their warehouses only, no prices, totals, cost or printed order', self._store_so),   # v1.107.15
            ('Record history, record print, audit log and the employee history leave out the fields hidden from the user', self._history_hidden),
            # v1.107.15 (security test on 1.107.14)
            ('Store staff in Sales: their warehouses only, no prices; no printed / e-mailed order with prices (Print as…, pro-forma …)', self._store_print),
            ('Open purchase orders and trainer rates only to the users who work with them; e-mail links only to trusted addresses', self._lists_links),
            ('Enterprise licence: only Adept\'s keys in the code are trusted, never keys from .env', self._licence_keys),
            ('Enterprise licence: tied to this server (machine code), Adept\'s public key in the package', self._licence_server),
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
                          self.style.ERROR(f'{self.fails} guard(s) missing – compare with RELEASE-NOTES-1.106.13 / 1.106.16 / 1.107.2 / 1.107.10 / 1.107.14 / 1.107.15 before going live.'))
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

    def _licence_keys(self):   # v1.107.2 (QA 17, L-01)
        from ZeoLicence import signing
        return 'enterprise' in self._src(signing.public_keys), 'ZEO_LICENCE_PUBLIC_KEYS in .env is trusted on an Enterprise server'

    def _licence_server(self):   # v1.107.2 (QA 17, L-02 / L-03)
        from django.conf import settings
        from ZeoLicence import keys, licence
        if not hasattr(licence, 'machine_code'):
            return False, 'the licence is not tied to the server – a copied server keeps it'
        if str(getattr(settings, 'ZEO_EDITION', '') or '').lower() == 'enterprise' and not keys.ADEPT_PUBLIC_KEYS:
            return False, 'ZeoLicence/keys.py has no Adept public key – no licence file can be accepted (see RELEASE-NOTES-1.107.2, L-03)'
        return True, ''

    def _team(self):
        from Chatter import nav
        return '_see_numbers' in inspect.getsource(nav), 'team document numbers shown to managers'

    def _errors(self):
        from zeo import exceptions
        return 'bad_value' in inspect.getsource(exceptions), 'wrong filter values answer 500'

    def _payroll_role(self):
        from OrganisationManager.signals import PAYROLL_CODES
        return ('change_airticketallocation' in PAYROLL_CODES and 'add_employeeovertime' in PAYROLL_CODES), 'PAYROLL_CODES_1_106_16 missing'

    def _sso(self):
        from ZeoCloud import directory, scim, sso, sso_views
        ok = (hasattr(sso, 'covered') and hasattr(sso, 'foreign_logins') and 'schemas' in self._src(sso.clean_domains)
              and 'O.covered(p, user)' in self._src(directory.provision) and 'O.covered(self.p, u)' in self._src(scim.Base.in_scope)
              and 'covered' in self._src(sso_views.DiscoverView.get) and ', p, schemas)' in self._src(sso_views.ProvidersView.post))
        return ok, 'the domain check, covered() or its use in SCIM / directory / discover is missing'

    def _spray(self):
        from UserManagement import views as V
        import zeo.signin_guard as G
        return ('guarded' in self._src(V.CustomTokenObtainPairView) and 'blocked(' in self._src(V.ValidateCredentialsView.post)
                and hasattr(G, 'failed')), 'zeo.signin_guard not used on the sign-in'

    def _djadmin(self):
        from django.conf import settings
        ok = ('zeo.djadmin.DjangoAdminGuard' in settings.MIDDLEWARE
              and 'rest_framework.authentication.SessionAuthentication' not in settings.REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES'])
        import os
        if os.environ.get('ZEO_API_SESSION_AUTH', '').lower() in ('1', 'true', 'yes'):
            ok = 'zeo.djadmin.DjangoAdminGuard' in settings.MIDDLEWARE
        return ok, 'DjangoAdminGuard missing from MIDDLEWARE or SessionAuthentication still on the API'

    def _rows(self):
        from AccessControl import access as A
        from calendars.views import AttendanceViewSet
        from EmpManagement.views import EmailTemplateViewset
        return (hasattr(A, 'template_recipients') and 'template_recipients' in self._src(EmailTemplateViewset.from_to_list)
                and 'scope_queryset' in self._src(AttendanceViewSet.employee_attendance)), 'from-to-addresses or employee_attendance unscoped'

    def _secret(self):
        from zeo.appkit import engine
        import ZeoMfg.app as MA
        return ('cr.scope_fn(qs, request)' in self._src(engine) and hasattr(MA, '_secret_guard')
                and getattr(MA.app.regs['bomline'].check, '__name__', '') == 'fn'), 'children scope or the secret change guard missing'

    def _users(self):
        from UserManagement.views import RegisterUserAPIView
        from EmpManagement import serializer as ES
        return (hasattr(RegisterUserAPIView, '_refuse_sysadmin') and '_refuse_sysadmin' in self._src(RegisterUserAPIView.deactivate_user)
                and hasattr(ES, '_login_link_problem')), 'system administrator guard or the login-link check missing'

    def _phones(self):
        from ZeoCloud import security as S, security_views as SV
        return ('lock_phones=True' in self._src(SV.SessionsView.post)   # v1.107.2 merged: the phones of the ended sign-ins (QA 16)
                and 'lock_phones=True' in self._src(SV.CompanyUsersView.post)
                and 'lock_phones=True' in self._src(S.end_other_sessions)), 'phones not signed out'

    def _links(self):
        from ZeoMasters import doclinks
        from SelfService.views import CalendarFeedView
        return ('max_age' in self._src(doclinks.read) and 'is_active=True' in self._src(CalendarFeedView.get)), 'document link expiry or calendar check missing'

    def _store_po(self):
        from ZeoPurchase import app as P
        regs = P.app.regs
        ok = (hasattr(P, 'store_q') and 'store_q' in self._src(regs['order'].public) if regs['order'].public else False)
        ok = ok and set(P.PRICE_FIELDS) <= set(regs['order'].restricted) and 'price' in regs['line'].restricted and 'value' in regs['receipt'].restricted
        ok = ok and getattr(regs['order'], 'pdf_restricted', False) and 'store_only' in self._src(P.dashboard)
        # v1.107.15 the print actions (Print as…, Commercial invoice, Print proposal, E-mail) refused too, not only the PDF
        from zeo.appkit import engine as EN
        ok = ok and hasattr(EN, 'priced_doc_refused') and 'priced_doc_refused' in self._src(EN.action_ok)
        return ok, 'store staff see every order to receive with its prices (or print it)'

    def _store_so(self):
        """v1.107.15 (QA): the Sales rule joined in 1.107.14 (as Purchase) was not in the self-check – a later merge could undo it unnoticed."""
        from ZeoSales import app as S
        regs = S.app.regs
        ok = hasattr(S, 'store_q') and regs['order'].public is not None and 'store_q' in self._src(regs['order'].public)
        ok = ok and set(S.PRICE_FIELDS) <= set(regs['order'].restricted) and 'price' in regs['line'].restricted
        ok = ok and getattr(regs['order'], 'pdf_restricted', False) and 'store_only' in self._src(S.app.dashboard)   # the app's dashboard (wrapped for store staff)
        return ok, 'store staff see every sales order with its prices'

    def _history_hidden(self):
        from Chatter import views as CV, collab_views as CC
        from EmployeeProfile import services as ES
        ok = (hasattr(CV, 'hidden_in_history') and 'hidden_in_history' in self._src(CC.PrintView.get) and 'for_model' in self._src(ES.timeline)
              and 'hidden_in_history' in self._src(CC.AuditView.get))
        return ok, 'hidden fields shown in the history / the printed record'

    def _store_print(self):
        from zeo.appkit import engine as E
        from ZeoSales import app as SA
        regs = SA.app.regs
        ok = hasattr(E, 'priced_doc_refused') and 'priced_doc_refused' in self._src(E.action_ok) and 'print_as' in E.PRICED_DOC_ACTIONS
        ok = ok and 'pdf_restricted' in self._src(E.detail) if hasattr(E, 'detail') else ok
        ok = ok and getattr(regs['order'], 'pdf_restricted', False) and set(SA.PRICE_FIELDS) <= set(regs['order'].restricted)
        ok = ok and 'hold_reason' in regs['order'].restricted and 'price' in regs['line'].restricted and 'value' in regs['delivery'].restricted
        return ok, 'store staff print or e-mail the order with its prices'

    def _lists_links(self):
        from DocCapture.views import MetaView
        from LearningPlus.serializers import TrainerSerializer
        from ZeoAdmin import invites as I
        ok = 'allowed &' in self._src(MetaView.get) and 'rate_per_hour' in self._src(TrainerSerializer.to_representation)
        ok = ok and hasattr(I, '_trusted_base') and '_trusted_base(' in self._src(I.app_url)
        return ok, 'purchase orders / trainer rates listed to every member, or an untrusted address in e-mail links'

    def _ghost(self):
        from ZeoCloud import security as S
        from UserManagement import serializers as US
        src = self._src(US)
        return (hasattr(S, 'ghost_fail') and hasattr(S, 'ghost_locked') and src.count('ghost_fail(') >= 4 and src.count('ghost_locked(') >= 2), \
            'unknown e-mails never lock'

    def _sales_own(self):
        from ZeoApps import reports as ZR
        from ZeoSales import app as SA
        return ('own_scoped' in self._src(ZR._sales) and 'own_orders(' in self._src(SA.dashboard)), 'Sales reports ignore "own orders"'

    def _wh_own(self):
        from ZeoApps import reports as ZR
        from ZeoInventory import app as IA
        return ('wh_scope' in self._src(ZR._inventory) and '_wh_limited' in self._src(IA.dashboard)), 'Inventory reports ignore warehouse rights'

    def _emp_branch(self):
        from zeo.appkit.engine import REGISTRY
        need = {('ZeoHR', 'matrix'), ('ZeoHR', 'functional_review'), ('ZeoJobCost', 'empcost'), ('ZeoJobCost', 'labourrate')}
        have = {(lbl, k) for lbl, a in REGISTRY.items() for k, r in a.regs.items() if (lbl, k) in need and r.scope_fn is not None}
        return have == {x for x in need if x[0] in REGISTRY}, f'no branch rule on {sorted(need - have)}'

    def _fa_emp(self):
        from EmployeeProfile import record as R
        from DashboardManagement import reports as DR
        return ('strip_emp' in self._src(R.RecordView.get) and 'strip_emp' in self._src(R.DirectoryView.get)
                and 'strip_emp' in self._src(DR.ReportView.get)), 'Field access missing on the employee page / list / reports'

    def _locations(self):
        from OrgStructure import location_views as LV
        return ('your own location access' in self._src(LV.LocationAccessView.put)
                and 'can change location control' in self._src(LV.LocationControlView.put)), 'location guards missing'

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
