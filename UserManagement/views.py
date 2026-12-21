from zeo.mailguard import essential_mail
from django.shortcuts import render
from django.contrib.auth.models import User,Group,Permission
from .serializers import CustomUserSerializer,CustomTokenObtainPairSerializer,CompanySerializer,DomainSerializer,UserListSerializer,Non_EssUserListSerializer,ValidateCredentialsSerializer,UserAllocatedCompanySerializer,ChangePasswordSerializer
from . models import CustomUser,company,Domain
from . permissions import (IsOwnerOrReadOnly,
                           IsSuperUser,IsEssUserOrReadOnly)
from OrganisationManager.serializer import PermissionSerializer,GroupSerializer
# from . custom_auth import GlobalJWTAuthentication
from rest_framework.response import Response
from rest_framework import status,generics,viewsets,permissions
from rest_framework.permissions import IsAuthenticated,AllowAny,IsAuthenticatedOrReadOnly,IsAdminUser
from rest_framework.decorators import action
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework.views import APIView
from rest_framework import viewsets, filters
from .signals import add_company_to_superusers
from tenant_users.tenants.models import UserTenantPermissions
from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from django_tenants.utils import schema_context
from .models import CustomUser
from .serializers import UserListSerializer
from django.core.exceptions import ValidationError
from django.db.models import Q
from EmpManagement .models import emp_master

# from .permissions import CompanyPermission
from django.http import Http404
# Create your views here.

#usergroups or roles
class RegisterUserAPIView(viewsets.ModelViewSet):
    queryset = CustomUser.objects.all()
    serializer_class = CustomUserSerializer

    def get_serializer_context(self):
        return {'request': self.request}

    def create(self, request, *args, **kwargs):
        """v1.26.0: an e-mail / user name that already has a ZEO login is invited to the chosen companies instead of
        failing with "already exists" (one login works for several companies – like Odoo Online and Zoho)."""
        from . import invites
        d = request.data
        target = invites.existing_login(d.get('email'), d.get('username'))
        if target is None:
            return super().create(request, *args, **kwargs)
        email = str(d.get('email') or '').strip().lower()
        if email and (target.email or '').lower() != email and (target.username or '').lower() != email:
            # only the user name is taken – by another person: a new login needs another user name
            return Response({'username': ['This user name is taken by another login. Choose another user name.']}, status=status.HTTP_400_BAD_REQUEST)
        if target.pk == request.user.pk:
            return Response({'detail': 'This is your own login.'}, status=status.HTTP_400_BAD_REQUEST)
        ids = d.get('tenants') or []
        if not isinstance(ids, (list, tuple)):
            ids = [ids]
        ids = [int(i) for i in ids if str(i).strip().isdigit()]
        if not ids:
            sch = request.query_params.get('schema') or request.headers.get('X-Schema') or ''
            ids = list(company.objects.filter(schema_name=sch).values_list('id', flat=True)) if sch else []
        comps = list(company.objects.filter(pk__in=ids))
        if not comps:
            return Response({'detail': 'This e-mail already has a ZEO login. Choose the company to invite it to.', 'existing': True},
                            status=status.HTTP_400_BAD_REQUEST)
        made, already, refused = invites.create(target, comps, request.user, is_staff=bool(d.get('is_staff')), is_superuser=bool(d.get('is_superuser')))
        if not made:
            if already:
                return Response({'detail': f'{target.email or target.username} already has access to ' + ', '.join(c.name for c in already) + '.',
                                 'existing': True}, status=status.HTTP_409_CONFLICT)
            return Response({'detail': 'You can only invite people to your own companies.'}, status=status.HTTP_403_FORBIDDEN)
        names = ', '.join(i.company.name for i in made)
        msg = (f'{target.email or target.username} already has a ZEO login, so an invitation to {names} was sent. '
               f'The company is added to their login when they accept it on their company list.')
        return Response({'invited': True, 'existing': True, 'detail': msg, 'user_id': target.pk,
                         'invites': [invites.invite_json(i, for_inviter=True) for i in made],
                         'already': [c.name for c in already]}, status=status.HTTP_202_ACCEPTED)

    
    @action(detail=True, methods=['get'])
    def user_permissions(self, request, pk=None):
        user = self.get_object()
        permissions = UserTenantPermissions.objects.filter(profile_id=user.id)
        serializer = PermissionSerializer(permissions, many=True)
        return Response(serializer.data)
    @action(detail=True, methods=['get'])
    def tenants(self, request, pk=None):
        user_profile = self.get_object()
        tenants = user_profile.tenants.exclude(schema_name__startswith='zeo_template')   # v1.106.13 the company template is nobody's company
        try:   # v1.67.1 (companies) inactive and deleted companies are not in the company menu
            from ZeoCloud.lifecycle import live
            tenants = live(tenants)
        except Exception:
            pass

        # v1.28.1: this is the top bar's company / branch menu – it wants the notification counts (the plain
        # /users/api/user/<id>/ no longer computes them unless ?notifications=1)
        class _Q(dict):
            def get(self, k, d=None): return '1' if k == 'notifications' else super().get(k, d)
        class _R:
            query_params = _Q()
            user = request.user
            # v1.37.1: the company logo (ImageField) is rendered as an absolute URL – the stand-in request must offer it
            def build_absolute_uri(self, location=None):
                return request.build_absolute_uri(location)
        serializer = UserAllocatedCompanySerializer(
            tenants.select_related('country', 'currency'),
            many=True,
            context={"user": user_profile, "request": _R()}
        )
        data = serializer.data
        # v1.62.0 ui: the company menu shows each company's apps (name + country + apps)
        try:
            from ZeoApps import services as _ZA
            for row in data:
                try:
                    with schema_context(row.get('schema_name')):
                        row['apps'] = _ZA.active_keys()
                except Exception:
                    row['apps'] = []
        except Exception:
            pass
        return Response(data)
    # @action(detail=True, methods=['get'])
    # def tenants(self, request, pk=None):
    #     user_profile = self.get_object()
    #     tenants = user_profile.tenants.all()

    #     # 🔥 SUPERUSER → ALL branches
    #     if user_profile.is_superuser:
    #         serializer = CompanySerializer(tenants, many=True)
    #     else:
    #         serializer = UserAllocatedCompanySerializer(
    #             tenants,
    #             many=True,
    #             context={"user": user_profile}
    #         )

    #     return Response(serializer.data)
    
    # ---- v1.26.0: a login shared with another ZEO account (invited) is not this administrator's to change or delete.
    # They may give or take away access to their own companies; e-mail, password and the login itself stay the person's.
    LOGIN_FIELDS = ('username', 'email', 'password', 'is_superuser', 'is_staff', 'is_active', 'is_ess')

    def _managed_ids(self, request):
        if request.user.is_superuser:
            return None
        try:
            from ZeoCloud.services import is_platform_admin
            if is_platform_admin(request.user):
                return None
        except Exception:
            pass
        return set(request.user.tenants.values_list('id', flat=True))

    def _foreign(self, request, user):
        """Companies of this login that the requester does not have (empty for a normal user of the account)."""
        mine = self._managed_ids(request)
        if mine is None or user.pk == request.user.pk:
            return set()
        return set(user.tenants.values_list('id', flat=True)) - mine

    def _remove_access(self, request, user):
        # the rights record of a login is shared by all its companies – it stays; the invited rights for these
        # companies (ZeoCloud CompanyAccess) are removed with the access (signal)
        mine = self._managed_ids(request) or set()
        comps = list(user.tenants.filter(id__in=mine))
        user.tenants.remove(*comps)
        return comps

    def update(self, request, *args, **kwargs):
        user = self.get_object()
        refused = self._refuse_sysadmin(request, user)   # v1.107.2
        if refused is not None:
            return refused
        if 'is_active' in request.data and str(request.data.get('is_active')).lower() in ('false', '0', 'no', 'off'):
            refused = self._refuse_last_admin(request, user)   # v1.67.7 (admin) switching off the only administrator
            if refused is not None:
                return refused
        if self._foreign(request, user):
            def same(a, b):
                return str(a if a is not None else '').strip().lower() == str(b if b is not None else '').strip().lower()
            touched = [f for f in self.LOGIN_FIELDS if f in request.data and (
                bool(request.data.get('password')) if f == 'password' else not same(request.data.get(f), getattr(user, f, '')))]
            if touched:
                from Translations.i18n import tr
                return Response({'detail': tr('This login also belongs to another ZEO account. Only its owner can change the e-mail, user name or password; you can change the access to your companies.'),
                                 'shared_login': True, 'fields': touched}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def _last_admin_of(self, request, user):
        """v1.67.7 (admin): the companies (of the requester) where this login is the only administrator – it may not be
        deleted, switched off or taken out of them (a company always keeps an administrator)."""
        try:
            from ZeoCloud import companyadmin as CA
            mine = self._managed_ids(request)
            comps = user.tenants.all() if mine is None else user.tenants.filter(id__in=mine)
            return [c for c in comps if CA.admin_ids(c.schema_name) == {user.pk}]
        except Exception:
            return []

    def _refuse_sysadmin(self, request, user):
        """v1.107.2 (security test on 1.107.1): a company administrator "switched off" the server's system administrator – its access
        to the company was removed. A system administrator (or Adept staff) is changed only by a system administrator."""
        if user.pk == request.user.pk or getattr(request.user, 'is_superuser', False):
            return None
        sys_admin = bool(user.is_superuser)
        if not sys_admin:
            try:
                from ZeoCloud.services import is_platform_admin
                sys_admin = is_platform_admin(user)
            except Exception:   # noqa: BLE001
                sys_admin = False
        if not sys_admin:
            return None
        from Translations.i18n import tr
        return Response({'detail': tr('A system administrator of the server can only be changed by a system administrator.'), 'code': 'system_admin'},
                        status=status.HTTP_403_FORBIDDEN)

    def _refuse_last_admin(self, request, user):
        comps = self._last_admin_of(request, user)
        if not comps:
            return None
        from Translations.i18n import tr
        names = ', '.join(c.name for c in comps)
        return Response({'detail': tr('{0} is the only administrator of {1}. Make another user administrator first.', user.username, names),
                         'code': 'last_admin'}, status=status.HTTP_409_CONFLICT)

    def destroy(self, request, *args, **kwargs):
        user = self.get_object()
        refused = self._refuse_sysadmin(request, user) or self._refuse_last_admin(request, user)   # v1.107.2 / v1.67.7 (admin)
        if refused is not None:
            return refused
        if self._foreign(request, user):
            from Translations.i18n import tr
            comps = self._remove_access(request, user)
            return Response({'detail': tr('Access to {0} removed. The login stays for its other ZEO account.', ', '.join(c.name for c in comps)),
                             'shared_login': True}, status=status.HTTP_200_OK)
        # v1.106.8 fix (field check): Delete on Settings › Users answered "Server error" every time – a login is a shared (tenant_users)
        # profile that refuses a plain delete. It now loses its access to the companies of this account and, with no company left,
        # is switched off (kept for the history of what it did, like tenant_users' own delete_user, which would also delete the
        # companies the login owns).
        from django.db import transaction as _tx
        with _tx.atomic():
            if self._managed_ids(request) is None:   # an administrator of every company: the company open now
                from django.db import connection as _c
                sch = getattr(_c, 'schema_name', 'public') or 'public'
                if sch == 'public':   # v1.107.10 (Bug07_12 #11) the users API runs on the public schema: the company is the one asked for
                    sch = (request.query_params.get('schema') or '').strip() or 'public'
                cur = company.objects.filter(schema_name=sch).first() if sch != 'public' else None
                if cur is None:   # nothing would change – say so instead of a silent 204
                    from Translations.i18n import tr
                    return Response({'detail': tr('Open the company first – the login is removed from the company you are working in.')},
                                    status=status.HTTP_400_BAD_REQUEST)
                user.tenants.remove(cur)
            else:
                self._remove_access(request, user)
            if not user.tenants.exclude(schema_name='public').exists():
                user.is_active = False
                user.save(update_fields=['is_active'])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'])
    def deactivate_user(self, request, pk=None):
        user = self.get_object()
        refused = self._refuse_sysadmin(request, user) or self._refuse_last_admin(request, user)   # v1.107.2 / v1.67.7 (admin)
        if refused is not None:
            return refused
        if self._foreign(request, user):   # v1.26.0: switching off a shared login would lock the person out of their own account
            from Translations.i18n import tr
            comps = self._remove_access(request, user)
            return Response({"message": tr('Access to {0} removed. The login stays for its other ZEO account.', ', '.join(c.name for c in comps)),
                             'shared_login': True}, status=status.HTTP_200_OK)
        user.is_active = False
        user.save()
        # logger.info(f"User {user.username} has been deactivated by {request.user.username}")
        return Response({"message": "User has been deactivated successfully"}, status=status.HTTP_200_OK)

def user_branch_map(schema_name, user_ids):
    """v1.22.0 branch rights: {user id: [(branch id, branch name), ...]} from "User branch access", falling back to the
    branch of the user's employee."""
    from OrganisationManager.models import UserBranchAccess
    out = {}
    user_ids = list(user_ids)
    with schema_context(schema_name):
        for uba in UserBranchAccess.objects.filter(user_id__in=user_ids).prefetch_related('branch'):
            lst = out.setdefault(uba.user_id, [])
            for b in uba.branch.all():
                if (b.id, b.branch_name) not in lst:
                    lst.append((b.id, b.branch_name))
        for e in emp_master.objects.filter(users_id__in=[u for u in user_ids if not out.get(u)], emp_branch_id__isnull=False).select_related('emp_branch_id'):
            if not out.get(e.users_id):
                out[e.users_id] = [(e.emp_branch_id_id, e.emp_branch_id.branch_name)]
    return out


class BranchUserListMixin:
    """v1.22.0 branch rights: branch-restricted back-office users only list users of their branches (by "User branch
    access" or by their employee's branch) and themselves; ?branch=<id> lists the users of one branch."""

    def scope_users(self, qs, schema_name):
        from AccessControl.access import allowed_branches, hr_backoffice
        if not hr_backoffice(self.request):   # v1.56.1: an app role (CRM, Property …) or a self-service login sees only its own login
            return qs.filter(pk=self.request.user.pk)
        mine = allowed_branches(self.request)
        ids = None
        if mine is not None:
            all_ids = list(qs.values_list('id', flat=True))
            bmap = user_branch_map(schema_name, all_ids)
            allowed = {str(b) for b in mine}
            ids = {u for u, brs in bmap.items() if any(str(b) in allowed for b, _ in brs)} | {self.request.user.pk}
        br = self.request.GET.get('branch')
        if br not in (None, ''):
            if not str(br).isdigit():
                return qs.none()
            bmap = user_branch_map(schema_name, qs.values_list('id', flat=True))
            in_branch = {u for u, brs in bmap.items() if any(b == int(br) for b, _ in brs)}
            ids = in_branch if ids is None else (ids & in_branch)
        return qs if ids is None else qs.filter(id__in=ids)

    def get_serializer_context(self):
        ctx_ = super().get_serializer_context()
        ctx_['schema_name'] = self.request.GET.get('schema')
        return ctx_

    def list(self, request, *args, **kwargs):
        # one query for the branches of all listed users (UserListSerializer.branches)
        qs = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(qs)
        rows = page if page is not None else list(qs)
        schema_name = request.GET.get('schema')
        context = self.get_serializer_context()
        context['branch_map'] = user_branch_map(schema_name, [u.pk for u in rows]) if schema_name else {}
        ser = self.get_serializer_class()(rows, many=True, context=context)
        return self.get_paginated_response(ser.data) if page is not None else Response(ser.data)


class TenantUserListView(BranchUserListMixin, generics.ListAPIView):  # v1.22.0 branch rights
    permission_classes = [IsAuthenticated]
    serializer_class = UserListSerializer

    def get_queryset(self):
        # Get the schema name from the request parameters
        schema_name = self.request.GET.get('schema')

        # Ensure the schema name is provided
        if not schema_name:
            raise ValidationError({"error": "Schema name is required"})

        # Use schema_context to access the correct tenant's users
        with schema_context(schema_name):
            # Filter users based on schema_name and only show active users
            qs = CustomUser.objects.filter(
                tenants__schema_name=schema_name,
                is_active=True)  # Filter for users that are active
            # ).exclude(is_ess=True)
            if self.request.GET.get('purpose') == 'approver':
                # v1.86.1 (BUG-007): approvers are the company's own people – the server's support / platform accounts (global
                # superusers that are members of every company) are left out unless they are an employee here
                from EmpManagement.models import emp_master
                from django.db.models import Q
                emp_users = list(emp_master.objects.filter(users__isnull=False).values_list('users_id', flat=True))
                qs = qs.filter(Q(is_superuser=False) | Q(pk__in=emp_users))
        return self.scope_users(qs, schema_name)  # v1.22.0 branch rights

from django.contrib.auth import login

# from .authentication import CentralizedJWTAuthentication
class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer

    def post(self, request, *args, **kwargs):   # v1.107.2 wrong sign-ins per address (zeo.signin_guard)
        from zeo.signin_guard import guarded
        return guarded(TokenObtainPairView.post)(self, request, *args, **kwargs)


class CompanyViewSet(viewsets.ModelViewSet):
    queryset = company.objects.all()
    serializer_class = CompanySerializer

    def get_queryset(self):
        """v1.67.1 (companies): inactive and deleted companies are not listed, opened or changed here."""
        # v1.107.10 (QA 13) the public schema and the company template are not companies: Settings › Company listed them with Edit,
        # and saving the template's row changed every new company's template
        qs = super().get_queryset().exclude(schema_name='public').exclude(schema_name__startswith='zeo_template')
        try:
            from ZeoCloud.lifecycle import live
            return live(qs)
        except Exception:
            return qs

    def update(self, request, *args, **kwargs):
        """v1.67.6 (setup) item 8: the industry type stays while active apps that follow it have records."""
        if 'industry_type' in (request.data or {}):
            obj = self.get_object()
            try:
                from django_tenants.utils import schema_context
                from ZeoApps.industrylock import company_refusal
                with schema_context(obj.schema_name):
                    msg = company_refusal(request.data.get('industry_type') or '')
            except Exception:   # noqa: BLE001
                msg = ''
            if msg:
                return Response({'detail': msg, 'industry_type': [msg], 'locked': True}, status=status.HTTP_409_CONFLICT)
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        """v1.67.1 (companies): a plain DELETE never removes a company (before, it deleted the company row at once – no
        check, no backup). Delete company on Choose a company makes a backup, keeps it 30 days and asks for the name."""
        from Translations.i18n import tr
        return Response({'detail': tr('A company is deleted from Choose a company › ⋯ › Delete company (a backup is made first and it is kept 30 days).')},
                        status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def create(self, request, *args, **kwargs):
        """v1.26.0: the company is created in the background (it took 6–7 minutes inside the request and timed out).
        Answers 202 {job, schema}; poll GET /users/api/company-jobs/<job>/. Send sync=1 to wait (scripts)."""
        if str(request.data.get('demo_level') or '').strip().lower() not in ('', 'none', 'no'):   # v1.106.9 all 14 demo companies: system administrators only
            from DataTools.demo_views import is_system_admin, SERVER_ONLY
            if str(request.data.get('demo_scope') or 'all').strip().lower() != 'one' and not is_system_admin(request):
                from Translations.i18n import tr as _tr
                return Response({'detail': _tr(SERVER_ONLY), 'demo_scope': [_tr(SERVER_ONLY)]}, status=403)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        apps = request.data.get('apps')
        keys = [a.strip() for a in str(apps).split(',') if a.strip()] if apps else ['hrms', 'payroll', 'projects']
        sub = str(request.data.get('sub_industry') or '').strip()[:20]   # v1.105.4 the sub-industry (Construction › MEP …) goes with the apps
        if sub and not any(k.startswith('sub:') for k in keys):
            keys.append('sub:' + sub)
        from DataTools.demo_jobs import sample_level   # v1.106.5 sample data in this company: none / simple / heavy (anyone who may create it)
        if sample_level(request.data.get('sample_data')) and not any(k.startswith('sample:') for k in keys):
            keys.append('sample:' + sample_level(request.data.get('sample_data')))
        if str(request.data.get('coa') or '').strip() == 'minimal' and not any(k.startswith('coa:') for k in keys):   # v1.105.4 the chart choice
            keys.append('coa:minimal')
        from .company_jobs import start, status as job_status
        user = request.user if getattr(request.user, 'is_authenticated', False) else None
        # v1.62.1 (user request 2 Nov): "Starting setup" – standard defaults, or the setup of a branch of a company the user administers
        from ZeoApps.company_copy import check_request, CopyRefused
        try:
            plan = check_request(user, request.data)
        except CopyRefused as e:
            body = {'detail': e.message}
            if e.field:
                body[e.field] = [e.message]
            return Response(body, status=e.status)
        sync = str(request.data.get('sync') or request.query_params.get('sync') or '').lower() in ('1', 'true', 'yes')
        # v1.73.15 demo data: "Do you want demo data?" – the demo companies are made in the background next to this one
        demo_job, demo_err = None, None
        if str(request.data.get('demo_level') or '').strip().lower() not in ('', 'none', 'no'):
            from DataTools.demo_views import may_make, start_from
            if not may_make(request):
                return Response({'detail': 'Only administrators can make demo data.', 'demo_level': ['Only administrators can make demo data.']}, status=403)
        account = None
        if request.data.get('account') not in (None, ''):   # v1.106.16 the full form for a ZEO Cloud account owner
            account, refused = _cloud_account_check(request, keys, serializer.validated_data.get('name') or '')
            if refused is not None:
                return refused
            if account.get('pending') is not None:
                return Response(account['pending'], status=202)
        job, schema = start(dict(serializer.validated_data), keys, user, run_now=sync, copy=plan, account=account)
        if str(request.data.get('demo_level') or '').strip().lower() not in ('', 'none', 'no'):
            try:
                from DataTools.demo_views import start_from
                demo_job, demo_err = start_from(request.data, user)
            except Exception as e:   # noqa: BLE001 – the company is made anyway; demo data can be made later in Choose a company
                demo_err = str(e)[:200]
        if sync:
            st = job_status(job) or {}
            if st.get('state') == 'failed':
                return Response({'error': st.get('error') or 'The company could not be created.', 'job': job}, status=status.HTTP_400_BAD_REQUEST)
            obj = company.objects.filter(pk=st.get('company_id')).first()
            return Response(dict(self.get_serializer(obj).data, job=job, setup=st), status=status.HTTP_201_CREATED)
        return Response({'job': job, 'schema': schema, 'name': serializer.validated_data.get('name'),
                         'demo_job': demo_job, 'demo_error': demo_err,   # v1.73.15
                         'status_url': f'/users/api/company-jobs/{job}/',
                         'message': 'The company is being created. This takes about 1–3 minutes.'}, status=status.HTTP_202_ACCEPTED)

    def perform_create(self, serializer):   # kept for API compatibility (create() above does the work)
        instance = serializer.save()
        apps = self.request.data.get('apps')
        if apps:
            try:
                from ZeoApps.services import setup_new_company
                setup_new_company(instance, [a.strip() for a in str(apps).split(',') if a.strip()],
                                  self.request.user if getattr(self.request.user, 'is_authenticated', False) else None)
            except Exception:
                import logging
                logging.getLogger(__name__).exception('apps of the new company %s', instance.schema_name)


class CompanyCopySourcesView(APIView):
    """v1.62.1 (user request 2 Nov) – GET /users/api/company-copy-sources/ → {companies: [{id, name, schema_name}]}: the companies
    the signed-in user administers, which the Create company form offers under "Copy from an existing company".
    ?company=<id> adds {branches: [{id, name, code}]} of that company (403 when the user does not administer it)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from ZeoApps.company_copy import sources, branches_of, can_administer
        out = {'companies': sources(request.user)}
        cid = request.query_params.get('company')
        if cid:
            c = company.objects.filter(pk=cid).exclude(schema_name='public').first() if str(cid).isdigit() else None
            if c is None or not can_administer(request.user, c):
                return Response({'detail': 'You can copy the setup only from a company you administer.'}, status=status.HTTP_403_FORBIDDEN)
            out['branches'] = branches_of(c)
        return Response(out)


class CompanyJobView(APIView):
    """v1.26.0 – progress of a background company creation."""
    permission_classes = [IsAuthenticated]

    def get(self, request, job):
        from .company_jobs import status as job_status
        st = job_status(job)
        if not st:
            return Response({'detail': 'Unknown or expired job.'}, status=status.HTTP_404_NOT_FOUND)
        if st.get('by') and st.get('by') != request.user.pk and not request.user.is_superuser:
            return Response({'detail': 'Not your job.'}, status=status.HTTP_403_FORBIDDEN)
        return Response({k: v for k, v in st.items() if k != 'by'})
    # permission_classes = [IsAuthenticated]

   

class DomainViewset(viewsets.ModelViewSet):
    queryset=Domain.objects.all()
    serializer_class = DomainSerializer

    def get_queryset(self):
        """v1.67.6 (setup) item 14: the domains of the user's own companies only (the list named every company of the server)."""
        qs = super().get_queryset()
        u = self.request.user
        if getattr(u, 'is_superuser', False):
            return qs
        try:
            from ZeoCloud.services import is_platform_admin
            if is_platform_admin(u):
                return qs
        except Exception:
            pass
        if not getattr(u, 'is_authenticated', False):
            return qs.none()
        return qs.filter(tenant__in=u.tenants.exclude(schema_name='public'))

    def create(self, request, *args, **kwargs):   # v1.67.6 (setup) domains are made with the company, never by hand
        if not request.user.is_superuser:
            return Response({'detail': 'Only a system administrator can add domains.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)



class UserDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, tenant_id):
        # Ensure the user is part of the tenant
        try:
            tenant = company.objects.get(schema_name=tenant_id)
            user = CustomUser.objects.get(id=request.user.id, tenants=tenant)
        except (company.DoesNotExist, CustomUser.DoesNotExist):
            return Response({"detail": "Not found."}, status=404)

        serializer = CustomUserSerializer(user)
        return Response(serializer.data)

class NoEssUerListView(BranchUserListMixin, generics.ListAPIView):  # v1.22.0 branch rights
    permission_classes = [IsAuthenticated]   # v1.22.0 branch rights: was open
    serializer_class = Non_EssUserListSerializer

    def get_queryset(self):
        # Get the schema name from the request parameters
        schema_name = self.request.GET.get('schema')

        # Ensure the schema name is provided
        if not schema_name:
            raise ValidationError({"error": "Schema name is required"})

        # Use schema_context to access the correct tenant's users
        with schema_context(schema_name):
            qs = CustomUser.objects.filter(
                tenants__schema_name=schema_name,
                is_active=True
            ).filter(
                Q(is_ess=False) | Q(is_ess__isnull=True)
            )
        return self.scope_users(qs, schema_name)  # v1.22.0 branch rights

class GroupPermTenantUserListView(BranchUserListMixin, generics.ListAPIView):  # v1.22.0 branch rights
    permission_classes = [IsAuthenticated]
    serializer_class = UserListSerializer

    def get_queryset(self):
        # Get the schema name from the request parameters
        schema_name = self.request.GET.get('schema')

        # Ensure the schema name is provided
        if not schema_name:
            raise ValidationError({"error": "Schema name is required"})

        # Use schema_context to access the correct tenant's users
        with schema_context(schema_name):
            # Filter users based on schema_name and only show active users
            qs = CustomUser.objects.filter(
                tenants__schema_name=schema_name,
                is_active=True  # Filter for users that are active
            )
        return self.scope_users(qs, schema_name)  # v1.22.0 branch rights

class ValidateCredentialsView(APIView):
    def post(self, request):
        from zeo.signin_guard import blocked, failed   # v1.107.2 wrong sign-ins per address
        bad = blocked(request)
        if bad is not None:
            return bad
        serializer = ValidateCredentialsSerializer(data=request.data, context={"request": request})
        if not serializer.is_valid():
            failed(request)
        serializer.is_valid(raise_exception=True)
        serializer.is_valid(raise_exception=True)

        out = {"message": "Credentials correct. Now call /send-otp/.", "user_id": serializer.validated_data["user_id"]}
        try:   # v1.86.1 the e-mail code only on a new device, network (IP address) or country – like Zoho's trusted browsers
            from ZeoCloud import security as _sec
            u = CustomUser.objects.get(pk=out["user_id"])
            why = _sec.signin_risk(u, request)
            out["otp_needed"] = bool(why)
            out["otp_why"] = why
            if not why:
                _sec.touch_signin(u, request)
        except Exception:   # noqa: BLE001 – when in doubt the code is asked
            out["otp_needed"] = True
            out["otp_why"] = ['device']
        return Response(out)
from django.utils import timezone
from django.core.mail import send_mail
import random    
class SendOTPView(APIView):
    @essential_mail   # v1.79.5 sent even when the company e-mails are off
    def post(self, request):
        user_id = request.data.get("user_id")
        # v1.106.13 (security test): the code was sent for any user id, without the password step – the e-mail code then signed in
        # on its own (verify-otp gave the tokens). Now only with the ticket of a correct password (15 minutes).
        from .serializers import email_ticket_ok
        user = CustomUser.objects.filter(id=user_id if str(user_id or '').isdigit() else 0, is_active=True).first()
        if user is None or not email_ticket_ok(user.id, request.data.get("challenge")):
            return Response({"error": "Sign in with your password first."}, status=400)
        _blk = _zeo_code_blocked(user)
        if _blk:
            return Response({"error": _blk}, status=400)

        import secrets
        from django.utils import timezone
        
        otp = secrets.randbelow(900000) + 100000   # v1.106.13 a random number from the system's secure source
        user.otp = str(otp)
        user.otp_created_at = timezone.now()
        user.is_2fa_verified = False
        user.save()

        # v1.67.1 (sign-in code fix): the code was sent from the made-up address "no-reply@example.com" through the server's
        # .env mail account only; mail servers that check the sender refuse it and the screen only said "Try again in a minute".
        # Now: the company's own mail server (Settings › E-mail configuration) with its own address, else the server's default
        # sender; a user without an e-mail address and a refused e-mail get a clear reason.
        if not (user.email or '').strip():
            return Response({"error": "This user has no e-mail address for the sign-in code. Ask your administrator to add one."}, status=400)
        try:
            from django.core.mail import EmailMessage
            from django.db import connection as _dbc
            from zeo.mailguard import essential
            # v1.107.14 (manual test on 1.107.13): the code is asked for at sign-in, before a company is chosen (public schema) – there is
            # no company mail table there, so the server's default was used; a server without its own mailbox (no ZEO_EMAIL_USER) only
            # wrote the code in its log and a staff user could not sign in from a new browser. The company of the user is used then.
            _sch = getattr(_dbc, 'schema_name', 'public') or 'public'
            if _sch == 'public':
                try:
                    _tn = user.tenants.exclude(schema_name='public').order_by('pk').first()
                    _sch = _tn.schema_name if _tn else 'public'
                except Exception:   # noqa: BLE001
                    _sch = 'public'
            from django_tenants.utils import schema_context
            with schema_context(_sch):
                try:
                    from ZeoAdmin.schedules import mail_connection
                    conn, sender = mail_connection()
                except Exception:   # no company mail table here (e.g. the public schema) – the server's default sender
                    from django.core.mail import get_connection
                    from django.conf import settings as _s
                    conn, sender = get_connection(), _s.DEFAULT_FROM_EMAIL
                # v1.67.7 (admin): in the user's own language (Arabic right-to-left in the HTML part), English as the fallback
                from ZeoCloud.mailtext import T, lang_of, message
                _L = lang_of(user, _sch if _sch != 'public' else '')
                with essential():   # a sign-in e-mail: it goes even while the company's notification e-mails are switched off
                    message(T('Your ZEO sign-in code', _L), T('Your sign-in code is {0}. It is valid for 5 minutes. Do not share it.', _L, otp),
                            _L, sender, [user.email], conn).send()
        except Exception as e:
            import logging
            logging.getLogger(__name__).exception('sign-in code e-mail')
            user.otp = None
            user.save(update_fields=['otp'])
            return Response({"error": f"The code could not be e-mailed ({str(e)[:120]}). Ask your administrator to check Settings › E-mail configuration."},
                            status=502)

        return Response({"message": "OTP sent successfully"})
from django.contrib.auth import authenticate
from rest_framework_simplejwt.tokens import RefreshToken
from django.utils import timezone
class VerifyOTPView(APIView):
    def post(self, request):
        user_id = request.data.get("user_id")
        otp = str(request.data.get("otp") or '').strip()

        from .serializers import email_ticket_ok   # v1.106.13 (security test) the code alone no longer signs in: the password step too
        user = CustomUser.objects.filter(id=user_id if str(user_id or '').isdigit() else 0, is_active=True).first()
        if user is None or not email_ticket_ok(user.id, request.data.get("challenge")):
            return Response({"error": "Sign in with your password first."}, status=400)

        _blk = _zeo_code_blocked(user)   # v1.52.0 wrong codes lock the account for a while
        if _blk:
            return Response({"error": _blk}, status=400)
        # validate OTP
        if not user.otp or not otp or user.otp != otp or not user.otp_created_at:
            _zeo_code_failed(user)
            return Response({"error": "Invalid OTP"}, status=400)

        # OTP Expired?
        if user.otp_created_at + timezone.timedelta(minutes=5) < timezone.now():
            return Response({"error": "OTP expired"}, status=400)

        # v1.106.13 the sign-in code is not a password-reset pass (is_2fa_verified opened the self-service reset) – it is not set here
        try:   # v1.86.1 this device, network and country are known now – no code next time from here
            from ZeoCloud.security import trust_signin
            trust_signin(user, request)
        except Exception:
            pass

        # Generate JWT tokens
        refresh = RefreshToken.for_user(user)
        refresh['otp'] = True   # v1.25.0: this login passed the code – the mobile app may then register the phone
        user.otp = None   # v1.52.0 a code works once
        user.save(update_fields=['otp'])
        try:   # v1.52.0 the sign-in session (sign out everywhere)
            from ZeoCloud.security import bind, login_ok
            from ZeoCloud.models import LoginSession
            _sid = ''
            _h = request.META.get('HTTP_AUTHORIZATION', '')
            if _h.startswith('Bearer '):   # the password step's token: the same sign-in continues (no second session)
                try:
                    from rest_framework_simplejwt.tokens import AccessToken
                    _a = AccessToken(_h[7:].strip())
                    if str(_a.get('user_id')) == str(user.pk):
                        _sid = _a.get('sid') or ''
                except Exception:
                    _sid = ''
            _row = LoginSession.objects.filter(sid=_sid, user=user, revoked_at__isnull=True).first() if _sid else None
            if _row is not None:
                refresh['sid'] = _row.sid
                _row.how = 'e-mail code'
                _row.save(update_fields=['how'])
            else:
                bind(refresh, user, request, 'e-mail code')
            login_ok(user)
        except Exception:
            pass

        # TENANTS LIST
        from ZeoCloud.lifecycle import live as _live   # v1.67.1 (companies) inactive / deleted companies are not offered
        _tl = list(_live(user.tenants.all()))
        tenants_data = [
            {
                "id": tenant.id,
                "name": tenant.name,
                "schema_name": tenant.schema_name
            }
            for tenant in _tl
        ]

        tenant_ids = [tenant.schema_name for tenant in _tl]

        # Final Response
        try:   # v1.106.13 what the password step's answer gave (the screens read it after the code now)
            from ZeoCloud import security as _sx
            _extra = {"password_expired": _sx.password_expired(user), "setup_2fa": _sx.needs_2fa(user, _sx.strictest(user))}
        except Exception:
            _extra = {}
        return Response({
            **_extra,
            "must_change_password": bool(getattr(user, 'must_change_password', False)),
            "is_ess": bool(getattr(user, 'is_ess', False)), "is_superuser": bool(user.is_superuser), "email": user.email or '',
            "message": "Login successful",
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user_id": user.id,
            "username": user.username,
            "tenants": tenants_data,   # ➜ ADDED
            "tenant_id": tenant_ids    # ➜ ADDED
        })
class SendResetPasswordOTP(APIView):
    @essential_mail   # v1.79.5 sent even when the company e-mails are off
    def post(self, request):
        from django.core.mail import EmailMessage
        from .utils import generate_otp
        email = request.data.get("email")

        if not email:
            return Response({"error": "Email is required"}, status=status.HTTP_400_BAD_REQUEST)

        user = CustomUser.objects.filter(email__iexact=str(email).strip(), is_active=True).order_by('id').first()
        if user is None:   # v1.106.13 (security test): "No user has this e-mail address" told which addresses have an account
            return Response({"message": "OTP sent successfully"}, status=status.HTTP_200_OK)
        if _zeo_code_blocked(user):
            return Response({"message": "OTP sent successfully"}, status=status.HTTP_200_OK)

        # Generate OTP
        otp = generate_otp()
        user.otp = otp
        user.otp_created_at = timezone.now()
        user.save()

        # Send email
        subject = "Password Reset OTP"
        message = f"Your OTP for resetting password is: {otp}"
        try:
            email_message = EmailMessage(subject, message, to=[user.email])
            email_message.send()
        except Exception as e:   # v1.28.1: a clear answer instead of a server error when the mail server is not set up
            import logging
            logging.getLogger(__name__).exception('reset code e-mail')
            return Response({"error": f"The code could not be e-mailed ({str(e)[:120]}). Ask your administrator to check the e-mail settings."}, status=status.HTTP_502_BAD_GATEWAY)

        return Response({"message": "OTP sent successfully"}, status=status.HTTP_200_OK)

class VerifyResetOTP(APIView):
    def post(self, request):
        email = request.data.get("email")
        otp = request.data.get("otp")

        if not email or not otp:
            return Response({"error": "Email and OTP are required"}, status=status.HTTP_400_BAD_REQUEST)

        user = CustomUser.objects.filter(email__iexact=str(email).strip(), is_active=True).order_by('id').first()
        if user is None:   # v1.106.13 the same answer as a wrong code
            return Response({"error": "The code is wrong or has expired. Ask for a new code."}, status=status.HTTP_400_BAD_REQUEST)
        _blk = _zeo_code_blocked(user)   # v1.106.13 (security test): wrong codes were not counted here – the code could be guessed
        if _blk:
            return Response({"error": _blk}, status=status.HTTP_400_BAD_REQUEST)
        if not user.otp or not user.otp_created_at or str(user.otp) != str(otp).strip() or (timezone.now() - user.otp_created_at).total_seconds() > 600:
            _zeo_code_failed(user)
            return Response({"error": "The code is wrong or has expired. Ask for a new code."}, status=status.HTTP_400_BAD_REQUEST)

        return Response({"message": "OTP verified successfully"}, status=status.HTTP_200_OK)
class ResetPassword(APIView):
    def post(self, request):
        email = request.data.get("email")
        new_password = request.data.get("new_password")
        otp = str(request.data.get("otp") or '').strip()

        user = CustomUser.objects.filter(email__iexact=str(email or '').strip(), is_active=True).order_by('id').first()
        if user is None:   # v1.106.13 the same answer as a wrong code
            return Response({"error": "The code is wrong or has expired. Ask for a new code."}, status=status.HTTP_400_BAD_REQUEST)

        # v1.28.1: the new password is accepted only with the code that was e-mailed (before, the e-mail address alone
        # was enough to set a new password); the code is valid for 10 minutes
        _blk = _zeo_code_blocked(user)   # v1.52.0 wrong codes lock the account for a while
        if _blk:
            return Response({"error": _blk}, status=status.HTTP_400_BAD_REQUEST)
        if not user.otp or not user.otp_created_at or otp != str(user.otp) or (timezone.now() - user.otp_created_at).total_seconds() > 600:
            _zeo_code_failed(user)
            return Response({"error": "The code is wrong or has expired. Ask for a new code."}, status=status.HTTP_400_BAD_REQUEST)
        if not new_password or len(str(new_password)) < 8:
            return Response({"error": "The new password must have at least 8 characters."}, status=status.HTTP_400_BAD_REQUEST)
        _bad = _zeo_password_rules(user, new_password)   # v1.52.0 the company's password rules
        if _bad:
            return Response({"error": _bad}, status=status.HTTP_400_BAD_REQUEST)
        _old = user.password
        user.set_password(new_password)
        _zeo_password_changed(user, _old)
        if hasattr(user, 'must_change_password'):
            user.must_change_password = False
        
        # Clear OTP after successful reset
        user.otp = None
        user.otp_created_at = None
        user.save()

        return Response({"message": "Password reset successful"}, status=status.HTTP_200_OK)
class ChangePasswordView(APIView):

    # permission_classes = [IsAuthenticated]

    def post(self, request):

        serializer = ChangePasswordSerializer(
            data=request.data
        )

        if serializer.is_valid():

            user = request.user

            old_password = serializer.validated_data[
                "old_password"
            ]

            new_password = serializer.validated_data[
                "new_password"
            ]

            if not user.check_password(old_password):
                return Response(
                    {
                        "success": False,
                        "message": "Old password is incorrect."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            _bad = _zeo_password_rules(user, new_password)   # v1.52.0 the company's password rules
            if not _bad and new_password == old_password:   # v1.62.0 a password HR knows cannot be "changed" to itself
                from Translations.i18n import tr
                _bad = tr('Choose a new password – not the one you have now.')
            if _bad:
                return Response({"success": False, "message": _bad}, status=status.HTTP_400_BAD_REQUEST)
            _old = user.password
            user.set_password(new_password)
            _zeo_password_changed(user, _old)

            user.must_change_password = False

            user.save()

            return Response(
                {
                    "success": True,
                    "message": "Password changed successfully."
                },
                status=status.HTTP_200_OK
            )

        return Response(
            serializer.errors,
            status=status.HTTP_400_BAD_REQUEST
        )

def get_ess_employee(emp_code, schema=None):
    """
    v1.106.13 (security test): the employee of THIS code in the company asked for. Before, every company was searched and the
    first match won – employee codes repeat between companies, so the code of another company's employee was sent to the wrong
    person. Without a company, a code found in more than one company finds nobody.
    """
    found = []
    qs = company.objects.exclude(schema_name="public")
    if schema:
        qs = qs.filter(schema_name=schema)
    for tenant in qs:
        try:
            with schema_context(tenant.schema_name):
                employee = (emp_master.objects.select_related("users")
                            .filter(emp_code=emp_code, is_ess=True, is_active=True).first())
                if employee:
                    found.append(employee)
        except Exception:
            continue
    return found[0] if len(found) == 1 else None

from django.core.mail import EmailMessage
from .utils import generate_otp

ESS_SENT = "If the employee code is right, a code was sent to the employee's e-mail address."
ESS_WRONG = "The code is wrong or has expired. Ask for a new code."


def _ess_user(request):
    emp_code = str(request.data.get("emp_code") or '').strip()
    if not emp_code:
        return None, None
    employee = get_ess_employee(emp_code, request.data.get("schema") or request.query_params.get("schema"))
    if employee is None or not employee.users or not employee.users.is_active:
        return employee, None
    return employee, employee.users


class ESSSendResetPasswordOTP(APIView):
    """v1.106.13 (security test): one answer whether or not the code exists; locked accounts get no new code"""

    @essential_mail   # v1.79.5 sent even when the company e-mails are off
    def post(self, request):
        if not request.data.get("emp_code"):
            return Response({"error": "Employee Code is required"}, status=status.HTTP_400_BAD_REQUEST)
        employee, user = _ess_user(request)
        email = (employee.emp_company_email or employee.emp_personal_email) if employee is not None else ''
        if user is None or not email or _zeo_code_blocked(user):
            return Response({"message": ESS_SENT}, status=status.HTTP_200_OK)
        otp = generate_otp()
        user.otp = otp
        user.otp_created_at = timezone.now()
        user.is_2fa_verified = False
        user.save(update_fields=['otp', 'otp_created_at', 'is_2fa_verified'])
        try:
            from Translations.i18n import bilingual as _bi, msg as _m   # v1.106.16 (QA 11) in English and Arabic
            EmailMessage(_bi(_m('Password reset code'), subject=True), _bi(_m('Your code to reset the password is: {0}', otp)), to=[email]).send()
        except Exception:
            import logging
            logging.getLogger(__name__).exception('self-service reset code e-mail')
        return Response({"message": ESS_SENT}, status=status.HTTP_200_OK)


def _ess_code_ok(user, otp):
    if user is None:
        return False
    if _zeo_code_blocked(user):
        return False
    if not user.otp or not user.otp_created_at or str(user.otp) != str(otp or '').strip() or \
            (timezone.now() - user.otp_created_at).total_seconds() > 600:
        _zeo_code_failed(user)   # v1.106.13 wrong codes count (the code could be guessed before)
        return False
    return True


class ESSVerifyResetOTP(APIView):

    def post(self, request):
        if not request.data.get("emp_code") or not request.data.get("otp"):
            return Response({"error": "Employee Code and OTP are required"}, status=status.HTTP_400_BAD_REQUEST)
        _e, user = _ess_user(request)
        if not _ess_code_ok(user, request.data.get("otp")):
            return Response({"error": _zeo_code_blocked(user) if user is not None and _zeo_code_blocked(user) else ESS_WRONG},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response({"message": "OTP verified successfully"}, status=status.HTTP_200_OK)


class ESSResetPassword(APIView):
    """v1.106.13 (security test): the new password needs the e-mailed code itself (10 minutes). Before, a flag set by any earlier
    code check (the sign-in code too) was enough, and it stayed set – the employee code alone then reset the password."""

    def post(self, request):
        new_password = request.data.get("new_password")
        if not request.data.get("emp_code"):
            return Response({"error": "Employee Code is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not new_password:
            return Response({"error": "New password is required"}, status=status.HTTP_400_BAD_REQUEST)
        _e, user = _ess_user(request)
        if not _ess_code_ok(user, request.data.get("otp")):
            return Response({"error": ESS_WRONG}, status=status.HTTP_400_BAD_REQUEST)
        _bad = _zeo_password_rules(user, new_password)   # v1.52.0 the company's password rules
        if _bad:
            return Response({"error": _bad}, status=status.HTTP_400_BAD_REQUEST)
        _old = user.password
        user.set_password(new_password)
        _zeo_password_changed(user, _old)
        user.otp = None
        user.otp_created_at = None
        user.is_2fa_verified = False
        user.must_change_password = False
        user.save()
        return Response({"message": "Password reset successful"}, status=status.HTTP_200_OK)


from .models import company   # v1.22.2


class MyCompaniesView(APIView):
    """v1.22.2 – the companies the signed-in user may open, for the company list after login (light: no notifications).

    GET /users/api/my-companies/ → {user, can_create, companies: [{id, name, schema_name, country, city, industry,
    state_label, logo, apps}]}. Only the user's own companies; nothing about other users.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django_tenants.utils import schema_context
        u = request.user
        labels = dict(company.INDUSTRY_CHOICES)
        out = []
        try:   # v1.67.1 (companies) inactive: only its owner / administrators see it (marked); deleted: nobody
            from ZeoCloud import lifecycle as _life
            _states = _life.state_map()
        except Exception:
            _life, _states = None, {}
        _cos = u.tenants.exclude(schema_name='public').exclude(schema_name__startswith='zeo_template')   # v1.106.13 the company template is nobody's company
        _cos = _cos.select_related('country').order_by('name')
        _a = getattr(request, 'auth', None)   # v1.67.6 (setup) item 14: "view as" – only the company it was started in
        if _a is not None and hasattr(_a, 'get') and _a.get('imp') and _a.get('isch'):
            _cos = _cos.filter(schema_name=_a.get('isch'))
        for c in _cos:
            _st = _states.get(c.schema_name, 'active')
            _mng = bool(_life and _st != 'deleted' and _life.can_manage(u, c))
            if _st == 'deleted' or (_st == 'inactive' and not _mng):
                continue
            if _st == 'inactive':
                _lf = _life.life_of(c, create=False)
                _h = next((h for h in reversed((_lf.history if _lf else []) or []) if h.get('action') == 'made_inactive'), None)
                out.append({'id': c.id, 'name': c.name, 'schema_name': c.schema_name, 'country': getattr(c.country, 'country_name', '') or '',
                            'city': c.city or '', 'industry': labels.get(c.industry_type or '', ''), 'state_label': '', 'logo': '', 'apps': [],
                            'neutralized': False, 'copy_of': '', 'state': 'inactive', 'can_manage': True,
                            'inactive_by': (_h or {}).get('by', ''), 'inactive_at': (_h or {}).get('at', ''),
                            'inactive_db': _st == 'inactive' and not (_lf and _lf.state == 'inactive')})
                continue
            try:   # v1.73.4: still being made in the background – listed with its progress, not opened
                from .company_jobs import creating as _creating
                _mk = _creating(c.schema_name)
            except Exception:
                _mk = None
            if _mk:
                out.append({'id': c.id, 'name': c.name, 'schema_name': c.schema_name, 'country': getattr(c.country, 'country_name', '') or '',
                            'city': c.city or '', 'industry': labels.get(c.industry_type or '', ''), 'state_label': '', 'logo': '', 'apps': [],
                            'neutralized': False, 'copy_of': '', 'state': 'creating', 'can_manage': False, 'creating': _mk})
                continue
            apps, neutral, origin, demo, sample = [], False, '', None, None
            try:
                with schema_context(c.schema_name):
                    from ZeoApps.services import APPS, is_active
                    apps = [a[2] for a in APPS if is_active(a[0])]
                    from ZeoApps.models import CompanyOption   # v1.22.3: test copies
                    opts = {o.key: o.value or {} for o in CompanyOption.objects.filter(key__in=('neutralized', 'duplicated_from', 'demo', 'sample'))}
                    neutral = bool(opts.get('neutralized', {}).get('on'))
                    origin = opts.get('duplicated_from', {}).get('name', '')
                    if opts.get('demo', {}).get('on'):   # v1.73.15 demo data: level and months of the demo company
                        dv = opts['demo']
                        demo = {'level': dv.get('level', ''), 'from': dv.get('from', ''), 'to': dv.get('to', ''), 'made': dv.get('made', '')}
                    if opts.get('sample', {}).get('on'):   # v1.106.5 sample data of the company itself: being added / added / failed
                        sv = opts['sample']
                        if sv.get('state') == 'running':   # v1.106.9 (sweep) a sample job stopped by a restart kept the company closed for ever
                            try:
                                import datetime as _dt
                                _st = _dt.datetime.fromisoformat(str(sv.get('started') or ''))
                                if (_dt.datetime.now() - _st).total_seconds() > 3 * 3600:
                                    sv = dict(sv, state='failed', error='The sample data stopped before it finished – the company can be used.')
                                    CompanyOption.objects.filter(key='sample').update(value=sv)
                            except ValueError:
                                pass
                        sample = {'state': sv.get('state', ''), 'level': sv.get('level', ''), 'rows': sv.get('rows', 0), 'error': sv.get('error', '')}
                        # v1.106.9 a load stopped half-way (worker or server restarted) left "running" for ever: the company kept
                        # "Sample data being added". After 6 hours it is shown as stopped.
                        if sample['state'] == 'running':
                            try:
                                import datetime as _dt
                                st = _dt.datetime.fromisoformat(str(sv.get('started') or ''))
                                if _dt.datetime.now() - st > _dt.timedelta(hours=6):
                                    sample['state'] = 'failed'
                                    sample['error'] = sample['error'] or 'The sample data stopped before it finished.'
                            except ValueError:
                                pass
            except Exception:
                apps = apps or []
            logo = ''
            try:
                logo = request.build_absolute_uri(c.logo.url) if c.logo else ''
            except Exception:
                logo = ''
            out.append({'id': c.id, 'name': c.name, 'schema_name': c.schema_name,
                        'country': getattr(c.country, 'country_name', '') or '', 'city': c.city or '',
                        'industry': labels.get(c.industry_type or '', ''),
                        'state_label': c.country.get_state_label() if c.country_id and hasattr(c.country, 'get_state_label') else '',
                        'logo': logo, 'apps': apps, 'neutralized': neutral, 'copy_of': origin, 'demo': demo, 'sample': sample,   # v1.73.15 demo data; v1.106.5 sample data
                        'state': 'active', 'can_manage': _mng})   # v1.67.1 (companies)
        res = {'user': {'id': u.pk, 'username': u.username, 'email': u.email, 'name': ' '.join(x for x in [u.first_name, u.last_name] if x) if hasattr(u, 'first_name') else ''},
               'can_create': bool(u.is_superuser), 'companies': out}
        try:   # v1.26.0 invitations of this login to other companies
            from ZeoCloud.models import UserInvite
            from .invites import invite_json
            res['invites'] = [invite_json(i) for i in UserInvite.objects.filter(user=u, state='pending').select_related('company', 'invited_by')[:20]]
        except Exception:
            res['invites'] = []
        try:   # v1.23.0 ZEO Cloud: companies grouped by account, the user's role in each, notices, console link
            from ZeoCloud.views import my_companies_extra
            my_companies_extra(request, res)
        except Exception:
            import logging
            logging.getLogger(__name__).exception('cloud company list')
        return Response(res)


def _cloud_owner(u, comp):
    try:
        from ZeoCloud.services import cloud_on
        return bool(cloud_on() and comp is not None and getattr(getattr(comp, 'cloud', None), 'account', None) and comp.cloud.account.owner_id == u.pk)
    except Exception:
        return False


class DuplicateCompanyView(APIView):
    """v1.22.3 – POST /users/api/my-companies/<id>/duplicate/ {name, neutralize} → {job, schema}
    Copies the company with all its data (like Odoo's Duplicate database). Administrators only."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        u = request.user
        src = u.tenants.exclude(schema_name='public').filter(pk=pk).first()
        try:   # v1.23.0 ZEO Cloud: the account owner duplicates within the plan; the copy joins the same account
            from ZeoCloud.views import duplicate_check
            refused = duplicate_check(u, src)
        except Exception:
            refused = None
        if refused is not None:
            return refused
        if not u.is_superuser and not getattr(request, '_cloud_owner_ok', False) and not _cloud_owner(u, src):
            return Response({'detail': 'Only an administrator can duplicate a company.'}, status=403)
        if src is None:
            return Response({'detail': 'Company not found.'}, status=404)
        name = ' '.join(str(request.data.get('name') or '').split())[:100]
        if len(name) < 2:
            return Response({'detail': 'Enter a name for the copy.', 'name': ['Enter a name for the copy.']}, status=400)
        try:   # v1.67.1 (companies) unique among the companies of this user / account only; an inactive source is not copied
            from ZeoCloud import lifecycle as _life
            if not _life.is_live(src.schema_name):
                return Response({'detail': 'This company is inactive – make it active first.'}, status=409)
            from ZeoCloud.models import AccountCompany
            _l = AccountCompany.objects.select_related('account').filter(company=src).first()
            clash = _life.name_clash(name, user=u, account=_l.account if _l else None)
        except Exception:
            clash = company.objects.filter(name__iexact=name).first()
        if clash is not None:
            return Response({'detail': 'A company with this name exists already.', 'name': ['A company with this name exists already.']}, status=400)
        neutral = bool(request.data.get('neutralize', True))
        try:   # v1.105.6 ZEO Cloud: the console approves copies (when switched on); a copy is always a neutralized 14-day test copy
            from ZeoCloud.views import duplicate_request
            from ZeoCloud.services import cloud_on
            sent = duplicate_request(u, src, name)
            if sent is not None:
                return sent
            if cloud_on():
                neutral = True
        except Exception:
            pass
        from ZeoApps.duplicate import start
        job, schema = start(src, name, neutral, u)
        return Response({'job': job, 'schema': schema}, status=202)


class DuplicateStatusView(APIView):
    """v1.22.3 – GET /users/api/my-companies/duplicate/<job>/ → {state: running|done|failed, step, step_no, steps, …}"""
    permission_classes = [IsAuthenticated]

    def get(self, request, job):
        from ZeoApps.duplicate import status
        s = status(job)
        if not s or s.get('by') != request.user.pk:
            return Response({'detail': 'Not found.'}, status=404)
        return Response(s)



class InvitesView(APIView):
    """v1.26.0 – invitations of an existing login.

    GET  /users/api/invites/                      my pending invitations (company list)
    GET  /users/api/invites/?schema=<company>     pending invitations sent by this company (Users screen)
    POST /users/api/invites/<id>/ {action: accept | decline | cancel}
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        from ZeoCloud.models import UserInvite
        from . import invites
        sch = request.query_params.get('schema')
        if sch:
            comp = company.objects.filter(schema_name=sch).first()
            if comp is None or not invites.may_manage(request.user, comp):
                return Response([], status=status.HTTP_200_OK)
            qs = UserInvite.objects.filter(company=comp, state='pending').select_related('user', 'company', 'invited_by')
            return Response([invites.invite_json(i, for_inviter=True) for i in qs[:200]])
        qs = UserInvite.objects.filter(user=request.user, state='pending').select_related('company', 'invited_by')
        return Response([invites.invite_json(i) for i in qs[:50]])

    def post(self, request, pk=None):
        from ZeoCloud.models import UserInvite
        from . import invites
        inv = UserInvite.objects.select_related('company', 'user').filter(pk=pk).first()
        if inv is None:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        a = request.data.get('action')
        try:
            if a == 'accept':
                invites.accept(inv, request.user)
                return Response({'ok': True, 'detail': f'{inv.company.name} was added to your companies.', 'company_id': inv.company_id,
                                 'schema_name': inv.company.schema_name})
            if a in ('decline', 'cancel'):
                invites.answer(inv, request.user, 'declined' if a == 'decline' else 'cancelled')
                return Response({'ok': True})
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_409_CONFLICT)
        return Response({'detail': 'Unknown action.'}, status=status.HTTP_400_BAD_REQUEST)



# ------------------------------------------------------------------ v1.52.0 sign-in security helpers (ZeoCloud.security)
def _zeo_password_rules(user, pw):
    try:
        from ZeoCloud.security import password_problems
        p = password_problems(user, pw)
        return f'The password needs {", ".join(p)}.' if p else ''
    except Exception:
        return ''


def _zeo_password_changed(user, old_hash=None):
    try:
        from ZeoCloud.security import password_changed
        password_changed(user, old_hash)
    except Exception:
        pass


def _zeo_code_blocked(user):
    try:
        from ZeoCloud.security import locked, sec
        s = sec(user)
        if locked(user, s):
            mins = int((s.locked_until - timezone.now()).total_seconds() // 60) + 1
            return f'Too many wrong tries – try again in {mins} minute(s).'
    except Exception:
        pass
    return ''


def _zeo_code_failed(user):
    try:
        from ZeoCloud.security import fail
        fail(user)
    except Exception:
        pass



class MyTimezoneView(APIView):
    """v1.73.16 GET/PUT users/api/my-timezone/ – the signed-in user's own time zone ('' = automatic: their branch's, else the
    company's). The screens' "today" and the server's day for what this user does follow it (zeo/tz.py)."""
    from rest_framework.permissions import IsAuthenticated as _IA
    permission_classes = [_IA]

    def _out(self, user):
        from zeo import tz as ZT
        d = ZT.explain(user)
        d['choices'] = [{'value': k, 'label': v} for k, v in ZT.CHOICES]
        if d['timezone'] and d['timezone'] not in [k for k, _ in ZT.CHOICES]:
            d['choices'].insert(0, {'value': d['timezone'], 'label': d['timezone']})
        d['today'] = str(ZT.today())
        return d

    def get(self, request):
        return Response(self._out(request.user))

    def put(self, request):
        from zeo import tz as ZT
        v = str(request.data.get('timezone') or '').strip()
        if v and not ZT.valid(v):
            return Response({'detail': 'Unknown time zone, e.g. Asia/Dubai.', 'problems': {'timezone': 'Unknown time zone.'}}, status=400)
        type(request.user).objects.filter(pk=request.user.pk).update(timezone=v or None)
        request.user.timezone = v or None
        ZT.forget()
        ZT.activate(ZT.user_zone_name(request.user))
        return Response(self._out(request.user))


def _cloud_account_check(request, keys, name):
    """v1.106.16 Create company (full form) for a ZEO Cloud account: the same checks as /cloud/api/accounts/<id>/companies/ –
    the owner (or Adept), the plan's company limit, a licence place for every app, the name, the console approval.
    Returns ({'id', 'extra', 'db'[, 'pending']}, None) or (None, Response)."""
    from ZeoCloud import services as S
    from ZeoCloud.models import Account
    from ZeoCloud.views import SIGNUP_KEYS, _pick_db, _sample
    from Translations.i18n import tr as _tr
    if not S.cloud_on():
        return None, Response({'detail': _tr('ZEO Cloud is not on on this server.')}, status=400)
    try:
        acc = Account.objects.select_related('plan').get(pk=int(request.data.get('account')))
    except (Account.DoesNotExist, TypeError, ValueError):
        return None, Response({'detail': _tr('Not found.')}, status=404)
    admin = S.is_platform_admin(request.user)
    if acc.owner_id != request.user.pk and not admin:
        return None, Response({'detail': _tr('Only the account owner can create companies.')}, status=403)
    ok, extra, msg = S.check_company_add(acc, admin=admin)
    if not ok:
        return None, Response({'detail': msg}, status=409)
    from ZeoCloud.lifecycle import name_clash
    if name_clash(name, user=request.user if acc.owner_id == request.user.pk else None, account=acc) is not None:
        return None, Response({'detail': _tr('A company with this name exists already.'), 'name': [_tr('A company with this name exists already.')]}, status=400)
    apps = [a for a in keys if a in SIGNUP_KEYS]
    if not apps:
        return None, Response({'detail': _tr('Select at least one app.')}, status=400)
    for a in apps:
        ok2, m2 = S.can_activate(acc, a, None)
        if not ok2:
            return None, Response({'detail': m2}, status=409)
    if extra and not admin and acc.extra_companies < len([l for l in S.company_links(acc) if l.extra]) + 1:
        acc.extra_companies = len([l for l in S.company_links(acc) if l.extra]) + 1   # the owner accepted the extra charge
        acc.save(update_fields=['extra_companies'])
        S.event(acc, 'extra', f'Extra company accepted by the owner – {name}', request.user)
    db, bad = _pick_db(acc, request.data.get('db'))
    if bad:
        return None, bad
    from ZeoCloud import approvals as AP
    if AP.approval_on() and not admin:   # v1.105.6: the console approves every new company (the form's details are kept in the request)
        if AP.pending(acc, 'company').filter(payload__name__iexact=name).exists():
            return None, Response({'detail': _tr('This company is already waiting for approval.')}, status=409)
        r = AP.make_request(acc, 'company', {'name': name, 'industry': str(request.data.get('industry_type') or 'OTH')[:10], 'apps': apps,
                                             'country_id': request.data.get('country'), 'db': db, 'sample': _sample(request.data)}, request.user)
        return {'pending': {'pending': True, 'request': r.pk, 'message': _tr('Your request is sent to Adept for approval. You will get an e-mail when the company is ready.')}}, None
    return {'id': acc.pk, 'extra': bool(extra), 'db': db}, None
