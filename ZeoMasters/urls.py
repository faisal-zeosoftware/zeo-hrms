from django.urls import path

from .app import app
from . import views as V
from . import quick as Q   # v1.73.5
from . import portal as TP   # v1.96.0 (#241)
from . import doclinks as DL   # v1.105.4

urlpatterns = app.urls() + [
    # v1.44.0 accounting-ready
    path('api/partners/<int:pk>/statement/', V.StatementView.as_view()),
    path('api/valuation/', V.ValuationView.as_view()),
    path('api/balances/refresh/', V.BalancesView.as_view()),
    path('api/quick/meta/', Q.QuickMetaView.as_view()),     # v1.73.5 "+ Create new …" in every master drop-down
    path('api/quick/names/', Q.QuickNamesView.as_view()),   # v1.73.5 the names the masters are known by
    # v1.96.0 (#241) the customer / supplier portal
    path('api/portal/me/', TP.MeView.as_view()),
    path('api/portal/orders/', TP.OrdersView.as_view()),
    path('api/portal/accept/', TP.AcceptView.as_view()),
    path('api/portal/statement/', TP.StatementView.as_view()),
    path('api/portal/invoices/', TP.InvoicesView.as_view()),
    path('api/portal/prices/', TP.PricesView.as_view()),
    path('api/portal/pos/', TP.PurchaseOrdersView.as_view()),
    path('api/portal/confirm/', TP.ConfirmPoView.as_view()),
    path('api/portal/asn/', TP.AsnView.as_view()),
    path('api/portal/supplier-invoices/', TP.SupplierInvoiceView.as_view()),
    path('api/portal/pdf/<str:kind>/<int:pk>/', TP.PdfView.as_view()),
    path('api/portal/vmi/', TP.VmiView.as_view()),   # v1.96.0 (#247)
    # v1.105.4 documents by a link (WhatsApp / e-mail): the document page, its PDF, the supplier's answer to an RFQ
    path('api/p/doc/', DL.DocPage.as_view()),
    path('api/p/doc/pdf/', DL.DocPdf.as_view()),
    path('api/p/rfq/', DL.RfqPage.as_view()),
]
