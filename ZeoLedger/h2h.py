"""v1.101.2 (#231) bank connections.

1. Host-to-host (the bank's own corporate channel, set up between the company and its bank): ZEO and the bank exchange files on the
   bank's SFTP server – ZEO puts the supplier payment run's bulk payment file (the bank's layout, #226) in the bank's "to the bank"
   folder and reads the bank's statements (MT940, camt.053, CSV – #225) and payment status files from its folders. The password or the
   private key is kept encrypted (Fernet with the server's secret), never shown again; the bank's host key fingerprint is checked on
   every connection (a changed key stops the exchange).
2. Open Finance (UAE): under the Central Bank's Open Finance Regulation (rulebook.centralbank.ae, articles 2, 3 and 15) only a licensed
   Open Finance Provider may read account data or start payments, through the CBUAE API Hub and Trust Framework; scraping is not allowed.
   ZEO is not such a provider, so the "Open Finance" channel is a provider slot that stays off until the company contracts a licensed
   provider and its interface is confirmed – the same rule as every outside service.
"""
import base64
import hashlib
import io
import logging
import posixpath

from django.db import transaction
from django.utils import timezone

log = logging.getLogger(__name__)


class H2HError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def _fernet():
    from cryptography.fernet import Fernet
    from django.conf import settings as dj
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('zeo-h2h:' + dj.SECRET_KEY).encode()).digest()))


def seal(plain):
    return _fernet().encrypt(str(plain).encode()).decode() if plain else ''


def unseal(token):
    if not token:
        return ''
    try:
        return _fernet().decrypt(token.encode()).decode()
    except Exception:   # noqa: BLE001 – a secret sealed with another server key
        raise H2HError('The saved password / key cannot be read on this server – enter it again.', 'secret')


def fingerprint(key):
    """SHA256:base64 – the form "ssh-keygen -lf" shows"""
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


class _Session:
    def __init__(self, ch):
        try:
            import paramiko
        except ImportError:
            raise H2HError('The server needs the "paramiko" package for host-to-host (pip install -r requirements.txt).')
        self.ch, self.paramiko = ch, paramiko
        self.t = None

    def __enter__(self):
        p, ch = self.paramiko, self.ch
        if ch.protocol != 'sftp':
            raise H2HError('Only SFTP is supported for host-to-host.')
        try:
            import socket   # v1.106.17 (QA 7/16) the connection itself had no limit: a bank server that did not answer held ZEO
            from zeo.callbudget import cap
            self.t = p.Transport(socket.create_connection((ch.host, int(ch.port or 22)), timeout=cap(30, 30)))
            self.t.banner_timeout = self.t.auth_timeout = 30
            self.t.start_client(timeout=30)
            fp = fingerprint(self.t.get_remote_server_key())
            if not ch.host_key:
                raise H2HError(f"The bank's host key is {fp} – check it with the bank and save it in the channel before the first exchange.", 'host_key')
            if fp != ch.host_key.strip():
                raise H2HError(f"The bank's host key changed ({fp}; saved {ch.host_key}) – nothing was exchanged. Check with the bank.", 'host_key')
            secret = unseal(ch.secret)
            if ch.auth == 'key':
                pk = None
                for K in (p.Ed25519Key, p.ECDSAKey, p.RSAKey):
                    try:
                        pk = K.from_private_key(io.StringIO(secret), password=unseal(ch.key_passphrase) or None)
                        break
                    except Exception:   # noqa: BLE001
                        continue
                if pk is None:
                    raise H2HError('The private key cannot be read (OpenSSH / PEM: Ed25519, ECDSA or RSA).', 'secret')
                self.t.auth_publickey(ch.username, pk)
            else:
                self.t.auth_password(ch.username, secret)
            self.sftp = p.SFTPClient.from_transport(self.t)
            return self.sftp
        except H2HError:
            self.close()
            raise
        except Exception as e:   # noqa: BLE001
            self.close()
            raise H2HError(f'The bank\'s server could not be reached: {e.__class__.__name__}: {e}'[:300])

    def close(self):
        try:
            if self.t is not None:
                self.t.close()
        except Exception:   # noqa: BLE001
            pass

    def __exit__(self, *a):
        self.close()


def test(ch):
    with _Session(ch) as s:
        out = {}
        for k in ('out_dir', 'in_dir', 'status_dir'):
            d = getattr(ch, k) or ''
            if d:
                try:
                    out[k] = len(s.listdir(d))
                except IOError:
                    raise H2HError(f'The folder {d} is not there on the bank\'s server.', k)
        return out


def _log(ch, kind, name, text, ok=True, size=0):
    from .models import BankExchange
    return BankExchange.objects.create(channel=ch, kind=kind, file_name=name[:200], text=text[:500], ok=ok, size=size)


@transaction.atomic
def send_payment_file(ch, run_, user=None):
    """the supplier payment run's bank file into the bank's folder; the run remembers it"""
    from ZeoPurchase import services as PS
    if not ch.enabled:
        raise H2HError('The channel is switched off.')
    if not ch.out_dir:
        raise H2HError('Enter the bank\'s folder for payment files.', 'out_dir')
    name, data, _mime = PS.bank_file(run_, ch.payment_layout or '')
    from .models import BankExchange
    if BankExchange.objects.filter(channel=ch, kind='payment', file_name=name, ok=True).exists():
        raise H2HError(f'{name} was sent to the bank already – it is not sent twice.')
    with _Session(ch) as s:
        target = posixpath.join(ch.out_dir, name)
        with s.open(target + '.part', 'wb') as fh:   # written in full, then renamed – the bank never picks up half a file
            fh.write(data if isinstance(data, bytes) else data.encode())
        s.rename(target + '.part', target)
    ex = _log(ch, 'payment', name, f'Payment run {run_.number}: {len(data)} bytes to {ch.out_dir}', size=len(data))
    return ex


def fetch(ch, user=None):
    """new statement files → imported into the bank account's statements; new status files → the payment runs' lines"""
    from .models import BankExchange
    from . import banking as BK
    if not ch.enabled:
        raise H2HError('The channel is switched off.')
    got = {'statements': 0, 'status': 0, 'skipped': 0, 'errors': []}
    with _Session(ch) as s:
        for folder, kind in ((ch.in_dir, 'statement'), (ch.status_dir, 'status')):
            if not folder:
                continue
            for a in sorted(s.listdir_attr(folder), key=lambda x: x.st_mtime or 0):
                name = a.filename
                if name.startswith('.') or name.endswith('.part'):
                    continue
                if BankExchange.objects.filter(channel=ch, kind=kind, file_name=name, ok=True).exists():
                    got['skipped'] += 1
                    continue
                with s.open(posixpath.join(folder, name), 'rb') as fh:
                    content = fh.read()
                try:
                    with transaction.atomic():
                        if kind == 'statement':
                            st = BK.import_statement(ch.journal, content, ch.statement_format or '', file_name=name, user=user)
                            _log(ch, kind, name, f'Statement {getattr(st, "number", "") or ""} imported', size=len(content))
                            got['statements'] += 1
                        else:
                            from ZeoPurchase.models import PaymentRun
                            from ZeoPurchase import services as PS
                            run_ = PaymentRun.objects.filter(journal_id=ch.journal_id, status__in=('approved', 'paid')).order_by('-id').first()
                            if run_ is None:
                                raise H2HError('No payment run of this bank account waits for a status.')
                            PS.bank_status(run_, content, user)
                            _log(ch, kind, name, f'Status of {run_.number}', size=len(content))
                            got['status'] += 1
                except Exception as e:   # noqa: BLE001 – a file that cannot be read is logged and tried again next time
                    msg = getattr(e, 'message', None) or str(e)
                    _log(ch, kind, name, f'Not imported: {msg}', ok=False, size=len(content))
                    got['errors'].append(f'{name}: {msg}'[:200])
    ch.last_fetch = timezone.now()
    ch.save(update_fields=['last_fetch'])
    return got


def fetch_all():
    """the scheduled fetch (Celery beat, hourly): every channel switched on, in every company"""
    from .models import BankChannel
    n = 0
    for ch in BankChannel.objects.filter(enabled=True, protocol='sftp').select_related('journal'):
        try:
            fetch(ch)
            n += 1
        except H2HError as e:
            log.info('h2h %s: %s', ch.pk, e.message)
    return n
