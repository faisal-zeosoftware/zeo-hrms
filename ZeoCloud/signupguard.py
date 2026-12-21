"""v1.107.2 (QA 11/16) – checks of a ZEO Cloud sign-up before anything is made.

* the terms of service and the privacy policy are accepted (the time and the addresses shown are kept on the account);
* throw-away e-mail domains are refused (Console › Settings can switch this off);
* a hidden field that people never see must stay empty (robots fill it);
* the e-mail is confirmed: the first send of the form mails a 6-digit code (valid 15 minutes, 5 tries); the form is sent again
  with the code and only then the login, the account and the company are made. At most 3 codes an hour for one e-mail.
"""
import hashlib
import hmac
import secrets

from django.conf import settings
from django.core.cache import cache

CODE_MIN = 15
TRIES = 5
SENDS_PER_HOUR = 3

# common throw-away (disposable) mail services – a sign-up must use a mailbox the customer keeps
DISPOSABLE = {
    'mailinator.com', 'guerrillamail.com', 'guerrillamail.net', 'guerrillamail.org', 'sharklasers.com', 'grr.la', '10minutemail.com',
    '10minutemail.net', 'tempmail.com', 'temp-mail.org', 'temp-mail.io', 'tempmail.net', 'tempmailo.com', 'tempail.com', 'yopmail.com',
    'yopmail.net', 'trashmail.com', 'trashmail.de', 'getnada.com', 'nada.email', 'dispostable.com', 'maildrop.cc', 'throwawaymail.com',
    'fakeinbox.com', 'mintemail.com', 'mohmal.com', 'emailondeck.com', 'burnermail.io', 'mailnesia.com', 'mailcatch.com',
    'spamgourmet.com', 'mytemp.email', 'tempr.email', 'discard.email', 'moakt.com', 'emailfake.com', 'fakemail.net', 'mailpoof.com',
    'inboxkitten.com', 'tmail.ws', 'tmpmail.org', 'tmpmail.net', 'linshiyouxiang.net', 'mail.tm', 'dropmail.me', 'crazymailing.com',
    'spambog.com', 'getairmail.com', 'anonaddy.me', 'harakirimail.com', '33mail.com', 'mailforspam.com', 'trbvm.com', 'byom.de',
}


def conf():
    from .models import CloudSettings
    return CloudSettings.get()


def disposable(email):
    dom = (email or '').rsplit('@', 1)[-1].lower().strip('.')
    return any(dom == d or dom.endswith('.' + d) for d in DISPOSABLE)


def _key(email):
    return 'zeo:signup:code:' + hashlib.sha256(email.lower().encode()).hexdigest()[:32]


def _hash(email, code):
    return hmac.new(settings.SECRET_KEY.encode(), f'{email.lower()}:{code}'.encode(), hashlib.sha256).hexdigest()


def send_code(email, company=''):
    """Mail a new code; False when 3 codes were already sent this hour."""
    k_n = 'zeo:signup:codes:' + hashlib.sha256(email.lower().encode()).hexdigest()[:32]
    n = cache.get(k_n, 0)
    if n >= SENDS_PER_HOUR:
        return False
    cache.set(k_n, n + 1, 3600)
    code = f'{secrets.randbelow(1000000):06d}'
    cache.set(_key(email), {'h': _hash(email, code), 'tries': 0}, CODE_MIN * 60)
    from django.core.mail import send_mail
    from Translations.i18n import tr
    subj_en = f'Your ZEO Books code: {code}'
    body = (f'Your code to start the ZEO Books free trial{" for " + company if company else ""} is:\n\n    {code}\n\n'
            f'It is valid for {CODE_MIN} minutes. If you did not sign up, ignore this e-mail.\n\n'
            'Adept Business Solutions – www.adept-sol.com – info@adept-sol.com – +971 55 890 9733')
    try:   # the Arabic too, as every e-mail of ZEO to someone whose language is not known (subject "English | العربية")
        subj_ar = tr('Your ZEO Books code: {0}', code, lang='ar')
        ar = tr('Your code to start the ZEO Books free trial is: {0}. It is valid for {1} minutes. If you did not sign up, ignore this e-mail.',
                code, CODE_MIN, lang='ar')
    except Exception:   # noqa: BLE001
        subj_ar, ar = '', ''
    subject = subj_en + (f' | {subj_ar}' if subj_ar and subj_ar != subj_en else '')
    text = body + (f'\n\n————————\n\n{ar}' if ar and not ar.startswith('Your code') else '')
    send_mail(subject, text, None, [email], fail_silently=False)
    return True


def check_code(email, code):
    """'' when the code is right (it is used up); else the reason."""
    k = _key(email)
    st = cache.get(k)
    if not st:
        return 'The code has expired. Send the form again to get a new code.'
    if st['tries'] >= TRIES:
        cache.delete(k)
        return 'Too many wrong codes. Send the form again to get a new code.'
    if not hmac.compare_digest(st['h'], _hash(email, str(code or '').strip())):
        st['tries'] += 1
        cache.set(k, st, CODE_MIN * 60)
        return 'The code is not right. Check the e-mail and try again.'
    cache.delete(k)
    return ''
