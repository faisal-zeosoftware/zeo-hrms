from django.urls import path

from .api import HubView, OrderView, POSView, PublicView
from .app import app

urlpatterns = [path('api/pos/<str:call>/', POSView.as_view(app=app)),                 # v1.94.0 the till
               path('api/hub/<str:call>/', HubView.as_view(app=app)),                 # v1.95.0 the offline register app and the store hub (device key)
               path('api/order/<str:token>/', OrderView.as_view(app=app)),           # v1.96.0 QR ordering at the table
               path('api/public/<str:kind>/<str:token>/', PublicView.as_view(app=app))] + app.urls()   # v1.98.0 online ordering, pickup screen, invoice request   # v1.96.0 QR ordering at the table
