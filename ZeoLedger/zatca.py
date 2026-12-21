"""v1.97.0 (#232) Saudi e-invoicing – ZATCA phase 2 (integration).

From the ZATCA E-Invoicing Detailed Guideline and the Electronic Invoice Security Features Implementation Standard:
  * every invoice and note of a solution unit is one chain: a counter (ICV) that is never reset and the hash of the invoice before (PIH);
  * the invoice hash is SHA-256 of the invoice XML; the solution signs it with ECDSA (256-bit key) under the certificate (CSID) ZATCA issues;
  * the QR code of a simplified invoice has 9 TLV tags: seller, VAT number, time stamp, total with VAT, VAT, invoice hash, the ECDSA signature, the
    public key and (simplified invoices) the signature of ZATCA's stamp certificate;
  * standard tax invoices (B2B) are cleared by ZATCA before they are given to the buyer; simplified invoices (B2C) are reported within 24 hours;
  * issued invoices are never changed or deleted – a credit note corrects them.
Onboarding: a CSR with the company's VAT number and unit, the one-time password from the FATOORA portal → the compliance CSID → the production CSID.
The keys and secrets are kept encrypted in the settings. The HTTP calls go through _http so tests replace them.
"""
import base64
import hashlib
import json
import urllib.error
import urllib.request
import uuid as _uuid
from decimal import Decimal
from xml.sax.saxutils import escape as x

from django.utils import timezone

from . import services as S

D0 = Decimal(0)
BASE = {'sandbox': 'https://gw-fatoora.zatca.gov.sa/e-invoicing/developer-portal', 'simulation': 'https://gw-fatoora.zatca.gov.sa/e-invoicing/simulation',
        'core': 'https://gw-fatoora.zatca.gov.sa/e-invoicing/core'}
FIRST_PIH = base64.b64encode(hashlib.sha256(b'0').hexdigest().encode()).decode()   # the "previous hash" of the first invoice of a unit


class ZatcaError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def _enc(v):
    from AISettings.service import encrypt_key
    return encrypt_key(v) if v else ''


def _dec(v):
    from AISettings.service import decrypt_key
    return decrypt_key(v) if v else ''


def _tlv(tag, value):
    b = value if isinstance(value, bytes) else str(value).encode('utf-8')
    return bytes([tag, len(b)]) + b if len(b) < 256 else bytes([tag, 0x81, len(b)]) + b


def phase1_qr(seller, vat_number, when, total, vat):
    """v1.107.2 (QA 13) the QR code every Saudi tax invoice carries (ZATCA phase 1, from 04/12/2021) when it is not stamped by the phase 2
    integration: the TLV fields seller name, VAT number, time stamp, total with VAT and the VAT, base64 – what the ZATCA app reads. Before,
    a Saudi company's printed invoices and POS receipts had a QR with plain text (name, number, amount) that the ZATCA app does not read."""
    import datetime as _dt
    if isinstance(when, _dt.datetime):
        ts = (when.astimezone(_dt.timezone.utc) if when.tzinfo else when).strftime('%Y-%m-%dT%H:%M:%SZ')
    elif isinstance(when, _dt.date):
        ts = when.strftime('%Y-%m-%dT00:00:00Z')
    else:
        ts = str(when or '')
    raw = (_tlv(1, seller or 'Company') + _tlv(2, vat_number or '') + _tlv(3, ts) + _tlv(4, f'{Decimal(str(total or 0)):.2f}')
           + _tlv(5, f'{Decimal(str(vat or 0)):.2f}'))
    return base64.b64encode(raw).decode()


def is_saudi():
    """the company's tax country is Saudi Arabia (Accounting › Settings, else the company's country)"""
    try:
        cc = (getattr(S.settings(), 'tax_country', '') or '').upper()
        if cc:
            return cc == 'SA'
    except Exception:   # noqa: BLE001
        pass
    try:
        from ZeoApps.countrydefaults import current_country
        return current_country() == 'SA'
    except Exception:   # noqa: BLE001
        return False


def read_qr(payload):
    raw, out, i = base64.b64decode(payload), {}, 0
    while i + 2 <= len(raw):
        tag, n = raw[i], raw[i + 1]
        j = i + 2
        if n == 0x81:
            n, j = raw[i + 2], i + 3
        val = raw[j:j + n]
        try:
            out[tag] = val.decode('utf-8')
        except UnicodeDecodeError:
            out[tag] = base64.b64encode(val).decode()
        i = j + n
    return out


# ------------------------------------------------------------------ keys and onboarding
def ensure_keys(common_name='ZEO Books', unit=None, user=None):
    """an ECDSA key of the unit and its certificate signing request (CSR) with the VAT number, the unit serial and the invoice types"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID, ObjectIdentifier
    st = S.settings()
    if not (st.trn and len(st.trn) == 15):
        raise ZatcaError('The company VAT number (15 digits, starts and ends with 3) is needed – Accounting › Setup.', 'trn')
    key = ec.generate_private_key(ec.SECP256K1())
    unit = unit or st.zatca_unit or '1-ZEO|2-Books|3-1'
    san = x509.DirectoryName(x509.Name([x509.NameAttribute(ObjectIdentifier('2.5.4.4'), unit), x509.NameAttribute(NameOID.USER_ID, st.trn),
                                        x509.NameAttribute(NameOID.TITLE, '1100'), x509.NameAttribute(ObjectIdentifier('2.5.4.26'), 'Saudi Arabia'),
                                        x509.NameAttribute(ObjectIdentifier('2.5.4.15'), 'Accounting')]))
    csr = (x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, 'SA'),
                                                                          x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, 'Head office'),
                                                                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, common_name[:60]),
                                                                          x509.NameAttribute(NameOID.COMMON_NAME, f'{common_name[:40]}-{st.trn[-4:]}')]))
           .add_extension(x509.SubjectAlternativeName([san]), critical=False).sign(key, hashes.SHA256()))
    st.zatca_key = _enc(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
    st.zatca_csr = base64.b64encode(csr.public_bytes(serialization.Encoding.PEM)).decode()
    st.zatca_unit = unit
    st.save(update_fields=['zatca_key', 'zatca_csr', 'zatca_unit'])
    return st.zatca_csr


def _key():
    from cryptography.hazmat.primitives import serialization
    pem = _dec(S.settings().zatca_key)
    if not pem:
        raise ZatcaError('Make the signing key first (Accounting › Setup › ZATCA: Make the key and CSR).')
    return serialization.load_pem_private_key(pem.encode(), password=None)


def _http(method, url, headers, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={**headers, 'Content-Type': 'application/json', 'Accept': 'application/json',
                                                                         'Accept-Version': 'V2', 'Accept-Language': 'en'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or 'null')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or 'null')
        except Exception:   # noqa: BLE001
            return e.code, None
    except urllib.error.URLError as e:
        raise ZatcaError(f'ZATCA could not be reached: {e.reason}')


def onboard(otp, production=False):
    """the compliance CSID for the CSR with the portal's one-time password; then (production=True) the production CSID"""
    st = S.settings()
    base = BASE[st.zatca_env]
    if not production:
        if not st.zatca_csr:
            raise ZatcaError('Make the key and CSR first.')
        code, js = _http('POST', f'{base}/compliance', {'OTP': str(otp)}, {'csr': st.zatca_csr})
    else:
        code, js = _http('POST', f'{base}/production/csids', _auth(), {'compliance_request_id': str(otp)})
    if code not in (200, 201) or not js or not js.get('binarySecurityToken'):
        raise ZatcaError(f'ZATCA refused the request ({code}): {(js or {}).get("errors") or (js or {}).get("message") or ""}'[:250])
    st.zatca_csid, st.zatca_secret = js['binarySecurityToken'], _enc(js.get('secret', ''))
    st.save(update_fields=['zatca_csid', 'zatca_secret'])
    return js.get('requestID')


def _auth():
    st = S.settings()
    if not st.zatca_csid:
        raise ZatcaError('The unit has no ZATCA certificate yet – onboard it first (Accounting › Setup › ZATCA).')
    return {'Authorization': 'Basic ' + base64.b64encode(f'{st.zatca_csid}:{_dec(st.zatca_secret)}'.encode()).decode()}


# ------------------------------------------------------------------ the invoice XML, hash, signature and QR
def simplified(doc):
    p = doc.partner
    return not (getattr(p, 'tax_id', '') or doc.bill_to_trn)


def build_xml(doc, icv, pih, issued):
    """UBL 2.1 in the ZATCA profile (without the signature and the QR – what the hash covers)"""
    st = S.settings()
    p = doc.partner
    cur = (doc.currency or S.base_currency()).upper()
    root = 'Invoice'
    code = {'invoice': '388', 'credit': '381', 'debit': '383'}.get(doc.kind, '388')
    name = ('02' if simplified(doc) else '01') + '00000'
    lines_xml = []
    for i, ln in enumerate(doc.lines.select_related('tax', 'product'), 1):
        t = ln.tax
        cat = {'SR': 'S', 'ZR': 'Z', 'EX': 'E', 'OS': 'O'}.get(t.treatment if t else 'SR', 'S')
        lines_xml.append(
            f'<cac:InvoiceLine><cbc:ID>{i}</cbc:ID><cbc:InvoicedQuantity unitCode="PCE">{ln.qty}</cbc:InvoicedQuantity>'
            f'<cbc:LineExtensionAmount currencyID="{cur}">{ln.net}</cbc:LineExtensionAmount>'
            f'<cac:TaxTotal><cbc:TaxAmount currencyID="{cur}">{ln.vat}</cbc:TaxAmount><cbc:RoundingAmount currencyID="{cur}">{Decimal(ln.net) + Decimal(ln.vat)}</cbc:RoundingAmount></cac:TaxTotal>'
            f'<cac:Item><cbc:Name>{x(ln.description or str(ln.product or ""))}</cbc:Name><cac:ClassifiedTaxCategory><cbc:ID>{cat}</cbc:ID>'
            f'<cbc:Percent>{(t.rate if t else 0):.2f}</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item>'
            f'<cac:Price><cbc:PriceAmount currencyID="{cur}">{ln.price}</cbc:PriceAmount></cac:Price></cac:InvoiceLine>')
    billing = (f'<cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>{x(doc.original.number)}</cbc:ID></cac:InvoiceDocumentReference></cac:BillingReference>'
               if doc.original_id else '')
    reason = (f'<cac:PaymentMeans><cbc:PaymentMeansCode>10</cbc:PaymentMeansCode><cbc:InstructionNote>{x(doc.notes or "Correction")[:200]}</cbc:InstructionNote></cac:PaymentMeans>'
              if doc.kind in ('credit', 'debit') else '')
    return (f'<?xml version="1.0" encoding="UTF-8"?><{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
            f'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
            f'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2" '
            f'xmlns:ext="urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2">'
            f'<cbc:ProfileID>reporting:1.0</cbc:ProfileID><cbc:ID>{x(doc.number)}</cbc:ID><cbc:UUID>{doc.einv_uuid}</cbc:UUID>'
            f'<cbc:IssueDate>{issued:%Y-%m-%d}</cbc:IssueDate><cbc:IssueTime>{issued:%H:%M:%S}</cbc:IssueTime>'
            f'<cbc:InvoiceTypeCode name="{name}">{code}</cbc:InvoiceTypeCode><cbc:DocumentCurrencyCode>{cur}</cbc:DocumentCurrencyCode>'
            f'<cbc:TaxCurrencyCode>SAR</cbc:TaxCurrencyCode>{billing}'
            f'<cac:AdditionalDocumentReference><cbc:ID>ICV</cbc:ID><cbc:UUID>{icv}</cbc:UUID></cac:AdditionalDocumentReference>'
            f'<cac:AdditionalDocumentReference><cbc:ID>PIH</cbc:ID><cac:Attachment><cbc:EmbeddedDocumentBinaryObject mimeCode="text/plain">{pih}'
            f'</cbc:EmbeddedDocumentBinaryObject></cac:Attachment></cac:AdditionalDocumentReference>'
            f'<cac:AccountingSupplierParty><cac:Party><cac:PartyTaxScheme><cbc:CompanyID>{x(st.trn)}</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>'
            f'</cac:PartyTaxScheme><cac:PartyLegalEntity><cbc:RegistrationName>{x(_seller())}</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>'
            f'<cac:AccountingCustomerParty><cac:Party><cac:PartyTaxScheme><cbc:CompanyID>{x(getattr(p, "tax_id", "") or doc.bill_to_trn or "")}</cbc:CompanyID>'
            f'<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme><cac:PartyLegalEntity><cbc:RegistrationName>{x(doc.bill_to_name or str(p))}'
            f'</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party></cac:AccountingCustomerParty>'
            f'<cac:Delivery><cbc:ActualDeliveryDate>{(doc.supply_date or doc.date):%Y-%m-%d}</cbc:ActualDeliveryDate></cac:Delivery>{reason}'
            f'<cac:TaxTotal><cbc:TaxAmount currencyID="{cur}">{doc.vat}</cbc:TaxAmount></cac:TaxTotal>'
            f'<cac:TaxTotal><cbc:TaxAmount currencyID="SAR">{S.r2(Decimal(doc.vat) * Decimal(doc.rate or 1))}</cbc:TaxAmount></cac:TaxTotal>'
            f'<cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID="{cur}">{doc.net}</cbc:LineExtensionAmount>'
            f'<cbc:TaxExclusiveAmount currencyID="{cur}">{doc.net}</cbc:TaxExclusiveAmount><cbc:TaxInclusiveAmount currencyID="{cur}">{doc.total}</cbc:TaxInclusiveAmount>'
            f'<cbc:PayableAmount currencyID="{cur}">{doc.total}</cbc:PayableAmount></cac:LegalMonetaryTotal>' + ''.join(lines_xml) + f'</{root}>')


def _seller():
    try:
        from ZeoMasters.docout import _company
        return _company() or 'Company'
    except Exception:   # noqa: BLE001
        return 'Company'


def invoice_hash(xml):
    return base64.b64encode(hashlib.sha256(xml.encode('utf-8')).digest()).decode()


def sign(hash_b64):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    k = _key()
    sig = k.sign(base64.b64decode(hash_b64), ec.ECDSA(hashes.SHA256()))
    pub = k.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return sig, pub


def verify(hash_b64, sig, pub):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        serialization.load_der_public_key(pub).verify(sig, base64.b64decode(hash_b64), ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False


def _cert_signature():
    st = S.settings()
    if not st.zatca_csid:
        return b''
    try:
        from cryptography import x509
        der = base64.b64decode(base64.b64decode(st.zatca_csid))
        return x509.load_der_x509_certificate(der).signature
    except Exception:   # noqa: BLE001
        return b''


def qr(doc, issued, h, sig, pub):
    raw = (_tlv(1, _seller()) + _tlv(2, S.settings().trn) + _tlv(3, issued.strftime('%Y-%m-%dT%H:%M:%S')) + _tlv(4, f'{Decimal(doc.total):.2f}')
           + _tlv(5, f'{Decimal(doc.vat):.2f}') + _tlv(6, h) + _tlv(7, base64.b64encode(sig).decode()) + _tlv(8, pub))
    if simplified(doc):
        cs = _cert_signature()
        if cs:
            raw += _tlv(9, cs)
    return base64.b64encode(raw).decode()


def stamp(doc):
    """at posting: the next counter of the unit, the hash chain, the XML, the signature and the QR (the settings row is locked so two postings never
    take the same counter)"""
    from .models import LedgerSettings
    if doc.zatca_icv:
        return doc
    st = LedgerSettings.objects.select_for_update().get(pk=S.settings().pk)
    if not st.zatca_key:
        return doc   # not onboarded yet: the invoice is posted; it is stamped when the unit is onboarded (Stamp e-invoice)
    if not doc.einv_uuid:
        doc.einv_uuid = str(_uuid.uuid4())
    icv = st.zatca_icv + 1
    pih = st.zatca_pih or FIRST_PIH
    issued = timezone.localtime()
    xml = build_xml(doc, icv, pih, issued)
    h = invoice_hash(xml)
    sig, pub = sign(h)
    doc.zatca_icv, doc.zatca_pih, doc.zatca_hash, doc.zatca_xml = icv, pih, h, xml
    doc.zatca_qr = qr(doc, issued, h, sig, pub)
    doc.einv_status = 'ready'
    LedgerSettings.objects.filter(pk=st.pk).update(zatca_icv=icv, zatca_pih=h)
    S.settings.cache_clear() if hasattr(S.settings, 'cache_clear') else None
    return doc


def submit(doc):
    """clearance (standard tax invoice) or reporting (simplified, within 24 hours) through the FATOORA API"""
    if not doc.zatca_xml:
        raise ZatcaError('Stamp the e-invoice first.')
    st = S.settings()
    kind = 'reporting' if simplified(doc) else 'clearance'
    body = {'invoiceHash': doc.zatca_hash, 'uuid': doc.einv_uuid, 'invoice': base64.b64encode(doc.zatca_xml.encode()).decode()}
    code, js = _http('POST', f'{BASE[st.zatca_env]}/invoices/{kind}/single', {**_auth(), 'Clearance-Status': '1' if kind == 'clearance' else '0'}, body)
    js = js or {}
    status = js.get('clearanceStatus') or js.get('reportingStatus') or ''
    ok = code in (200, 202) and status in ('CLEARED', 'REPORTED')
    msgs = [m.get('message', '') for m in ((js.get('validationResults') or {}).get('errorMessages') or []) + ((js.get('validationResults') or {}).get('warningMessages') or [])]
    doc.einv_status = 'accepted' if ok else 'rejected'
    doc.einv_message = (status + ' ' + '; '.join(msgs))[:255]
    if ok and js.get('clearedInvoice'):
        doc.zatca_xml = base64.b64decode(js['clearedInvoice']).decode('utf-8', 'replace')
    doc.save(update_fields=['einv_status', 'einv_message', 'zatca_xml'])
    return ok, kind, doc.einv_message


def chain_ok():
    """every stamped invoice carries the hash of the one before it and the counters follow on (the audit check)"""
    from .models import Document
    prev, n, bad = None, 0, []
    for d in Document.objects.exclude(zatca_icv=None).order_by('zatca_icv'):
        exp_pih = prev.zatca_hash if prev else FIRST_PIH
        if d.zatca_pih != exp_pih or (prev and d.zatca_icv != prev.zatca_icv + 1):
            bad.append(d.number)
        if invoice_hash(d.zatca_xml) != d.zatca_hash and d.einv_status != 'accepted':
            bad.append(f'{d.number} (changed)')
        prev, n = d, n + 1
    return n, bad
