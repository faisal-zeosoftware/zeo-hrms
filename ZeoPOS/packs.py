"""POS packs: payment methods (cash, card, foreign cash, gift card, store credit, credit sale, points, BNPL, payment link, staff),
reasons for discounts, returns, voids, paid in and out, and for the food and beverage pack the kitchen stations and a floor."""

METHODS = [
    {'code': 'CASH', 'name': 'Cash', 'name_ar': 'نقداً', 'kind': 'cash', 'gives_change': True, 'sequence': 1},
    {'code': 'CARD', 'name': 'Card', 'name_ar': 'بطاقة', 'kind': 'card', 'needs_reference': True, 'allows_tip': True, 'opens_drawer': False, 'sequence': 2},
    {'code': 'USD', 'name': 'US dollars', 'name_ar': 'دولار أمريكي', 'kind': 'foreign', 'currency': 'USD', 'rate': '3.6725', 'sequence': 3},
    {'code': 'GIFT', 'name': 'Gift card', 'name_ar': 'بطاقة هدية', 'kind': 'giftcard', 'opens_drawer': False, 'offline_ok': False, 'sequence': 4},
    {'code': 'CREDIT', 'name': 'Store credit', 'name_ar': 'رصيد المتجر', 'kind': 'storecredit', 'opens_drawer': False, 'offline_ok': False, 'sequence': 5},
    {'code': 'ACCOUNT', 'name': 'On account', 'name_ar': 'على الحساب', 'kind': 'credit', 'opens_drawer': False, 'offline_ok': False, 'sequence': 6},
    {'code': 'POINTS', 'name': 'Loyalty points', 'name_ar': 'نقاط الولاء', 'kind': 'points', 'opens_drawer': False, 'offline_ok': False, 'sequence': 7},
    {'code': 'TABBY', 'name': 'Tabby', 'name_ar': 'تابي', 'kind': 'bnpl', 'opens_drawer': False, 'offline_ok': False, 'needs_reference': True,
     'is_active': False, 'sequence': 8},
    {'code': 'TAMARA', 'name': 'Tamara', 'name_ar': 'تمارا', 'kind': 'bnpl', 'opens_drawer': False, 'offline_ok': False, 'needs_reference': True,
     'is_active': False, 'sequence': 9},
    {'code': 'LINK', 'name': 'Payment link / QR', 'name_ar': 'رابط دفع', 'kind': 'link', 'opens_drawer': False, 'offline_ok': False, 'needs_reference': True,
     'sequence': 10},
]

REASONS = [
    ('D-DMG', 'Damaged packaging', 'تلف في التغليف', 'discount', True), ('D-LOY', 'Regular customer', 'عميل دائم', 'discount', True),
    ('D-PM', 'Price match', 'مطابقة السعر', 'discount', True), ('D-STF', 'Staff discount', 'خصم الموظفين', 'discount', True),
    ('P-TAG', 'Shelf price differs', 'سعر الرف مختلف', 'price', True),
    ('R-CHG', 'Changed mind', 'غير رأيه', 'return', True), ('R-SIZE', 'Wrong size or colour', 'مقاس أو لون خطأ', 'return', True),
    ('R-DEF', 'Faulty', 'معيب', 'return', False), ('R-EXP', 'Expired', 'منتهي الصلاحية', 'return', False),
    ('V-ERR', 'Rung by mistake', 'أدخل بالخطأ', 'void', True), ('V-CUS', 'Customer left', 'غادر العميل', 'void', True),
    ('I-FLT', 'Float top-up', 'زيادة الفكة', 'paid_in', True), ('I-OTH', 'Other income', 'دخل آخر', 'paid_in', True),
    ('O-PET', 'Petty expense', 'مصروف نثري', 'paid_out', True), ('O-DEL', 'Delivery charge paid', 'رسوم توصيل', 'paid_out', True),
    ('N-CHG', 'Change for the customer', 'فكة للعميل', 'no_sale', True),
    ('W-SPL', 'Spoiled', 'تالف', 'wastage', False), ('W-DRP', 'Dropped', 'سقط', 'wastage', False),
    ('C-MGR', 'Manager complimentary', 'ضيافة المدير', 'comp', True),
]


def _rows(extra=None):
    rows = {'method': METHODS, 'reason': [{'code': c, 'name': n, 'name_ar': a, 'kind': k, 'restock': r} for c, n, a, k, r in REASONS]}
    rows.update(extra or {})
    return rows


PACKS = {
    'retail': {'label': 'Retail store', 'description': 'Cash, card, US dollars, gift cards, store credit, credit sales, points, payment links (Tabby and Tamara switched off), '
               'and the reasons for discounts, price changes, returns, voids, paid in and out.',
               'highlights': ['10 payment methods', '19 reasons'], 'rows': _rows()},
    'food': {'label': 'Restaurant / café', 'description': 'The retail methods and reasons, with wastage and complimentary reasons for the kitchen.',
             'highlights': ['10 payment methods', '19 reasons', 'Dine-in, takeaway, delivery'], 'rows': _rows()},
}
