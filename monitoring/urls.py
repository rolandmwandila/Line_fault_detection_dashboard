from django.urls import path

from . import views

app_name = 'monitoring'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('live/', views.live_monitoring, name='live_monitoring'),
    path('devices/', views.devices, name='devices'),
    path('settings/', views.settings_page, name='settings'),
    path('network/', views.distribution_network, name='distribution_network'),
    path('history/', views.fault_history, name='fault_history'),
    path('history/<int:pk>/', views.fault_detail, name='fault_detail'),
    path('history/export/', views.export_faults_csv, name='export_faults_csv'),
    path('reports/', views.reports_view, name='reports'),
    path('reports/export/', views.export_reports_csv, name='export_reports_csv'),
    path('reports/export/pdf/', views.export_reports_pdf, name='export_reports_pdf'),
    path('reports/pdf/', views.export_fault_history_pdf, name='export_fault_history_pdf'),
    path('api/readings/', views.SensorReadingCreateAPIView.as_view(), name='api_readings'),
    path('api/dashboard/', views.DashboardAPIView.as_view(), name='api_dashboard'),
    path('api/live/history/', views.LiveHistoryAPIView.as_view(), name='api_live_history'),
    path('api/live/snapshot/', views.LiveSnapshotAPIView.as_view(), name='api_live_snapshot'),
    path('api/devices/', views.DevicesAPIView.as_view(), name='api_devices'),
    path('api/network-info/', views.NetworkInfoAPIView.as_view(), name='api_network_info'),
    path('api/network/replay/', views.NetworkReplayAPIView.as_view(), name='api_network_replay'),
    path('api/devices/<str:identifier>/reset-relay/', views.RelayResetCommandAPIView.as_view(), name='api_relay_reset'),
    path('api/relay-reset-commands/<uuid:command_id>/', views.RelayResetCommandDetailAPIView.as_view(), name='api_relay_reset_detail'),
    path('api/relay-reset-acknowledgements/', views.RelayResetAcknowledgementAPIView.as_view(), name='api_relay_reset_ack'),
]
