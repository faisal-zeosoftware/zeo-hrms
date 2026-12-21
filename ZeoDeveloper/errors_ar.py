"""v1.84.1 (#218, the other team's updated 1.80.4 patch): the messages of a script run and of Check in the reader's language.

The run log keeps the English message (it is what support reads). The screens get the message in the language of the user
(Arabic today): each English template below is matched with its values, and the values are put into the Arabic text.
The Arabic of the patch (a PDF) could not be copied – written again here.
A message that matches nothing is looked up in the language packs as it is, and otherwise shown in English."""
import re

# (English template with {0} {1} … , Arabic). Longer, more specific templates first where two could match.
_T = [
    # v1.107.2 (QA 14) custom fields of app screens
    ('{0} has no custom field "{1}" (Design this form on its screen adds one).', '{0} ليس فيه حقل مخصص "{1}" (أضفه من "تصميم هذا النموذج" في شاشته).'),
    ('{0} has no custom field "{1}".', '{0} ليس فيه حقل مخصص "{1}".'),
    ('set_custom: {0}', 'set_custom: {0}'),
    ('the script was stopped: it ran longer than {0} seconds.', 'أُوقف البرنامج النصي: عمل أكثر من {0} ثانية.'),
    ('the script was stopped: it ran more than {0} steps (an endless loop?).', 'أُوقف البرنامج النصي: نفّذ أكثر من {0} خطوة (حلقة لا تنتهي؟).'),
    ('the script was stopped: a list, text or table of {0} items is more than the limit of {1} (memory).', 'أُوقف البرنامج النصي: قائمة أو نص أو جدول من {0} عنصر يتجاوز الحد البالغ {1} (الذاكرة).'),
    ('the script was stopped: it made more than {0} items in total (memory).', 'أُوقف البرنامج النصي: أنشأ أكثر من {0} عنصر إجمالاً (الذاكرة).'),
    ('the script was stopped: functions called each other more than {0} deep.', 'أُوقف البرنامج النصي: استدعت الدوال بعضها بعمق يتجاوز {0}.'),
    ('the script was stopped: it read more than {0} records.', 'أُوقف البرنامج النصي: قرأ أكثر من {0} سجل.'),
    ('the script was stopped: it changed more than {0} records.', 'أُوقف البرنامج النصي: غيّر أكثر من {0} سجل.'),
    ('the script was stopped: a number became too large.', 'أُوقف البرنامج النصي: أصبح رقم كبيراً جداً.'),
    ('the script was stopped: a power above 1000 is too large.', 'أُوقف البرنامج النصي: الأُس الأكبر من 1000 كبير جداً.'),
    ('the script was stopped: more than 2,000 log lines.', 'أُوقف البرنامج النصي: أكثر من 2,000 سطر في السجل.'),
    ('the script is nested too deeply (brackets or calls).', 'البرنامج النصي متداخل بعمق كبير (أقواس أو استدعاءات).'),
    ('stopped by the script: {0}', 'أوقفه البرنامج النصي: {0}'),
    ('ZEO could not finish the run ({0}). The server log has the details.', 'لم يتمكن ZEO من إكمال التشغيل ({0}). التفاصيل في سجل الخادم.'),
    ('The script is empty.', 'البرنامج النصي فارغ.'),
    ('The script is too long (more than 100,000 characters).', 'البرنامج النصي طويل جداً (أكثر من 100,000 حرف).'),
    ('the indentation is wrong here – the lines of one block must start at the same column.', 'المسافة البادئة خاطئة هنا – يجب أن تبدأ أسطر الكتلة الواحدة من العمود نفسه.'),
    ('a bracket or a quote is not closed.', 'قوس أو علامة اقتباس غير مغلقة.'),
    ('a ":" is missing at the end of this line (after if / for / def / else …).', 'تنقص النقطتان ":" في نهاية هذا السطر (بعد if / for / def / else …).'),
    ('this line is not valid Python – check brackets, commas, quotes and ":".', 'هذا السطر ليس Python صحيحاً – تحقق من الأقواس والفواصل وعلامات الاقتباس و ":".'),
    ('this line is not valid Python ({0}).', 'هذا السطر ليس Python صحيحاً ({0}).'),
    ('import is not allowed in scripts – everything a script may use is already there (see Help).', 'import غير مسموح في البرامج النصية – كل ما يمكن للبرنامج النصي استخدامه متاح مسبقاً (انظر المساعدة).'),
    ('classes are not allowed in scripts – use functions and dictionaries.', 'الأصناف (class) غير مسموحة في البرامج النصية – استخدم الدوال والقواميس.'),
    ('"global" is not allowed in scripts – return the value from the function instead.', '"global" غير مسموح في البرامج النصية – أعد القيمة من الدالة بدلاً من ذلك.'),
    ('"lambda" is not allowed in scripts – write a small function with def.', '"lambda" غير مسموح في البرامج النصية – اكتب دالة صغيرة باستخدام def.'),
    ('"match" is not allowed in scripts – use if / elif.', '"match" غير مسموح في البرامج النصية – استخدم if / elif.'),
    ('use a list [ ... for ... ] instead of ( ... for ... ).', 'استخدم قائمة [ ... for ... ] بدلاً من ( ... for ... ).'),
    ('* and ** in calls are not allowed in scripts.', '* و ** في الاستدعاءات غير مسموحة في البرامج النصية.'),
    ('** in calls is not allowed in scripts.', '** في الاستدعاءات غير مسموح في البرامج النصية.'),
    ('** in a dictionary is not allowed in scripts.', '** في القاموس غير مسموح في البرامج النصية.'),
    ('the := operator is not allowed in scripts.', 'المعامل := غير مسموح في البرامج النصية.'),
    ('decorators (@...) are not allowed in scripts.', 'المزخرفات (@...) غير مسموحة في البرامج النصية.'),
    ('functions in scripts take plain arguments only (no *args / **kwargs).', 'الدوال في البرامج النصية تأخذ وسائط عادية فقط (بدون *args / **kwargs).'),
    ('nested { } in an f-string format is not allowed.', 'الأقواس { } المتداخلة في تنسيق f-string غير مسموحة.'),
    ('"{0}" is not allowed in scripts.', '"{0}" غير مسموح في البرامج النصية.'),
    ('this operator (bit operations, @) is not allowed in scripts.', 'هذا المعامل (عمليات البت، @) غير مسموح في البرامج النصية.'),
    ('this operator is not allowed in scripts.', 'هذا المعامل غير مسموح في البرامج النصية.'),
    ('this kind of assignment is not allowed in scripts.', 'هذا النوع من الإسناد غير مسموح في البرامج النصية.'),
    ('this kind of value is not allowed in scripts.', 'هذا النوع من القيم غير مسموح في البرامج النصية.'),
    ('names starting with "_" are not allowed.', 'الأسماء التي تبدأ بـ "_" غير مسموحة.'),
    ('names starting with "_" are not allowed ({0}).', 'الأسماء التي تبدأ بـ "_" غير مسموحة ({0}).'),
    ('function names starting with "_" are not allowed ({0}).', 'أسماء الدوال التي تبدأ بـ "_" غير مسموحة ({0}).'),
    ('attributes starting with "_" are not allowed (.{0}).', 'الخصائص التي تبدأ بـ "_" غير مسموحة (.{0}).'),
    ('"{0}" is a name of ZEO – choose another name for your variable.', '"{0}" اسم من أسماء ZEO – اختر اسماً آخر لمتغيرك.'),
    ('"break" / "continue" outside a loop.', '"break" / "continue" خارج حلقة.'),
    ('the format ":{0}" is not allowed in scripts (use e.g. :.2f or :,.2f).', 'التنسيق ":{0}" غير مسموح في البرامج النصية (استخدم مثلاً :.2f أو :,.2f).'),
    ('the format ":{0}" does not fit a {1}.', 'التنسيق ":{0}" لا يناسب {1}.'),
    ('division by zero.', 'قسمة على صفر.'),
    ('item {0} is past the end of the list.', 'العنصر {0} بعد نهاية القائمة.'),
    ('the key {0} is not in the dictionary – use .get({1}) when it may be missing.', 'المفتاح {0} غير موجود في القاموس – استخدم .get({1}) عندما قد يكون مفقوداً.'),
    ('the name "{0}" is not known – this is not allowed in scripts.', 'الاسم "{0}" غير معروف – وهذا غير مسموح في البرامج النصية.'),
    ('the name "{0}" is not known.', 'الاسم "{0}" غير معروف.'),
    ('a {0} and a {1} cannot be used with this operator.', 'لا يمكن استخدام {0} و {1} مع هذا المعامل.'),
    ('a {0} cannot be compared with a {1}.', 'لا يمكن مقارنة {0} مع {1}.'),
    ('a {0} cannot be called.', 'لا يمكن استدعاء {0}.'),
    ('a {0} cannot be cut with [a:b].', 'لا يمكن قص {0} باستخدام [a:b].'),
    ('a {0} cannot be read with [{1}].', 'لا يمكن قراءة {0} باستخدام [{1}].'),
    ('a {0} cannot be read with [ ].', 'لا يمكن قراءة {0} باستخدام [ ].'),
    ('a {0} cannot be looped over.', 'لا يمكن المرور على {0} في حلقة.'),
    ('a {0} has no "{1}" that scripts may use.', 'ليس لدى {0} "{1}" يمكن للبرامج النصية استخدامه.'),
    ('{0} has no "{1}" (see Help for what it has).', 'ليس لدى {0} "{1}" (انظر المساعدة لمعرفة ما لديه).'),
    ('cannot set .{0} of a {1}.', 'لا يمكن تعيين .{0} لـ {1}.'),
    ('cannot set an item of a {0}.', 'لا يمكن تعيين عنصر في {0}.'),
    ('del works on lists and dictionaries only.', 'del يعمل على القوائم والقواميس فقط.'),
    ('del works on names, list items and dictionary keys only.', 'del يعمل على الأسماء وعناصر القوائم ومفاتيح القواميس فقط.'),
    ('a function gave back a value scripts may not hold.', 'أعادت دالة قيمة لا يمكن للبرامج النصية الاحتفاظ بها.'),
    ('{0} names but {1} values.', '{0} أسماء مقابل {1} قيم.'),
    ('{0}() has no argument "{1}".', 'ليس لـ {0}() وسيط باسم "{1}".'),
    ('{0}() needs a value for "{1}".', 'يحتاج {0}() إلى قيمة لـ "{1}".'),
    ('{0}() takes {1} value(s) but got {2}.', 'يأخذ {0}() عدد {1} من القيم لكنه تلقى {2}.'),
    ('"{0}" is not a number.', '"{0}" ليس رقماً.'),
    ('"{0}" is too large or not a number.', '"{0}" كبير جداً أو ليس رقماً.'),
    ('the number of values given is not right.', 'عدد القيم المعطاة غير صحيح.'),
    ('one of the names= given is not known.', 'أحد الأسماء المعطاة في names= غير معروف.'),
    ('these values cannot be used together.', 'لا يمكن استخدام هذه القيم معاً.'),
    ('"{0}" is not a record type of the active apps (data.models() lists them).', '"{0}" ليس نوع سجل من التطبيقات النشطة (data.models() تعرضها).'),
    ('"{0}" is not a field of {1} (data.fields shows them).', '"{0}" ليس حقلاً في {1} (data.fields تعرضها).'),
    ('"{0}" is not a link field of {1}.', '"{0}" ليس حقل ربط في {1}.'),
    ('"{0}" cannot be set by scripts.', '"{0}" لا يمكن تعيينه من البرامج النصية.'),
    ('{0} has no field "{1}".', 'ليس لدى {0} حقل باسم "{1}".'),
    ('{0} #{1} was not found (or you may not see it).', 'لم يُعثر على {0} رقم {1} (أو لا يمكنك رؤيته).'),
    ('{0} cannot be changed by scripts (it has no screen API for it).', 'لا يمكن للبرامج النصية تغيير {0} (ليس له واجهة شاشة لذلك).'),
    ('{0} cannot be created by scripts (it has no screen API for it).', 'لا يمكن للبرامج النصية إنشاء {0} (ليس له واجهة شاشة لذلك).'),
    ("{0} belongs to ZEO's own calculations or security – scripts may read it, never change it.", '{0} جزء من حسابات ZEO أو أمانه – يمكن للبرامج النصية قراءته ولا يمكنها تغييره أبداً.'),
    ("{0} belongs to ZEO's own calculations or security – it is never changed by a script.", '{0} جزء من حسابات ZEO أو أمانه – لا يغيره أي برنامج نصي أبداً.'),
    # v1.106.9 the record actions of every app (data.actions / data.action / record.do) and the app buttons
    ('{0} has no actions scripts can run (use data.update for its fields).', 'ليس لدى {0} إجراءات يمكن للبرامج النصية تنفيذها (استخدم data.update لحقوله).'),
    ('{0} has no action "{1}" – its actions: {2}.', 'ليس لدى {0} إجراء باسم "{1}" – إجراءاته: {2}.'),
    ('"{0}" is not possible now on {1} #{2} (its state, or your rights).', '"{0}" غير ممكن الآن على {1} رقم {2} (حالته أو صلاحياتك).'),
    ('"{0}" needs: {1}.', '"{0}" يحتاج إلى: {1}.'),
    ('data.action(key, id, name, values): values is a dictionary.', 'data.action(key, id, name, values): يجب أن تكون values قاموساً.'),
    ('"{0}" is not a record id.', '"{0}" ليس رقم سجل.'),
    ('{0} is made under its parent: give "{1}".', 'يُنشأ {0} تحت سجله الأصلي: أدخل "{1}".'),
    ('a filter does not fit the field ({0}).', 'عامل تصفية لا يناسب الحقل ({0}).'),
    ('data.search(key, filters, limit): filters is a dictionary.', 'data.search(key, filters, limit): يجب أن تكون filters قاموساً.'),
    ('data.create: give the values as a dictionary.', 'data.create: أعطِ القيم كقاموس.'),
    ('data.update: give the values as a dictionary.', 'data.update: أعطِ القيم كقاموس.'),
    ('there is no custom module "{0}" in this company.', 'لا توجد وحدة مخصصة باسم "{0}" في هذه الشركة.'),
    ('the module {0} has no field "{1}".', 'ليس للوحدة {0} حقل باسم "{1}".'),
    ('change a record with record.update({...}) – then ZEO checks the values and keeps the history.', 'غيّر السجل باستخدام record.update({...}) – عندها يتحقق ZEO من القيم ويحتفظ بالسجل التاريخي.'),
    ('"{0}" is not a child table of {1}.', '"{0}" ليس جدولاً فرعياً في {1}.'),
    ('filter "{0}": use one of __gt __gte __lt __lte __ne __in __contains __empty.', 'عامل التصفية "{0}": استخدم أحد __gt __gte __lt __lte __ne __in __contains __empty.'),
    ('filter "{0}": the value cannot be compared with the field.', 'عامل التصفية "{0}": لا يمكن مقارنة القيمة مع الحقل.'),
    ('records.search(module, filters, limit): filters is a dictionary, e.g. {"state": "open"}.', 'records.search(module, filters, limit): يجب أن تكون filters قاموساً، مثل {"state": "open"}.'),
    ('records.create(module, data): data is a dictionary of field keys.', 'records.create(module, data): يجب أن تكون data قاموساً بمفاتيح الحقول.'),
    ('employees.search(filters, limit): filters is a dictionary, e.g. {"gender": "Male"}.', 'employees.search(filters, limit): يجب أن تكون filters قاموساً، مثل {"gender": "Male"}.'),
    ('employees.search: "{0}" is not an employee field (see Help).', 'employees.search: "{0}" ليس حقلاً من حقول الموظف (انظر المساعدة).'),
    ('http: "{0}" is not a web address.', 'http: "{0}" ليس عنوان ويب.'),
    ('http: the site "{0}" is not allowed – an administrator adds it in Developer › Settings › Allowed sites.', 'http: الموقع "{0}" غير مسموح – يضيفه المسؤول في المطوّر › الإعدادات › المواقع المسموحة.'),
    ('http: addresses inside the server network are never allowed.', 'http: العناوين داخل شبكة الخادم غير مسموحة أبداً.'),
    ('http: the site did not answer ({0}).', 'http: لم يُجب الموقع ({0}).'),
    ('http: the answer is larger than 1 MB.', 'http: الرد أكبر من 1 ميغابايت.'),
    ('"{0}" is not in the rate table "{1}".', '"{0}" غير موجود في جدول الأسعار "{1}".'),
    ('"{0}" is not in the rate table "{1}"', '"{0}" غير موجود في جدول الأسعار "{1}"'),
    ('the rate table "{0}" has no column "{1}".', 'ليس لجدول الأسعار "{0}" عمود باسم "{1}".'),
    ('the rate table "{0}" has no column "{1}"', 'ليس لجدول الأسعار "{0}" عمود باسم "{1}"'),
    ('the rate table "{0}" has no columns', 'ليس لجدول الأسعار "{0}" أعمدة'),
    ('there is no rate table "{0}".', 'لا يوجد جدول أسعار باسم "{0}".'),
    ('there is no rate table "{0}"', 'لا يوجد جدول أسعار باسم "{0}"'),
]

_COMPILED = None


def _compile():
    global _COMPILED
    out = []
    for en, ar in _T:
        parts = re.split(r'(\{\d\})', en)
        rx = ''.join('(?P<g%s>.+?)' % p[1] if re.fullmatch(r'\{\d\}', p) else re.escape(p) for p in parts)
        out.append((re.compile('^' + rx + '$', re.S), ar))
    _COMPILED = out
    return out


def _one(msg):
    for rx, ar in (_COMPILED or _compile()):
        m = rx.match(msg)
        if m:
            vals = {k: v for k, v in m.groupdict().items()}
            return re.sub(r'\{(\d)\}', lambda x: _type_word(vals.get('g' + x.group(1), '')), ar)
    return None


_TYPES = {'nothing (None)': 'لا شيء (None)', 'yes/no': 'نعم/لا', 'number': 'رقم', 'text': 'نص', 'list': 'قائمة', 'dictionary': 'قاموس', 'set': 'مجموعة', 'date': 'تاريخ', 'date and time': 'تاريخ ووقت', 'value': 'قيمة', 'ZEO object': 'كائن ZEO'}


def _type_word(v):
    return _TYPES.get(v, v)


def translate(msg, lang):
    """The message in `lang` (only Arabic has a script-message translation); English when unknown."""
    if not msg or not lang or not str(lang).lower().startswith('ar'):
        return msg
    msg = str(msg)
    got = _one(msg)
    if got is not None:
        return got
    # "name(): message" / "name: message" / "TRIP-00001: message" – keep the name, translate the rest
    m = re.match(r'^([\w.#\-]+(?:\(\))?(?: line \d+)?): (.+)$', msg, re.S)
    if m:
        rest = translate(m.group(2), lang)
        if rest != m.group(2):
            return f'{m.group(1)}: {rest}'
    try:   # a message of an app or of an action (already in the language packs)
        from Translations.i18n import tr
        t = tr(msg, lang=lang)
        if t and t != msg:
            return t
    except Exception:   # noqa: BLE001
        pass
    return msg
