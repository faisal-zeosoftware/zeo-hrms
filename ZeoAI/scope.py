"""v1.106.13 (security test) – which employees the AI assistants may read for this request.

None = no limit (company administrators, users with the assistant's rights and no branch limit). A set of employee ids =
only those: a branch-limited HR user gets the employees of their branches; a manager without the rights gets their direct
reports only. Set by ZeoAI.views.Base.initial on every request of the assistants (each request sets it again)."""
import contextvars

EMP_IDS = contextvars.ContextVar('zeo_ai_emp_ids', default=None)


def set_ids(ids):
    EMP_IDS.set(None if ids is None else set(ids))


def limit(qs, field='pk'):
    ids = EMP_IDS.get()
    return qs if ids is None else qs.filter(**{f'{field}__in': ids})


def allowed(emp_id):
    ids = EMP_IDS.get()
    return ids is None or (emp_id is not None and int(emp_id) in ids)
