"""v1.13.1 – first-time setup of a new ZEO HRMS installation (run once after `migrate_schemas --shared`).

Creates (each step is skipped when it already exists, so the command can be run again):
  1. shared master data (countries, emirates, currencies, nationalities, religions, languages, VAT);
  2. the public tenant and its domain;
  3. the first administrator (a superuser who can open every company);
  4. the first company (its own database schema, with all tables) and its first branch;
  5. the country defaults of the company's country pack (document types, country rule set, weekend; v1.14.0 –
     skip with --no-country-defaults) and optional company defaults: UAE leave types and policies, expense categories and policy.

Example:
  python manage.py setup_zeo --company "Adept Business Solutions FZE" --admin-username admin \
      --admin-email admin@example.com --branch "Head office" --branch-code HO --uae-leave --expense-defaults
The administrator password is asked for (or taken from ZEO_ADMIN_PASSWORD).
"""
import getpass
import os

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django_tenants.utils import schema_context


class Command(BaseCommand):
    help = 'First-time setup: master data, public tenant, administrator, first company and branch.'

    def add_arguments(self, p):
        p.add_argument('--company', required=True, help='Company name, e.g. "Adept Business Solutions FZE"')
        p.add_argument('--schema', help='Database schema of the company (letters and digits; default: from the name)')
        p.add_argument('--country', default='United Arab Emirates')
        p.add_argument('--currency', default=None, help="Currency code (default: the country's currency, AED for the UAE)")
        p.add_argument('--timezone', default=None, help="IANA time zone (default: the country's, Asia/Dubai for the UAE)")
        p.add_argument('--domain', default='localhost', help='Host name of the public tenant (default: localhost)')
        p.add_argument('--no-template', action='store_true', dest='no_template',
                       help='make the new company with every migration even when a ready template exists (an hour or more; v1.106.11)')
        p.add_argument('--admin-username', required=True)
        p.add_argument('--admin-email', required=True)
        p.add_argument('--admin-password', help='Better: leave out and type it, or set ZEO_ADMIN_PASSWORD')
        # v1.106.13 (security test): a NEW administrator of a second company is that company's administrator only
        p.add_argument('--system-admin', action='store_true', dest='system_admin',
                       help='Make a new administrator a system administrator (every company on the server). Only the first one is by default.')
        p.add_argument('--branch', help='First branch name (e.g. "Head office")')
        p.add_argument('--branch-code', default='HO')
        p.add_argument('--probation-days', type=int, default=180)
        p.add_argument('--uae-leave', action='store_true', help='Load the UAE leave types and Office / Labour policies')
        p.add_argument('--expense-defaults', action='store_true', help='Load UAE expense categories and a default policy')
        # v1.73.15 demo data: the demo companies next to this one (7 countries, 10 industries – or one industry with --demo-industry)
        p.add_argument('--demo', choices=['none', 'simple', 'heavy'], default='none',
                       help='Make demo companies too: simple (1 month) or heavy (6 months). Same as manage.py make_demo_data')
        p.add_argument('--demo-industry', default='', help='With --demo: one industry only (CON FM PM OG RET HC MFG FIN EDU IT)')
        p.add_argument('--demo-country', default='AE', help='With --demo-industry: its country (AE SA QA OM BH KW IN)')
        # v1.21.0 apps of the company and its industry type (each app's default industry; Settings → Apps can change both later)
        p.add_argument('--apps', default=None,
                       help='Apps the company uses, comma separated: hrms, payroll, projects, crm, property, maintenance, assets, people, hse (default for a new company: hrms,projects; add payroll for payroll. v1.67.3: HR only when named or needed – payroll and people bring HR; e.g. --apps property makes a company without HR. On a re-run only the apps named are switched on – none is switched off)')
        p.add_argument('--industry', default=None,
                       help='Company industry type: IT, HC, FIN, EDU, MFG, CON, OG, PM, RET or OTH (General)')
        p.add_argument('--no-country-defaults', action='store_true',
                       help="Do not load the country pack defaults (document types, country rule set, weekend) for the company's country")

    def handle(self, *args, **o):
        from Core.models import cntry_mstr, crncy_mstr
        from UserManagement.models import CustomUser, Domain, company

        # v1.106.13 (H5) an industry code that is not one of the list ("general") was saved: Payroll then stopped with "Choose the
        # industry for Payroll" and the company had no payroll. The code is checked first ("general" / "other" mean OTH).
        if o.get('industry'):
            codes = {c for c, _l in company.INDUSTRY_CHOICES}
            ind = str(o['industry']).strip().upper()
            ind = {'GENERAL': 'OTH', 'OTHER': 'OTH'}.get(ind, ind)
            if ind not in codes:
                raise CommandError(f'Unknown industry "{o["industry"]}" – use one of: {", ".join(sorted(codes))}.')
            o['industry'] = ind

        # 1. master data
        call_command('load_master_data', stdout=self.stdout)
        country = cntry_mstr.objects.filter(country_name__iexact=o['country']).first()
        if country is None:
            raise CommandError(f'Country "{o["country"]}" not found – use the English name, e.g. "United Arab Emirates".')
        # v1.14.0: currency and time zone follow the country unless given (UAE: AED, Asia/Dubai as before)
        if o.get('currency'):
            currency = crncy_mstr.objects.filter(currency_code__iexact=o['currency']).first()
        else:
            currency = crncy_mstr.objects.filter(country=country).order_by('id').first() or crncy_mstr.objects.filter(currency_code='AED').first()
        o['timezone'] = o.get('timezone') or country.timezone or 'Asia/Dubai'

        # 2. public tenant (no schema to create: "public" exists already)
        if not company.objects.filter(schema_name='public').exists():
            with transaction.atomic():
                company.objects.bulk_create([company(schema_name='public', name='Public', country=country)])
                pub = company.objects.get(schema_name='public')
                Domain.objects.create(domain=o['domain'], tenant=pub, is_primary=True)
            self.stdout.write(self.style.SUCCESS(f'Public tenant created (domain {o["domain"]}).'))
        else:
            self.stdout.write('Public tenant exists.')

        # 3. administrator
        user = CustomUser.objects.filter(username=o['admin_username']).first()
        if user is None:
            pw = o.get('admin_password') or os.environ.get('ZEO_ADMIN_PASSWORD')
            if not pw:
                pw = getpass.getpass('Password for the administrator: ')
                if pw != getpass.getpass('Again: '):
                    raise CommandError('The passwords do not match.')
            if len(pw) < 10:
                raise CommandError('Use a password of at least 10 characters.')
            # v1.106.13 (security test): every new administrator was made a SYSTEM administrator – added to every company on the server
            # with all rights (create_superuser), so the administrator of a second client company could open the first client's data.
            # Only the first administrator of the installation is a system administrator now; a later new one administers only the
            # company made here (as on Settings › Companies). --system-admin keeps the old way.
            if o.get('system_admin') or not CustomUser.objects.filter(is_superuser=True, is_active=True).exists():
                user = CustomUser.objects.create_superuser(o['admin_username'], o['admin_email'], pw)
                self.stdout.write(self.style.SUCCESS(f'Administrator {user.username} created (system administrator: every company).'))
            else:
                user = CustomUser.objects.create_user(o['admin_username'], pw, email=o['admin_email'])
                self._company_admin = user
                self.stdout.write(self.style.SUCCESS(f'Administrator {user.username} created – administrator of this company only '
                                                     f'(--system-admin for every company).'))
        else:
            self.stdout.write(f'Administrator {user.username} exists.')

        # 4. company (saving it creates the schema and all company tables – takes a minute)
        # v1.62.0: the same name ignoring case and spacing is the same company (as on the Companies screen, v1.28.1) – before, a
        # second company "FRESH  install trading llc" was created next to "Fresh Install Trading LLC"
        # v1.67.1 (companies, like Odoo): a company name is unique only among the companies of one user / account – the
        # "same name = same company, run again" rule applies only when the given administrator already has that company;
        # another user's company with the same name is not touched and a new company is made. Deleted companies never count.
        o['company'] = ' '.join(str(o['company'] or '').split())
        from ZeoCloud import lifecycle as _life
        t = _life.name_clash(o['company'], user=user)
        if t is not None and o.get('schema') and t.schema_name != o['schema']:
            raise CommandError(f'A company named "{t.name}" already exists (schema "{t.schema_name}"). Use a different name, '
                               f'or leave out --schema to set up that company again.')
        if t is None and o.get('schema'):
            t = company.objects.filter(schema_name=o['schema']).first()
            if t is not None and _life.state_of(t.schema_name) == 'deleted':
                raise CommandError(f'The schema "{o["schema"]}" belongs to a deleted company (kept 30 days). Choose another schema, '
                                   f'or restore it: python manage.py restore_company {o["schema"]}')
        is_new = t is None
        # v1.56.1: a re-run ("safe to run again") left out --apps and the default hrms,projects switched Payroll / other core apps
        # of an existing company off. New company: default hrms,projects as before; existing company: apps only when --apps is given.
        if o.get('apps') is None and is_new:
            o['apps'] = 'hrms,projects'
        # v1.106.16 (QA 1, B15-01): an app name that is not one of the apps is refused before anything is made – before, it was skipped
        # in silence ("--apps all" made a company with HR only, "--apps payrol" one without Payroll). "all" = every app
        if o.get('apps'):
            from ZeoApps import services as _AS
            _keys = [k.strip().lower() for k in o['apps'].split(',') if k.strip()]
            if 'all' in _keys:
                _keys = list(_AS.KEYS)
            _bad = [k for k in _keys if k not in _AS.BY_KEY]
            if _bad:
                raise CommandError(f'Unknown app(s): {", ".join(_bad)}. The apps are: {", ".join(_AS.KEYS)} – or "all".')
            o['apps'] = ','.join(_keys)
        if t is None:
            t = company(name=o['company'], schema_name=o.get('schema') or None, country=country, currency=currency, timezone=o['timezone'],
                        industry_type=(o.get('industry') or '').upper() or None)
            # v1.106.9 a ready company template (fast_install, cloud_template) is copied – seconds instead of replaying every
            # migration for the company (more than an hour on a small server); without one, the migrations as before
            cloned = False if o.get('no_template') else self.copy_template(t)
            if not cloned:   # v1.106.11: said before the template copy was tried – also when the copy took seconds
                self.stdout.write('Creating the company schema and its tables – this runs every migration of every app for the company and can take an hour or more on a small server; leave it running…')   # v1.106.9 (bulk test gap 34): it said "about a minute" (80 minutes on the test server)
            t.save()
            if cloned:
                from UserManagement.company_jobs import _after_clone
                try:
                    _after_clone(t)
                except Exception as e:   # noqa: BLE001
                    self.stdout.write(self.style.WARNING(f'Branch name of the copied template not changed: {e}'))
            self.stdout.write(self.style.SUCCESS(f'Company "{t.name}" created – schema "{t.schema_name}".'))
        else:
            self.stdout.write(f'Company "{t.name}" exists – schema "{t.schema_name}".')
        if not user.tenants.filter(pk=t.pk).exists():
            user.tenants.add(t)
        if getattr(self, '_company_admin', None) is user:   # v1.106.13 administrator of this company only
            from ZeoCloud.models import CompanyAdmin
            from ZeoCloud import companyadmin as _ca
            CompanyAdmin.objects.update_or_create(user=user, company=t, defaults={'admin': True})
            _ca.forget()
        # company-admin rights row (the menus and every screen read it; without it the administrator sees no pages)
        from tenant_users.permissions.models import UserTenantPermissions
        with schema_context(t.schema_name):
            utp, _ = UserTenantPermissions.objects.get_or_create(profile=user, defaults={'is_superuser': True, 'is_staff': True})
            if not (utp.is_superuser and utp.is_staff):
                utp.is_superuser = utp.is_staff = True
                utp.save(update_fields=['is_superuser', 'is_staff'])

        with schema_context(t.schema_name):
            from OrganisationManager.models import brnch_mstr
            if o.get('branch') and not brnch_mstr.objects.filter(branch_code=o['branch_code']).exists():
                # v1.18.0: saving the company already made one branch (named after the company) and tied the weekend and holiday
                # calendars, leave types and salary components to it. The first branch asked for here is that branch, renamed –
                # before, a second, empty branch was added and employees put in it had no holiday or weekend calendar.
                auto = list(brnch_mstr.objects.all()[:2])
                if len(auto) == 1 and auto[0].branch_name == t.name:
                    b = auto[0]
                    b.branch_name, b.branch_code, b.probation_period_days = o['branch'], o['branch_code'], o['probation_days']
                    if b.br_city == 'Sample City':
                        b.br_city = ''
                    if b.br_pincode == '123456':
                        b.br_pincode = ''
                    b.save()
                    self.stdout.write(self.style.SUCCESS(f'Branch "{o["branch"]}" ({o["branch_code"]}) set up.'))
                else:
                    brnch_mstr.objects.create(branch_name=o['branch'], branch_code=o['branch_code'], br_country=country,
                                              probation_period_days=o['probation_days'], br_created_by=user)
                    self.stdout.write(self.style.SUCCESS(f'Branch "{o["branch"]}" ({o["branch_code"]}) created.'))
            # 5. defaults
            if not o.get('no_country_defaults'):
                try:
                    from CountryPack.services import apply_defaults
                    r = apply_defaults(user, schema_name=t.schema_name, basic=True)   # v1.106.13 the basic leave types
                    if self._hr(o) or not is_new:
                        self.stdout.write(self.style.SUCCESS(
                            f'Country defaults ({r["pack"]}): ' + (', '.join(f'{a["kind"]} {a["name"]}' for a in r['added']) or 'nothing to add') + '.'))
                    else:   # v1.106.13 the HR defaults are taken out again below (HR is not one of the apps) – do not list them
                        self.stdout.write(self.style.SUCCESS(f'Country defaults ({r["pack"]}): the HR ones are loaded when HR is activated.'))
                except ImportError:
                    pass
            if o.get('uae_leave'):
                from LeavePolicy import setup as leave_setup
                r = leave_setup.load(user)
                nt, np_ = len(r.get('created_leave_types', [])), len(r.get('created_policies', []))
                # v1.62.0: the country defaults above usually made them already – "0 leave types" read as if nothing was there
                self.stdout.write(self.style.SUCCESS(f'UAE leave setup: {nt} leave types and {np_} policies added'
                                                     + (' (the others were already there from the country defaults).' if not (nt and np_) else '.')))
            try:   # v1.56.1: the standard approval chains (reporting manager) – without them every request of a new company was refused
                from ZeoAdmin.approval_defaults import ensure as _chains
                added = _chains(user=user)
                if self._hr(o) or not is_new:
                    # v1.107.10 (B1079-02): what each request kind really is (most are "No approval" in a new company, #203)
                    # v1.107.14 (B10713-03): printed after the apps are set up – a new company's "no approval" default comes with them
                    # (Late in and Resignation were printed "Reporting manager" and then made "No approval")
                    self._chains_added = added
            except Exception as e:   # noqa: BLE001
                self.stdout.write(f'Approval chains not set up: {e}')
        if o.get('expense_defaults'):
            call_command('load_expense_defaults', schema=t.schema_name, stdout=self.stdout)
        # v1.20.0: Projects app defaults (SLA policy, teams, products, categories, plan template) and its role groups
        try:
            from django.apps import apps as _apps
            chosen = [k.strip().lower() for k in (o.get('apps') or '').split(',') if k.strip()]
            if _apps.is_installed('ZeoProjects') and (not chosen or 'projects' in chosen):   # v1.22.0: only when Projects is chosen
                call_command('zeoprojects_setup', schema=t.schema_name, roles=True, stdout=self.stdout)
        except Exception as e:   # the company is set up; the Projects defaults can be added later
            self.stdout.write(self.style.WARNING(f'Projects defaults not added ({e}); run: python manage.py zeoprojects_setup --schema {t.schema_name} --roles'))
        # v1.21.0: the apps of the company (on / off, industry from the company) and the role groups of every installed app
        try:
            from ZeoApps import services as AS
            if o.get('industry') and (t.industry_type or '') != o['industry'].upper():
                t.industry_type = o['industry'].upper()
                t.save(update_fields=['industry_type'])
            keys = [k.strip().lower() for k in (o.get('apps') or '').split(',') if k.strip()]
            if is_new:
                done, failed = AS.setup_new_company(t, keys, user)
            else:   # an existing company: switch on what --apps names, never switch an app off
                done, failed = [], {}
                with schema_context(t.schema_name):
                    from ZeoApps.models import AppState
                    for k in AS.with_deps(keys):   # v1.67.3 (apps) what the named apps need comes too (Payroll → HR)
                        if k not in AS.BY_KEY:
                            continue
                        try:
                            if k in AS.CORE:
                                st = AppState.objects.filter(app=k).first() or AppState(app=k)
                                if not st.active:
                                    st.active = True; st.save()
                            else:
                                AS.activate(k, None, user)
                            done.append(k)
                        except Exception as e:
                            failed[k] = str(getattr(e, 'message', e))[:200]
                    done = sorted(set(done) | set(AppState.objects.filter(active=True).values_list('app', flat=True)))
            with schema_context(t.schema_name):
                for k in AS.KEYS:
                    if AS.installed(k):
                        try:
                            AS.make_roles(k)
                        except Exception:
                            pass
            self.stdout.write(self.style.SUCCESS(f'Apps active: {", ".join(done) or "none"}.'))
            if getattr(self, '_chains_added', None) is not None:   # v1.107.14 (B10713-03) the chains as they are now
                from ZeoAdmin.approval_defaults import summary as _chain_summary
                with schema_context(t.schema_name):
                    _sm = _chain_summary()
                self.stdout.write(self.style.SUCCESS('Approval chains: ' + ('; '.join(_sm) or 'none') + '.'
                                                     + (f' Added for: {"; ".join(self._chains_added)}.' if self._chains_added else '')))
                self._chains_added = None
            for k, why in failed.items():
                self.stdout.write(self.style.WARNING(f'{k} not activated ({why}); activate it in Settings → Apps.'))
        except Exception as e:
            self.stdout.write(self.style.WARNING(f'Apps not set ({e}); choose them in Settings → Apps.'))
        try:   # v1.62.0: link the app records to business partners now that every app's tables exist (the migrations of a new
            # company run before the later apps are created and said "not linked here – run masters_link")
            from django.core.management import call_command as _call
            from io import StringIO
            _call('masters_link', schema=t.schema_name, stdout=StringIO())
            self.stdout.write(self.style.SUCCESS('Business partners linked (masters_link).'))
        except Exception as e:   # noqa: BLE001
            self.stdout.write(self.style.WARNING(f'Business partners not linked ({e}); run: python manage.py masters_link --schema {t.schema_name}'))
        if o.get('demo') and o['demo'] != 'none':   # v1.73.15 demo data
            try:
                from django.core.management import call_command as _call
                _call('make_demo_data', level=o['demo'], industry=o.get('demo_industry') or '', country=o.get('demo_country') or 'AE',
                      user=user.username, stdout=self.stdout)
            except Exception as e:   # noqa: BLE001
                self.stdout.write(self.style.WARNING(f'Demo data not made ({e}); run: python manage.py make_demo_data --level {o["demo"]}'))
        nxt = ('Settings → Branch permissions, Organisation → Settings, Employees → Setup.' if self._hr(o) else
               'Get started on the home page – a few set-up steps for each app; Settings → Features to switch on more.')   # v1.106.13
        self.stdout.write(self.style.SUCCESS(f'Done. Log in with the e-mail "{user.email}" and choose "{t.name}". Next: {nxt}'))

    @staticmethod
    def _hr(o):
        """v1.106.13 HR is one of the company's apps (named, needed by Payroll / People, or no apps named = HR and Projects)"""
        chosen = [k.strip().lower() for k in (o.get('apps') or '').split(',') if k.strip()]
        return not chosen or any(k in chosen for k in ('hrms', 'payroll', 'people'))

    def copy_template(self, t):
        """v1.106.9 the new company as a copy of the ready template; False (the migrations make it) when there is none"""
        try:
            from ZeoCloud.services import TEMPLATE, template_ready
            if not template_ready():
                return False
            from django_tenants.utils import schema_exists
            if not t.schema_name:   # the name company.save() would give (UserManagement.models)
                import re
                from django.utils.text import slugify
                base = slugify(re.sub(r'[^a-zA-Z0-9]', '', t.name))
                name, n = base, 1
                while type(t).objects.filter(schema_name=name).exists() or schema_exists(name):
                    n += 1
                    name = f'{base}{n}'
                t.schema_name = name
            if schema_exists(t.schema_name):
                return False
            from django_tenants.clone import CloneSchema
            from django.db import connection
            connection.set_schema_to_public()
            try:   # v1.106.11: PostgreSQL's lock room first – the copy failed with a raw "out of shared memory" PL/pgSQL error
                from ZeoApps.job_progress import CopyLockRoom, check_lock_room, schema_info
                check_lock_room(schema_info(TEMPLATE))
            except CopyLockRoom as e:   # stop before anything of the company exists – one setting, against an hour of migrations
                raise CommandError(f'The ready company template cannot be copied: {e} As postgres: ALTER SYSTEM SET '
                                   f'max_locks_per_transaction = {e.advice}; then restart PostgreSQL and run setup_zeo again. '
                                   f'(Or add --no-template to make the company with every migration – an hour or more.)')
            self.stdout.write('Copying the ready company template…')
            from zeo.schemacopy import clone as _clone   # v1.107.2 (QA 10/16) pg_dump | psql when the tools are there (zeo/schemacopy.py)
            _clone(TEMPLATE, t.schema_name)
            try:   # v1.106.11 (bulk test N4): SAL-ZEO → the company's own suffix
                from OrganisationManager.defaults import retag_after_copy
                retag_after_copy(TEMPLATE, t.schema_name)
            except Exception:   # noqa: BLE001 – cosmetic; the copy itself is done
                pass
            finally:
                connection.set_schema_to_public()
            t.auto_create_schema = False
            return True
        except CommandError:
            raise
        except Exception as e:   # noqa: BLE001
            self.stdout.write(self.style.WARNING(f'The company template could not be copied ({e}) – making the tables with the migrations.'))
            return False
