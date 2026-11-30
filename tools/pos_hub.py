#!/usr/bin/env python3
"""ZEO POS store hub (v1.95.0; v1.98.0 printing) – a small program for a mini PC on a UPS in the shop, on the shop network.

The tills of the store talk to the hub when the internet is down; the hub keeps the store's catalogue, takes their sales (each saved once
by its unique id, in SQLite), prints kitchen tickets and receipts on network printers (ESC/POS, port 9100) and sends everything to ZEO
oldest first when the internet is back. Only the Python standard library – no installation needed.

    python3 pos_hub.py --cloud https://zeo.example.com --company <company schema> --register <register id> --key <device key> \
                       [--port 8088] [--db pos_hub.sqlite] [--pull-minutes 5]

The device key comes from POS › Registers › the hub's register › "Pair a device"; it is shown once. Keep it in the command line of the
service or in the environment (ZEO_POS_HUB_KEY), never in a file the tills can read. Set the store's mode to "Store hub" and its hub
address (e.g. http://192.168.1.10:8088) in POS › Stores – the tills then send to the hub when ZEO cannot be reached.

v1.98.0 printing: the tills (and tablets) send receipts, KOTs and labels to the hub, which passes them to the network printers of the store
on port 9100 – only to the printer addresses set up in ZEO (registers, label printers, kitchen stations), never anywhere else. ZEO runs on
https, so a browser only talks to the hub over https: start the hub with a certificate for its address

    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=192.168.1.10" -addext "subjectAltName=IP:192.168.1.10" \
            -keyout hub.key -out hub.crt
    python3 pos_hub.py ... --cert hub.crt --keyfile hub.key        (the store's hub address is then https://192.168.1.10:8088)

and open https://192.168.1.10:8088/pos-hub/status once on each till and tablet to accept the certificate.

v1.99.0 the customer screen and the pole display: a separate customer screen (tablet / TV) of a register reads the till's bill from the hub on
the shop network – it keeps working when the internet is down. A pole display connected to the hub PC's serial port (COM3, /dev/ttyUSB0) shows
what the till sends – only on the ports set up in ZEO (Registers › pole display port). The serial port needs pyserial on the hub PC:

    pip install pyserial
"""
import argparse
import base64
import hashlib
import json
import os
import socket
import ssl
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()
DISPLAYS = {}   # v1.99.0 the bill of each customer screen (by the hash of its key), kept in memory only


class Hub:
    def __init__(self, a):
        self.cloud, self.company, self.register, self.key = a.cloud.rstrip('/'), a.company, str(a.register), a.key or os.environ.get('ZEO_POS_HUB_KEY', '')
        self.db = sqlite3.connect(a.db, check_same_thread=False)
        self.db.execute('create table if not exists kv (k text primary key, v text)')
        self.db.execute('create table if not exists sale (uuid text primary key, at text, body text, sent integer default 0, number text, error text)')
        self.db.commit()
        self.pull_every = max(1, a.pull_minutes) * 60
        self.online = False
        self.last_pull = None

    # -------------------------------------------------------------- ZEO
    def _req(self, method, path, body=None):
        url = f'{self.cloud}/zeo-pos/api/hub/{path}/?schema={self.company}'
        r = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                   headers={'Content-Type': 'application/json', 'X-POS-Register': self.register, 'X-POS-Key': self.key})
        with urllib.request.urlopen(r, timeout=60) as resp:
            return json.loads(resp.read() or b'null')

    def pull(self):
        try:
            cat = self._req('GET', 'pull')
            with LOCK:
                self.db.execute('insert or replace into kv values (?, ?)', ('catalogue', json.dumps(cat)))
                self.db.commit()
            self.online, self.last_pull = True, time.strftime('%Y-%m-%d %H:%M:%S')
        except (urllib.error.URLError, OSError, ValueError):
            self.online = False

    def push(self):
        with LOCK:
            rows = self.db.execute('select uuid, body from sale where sent = 0 order by at limit 200').fetchall()
        if not rows:
            return
        try:
            res = self._req('POST', 'push', {'sales': [json.loads(b) for _, b in rows], 'hub': True, 'waiting': len(rows)})
        except (urllib.error.URLError, OSError, ValueError):
            self.online = False
            return
        self.online = True
        with LOCK:
            for x in res.get('results', []):
                if x.get('ok'):
                    self.db.execute('update sale set sent = 1, number = ?, error = null where uuid = ?', (x.get('number') or '', x.get('uuid')))
                else:   # kept by ZEO in the upload's list of errors for the manager; not sent again
                    self.db.execute('update sale set sent = 2, error = ? where uuid = ?', (x.get('error') or '', x.get('uuid')))
            self.db.commit()

    def loop(self):
        nxt = 0
        while True:
            if time.time() >= nxt:
                self.pull()
                nxt = time.time() + self.pull_every
            self.push()
            time.sleep(30)

    # -------------------------------------------------------------- the tills
    def catalogue(self):
        with LOCK:
            row = self.db.execute("select v from kv where k = 'catalogue'").fetchone()
        return json.loads(row[0]) if row else None

    def printers(self):
        c = self.catalogue() or {}
        return {str(x).strip() for x in c.get('printers') or [] if str(x).strip()}

    def displays(self):
        c = self.catalogue() or {}
        return set(c.get('displays') or [])

    def poles(self):
        c = self.catalogue() or {}
        return {str(x).strip() for x in c.get('poles') or [] if str(x).strip()}

    def take(self, sale):
        uid = str(sale.get('uuid') or '')
        if not uid:
            return {'ok': False, 'error': 'The sale has no unique id.'}
        with LOCK:
            dup = self.db.execute('select 1 from sale where uuid = ?', (uid,)).fetchone()
            if not dup:
                self.db.execute('insert into sale (uuid, at, body) values (?, ?, ?)', (uid, sale.get('at') or time.strftime('%Y-%m-%dT%H:%M:%S'), json.dumps(sale)))
                self.db.commit()
        return {'ok': True, 'uuid': uid, 'number': sale.get('number'), 'duplicate': bool(dup), 'queued': True}

    def status(self):
        with LOCK:
            waiting = self.db.execute('select count(*) from sale where sent = 0').fetchone()[0]
            failed = self.db.execute('select count(*) from sale where sent = 2').fetchone()[0]
        return {'online': self.online, 'last_pull': self.last_pull, 'waiting': waiting, 'not_saved_by_zeo': failed, 'register': self.register}


def _target(printer):
    host, _, port = (printer or '').strip().partition(':')
    port = int(port or 9100)
    if not host or not (9100 <= port <= 9109):
        raise ValueError('A printer is an IP address with port 9100–9109.')
    return host, port


def print_raw(printer, text=None, data=None):
    """a job for a network printer (host:port, port 9100 by default): the bytes the till made (ESC/POS raster, ZPL or TSPL) or, from older
    tills, plain text with feed and cut"""
    host, port = _target(printer)
    if data is None:
        data = b'\x1b@' + (text or '').encode('cp864', errors='replace') + b'\n\n\n\n\x1dV\x00'
    with socket.create_connection((host, port), timeout=8) as s:
        s.sendall(data)


def pole_write(port, baud, data):
    """v1.99.0 the text for the pole display on the hub PC's serial port"""
    try:
        import serial   # pyserial – only on a hub with a pole display
    except ImportError:
        raise RuntimeError('pyserial is not installed on the hub PC – pip install pyserial')
    with serial.Serial(port, int(baud or 9600), timeout=2, write_timeout=2) as s:
        s.write(data)


def handler(hub):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, body):
            b = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
            self.send_header('Access-Control-Allow-Private-Network', 'true')   # Chrome: an https site talking to a device on the shop network
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_OPTIONS(self):
            self._send(204, {})

        def do_GET(self):
            if self.path.startswith('/pos-hub/catalogue'):
                c = hub.catalogue()
                return self._send(200 if c else 503, c or {'error': 'The hub has not reached ZEO yet.'})
            if self.path.startswith('/pos-hub/status'):
                return self._send(200, hub.status())
            if self.path.startswith('/pos-hub/display'):   # v1.99.0 the customer screen reads its till's bill
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                h = hashlib.sha256((q.get('key') or [''])[0].encode()).hexdigest()
                if h not in hub.displays():
                    return self._send(403, {'error': 'Not a customer screen of this store in ZEO.'})
                x = DISPLAYS.get(h) or {'v': 0, 'state': {}}
                since = (q.get('v') or ['0'])[0]
                return self._send(200, {'v': x['v'], 'state': x['state'] if str(x['v']) != since else None})
            return self._send(404, {'error': 'Not found'})

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            try:
                body = json.loads(self.rfile.read(n) or b'{}')
            except ValueError:
                return self._send(400, {'error': 'Not JSON.'})
            if self.path.startswith('/pos-hub/sale'):
                r = hub.take(body)
                return self._send(200 if r['ok'] else 400, r)
            if self.path.startswith('/pos-hub/display'):   # v1.99.0 the till sends its bill for the customer screen
                h = hashlib.sha256(str(body.get('key') or '').encode()).hexdigest()
                if h not in hub.displays():
                    return self._send(403, {'ok': False, 'error': 'Not a customer screen of this store in ZEO.'})
                state = body.get('state') if isinstance(body.get('state'), dict) else {}
                if len(json.dumps(state)) > 200_000:
                    return self._send(413, {'ok': False, 'error': 'Too big.'})
                v = int(time.time() * 1000)
                DISPLAYS[h] = {'v': v, 'state': state}
                return self._send(200, {'ok': True, 'v': v})
            if self.path.startswith('/pos-hub/pole'):   # v1.99.0 the pole display on the hub PC's serial port
                port = str(body.get('port') or '').strip()
                if port not in hub.poles():
                    return self._send(403, {'ok': False, 'error': f'{port} is not a pole display port of this store in ZEO.'})
                try:
                    data = base64.b64decode(body.get('data') or '')
                    if len(data) > 400:
                        return self._send(413, {'ok': False, 'error': 'Too long for a pole display.'})
                    pole_write(port, body.get('baud') or 9600, data)
                    return self._send(200, {'ok': True})
                except RuntimeError as e:
                    return self._send(501, {'ok': False, 'error': str(e)})
                except (OSError, ValueError) as e:
                    return self._send(502, {'ok': False, 'error': f'Pole display not reached: {e}'})
            if self.path.startswith('/pos-hub/print'):
                printer = (body.get('printer') or '').strip()
                allowed = hub.printers()
                if printer not in allowed and f'{printer}:9100' not in allowed and printer.replace(':9100', '') not in allowed:
                    return self._send(403, {'ok': False, 'error': f'{printer} is not a printer of this store in ZEO (registers, label printers, kitchen stations).'})
                try:
                    data = base64.b64decode(body['data']) if body.get('data') else None
                    if data is not None and len(data) > 4_000_000:
                        return self._send(413, {'ok': False, 'error': 'The print job is too big.'})
                    for _ in range(max(1, min(5, int(body.get('copies') or 1)))):
                        print_raw(printer, body.get('text') or '', data)
                    return self._send(200, {'ok': True})
                except (ValueError, TypeError) as e:
                    return self._send(400, {'ok': False, 'error': str(e)})
                except OSError as e:
                    return self._send(502, {'ok': False, 'error': f'Printer not reached: {e}'})
            return self._send(404, {'error': 'Not found'})

        def log_message(self, *a):
            pass
    return H


def main():
    p = argparse.ArgumentParser(description='ZEO POS store hub')
    p.add_argument('--cloud', required=True)
    p.add_argument('--company', required=True)
    p.add_argument('--register', required=True)
    p.add_argument('--key', default='')
    p.add_argument('--port', type=int, default=8088)
    p.add_argument('--db', default='pos_hub.sqlite')
    p.add_argument('--pull-minutes', type=int, default=5)
    p.add_argument('--cert', default='', help='certificate of the hub (https – needed by tills and tablets on ZEO over https)')
    p.add_argument('--keyfile', default='', help='private key of the certificate')
    a = p.parse_args()
    hub = Hub(a)
    threading.Thread(target=hub.loop, daemon=True).start()
    srv = ThreadingHTTPServer(('0.0.0.0', a.port), handler(hub))
    if a.cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(a.cert, a.keyfile or None)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    print(f'ZEO POS hub on {"https" if a.cert else "http"} port {a.port} for register {a.register} of {a.company}', flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
