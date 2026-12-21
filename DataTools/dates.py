"""v1.107.2 (G8): the day / month order of the dates of one import file.

A file from QuickBooks or another US system writes 03/04/2026 for 4 March. ZEO read every such date as 3 April, without a word, and
refused 01/15/2026. The order is now taken from the file itself: a date whose first number is above 12 shows day / month, one whose
second number is above 12 shows month / day; the window can also send it ("date_order": "dmy" or "mdy"). A file that shows both is
refused with the rows to correct, and a file read as month / day says so in the result."""
import re
import threading

_T = threading.local()
PAT = re.compile(r'^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\s*$')


def detect(rows, given=None):
    """'dmy' | 'mdy' | 'mixed' – from the rows' text dates (default day / month, as in the UAE)"""
    given = str(given or '').strip().lower()
    if given in ('dmy', 'mdy'):
        return given
    dmy = mdy = False
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        for v in r.values():
            if not isinstance(v, str):
                continue
            m = PAT.match(v)
            if not m:
                continue
            a, b = int(m.group(1)), int(m.group(2))
            if a > 12 >= b:
                dmy = True
            elif b > 12 >= a:
                mdy = True
    if dmy and mdy:
        return 'mixed'
    return 'mdy' if mdy else 'dmy'


def set_order(order):
    _T.order = order


def order():
    return getattr(_T, 'order', 'dmy')


def iso(s):
    """'03/04/2026' → ISO by the file's order; None when it is not such a date"""
    m = PAT.match(str(s))
    if not m:
        return None
    a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
    d, mo = (b, a) if order() == 'mdy' else (a, b)
    return f'{y}-{mo:02d}-{d:02d}'


class file_order:
    """with file_order(rows, request.data.get('date_order')) as o: … – the order for the rows of this request"""

    def __init__(self, rows, given=None):
        self.o = detect(rows, given)

    def __enter__(self):
        self.prev = getattr(_T, 'order', None)
        set_order('dmy' if self.o == 'mixed' else self.o)
        return self.o

    def __exit__(self, *a):
        if self.prev is None:
            try:
                del _T.order
            except AttributeError:
                pass
        else:
            _T.order = self.prev
