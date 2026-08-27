from django.db.models import Count
from django.shortcuts import render
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from rest_framework import generics, response, status
from rest_framework.views import APIView

from . import reports, selectors
from .models import Device, Feeder, SensorReading
from .serializers import SensorReadingSerializer
from django.core.paginator import Paginator
from django.http import HttpResponse
import csv
from django.db.models.functions import TruncDay
from django.utils import timezone
from django.conf import settings




class SensorReadingCreateAPIView(generics.CreateAPIView):
    queryset = SensorReading.objects.all()
    serializer_class = SensorReadingSerializer

    def perform_create(self, serializer):
        reading = serializer.save()
        channel_layer = get_channel_layer()
        payload = {
            'type': 'new_reading',
            'reading': SensorReadingSerializer(reading).data,
        }
        async_to_sync(channel_layer.group_send)(
            'monitoring_updates',
            {
                'type': 'sensor_update',
                'payload': payload,
            }
        )


class DashboardAPIView(APIView):
    """JSON summary used by the dashboard's auto-refresh polling."""

    def get(self, request):
        summary = selectors.dashboard_summary()
        events = selectors.recent_events(limit=8)
        latest = summary['latest_reading']
        # Severity breakdown of current active faults, for the donut chart.
        severity_rows = SensorReading.objects.filter(fault_status=True).values('severity').annotate(count=Count('id'))
        severity_breakdown = {'critical': 0, 'major': 0, 'minor': 0}
        for row in severity_rows:
            key = row['severity'] or 'minor'
            severity_breakdown[key] = row['count']
        data = {
            'system_health': summary['system_health'],
            'severity_breakdown': severity_breakdown,
            'active_faults': summary['active_faults'],
            'faults_today': summary['faults_today'],
            'online_devices': summary['online_devices'],
            'offline_devices': summary['offline_devices'],
            'total_devices': summary['total_devices'],
            'active_feeders': summary['active_feeders'],
            'total_feeders': summary['total_feeders'],
            'avg_load': summary['avg_load'],
            'peak_load': summary['peak_load'],
            'total_energy_kwh': summary['total_energy_kwh'],
            'frequency': latest.frequency if latest else None,
            'latest_timestamp': latest.timestamp.isoformat() if latest else None,
            'load_trend': summary['load_trend'],
            'frequency_trend': summary['frequency_trend'],
            'voltage_trend': summary['voltage_trend'],
            'current_trend': summary['current_trend'],
            'phase_summary': summary['phase_summary'],
            'energy_trend': summary['energy_trend'],
            'events': [
                {
                    'reading_id': e['reading_id'],
                    'timestamp': e['timestamp'].isoformat(),
                    'level': e['level'],
                    'message': e['message'],
                }
                for e in events
            ],
        }
        return response.Response(data)


def dashboard(request):
    summary = selectors.dashboard_summary()
    events = selectors.recent_events(limit=8)
    severity_rows = SensorReading.objects.filter(fault_status=True).values('severity').annotate(count=Count('id'))
    severity_breakdown = {'critical': 0, 'major': 0, 'minor': 0}
    for row in severity_rows:
        key = row['severity'] or 'minor'
        severity_breakdown[key] = row['count']
    return render(request, 'monitoring/dashboard.html', {
        **summary,
        'events': events,
        'severity_breakdown': severity_breakdown,
    })


def live_monitoring(request):
    feeder_id = request.GET.get('feeder') or None
    device_id = request.GET.get('device') or None
    minutes = request.GET.get('range', '60')
    try:
        minutes = int(minutes)
    except ValueError:
        minutes = 60

    latest_reading, feeders, devices = selectors.live_snapshot(feeder_id=feeder_id, device_id=device_id)
    history = selectors.historical_series(feeder_id=feeder_id, device_id=device_id, minutes=minutes)

    # Average system load across the selected historical window. Used by the
    # "Avg Load" gauge; the client recomputes it live as readings arrive.
    avg_load = 0.0
    if history:
        avg_load = round(sum(point['system_load'] for point in history) / len(history), 1)

    return render(request, 'monitoring/live_monitoring.html', {
        'latest_reading': latest_reading,
        'feeders': feeders,
        'devices': devices,
        'selected_feeder': feeder_id,
        'selected_device': device_id,
        'selected_range': minutes,
        'history_json': history,
        'avg_load': avg_load,
    })


def devices(request):
    """Hardware inventory and live ESP32-S3 connection state."""
    return render(request, 'monitoring/devices.html', selectors.device_inventory())


def distribution_network(request):
    now = timezone.now()

    substation = {
        "name": "Chitawira Substation",
        "lat": -15.8103231,
        "lng": 35.0267171,
    }
    
    feeders = [
        {
            "id": "F1",
            "name": "Source 1 — Industrial Zone",
            "status": "fault",          # 'ok' | 'fault' | 'offline'
            "length_km": 10,
            "load_pct": 78.4,
            "endpoint_name": "Industrial Estate",
            "voltage": 398.2,
            "current": 42.6,
            "power": 27.3,
            "last_updated": now,
            "sections": [
                {"distance_km": 2, "status": "ok", "voltage": 400.1, "current": 40.2, "last_updated": now},
                {"distance_km": 2, "status": "ok", "voltage": 399.8, "current": 41.0, "last_updated": now},
                {"distance_km": 2, "status": "fault", "voltage": 210.4, "current": 88.5, "last_updated": now},
                {"distance_km": 2, "status": "ok", "voltage": 0, "current": 0, "last_updated": now},
                {"distance_km": 2, "status": "ok", "voltage": 0, "current": 0, "last_updated": now},
            ],
            "devices": [
                {"id": "R-101", "type": "Recloser", "section": "Section 3", "status": "fault", "last_seen": now},
                {"id": "S-102", "type": "ACS712 Sensor", "section": "Section 3", "status": "online", "last_seen": now},
                {"id": "S-103", "type": "ACS712 Sensor", "section": "Section 1", "status": "online", "last_seen": now},
            ],
            "events": [
                {"message": "LG fault detected on Section 3", "level": "critical", "timestamp": now},
                {"message": "Load exceeded 75% threshold", "level": "info", "timestamp": now},
            ],
        },
        {
            "id": "F2",
            "name": "Source 2 — Residential East",
            "status": "ok",
            "length_km": 8,
            "load_pct": 52.1,
            "endpoint_name": "Residential East",
            "voltage": 401.0,
            "current": 30.4,
            "power": 19.8,
            "last_updated": now,
            "sections": [
                {"distance_km": 2, "status": "ok", "voltage": 401.2, "current": 29.8, "last_updated": now},
                {"distance_km": 2, "status": "ok", "voltage": 400.9, "current": 30.1, "last_updated": now},
                {"distance_km": 2, "status": "ok", "voltage": 400.5, "current": 30.6, "last_updated": now},
                {"distance_km": 2, "status": "ok", "voltage": 400.3, "current": 31.0, "last_updated": now},
            ],
            "devices": [
                {"id": "S-201", "type": "ACS712 Sensor", "section": "Section 1", "status": "online", "last_seen": now},
            ],
            "events": [],
        },
        {
            "id": "F3",
            "name": "Source 3 — Commercial Centre",
            "status": "offline",
            "length_km": 12,
            "load_pct": 0,
            "endpoint_name": "Commercial Centre",
            "voltage": 0,
            "current": 0,
            "power": 0,
            "last_updated": now,
            "sections": [
                {"distance_km": 3, "status": "ok", "voltage": 0, "current": 0, "last_updated": now},
                {"distance_km": 3, "status": "ok", "voltage": 0, "current": 0, "last_updated": now},
            ],
            "devices": [
                {"id": "S-301", "type": "ACS712 Sensor", "section": "Section 1", "status": "offline", "last_seen": now},
            ],
            "events": [
                {"message": "GSM module lost signal", "level": "critical", "timestamp": now},
            ],
        },
    ]

    # The industrial distributor is the physical ESP32 installation.  Replace
    # its display values with the latest real measurement when available;
    # the sample values above remain a usable engineering fallback.
    esp32_reading = (
        SensorReading.objects.filter(device__identifier='esp32-01')
        .select_related('device').order_by('-timestamp').first()
    )
    if esp32_reading:
        industrial = feeders[0]
        industrial.update({
            'status': 'fault' if esp32_reading.fault_status else ('ok' if esp32_reading.device.is_online else 'offline'),
            'load_pct': esp32_reading.system_load,
            'voltage': (esp32_reading.phase_r_voltage + esp32_reading.phase_y_voltage + esp32_reading.phase_b_voltage) / 3,
            'current': (esp32_reading.phase_r_current + esp32_reading.phase_y_current + esp32_reading.phase_b_current) / 3,
            'power': esp32_reading.active_power,
            'last_updated': esp32_reading.timestamp,
        })
        for section in industrial['sections']:
            section.update({
                'status': 'fault' if esp32_reading.fault_status else 'ok',
                'voltage': industrial['voltage'], 'current': industrial['current'],
                'last_updated': esp32_reading.timestamp,
            })

    selected_id = request.GET.get("feeder")
    selected_feeder = next((f for f in feeders if f["id"] == selected_id), feeders[0])
    feeders_geojson = [
        {
            "id": "F1",
            "name": "Source 1 — Industrial Zone",
            "status": "fault",
            "load_pct": 78.4,
            "endpoint_name": "Industrial Estate",
            "path": [
                [-15.8103231, 35.0267171],
                [-15.8303431, 35.028222],
                [-15.858710, 35.0343751],
                [-15.868910, 35.10895],
            ],
            "faults": [
                {"lat": -15.8434865, "lng": 35.029840, "label": "Section 3 LG fault"},
            ],
        },
        {
            "id": "F2",
            "name": "Source 2 — Residential East",
            "status": "ok",
            "load_pct": 52.1,
            "endpoint_name": "Residential East",
            "path": [
                [-15.8103231, 35.0267171],
                [-15.7903031, 35.0412171],
                [-15.7702831, 35.0557171],
            ],
            "faults": [],
        },
        {
            "id": "F3",
            "name": "Source 3 — Commercial Centre",
            "status": "offline",
            "load_pct": 0,
            "endpoint_name": "Commercial Centre",
            "path": [
                [-15.8103231, 35.0267171],
                [-15.8103231, 35.0067171],
                [-15.8103231, 34.9867171],
            ],
            "faults": [],
        },
    ]

    network_kpis = {
        "total_feeders": len(feeders),
        "online_feeders": sum(1 for f in feeders if f["status"] != "offline"),
        "total_length_km": sum(f["length_km"] for f in feeders),
        "sections_monitored": sum(len(f["sections"]) for f in feeders),
        "active_faults": sum(1 for f in feeders if f["status"] == "fault"),
        "devices_online": sum(
            1 for f in feeders for d in f["devices"] if d["status"] == "online"
        ),
        "devices_total": sum(len(f["devices"]) for f in feeders),
    }

    context = {
        "substation": substation,
        "feeders": feeders,
        "selected_feeder": selected_feeder,
        "feeders_geojson": feeders_geojson,
        "GOOGLE_MAPS_API_KEY": settings.GOOGLE_MAPS_API_KEY,
        "network_kpis": network_kpis,
        "industrial_sensor_online": selectors.device_inventory()["online"],
    }
    return render(request, "monitoring/distribution_network.html", context)


class LiveHistoryAPIView(APIView):
    """Historical points for the live chart, filtered by feeder/device/range."""

    def get(self, request):
        feeder_id = request.query_params.get('feeder') or None
        device_id = request.query_params.get('device') or None
        minutes = request.query_params.get('range', '60')
        try:
            minutes = int(minutes)
        except ValueError:
            minutes = 60
        points = selectors.historical_series(feeder_id=feeder_id, device_id=device_id, minutes=minutes)
        return response.Response({'results': points})


class LiveSnapshotAPIView(APIView):
    """Latest reading for a given feeder/device filter, used for polling fallback."""

    def get(self, request):
        feeder_id = request.query_params.get('feeder') or None
        device_id = request.query_params.get('device') or None
        latest_reading, _, _ = selectors.live_snapshot(feeder_id=feeder_id, device_id=device_id)
        data = SensorReadingSerializer(latest_reading).data if latest_reading else None
        return response.Response({
            'reading': data,
            'device_online': latest_reading.device.is_online if latest_reading else None,
        })


class DevicesAPIView(APIView):
    """Polling endpoint for the Devices page heartbeat indicator."""

    def get(self, request):
        inventory = selectors.device_inventory()
        return response.Response({
            'online': inventory['online'],
            'last_seen': inventory['last_seen'].isoformat() if inventory['last_seen'] else None,
            'components': inventory['components'],
        })


def fault_history(request):
    qs = selectors.fault_queryset(request.GET)

    # Summary cards
    total_faults = SensorReading.objects.filter(fault_status=True).count()
    active_faults = SensorReading.objects.filter(fault_status=True).count()
    recent_count = qs.count()

    chart_data_qs = qs.annotate(day=TruncDay('timestamp')).values('day').annotate(count=Count('id')).order_by('day')
    history_chart_data = [{'period': item['day'].date().isoformat(), 'count': item['count']} for item in chart_data_qs]

    # Pagination
    paginator = Paginator(qs, 25)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    cleared_faults = SensorReading.objects.filter(fault_status=False).count()
    top_locations = qs.exclude(fault_location='').values('fault_location').annotate(count=Count('id')).order_by('-count')[:5]

    # Sort links need the current filters minus 'sort'/'page' so clicking a
    # column header toggles sort without dropping active filters.
    base_params = request.GET.copy()
    base_params.pop('sort', None)
    base_params.pop('page', None)
    current_sort = request.GET.get('sort', selectors.DEFAULT_FAULT_SORT)

    severity_stats = selectors.severity_breakdown(qs)
    severity_total = sum(row['count'] for row in severity_stats) or 1

    return render(request, 'monitoring/fault_history.html', {
        'page_obj': page_obj,
        'total_faults': total_faults,
        'active_faults': active_faults,
        'recent_count': recent_count,
        'filters': request.GET,
        'history_chart_data': history_chart_data,
        'cleared_faults': cleared_faults,
        'system_availability': 99.8,
        'top_locations': top_locations,
        'severity_breakdown': severity_stats,
        'severity_total': severity_total,
        'feeders': Feeder.objects.all(),
        'base_qs': base_params.urlencode(),
        'current_sort': current_sort,
    })


def fault_detail(request, pk):
    from django.http import Http404
    try:
        context = selectors.fault_detail_context(pk)
    except SensorReading.DoesNotExist:
        raise Http404('Fault not found')

    context['timeline_json'] = [
        {
            'time': r.timestamp.strftime('%H:%M:%S'),
            'voltage': r.phase_r_voltage,
            'current': r.phase_r_current,
        }
        for r in context['timeline']
    ]
    return render(request, 'monitoring/fault_detail.html', context)


def export_faults_csv(request):
    qs = selectors.fault_queryset(request.GET).filter(fault_status=True)

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="faults_export.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Fault ID', 'Date', 'Time', 'Fault Type', 'Voltage (R/Y/B)', 'Current (R/Y/B)',
        'Affected Feeder', 'Location', 'Duration (s)', 'Severity', 'Status', 'Cause',
    ])
    for r in qs:
        writer.writerow([
            r.fault_id,
            r.timestamp.date().isoformat(),
            r.timestamp.time().isoformat(timespec='seconds'),
            r.fault_type,
            f'{r.phase_r_voltage:.1f}/{r.phase_y_voltage:.1f}/{r.phase_b_voltage:.1f}',
            f'{r.phase_r_current:.1f}/{r.phase_y_current:.1f}/{r.phase_b_current:.1f}',
            r.device.feeder.code if r.device and r.device.feeder else '',
            r.fault_location,
            r.duration_seconds if r.duration_seconds is not None else '',
            r.get_severity_display() if r.severity else '',
            'Active' if r.fault_status else 'Cleared',
            r.cause,
        ])

    return response


def reports_view(request):
    report_type = request.GET.get('report_type', 'daily')
    start_date, end_date, start_dt, end_dt, resolved_type = selectors.report_period_bounds(
        report_type, request.GET.get('start_date'), request.GET.get('end_date')
    )
    summary = selectors.report_summary(start_dt, end_dt)
    recommendations = selectors.report_recommendations(summary)

    export_params = f'report_type={resolved_type}&start_date={start_date.isoformat()}&end_date={end_date.isoformat()}'

    return render(request, 'monitoring/reports.html', {
        'report_type': resolved_type,
        'start_date': start_date,
        'end_date': end_date,
        'period_label': _period_label(resolved_type, start_date, end_date),
        'summary': summary,
        'recommendations': recommendations,
        'export_params': export_params,
    })


def _period_label(report_type, start_date, end_date):
    label = {'daily': 'Daily Report', 'weekly': 'Weekly Report', 'monthly': 'Monthly Report', 'custom': 'Custom Report'}[report_type]
    if start_date == end_date:
        return f'{label}: {start_date:%d %b %Y}'
    return f'{label}: {start_date:%d %b %Y} - {end_date:%d %b %Y}'


def _report_context(request):
    """Shared context builder for both export endpoints, so the PDF and CSV
    for the same filters always agree with each other and with the preview
    on the reports page."""
    report_type = request.GET.get('report_type', 'daily')
    start_date, end_date, start_dt, end_dt, resolved_type = selectors.report_period_bounds(
        report_type, request.GET.get('start_date'), request.GET.get('end_date')
    )
    summary = selectors.report_summary(start_dt, end_dt)
    recommendations = selectors.report_recommendations(summary)

    fault_rows = []
    for r in selectors.fault_rows_for_period(start_dt, end_dt):
        fault_rows.append([
            r.fault_id,
            r.timestamp.date().isoformat(),
            r.timestamp.time().isoformat(timespec='seconds'),
            r.fault_type,
            f'{r.phase_r_voltage:.1f}/{r.phase_y_voltage:.1f}/{r.phase_b_voltage:.1f}',
            f'{r.phase_r_current:.1f}/{r.phase_y_current:.1f}/{r.phase_b_current:.1f}',
            r.device.feeder.code if r.device and r.device.feeder else '',
            r.fault_location,
            r.duration_seconds if r.duration_seconds is not None else '',
            r.get_severity_display() if r.severity else '',
            r.cause,
        ])

    raw_rows = []
    for r in selectors.raw_readings_for_period(start_dt, end_dt):
        raw_rows.append([
            r.timestamp.isoformat(), r.device.identifier if r.device else '',
            r.phase_r_voltage, r.phase_y_voltage, r.phase_b_voltage,
            r.phase_r_current, r.phase_y_current, r.phase_b_current,
            r.frequency, r.power_factor, r.active_power, r.system_load,
            r.energy_kwh, r.fault_status,
        ])

    return {
        'title': 'Electrical Fault &amp; Performance Report',
        'period_label': _period_label(resolved_type, start_date, end_date),
        'period_range': f'{start_date:%d %b %Y} to {end_date:%d %b %Y}',
        'generated_at': timezone.localtime().strftime('%d %b %Y, %H:%M'),
        'summary': summary,
        'recommendations': recommendations,
        'fault_rows': fault_rows,
        'raw_rows': raw_rows,
    }, resolved_type, start_date, end_date


def export_reports_csv(request):
    context, report_type, start_date, end_date = _report_context(request)
    csv_text = reports.render_report_csv(context)
    response = HttpResponse(csv_text, content_type='text/csv')
    filename = f'faultwatch_report_{report_type}_{start_date.isoformat()}_{end_date.isoformat()}.csv'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def export_reports_pdf(request):
    context, report_type, start_date, end_date = _report_context(request)
    pdf_bytes = reports.render_fault_report_pdf(context)
    filename = f'faultwatch_report_{report_type}_{start_date.isoformat()}_{end_date.isoformat()}.pdf'
    return HttpResponse(pdf_bytes, content_type='application/pdf', headers={
        'Content-Disposition': f'attachment; filename="{filename}"'
    })
