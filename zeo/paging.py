"""v1.106.17 (QA 7/16 – paging on long lists): a few older lists sent every employee in one answer and worked out each one first –
/employee/api/ess-users/ (1,500 employees: 8 MB in 50 s) and /calendars/api/employee-attendance-summary/ (69 s). With ?page= /
?page_size= they now send one page (the work is done for that page only) and say the total in the headers X-Total-Count and
X-Next-Page (the answer stays a list, as before). Without them the whole list as before – up to 500 rows; a longer list sends its
first 500 with the same headers (the whole list held a server worker for more than a minute)."""


def page_of(request, qs, default_size=100, max_size=500):
    """(rows of the page or the whole queryset, headers)"""
    q = request.query_params if hasattr(request, 'query_params') else request.GET
    if 'page' not in q and 'page_size' not in q:
        total = qs.count()
        if total <= max_size:
            return qs, {}
        return qs[:max_size], {'X-Total-Count': str(total), 'X-Page': '1', 'X-Page-Size': str(max_size), 'X-Next-Page': '2'}
    try:
        page = max(1, int(q.get('page') or 1))
        size = min(max_size, max(1, int(q.get('page_size') or default_size)))
    except ValueError:
        from rest_framework.exceptions import ValidationError
        raise ValidationError({'detail': 'page and page_size are whole numbers.'})
    total = qs.count()
    rows = qs[(page - 1) * size: page * size]
    h = {'X-Total-Count': str(total), 'X-Page': str(page), 'X-Page-Size': str(size)}
    if page * size < total:
        h['X-Next-Page'] = str(page + 1)
    return rows, h


def respond(data, headers, status=200):
    from rest_framework.response import Response
    r = Response(data, status=status)
    for k, v in headers.items():
        r[k] = v
    return r
