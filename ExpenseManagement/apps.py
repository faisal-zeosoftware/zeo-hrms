from django.apps import AppConfig


def _scope(viewset_cls):
    """v1.107.10 (QA 1 by hand, B1079-05): who may open an expense record outside its own screens – the receipt at /media/ and
    the record panel (notes, files). The expense tables keep the employee as a number (employee_id), so the generic rule found
    another path to an employee (merchant_partner → employee) and an employee could not open the receipt of her own expense
    (403), nor the approver. The rule is now the same as the expense screens: own rows, rows waiting for me as approver, and
    all rows of my branches with view_<model> (or an administrator)."""
    def fn(request, qs):
        v = viewset_cls()
        v.request = request
        v.kwargs, v.args, v.format_kwarg, v.action = {}, (), None, 'retrieve'
        v.queryset = qs
        return v.get_queryset()
    return fn


class ExpenseManagementConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ExpenseManagement'
    verbose_name = 'Expense management'

    def ready(self):
        from . import signals  # noqa: F401  (payslips → expense reports paid with the payroll)
        try:
            from Chatter.views import register_scope
            from . import views as V
            register_scope(V.Expense, _scope(V.ExpenseViewSet))
            register_scope(V.ExpenseReport, _scope(V.ReportViewSet))
            register_scope(V.Trip, _scope(V.TripViewSet))
            register_scope(V.ExpenseAdvance, _scope(V.AdvanceViewSet))
        except Exception:   # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception('expense record scopes')
