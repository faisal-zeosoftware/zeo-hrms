from django.urls import path
from . import views as V

urlpatterns = [
    path('api/', V.StatusView.as_view()),
    path('api/banner/', V.BannerView.as_view()),
    path('api/upload/', V.UploadView.as_view()),
    path('api/activate/', V.ActivateOnlineView.as_view()),              # v1.107.2 online activation / renewal
    path('api/remote/activate/', V.RemoteActivateView.as_view()),       # v1.107.2 Adept's licence server
    path('api/support-access/', V.SupportAccessView.as_view()),         # v1.107.2 Adept remote support with consent
    path('api/enterprise-request/', V.EnterpriseRequestView.as_view()),
    path('api/console/requests/', V.ConsoleRequestsView.as_view()),
    path('api/console/requests/<int:pk>/', V.ConsoleRequestsView.as_view()),
    path('api/console/licences/', V.ConsoleLicencesView.as_view()),
    path('api/console/licences/<int:pk>/<str:what>/', V.ConsoleLicencesView.as_view()),
]
