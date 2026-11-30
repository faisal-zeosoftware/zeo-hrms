from django.urls import path

from . import public as P
from .app import app
from .pdf import JobPdfView

urlpatterns = [path('api/r/<str:kind>/<int:pk>/pdf/', JobPdfView.as_view(app=app)),   # v1.83.0 job card, estimate, quotation, tax invoice
               # v1.105.2 the pages without a sign-in: the customer's job page (approval, payment), signatures, portal, booking, technician screen
               path('api/p/job/<str:token>/', P.JobPage.as_view()),
               path('api/p/file/<str:token>/<int:pk>/', P.FilePage.as_view()),
               path('api/p/sign/<str:token>/<str:stage>/', P.SignPage.as_view()),
               path('api/p/my/<str:token>/', P.PortalPage.as_view()),
               path('api/p/book/', P.BookPage.as_view()),
               path('api/p/floor/', P.FloorPage.as_view())] + app.urls()
