from django.urls import path

from monitoring.consumers import DeviceTelemetryConsumer, LiveMonitoringConsumer

websocket_urlpatterns = [
    path('ws/live/', LiveMonitoringConsumer.as_asgi()),
    path('ws/device/', DeviceTelemetryConsumer.as_asgi()),
]
