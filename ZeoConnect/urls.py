from django.urls import path

from . import views as V

urlpatterns = [
    path('api/overview/', V.OverviewView.as_view()),
    path('api/connections/', V.ConnectionsView.as_view()),
    path('api/connections/<int:pk>/', V.ConnectionsView.as_view()),
    path('api/connections/<int:pk>/<str:action>/', V.ConnectionsView.as_view()),
    path('api/rules/', V.RulesView.as_view()),
    path('api/rules/<int:pk>/', V.RulesView.as_view()),
    path('api/rules/<int:pk>/<str:action>/', V.RulesView.as_view()),
    path('api/mappings/', V.MappingsView.as_view()),
    path('api/mappings/<int:pk>/', V.MappingsView.as_view()),
    path('api/outbox/', V.OutboxView.as_view()),
    path('api/outbox/<int:pk>/', V.OutboxView.as_view()),
    path('api/outbox/<int:pk>/<str:action>/', V.OutboxView.as_view()),
    path('api/preview/', V.PreviewView.as_view()),
]
