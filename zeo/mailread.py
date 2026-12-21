"""v1.107.2 (QA 7/16 – "when a database or an external system is down ZEO loses no data"): mail read from a mailbox (Projects and Asset
Management e-mail to ticket, replies to ZEO notices, CRM inboxes) is only marked as read when ZEO has made the record.

Before: a mail that failed (the database was down for a moment, a bug in one mail) was marked as read anyway – the reader only takes
unread mail, so it was never read again: the ticket or the reply was lost without a trace. Fetching a mail with RFC822 also marks it
read on the mail server.

Now a mail that fails is put back to unread and tried again next run; after 5 failed runs it is left read and the error is shown on
the mailbox settings (so one broken mail cannot stop the box for ever). When the database is down the run stops at once and every mail
not yet taken stays unread."""
import hashlib
import logging

from django.core.cache import cache
from django.db import connection

log = logging.getLogger('zeo.mailread')
TRIES = 5


class DatabaseDown(Exception):
    pass


def mail_key(box, raw_or_msg):
    """an id of the mail: its Message-ID, else a hash of the mail"""
    mid = ''
    try:
        mid = (raw_or_msg.get('Message-ID') or '').strip()
    except AttributeError:
        pass
    if not mid:
        b = raw_or_msg if isinstance(raw_or_msg, (bytes, bytearray)) else str(raw_or_msg).encode('utf-8', 'replace')
        mid = hashlib.sha1(bytes(b)).hexdigest()
    return f'zeo:mailfail:{getattr(connection, "schema_name", "")}:{box}:{hashlib.sha1(mid.encode()).hexdigest()}'


def failed(key, exc):
    """a mail failed: True when it is given up (tried TRIES times – leave it read), False when it is tried again next run.
    Raises DatabaseDown when the database is down (the run stops; nothing more is marked read)."""
    try:
        from zeo.dbguard import is_down
        if is_down(exc):
            raise DatabaseDown(str(exc))
    except ImportError:
        pass
    try:
        n = (cache.get(key) or 0) + 1
        cache.set(key, n, 7 * 86400)
    except Exception:   # noqa: BLE001  no cache: never given up (tried again each run, nothing is lost)
        return False
    if n >= TRIES:
        log.error('mail %s given up after %s tries: %s', key, n, exc)
        return True
    return False


def done(key):
    try:
        cache.delete(key)
    except Exception:   # noqa: BLE001
        pass


def unread(box, num):
    """put a fetched mail back to unread (fetching RFC822 marks it read on most servers)"""
    try:
        box.store(num, '-FLAGS', '\\Seen')
    except Exception:   # noqa: BLE001
        log.warning('could not mark mail %s unread again', num)


def imap_timeout(own=30.0):
    """v1.107.2 (QA 7/16) the time limit of one mailbox step: 30 s in the background; a check pressed on a screen keeps within the
    screen's budget for outside calls (ZEO_CALL_BUDGET, 15 s) – a mail server that did not answer held the screen 30 s per step"""
    try:
        from zeo.callbudget import cap
        return cap(own, own)
    except Exception:   # noqa: BLE001
        return own
