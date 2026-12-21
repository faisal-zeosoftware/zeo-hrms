"""v1.23.0 – daily ZEO Cloud reminders to account owners: 30, 14 and 7 days before the renewal (or the trial end), the first
day of the grace period, and the day the account becomes read-only."""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import logging

from celery import shared_task

log = logging.getLogger(__name__)


def run_daily(today=None):
    from django.conf import settings
    from django.core.mail import send_mail
    from django.utils import timezone
    from .models import Account
    from .services import cloud_on, event, status_of, tr
    d = today or _zt_today()
    try:   # v1.67.1 (companies) deleted companies past their 30 days are removed – on every server, ZEO Cloud or not
        from .lifecycle import purge_due
        res = purge_due(d)
        if res['companies'] or res['backups_removed']:
            log.info('deleted companies removed: %s; old deletion backups removed: %s', res['companies'], res['backups_removed'])
    except Exception:
        log.exception('remove deleted companies')
    if not cloud_on():
        try:   # v1.67.1 (companies) own databases removed 30 days ago are dropped (also when ZEO Cloud was switched off)
            from . import owndb
            owndb.drop_retired(d)
        except Exception:
            log.exception('drop retired databases')
        return 0
    sent = 0
    for acc in Account.objects.select_related('plan'):   # v1.107.2 cancelled accounts too (their kept days)
        st = status_of(acc, d)
        msg = None
        if st['status'] in ('trial', 'active') and st['days_left'] in (30, 14, 7, 1):
            what = tr('Your ZEO free trial ends on {0}.', st['until']) if st['status'] == 'trial' else tr('Your ZEO subscription renews on {0}.', st['until'])
            msg = (tr('ZEO Books – {0} days left', st['days_left']), what + ' ' + tr('Adept sends the invoice; once it is paid nothing changes for your users.'))
        elif st['status'] == 'grace' and st['days_left'] == acc.grace_days - 1:
            msg = (tr('ZEO Books – grace period started'), tr('The renewal date has passed. Everything still works for {0} days; after that ZEO becomes read-only until the invoice is paid.', st['days_left']))
        elif st['status'] == 'suspended' and st.get('expired') and st['until'] == (d - __import__('datetime').timedelta(days=1)).isoformat():
            msg = (tr('ZEO – read-only'), tr('Your ZEO account {0} is read-only: users can view, export and print. Nothing is deleted. Pay the invoice to continue.', acc.name))
        # v1.107.2 (QA 11/16) the data of an unpaid (read-only, then suspended) or cancelled account is deleted on the stated day;
        # the owner is told 30, 14, 7 and 1 days before, with the export offered (Account › Export all data)
        if not msg and st.get('delete_on') and not (acc.console_flags or {}).get('data_deleted'):
            from datetime import date as _date
            left = (_date.fromisoformat(st['delete_on']) - d).days
            where = (getattr(settings, 'ZEO_APP_URL', '') or '').rstrip('/')
            if left in (30, 14, 7, 1):
                msg = (tr('ZEO Books – your data will be deleted on {0}', st['delete_on']),
                       tr('The ZEO subscription of {0} is not paid or was cancelled. Its companies and their data will be deleted on {1}. '
                          'To keep them, pay the invoice (or ask Adept to reactivate the account). To take a copy, export it now: '
                          'ZEO Books › Account › Export all data{2}.', acc.name, st['delete_on'], f' ({where}/main-sidebar/cloud-account)' if where else ''))
            elif left <= 0 and (st.get('locked') or st['status'] == 'cancelled'):
                from .lifecycle import delete_account_data
                done = delete_account_data(acc, d)
                flags = dict(acc.console_flags or {}, data_deleted=d.isoformat(), deleted_companies=done)
                if acc.state != 'cancelled':
                    flags['cancelled_on'] = flags.get('cancelled_on') or d.isoformat()
                acc.console_flags = flags
                acc.state = 'cancelled'
                acc.save(update_fields=['console_flags', 'state'])
                msg = (tr('ZEO Books – the data was deleted'),
                       tr('The subscription of {0} ended and its companies were deleted today. Adept can still restore them for 30 days – contact Adept: info@adept-sol.com, +971 55 890 9733.', acc.name))
        if msg and acc.owner_email:
            send_mail(msg[0], msg[1], None, [acc.owner_email], fail_silently=True)
            event(acc, 'reminder', f'E-mail to the owner: {msg[0]}')
            sent += 1
    try:   # v1.107.0 alerts to Adept (trials ending, invoices due) and the program earnings past their refund window
        from . import alerts, programs
        alerts.daily(d)
        programs.refresh()
    except Exception:
        log.exception('console alerts / program earnings')
    # v1.24.0: old copies of moved companies are removed after 7 days; shared rows refreshed in own databases
    # v1.67.1 (companies): a removed / deleted own database is dropped 30 days after it was removed (drop_retired)
    try:
        from . import owndb
        from .models import DatabaseServer
        owndb.drop_old_copies(d)
        owndb.drop_retired(d)
        for srv in DatabaseServer.objects.filter(state='ready'):
            owndb.sync_shared(srv.key)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('own databases daily')
    return sent


@shared_task
def daily():
    try:
        return run_daily()
    except Exception:
        log.exception('ZEO Cloud daily')


@shared_task
def odoo_sync():
    """v1.28.0 – hourly: payment state of unpaid invoices from Odoo (nothing when Odoo is not set up)."""
    from .odoo import configured, sync_all
    if not configured():
        return 'odoo not set up'
    n, errors = sync_all()
    return f'{n} paid, {len(errors)} errors'
