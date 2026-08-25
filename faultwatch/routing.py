from django.urls import path

from monitoring.consumers import LiveMonitoringConsumer

websocket_urlpatterns = [
    path('ws/live/', LiveMonitoringConsumer.as_asgi()),
]
