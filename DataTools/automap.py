"""v1.107.2 (G11): the columns of another system's export are matched to ZEO's columns by their usual names.

The import window matched a column only when its heading was the ZEO label or key; a Zoho Books "Contacts.csv" got 4 of its 12
columns, and "Contact Type" went to "Type". When no mapping of this file layout is remembered, the window now gets a suggestion:
the ZEO label or key first, then the names Tally, Zoho Books, QuickBooks, Sage and Excel templates use for the same thing. A column
that matches nothing stays unmapped (never a guess on a near word)."""
import re

# ZEO field key → the headings other systems use (lower case, words only)
SYNONYMS = {
    'name': ['display name', 'contact name', 'company name', 'customer name', 'supplier name', 'vendor name', 'ledger name', 'account name',
             'party name', 'customer', 'vendor', 'supplier', 'item name', 'product name', 'stock item'],
    'role': ['contact type', 'customer or vendor', 'type of contact', 'party type'],
    'roles': ['contact type', 'customer or vendor', 'type of contact', 'party type', 'roles', 'role'],
    'address': ['billing address', 'billing street', 'billing address line 1', 'address', 'address 1', 'street', 'mailing address'],
    'mobile': ['mobile', 'mobile phone', 'mobile number', 'cell', 'cell phone'],
    'email': ['emailid', 'email id', 'e mail', 'email address', 'primary email', 'mail'],
    'phone': ['phone', 'phone number', 'telephone', 'tel', 'work phone', 'contact number', 'landline'],
    'tax_id': ['trn', 'tax registration number', 'tax reg no', 'vat number', 'vat registration number', 'vat reg no', 'tax number',
               'trn number', 'gstin', 'tax id'],
    'billing_address': ['billing address', 'billing street', 'billing address line 1', 'address', 'bill to', 'address 1', 'street'],
    'shipping_address': ['shipping address', 'shipping street', 'ship to', 'delivery address'],
    'city': ['billing city', 'town', 'city'],
    'country': ['billing country', 'country', 'country region', 'country code'],
    'currency': ['currency code', 'currency', 'curr'],
    'payment_term': ['payment terms', 'payment terms label', 'terms', 'credit terms', 'credit days'],
    'credit_limit': ['credit limit', 'credit limit amount'],
    'website': ['website', 'web', 'url'],
    'code': ['sku', 'item code', 'product code', 'part number', 'part no', 'stock code', 'account code', 'customer code', 'supplier code',
             'contact id', 'ledger code', 'alias'],
    'number': ['invoice number', 'invoice no', 'bill number', 'bill no', 'voucher number', 'voucher no', 'document number', 'doc no'],
    'reference': ['reference', 'reference number', 'ref', 'ref no', 'order number', 'po number', 'lpo number'],
    'date': ['invoice date', 'bill date', 'voucher date', 'transaction date', 'txn date', 'document date', 'posting date'],
    'due_date': ['due date', 'payment due date'],
    'notes': ['notes', 'memo', 'narration', 'remarks', 'description'],
    'sale_price': ['rate', 'selling price', 'sales price', 'sale price', 'price', 'unit price'],
    'cost': ['purchase rate', 'purchase price', 'cost price', 'cost', 'standard cost', 'unit cost'],
    'qty': ['quantity', 'qty', 'opening quantity', 'quantity on hand'],
    'uom': ['unit', 'unit of measure', 'uom', 'units'],
    'debit': ['debit', 'dr', 'debit amount'],
    'credit': ['credit', 'cr', 'credit amount'],
    'amount': ['amount', 'total', 'invoice total', 'balance'],
    'emp_code': ['employee id', 'employee code', 'emp id', 'staff id', 'employee number'],
    'emp_first_name': ['first name', 'given name'],
    'emp_last_name': ['last name', 'surname', 'family name'],
}


PREFER_SYNONYM = {'contact type', 'customer or vendor', 'party type'}


def _norm(s):
    return re.sub(r'[^a-z0-9]+', ' ', str(s or '').lower().replace('*', '')).strip()


def suggest(headers, fields):
    """{heading: field key} – the ZEO label / key first, then the usual names; each field at most once"""
    keys = {f['key'] for f in fields}
    by_label = {}
    for f in fields:
        by_label.setdefault(_norm(f.get('label')), f['key'])
        by_label.setdefault(_norm(f['key']), f['key'])
    syn = {}
    for k, names in SYNONYMS.items():
        if k in keys:
            for n in names:
                syn.setdefault(_norm(n), k)
    out, used = {}, set()
    for h in headers or []:
        n = _norm(h)
        # "Contact Type" of Zoho / QuickBooks holds customer / vendor – the roles, not ZEO's contact type of a person
        k = syn.get(n) if n in PREFER_SYNONYM and syn.get(n) else by_label.get(n)
        if k is None:
            k = syn.get(n)
        if k is not None and k not in used:
            out[h] = k
            used.add(k)
    return out
