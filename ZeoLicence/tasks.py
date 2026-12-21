"""v1.107.2 (QA 17) – licence jobs (Enterprise servers; nothing happens on other servers)."""
import logging

from celery import shared_task

log = logging.getLogger(__name__)


@shared_task
def online_check():
    """daily: renew the licence online when Adept issued a newer file, note the newest ZEO version. Without internet: one line in
    the log and the error shown in Settings → Licence – nothing else changes."""
    from . import licence as L
    if not L.edition_on():
        return 'not an Enterprise server'
    from . import online
    if not online.server_url():
        return 'no licence server set'
    out = online.check()
    if not out['ok']:
        log.warning('licence online check: %s', out['detail'])
    return {k: out.get(k) for k in ('ok', 'licence_saved', 'latest_version', 'status')}


@shared_task
def support_expire():
    """every 15 minutes: Adept support access whose end time passed is closed (the sign-in is switched off)"""
    from . import support_access as SA
    return {'expired': SA.expire_due()}
