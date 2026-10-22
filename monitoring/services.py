"""Read-model helpers shared by pages and API endpoints.

Keeping aggregation out of views gives the web UI and future integrations one
consistent definition of operational metrics.
"""
from datetime import timedelta

from django.db.models import Avg, Count, Max
from django.db.models.functions import TruncHour
from django.utils import timezone

from .models import Device, FaultIncident, SensorReading


def dashboard_summary():
    readings = SensorReading.objects.select_related('device')
    latest = readings.first()
    today = timezone.localdate()
    today_readings = readings.filter(timestamp__date=today)
    active_faults = readings.filter(fault_status=True)
    aggregates = today_readings.aggregate(
        average_load=Avg('system_load'),
        peak_load=Max('system_load'),
        average_power=Avg('active_power'),
    )
    return {
        'latest': latest,
        'device_count': Device.objects.count(),
        'active_devices': Device.objects.filter(is_active=True).count(),
        'online_devices': Device.objects.filter(is_active=True, readings__timestamp__gte=timezone.now() - timedelta(minutes=15)).distinct().count(),
        'active_faults': active_faults.count(),
        'faults_today': active_faults.filter(timestamp__date=today).count(),
        'average_load': aggregates['average_load'],
        'peak_load': aggregates['peak_load'],
        'average_power': aggregates['average_power'],
        'recent_faults': active_faults[:5],
    }


def telemetry_series(hours=24, device_id=None):
    """Return a compact hourly telemetry series suited for dashboard charts."""
    since = timezone.now() - timedelta(hours=hours)
    readings = SensorReading.objects.filter(timestamp__gte=since)
    if device_id:
        readings = readings.filter(device_id=device_id)
    buckets = readings.annotate(period=TruncHour('timestamp')).values('period').annotate(
        voltage_r=Avg('phase_r_voltage'), voltage_y=Avg('phase_y_voltage'), voltage_b=Avg('phase_b_voltage'),
        current_r=Avg('phase_r_current'), current_y=Avg('phase_y_current'), current_b=Avg('phase_b_current'),
        load=Avg('system_load'), power=Avg('active_power'), frequency=Avg('frequency'),
    ).order_by('period')
    fault_counts = FaultIncident.objects.filter(start_timestamp__gte=since)
    if device_id:
        fault_counts = fault_counts.filter(device_id=device_id)
    fault_counts = {
        row['period']: row['count']
        for row in fault_counts.annotate(period=TruncHour('start_timestamp'))
        .values('period').annotate(count=Count('id'))
    }
    return [
        {
            'timestamp': item['period'].isoformat(),
            'faults': fault_counts.get(item['period'], 0),
            **{key: round(value, 2) if value is not None else None for key, value in item.items() if key != 'period'},
        }
        for item in buckets
    ]
