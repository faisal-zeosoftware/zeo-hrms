"""v1.106.13 (QA 4/16) money rounding by the company's currency: 2 decimals (AED, SAR, QAR, INR …), 3 (KWD, OMR, BHD).

Accounting, Sales and Purchase rounded every amount to 2 decimals – a company in Kuwait, Oman or Bahrain lost the third decimal (fils / baisa)
on every line, VAT amount and total. The places come from the company's country pack (cached per company)."""
from decimal import Decimal, ROUND_HALF_UP

_Q = {0: Decimal('1'), 1: Decimal('0.1'), 2: Decimal('0.01'), 3: Decimal('0.001'), 4: Decimal('0.0001')}


def places():
    try:
        from django.db import connection
        if getattr(connection, 'schema_name', 'public') in ('public', '', None):
            return 2
        from CountryPack.services import current_pack
        n = int((current_pack().get('currency') or {}).get('decimals', 2))
        return n if n in _Q else 2
    except Exception:   # noqa: BLE001 – no country pack: 2 decimals as before
        return 2


def quantum():
    return _Q[places()]


def rmoney(x):
    return Decimal(x or 0).quantize(quantum(), rounding=ROUND_HALF_UP)


def fmt(x):
    """v1.106.16 (QA 4/16 – prints) an amount as printed: thousands separators and the company's decimals (at least 2) – the prints
    showed 2 decimals where the screen, the database and the export have 3 (KWD, OMR, BHD)."""
    try:
        return f'{Decimal(str(x or 0)):,.{max(2, places())}f}'
    except Exception:   # noqa: BLE001
        return str(x or '')
