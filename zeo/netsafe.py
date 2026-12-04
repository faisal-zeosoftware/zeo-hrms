"""v1.106.14 merge: the security test's zeo.netsafe (1.106.13) and QA 15's zeo.outbound (1.106.12 fix) did the same check – addresses a
company types (webhooks, chat / SMS gateways, calendars, connectors, Odoo, single sign-on, Developer scripts) never reach the server
itself or its network. One rule now, in zeo/outbound.py: link-local (169.254.x – the cloud metadata service), 0.0.0.0, multicast and
addresses with a user name / password are never called; this server and the private network (127.x, 10.x, 172.16–31.x, 192.168.x) are
refused on ZEO Cloud and allowed on a company's own server, unless ZEO_ALLOW_PRIVATE_URLS=true / false in .env says otherwise. The
address is checked again right before each call. This module keeps the security test's names for its callers."""
from zeo.outbound import Refused as UnsafeURL, url_problem


def problem(url):
    """'' when the address may be called, else the reason"""
    return url_problem(url)


def check(url):
    p = url_problem(url)
    if p:
        raise UnsafeURL(p)
    return url
