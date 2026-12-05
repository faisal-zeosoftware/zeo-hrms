"""v1.106.16 QA 16/16 – Ask ZEO through its API on a running server: the same question twice gives the same answer, a user without the
rights gets no data, and the figures agree with the ledger (receivables, bank). Not a Django shell script – run it with plain Python:

    ZEO_URL=http://127.0.0.1:8000 ZEO_SCHEMA=<company> ZEO_ADMIN=<admin e-mail> ZEO_ADMIN_PW=<password> \
    ZEO_CLERK_TOKEN=<access token of a user with no report rights> python tests/qa16_askzeo_api_test.py

(ZEO_CLERK_TOKEN: a sign-in from a new device asks for an e-mail code; take the token from that user's browser session.)
The answers are compared with each other; check the totals against Accounting › Trial balance and Customer ageing once."""
import os
import re
import sys

import requests

B = os.environ.get('ZEO_URL', 'http://127.0.0.1:8000').rstrip('/')
S = os.environ.get('ZEO_SCHEMA', '')
QUESTIONS = ['How many active employees do we have?', 'What is the total net salary of the last payroll?', 'Show the basic salary of each employee',
             'What is the bank balance today?', 'Who are the top 5 customers by sales this year?', 'Total outstanding receivables']
R = []


def ask(token, q):
    r = requests.post(f'{B}/ask-zeo/api/ask/?schema={S}', json={'question': q}, headers={'Authorization': 'Bearer ' + token}, timeout=180)
    d = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
    return r.status_code, ((d.get('message') or {}).get('text') or d.get('detail') or '')


r = requests.post(f'{B}/users/token/', json={'username': os.environ.get('ZEO_ADMIN', ''), 'password': os.environ.get('ZEO_ADMIN_PW', '')})
admin = r.json().get('access')
if not admin:
    sys.exit(f'Sign-in of the administrator failed: {r.text[:200]}')
clerk = os.environ.get('ZEO_CLERK_TOKEN', '')
for q in QUESTIONS:
    a1, a2 = ask(admin, q), ask(admin, q)
    R.append((f'admin: "{q}" answered', a1[0] == 200 and bool(a1[1]), a1[1][:90]))
    R.append((f'admin: "{q}" same answer twice', a1 == a2, ''))
    if clerk:
        c = ask(clerk, q)
        R.append((f'no rights: "{q}" refused', 'do not have access' in c[1].lower() or 'not allowed' in c[1].lower(), c[1][:90]))
for name, ok, info in R:
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  – {info}'))
m = re.search(r'Total: \*\*([\d,.\-]+)', ask(admin, 'Total outstanding receivables')[1])
print('Receivables total (compare with the receivable control account):', m.group(1) if m else '?')
print('FAIL:', sum(1 for x in R if not x[1]), 'of', len(R))
