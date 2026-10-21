from django.db.models import Count
from django.shortcuts import render
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from rest_framework import generics, response, status
from rest_framework.views import APIView

from . import reports, selectors
from .models import DEVICE_OFFLINE_THRESHOLD_SECONDS, Device, Feeder, RelayResetCommand, SensorReading
from .mqtt import publish_reset_command
from .serializers import SensorReadingSerializer
from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseBadRequest
import socket
import csv
import uuid
import logging
from django.db.models.functions import TruncDay
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.conf import settings

logger = logging.getLogger(__name__)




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
        active_fault_readings = selectors.current_fault_readings()
        severity_breakdown = {'critical': 0, 'major': 0, 'minor': 0}
        for fault in active_fault_readings:
            key = fault.severity or 'minor'
            severity_breakdown[key] += 1
        fault_type_breakdown = selectors.fault_type_breakdown()
        data = {
            'system_health': summary['system_health'],
            'latest': SensorReadingSerializer(latest).data if latest else None,
            'active_fault_details': [SensorReadingSerializer(fault).data for fault in active_fault_readings],
            'total_faults': SensorReading.objects.filter(fault_status=True).count(),
            'severity_breakdown': severity_breakdown,
            'fault_type_breakdown': fault_type_breakdown,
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
            'no_power': summary['no_power'],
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


def _expire_reset_command(command):
    if command.status in (RelayResetCommand.STATUS_PENDING, RelayResetCommand.STATUS_ACCEPTED):
        age = (timezone.now() - command.created_at).total_seconds()
        if age >= settings.FAULTWATCH_COMMAND_TIMEOUT_SECONDS:
            command.status = RelayResetCommand.STATUS_TIMEOUT
            command.result_code = 'ack_timeout'
            command.detail = 'The device did not acknowledge the command before the timeout.'
            command.save(update_fields=['status', 'result_code', 'detail'])
            logger.warning('relay_reset.timeout command_id=%s device=%s age_seconds=%.1f', command.command_id, command.device.identifier, age)
    return command


def _command_data(command):
    _expire_reset_command(command)
    return {
        'command_id': str(command.command_id), 'device_identifier': command.device.identifier,
        'status': command.status, 'result_code': command.result_code,
        'detail': command.detail, 'relay_state': command.relay_state,
        'created_at': command.created_at.isoformat(),
        'acknowledged_at': command.acknowledged_at.isoformat() if command.acknowledged_at else None,
    }


class RelayResetCommandAPIView(APIView):
    """Queue a uniquely identified reset request for the existing ESP32."""

    def post(self, request, identifier):
        try:
            command_id = uuid.UUID(str(request.data.get('command_id') or uuid.uuid4()))
        except (ValueError, TypeError):
            return response.Response({'detail': 'command_id must be a UUID.'}, status=status.HTTP_400_BAD_REQUEST)
        device, _ = Device.objects.get_or_create(
            identifier=identifier, defaults={'name': 'ESP32 Device', 'location': 'Primary Feeder'}
        )
        # A timed-out publish has an unknown device outcome. Do not dispatch a
        # second command while that outcome can still be reconciled by a late ACK.
        unresolved = RelayResetCommand.objects.filter(
            device=device,
            status__in=(RelayResetCommand.STATUS_PENDING, RelayResetCommand.STATUS_ACCEPTED, RelayResetCommand.STATUS_TIMEOUT),
        ).order_by('-created_at').first()
        if unresolved and unresolved.command_id != command_id:
            _expire_reset_command(unresolved)
            logger.warning('relay_reset.blocked_unresolved command_id=%s requested_id=%s device=%s status=%s', unresolved.command_id, command_id, identifier, unresolved.status)
            return response.Response(_command_data(unresolved), status=status.HTTP_409_CONFLICT)
        command, created = RelayResetCommand.objects.get_or_create(
            command_id=command_id, defaults={'device': device}
        )
        if not created:
            return response.Response(_command_data(command), status=status.HTTP_200_OK)
        if not device.is_online:
            command.status = RelayResetCommand.STATUS_OFFLINE
            command.result_code = 'device_offline'
            command.detail = 'The device has no current telemetry heartbeat; no command was published.'
            command.save(update_fields=['status', 'result_code', 'detail'])
            return response.Response(_command_data(command), status=status.HTTP_409_CONFLICT)
        try:
            logger.info('relay_reset.created command_id=%s device=%s', command.command_id, identifier)
            publish_reset_command(identifier, command.command_id)
        except RuntimeError as exc:
            command.status = RelayResetCommand.STATUS_OFFLINE
            command.result_code = 'mqtt_unavailable'
            command.detail = str(exc)
            command.save(update_fields=['status', 'result_code', 'detail'])
            logger.exception('relay_reset.publish_failed command_id=%s device=%s', command.command_id, identifier)
            return response.Response(_command_data(command), status=status.HTTP_503_SERVICE_UNAVAILABLE)
        logger.info('relay_reset.published command_id=%s device=%s', command.command_id, identifier)
        return response.Response(_command_data(command), status=status.HTTP_202_ACCEPTED)


class RelayResetCommandDetailAPIView(APIView):
    def get(self, request, command_id):
        try:
            command = RelayResetCommand.objects.select_related('device').get(command_id=command_id)
        except RelayResetCommand.DoesNotExist:
            return response.Response({'detail': 'Command not found.'}, status=status.HTTP_404_NOT_FOUND)
        return response.Response(_command_data(command))


class RelayResetAcknowledgementAPIView(APIView):
    """Called by the MQTT bridge only after an ESP32 acknowledgement arrives."""
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        try:
            command_id = uuid.UUID(str(request.data.get('command_id') or ''))
        except (ValueError, TypeError, AttributeError):
            return response.Response({'detail': 'command_id must be a UUID.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            command = RelayResetCommand.objects.get(command_id=command_id)
        except (RelayResetCommand.DoesNotExist, ValueError, TypeError):
            return response.Response({'detail': 'Unknown command_id.'}, status=status.HTTP_404_NOT_FOUND)
        status_value = request.data.get('status')
        if status_value not in (RelayResetCommand.STATUS_ACCEPTED, RelayResetCommand.STATUS_EXECUTED, RelayResetCommand.STATUS_REJECTED):
            return response.Response({'detail': 'Invalid acknowledgement status.'}, status=status.HTTP_400_BAD_REQUEST)
        logger.info('relay_reset.ack command_id=%s status=%s result_code=%s', command_id, status_value, str(request.data.get('result_code') or '')[:80])
        # A late acknowledgement may resolve a timeout, but duplicate device
        # messages cannot overwrite a confirmed terminal device result.
        if command.status not in (RelayResetCommand.STATUS_EXECUTED, RelayResetCommand.STATUS_REJECTED):
            command.status = status_value
            command.result_code = str(request.data.get('result_code') or '')[:80]
            command.detail = str(request.data.get('detail') or '')[:255]
            command.relay_state = str(request.data.get('relay_state') or '')[:32]
            command.acknowledged_at = timezone.now()
            command.save(update_fields=['status', 'result_code', 'detail', 'relay_state', 'acknowledged_at'])
        return response.Response(_command_data(command))


def dashboard(request):
    summary = selectors.dashboard_summary()
    events = selectors.recent_events(limit=8)
    severity_breakdown = {'critical': 0, 'major': 0, 'minor': 0}
    for fault in selectors.current_fault_readings():
        key = fault.severity or 'minor'
        severity_breakdown[key] += 1
    fault_type_breakdown = selectors.fault_type_breakdown()
    latest = summary['latest_reading']
    active_fault_readings = selectors.current_fault_readings()
    network_context = _distribution_map_data()
    no_power = selectors.reading_has_no_power(latest)
    industrial_status = (
        'fault' if latest and latest.fault_status
        else 'no_power' if no_power
        else 'ok' if latest
        else 'offline'
    )
    fault_distance_km = None
    if latest and latest.fault_status and latest.fault_distance is not None:
        fault_distance_km = max(0, min(float(latest.fault_distance), 0.8))
    fault_position_pct = None
    if fault_distance_km is not None:
        fault_position_pct = round((fault_distance_km / 0.8) * 100, 2)
    sensor_positions = [0.2, 0.4, 0.6, 0.8]
    sensor_statuses = []
    for distance_km in sensor_positions:
        if fault_distance_km is not None and distance_km <= fault_distance_km + 0.05:
            sensor_statuses.append('fault')
        elif industrial_status == 'offline':
            sensor_statuses.append('offline')
        else:
            sensor_statuses.append('ok')
    industrial_distributor = {
        'name': 'Source 1 — Industrial Zone',
        'status': industrial_status,
        'fault_type': getattr(latest, 'fault_type', '') or 'Fault',
        'fault_distance_km': fault_distance_km,
        'fault_position_pct': fault_position_pct,
        'fault_position_x': 116 + (fault_distance_km / 0.8) * (960 - 116) if fault_distance_km is not None else None,
        'sensor_statuses': sensor_statuses,
        'load_pct': latest.system_load if latest else None,
        'voltage': ((latest.phase_r_voltage + latest.phase_y_voltage + latest.phase_b_voltage) / 3) if latest else None,
        'current': ((latest.phase_r_current + latest.phase_y_current + latest.phase_b_current) / 3) if latest else None,
        # Matches the transformer-to-endpoint span shown on the network map.
        'length_km': 0.8,
        'sections': [
            {
                'distance_km': 0.16,
                'start_km': round((index - 1) * 0.16, 2),
                'end_km': round(index * 0.16, 2),
                'fault_distance_km': 0.4 if latest and latest.fault_status and index == 3 else None,
                'status': 'fault' if latest and latest.fault_status and index == 3 else industrial_status if industrial_status == 'offline' else 'ok',
            }
            for index in range(1, 6)
        ],
    }
    return render(request, 'monitoring/dashboard.html', {
        **summary,
        'events': events,
        'severity_breakdown': severity_breakdown,
        'fault_type_breakdown': fault_type_breakdown,
        'active_fault_reading': active_fault_readings[0] if active_fault_readings else None,
        'no_power': no_power,
        'industrial_distributor': industrial_distributor,
        'industrial_sensor_online': selectors.device_inventory()['online'],
        **network_context,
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
    history = selectors.historical_series(feeder_id=feeder_id, device_id=device_id, minutes=minutes, limit=10000)
    recent_live_events = list(
        SensorReading.objects.select_related('device')
        .filter(**({'device_id': device_id} if device_id else {'device__feeder_id': feeder_id} if feeder_id else {}))
        .order_by('-timestamp')[:8]
    )
    live_device = latest_reading.device if latest_reading else (
        Device.objects.filter(pk=device_id).first() if device_id else
        Device.objects.filter(identifier='esp32-01').first()
    )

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
        'device_feeder_map': {
            str(device.id): str(device.feeder_id or '')
            for device in devices
        },
        'avg_load': avg_load,
        'latest_reading_json': SensorReadingSerializer(latest_reading).data if latest_reading else None,
        'recent_live_events': recent_live_events,
        'live_device': live_device,
        'live_device_online': live_device.is_online if live_device else False,
        'live_database_connected': True,
    })


def devices(request):
    """Hardware inventory and live ESP32-S3 connection state."""
    return render(request, 'monitoring/devices.html', selectors.device_inventory())


def _local_ipv4_addresses():
    """Return useful LAN IPv4 addresses for the dashboard PC.

    This is informational only; the ESP32 performs its own dashboard discovery.
    """
    addresses = set()
    try:
        hostname = socket.gethostname()
        for item in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = item[4][0]
            if ip and not ip.startswith('127.'):
                addresses.add(ip)
    except OSError:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(('8.8.8.8', 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith('127.'):
            addresses.add(ip)
        sock.close()
    except OSError:
        pass
    return sorted(addresses)


def settings_page(request):
    """Network/device settings page. IP addresses are informational and auto-detected."""
    inventory = selectors.device_inventory()
    controller = inventory.get('controller')
    return render(request, 'monitoring/settings.html', {
        'controller': controller,
        'device_online': inventory.get('online', False),
        'last_seen': inventory.get('last_seen'),
        'dashboard_host': request.get_host(),
        'dashboard_port': request.get_port(),
        'lan_ips': _local_ipv4_addresses(),
        'esp32_hostname': 'faultwatch.local',
        'esp32_identifier': 'esp32-01',
        'api_path': '/api/readings/',
    })


class NetworkInfoAPIView(APIView):
    """Expose current dashboard network information to the Settings UI."""

    def get(self, request):
        inventory = selectors.device_inventory()
        return response.Response({
            'dashboard_host': request.get_host(),
            'dashboard_port': request.get_port(),
            'dashboard_api': request.build_absolute_uri('/api/readings/'),
            'lan_ips': _local_ipv4_addresses(),
            'esp32_hostname': 'faultwatch.local',
            'esp32_identifier': 'esp32-01',
            'esp32_online': inventory.get('online', False),
            'last_seen': inventory.get('last_seen').isoformat() if inventory.get('last_seen') else None,
        })


def _distribution_map_data(esp32_reading=None, selected_id=None):
    """Shared map payload for the dashboard and network page."""
    now = timezone.now()
    substation = {
        "name": "Chitawira Distribution Transformer",
        "transformer_id": "TX-01",
        "source_voltage": "11 kV",
        "distribution_voltage": "400 V",
        "lat": -15.8103231,
        "lng": 35.0267171,
    }

    # The 400 V F1 span begins at the transformer secondary and ends at the
    # industrial-estate endpoint. 0.8 km is a practical LV distributor span.
    industrial_line_path = [
        [-15.8103231, 35.0267171], [-15.8137, 35.0289],
        [-15.8170, 35.0294],
    ]

    industrial_span_km = 0.8
    industrial_section_km = round(industrial_span_km / 5, 1)
    
    feeders = [
        {
            "id": "F1",
            "name": "Source 1 — Industrial Zone",
            "status": "fault",          # 'ok' | 'fault' | 'offline'
            "length_km": industrial_span_km,
            "load_pct": 78.4,
            "endpoint_name": "Industrial Estate",
            "voltage": 398.2,
            "current": 42.6,
            "power": 27.3,
            "last_updated": now,
            "sections": [
                {"distance_km": industrial_section_km, "status": "ok", "voltage": 400.1, "current": 40.2, "last_updated": now},
                {"distance_km": industrial_section_km, "status": "ok", "voltage": 399.8, "current": 41.0, "last_updated": now},
                {"distance_km": industrial_section_km, "status": "fault", "voltage": 210.4, "current": 88.5, "last_updated": now},
                {"distance_km": industrial_section_km, "status": "ok", "voltage": 0, "current": 0, "last_updated": now},
                {"distance_km": industrial_section_km, "status": "ok", "voltage": 0, "current": 0, "last_updated": now},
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
    esp32_reading = esp32_reading or (
        SensorReading.objects.filter(device__identifier='esp32-01')
        .select_related('device').order_by('-timestamp').first()
    )
    fault_distance = None
    fault_distance_km = None
    fault_position_pct = None
    sensor_statuses = ['ok', 'ok', 'ok', 'ok']
    if esp32_reading:
        industrial = feeders[0]
        phase_voltages = (
            esp32_reading.phase_r_voltage,
            esp32_reading.phase_y_voltage,
            esp32_reading.phase_b_voltage,
        )
        line_is_deenergized = all(voltage == 0 for voltage in phase_voltages)
        industrial_status = (
            'fault' if esp32_reading.fault_status
            else 'offline' if line_is_deenergized
            else 'ok'
        )
        industrial.update({
            'status': industrial_status,
            'load_pct': esp32_reading.system_load,
            'voltage': (esp32_reading.phase_r_voltage + esp32_reading.phase_y_voltage + esp32_reading.phase_b_voltage) / 3,
            'current': (esp32_reading.phase_r_current + esp32_reading.phase_y_current + esp32_reading.phase_b_current) / 3,
            'power': esp32_reading.active_power,
            'last_updated': esp32_reading.timestamp,
        })
        fault_distance = esp32_reading.fault_distance
        if fault_distance is not None:
            fault_distance = max(0, min(fault_distance, industrial_span_km))
            fault_distance_km = fault_distance
            fault_position_pct = round((fault_distance_km / industrial_span_km) * 100, 2)
        for index, distance_km in enumerate([0.2, 0.4, 0.6, 0.8]):
            if fault_distance_km is not None and distance_km <= fault_distance_km + 0.05:
                sensor_statuses[index] = 'fault'
            elif industrial_status == 'offline':
                sensor_statuses[index] = 'offline'
            else:
                sensor_statuses[index] = 'ok'
        section_start = 0
        for section in industrial['sections']:
            section_end = section_start + section['distance_km']
            is_fault_section = (
                esp32_reading.fault_status
                and fault_distance is not None
                and section_start <= fault_distance <= section_end
            )
            section.update({
                'status': 'fault' if is_fault_section else industrial_status,
                'voltage': industrial['voltage'], 'current': industrial['current'],
                'last_updated': esp32_reading.timestamp,
            })
            section_start = section_end

    industrial_topology = {
        'name': 'Source 1 — Industrial Zone',
        'status': feeders[0]['status'],
        'fault_type': esp32_reading.fault_type if esp32_reading and esp32_reading.fault_status else 'Fault',
        'fault_distance_km': fault_distance_km,
        'fault_position_pct': fault_position_pct,
        'fault_position_x': 116 + (fault_distance_km / industrial_span_km) * (960 - 116) if fault_distance_km is not None else None,
        'sensor_statuses': sensor_statuses,
        'length_km': industrial_span_km,
        'voltage': feeders[0].get('voltage'),
        'current': feeders[0].get('current'),
    }

    for feeder in feeders:
        distance = 0
        for section in feeder['sections']:
            section['start_km'] = distance
            distance += section['distance_km']
            section['end_km'] = distance
            if section['status'] == 'fault':
                section['fault_distance_km'] = (
                    fault_distance if esp32_reading and esp32_reading.fault_status and fault_distance is not None
                    else round(section['start_km'] + section['distance_km'] / 2, 1)
                )

    selected_id = selected_id
    all_distributors = not selected_id
    selected_feeder = next((f for f in feeders if f["id"] == selected_id), None)
    if selected_feeder:
        selected_feeder['events'] = [
            event for event in selected_feeder.get('events', [])
            if event['level'] == 'critical'
        ]
    if selected_feeder and selected_feeder.get('id') == 'F1':
        selected_feeder.setdefault('fault_type', esp32_reading.fault_type if esp32_reading and esp32_reading.fault_status else 'Fault')
        selected_feeder.setdefault('fault_distance_km', fault_distance_km)
        selected_feeder.setdefault('fault_position_pct', fault_position_pct)
        selected_feeder['sensor_statuses'] = sensor_statuses
    elif selected_feeder and not selected_feeder.get('sensor_statuses'):
        selected_feeder['sensor_statuses'] = ['ok', 'ok', 'ok', 'ok']
    industrial_faults = []
    last_relay_ack = RelayResetCommand.objects.filter(
        device__identifier='esp32-01', acknowledged_at__isnull=False
    ).order_by('-acknowledged_at').first()
    isolation_confirmed = bool(
        esp32_reading and esp32_reading.fault_status
        and last_relay_ack and last_relay_ack.relay_state == 'isolated'
    )
    if esp32_reading and esp32_reading.fault_status and esp32_reading.fault_distance is not None:
        distance_km = max(0, min(esp32_reading.fault_distance, industrial_span_km))
        industrial_faults.append({
            'distance_km': distance_km,
            'label': f'{esp32_reading.fault_type or "Fault"} at {distance_km:.2f} km from TX-01',
        })
    feeders_geojson = [
        {
            "id": "F1",
            "name": "Source 1 — Industrial Zone",
            "status": feeders[0]['status'],
            "load_pct": feeders[0]['load_pct'],
            "source_voltage": "11 kV",
            "distribution_voltage": "400 V",
            "length_km": industrial_span_km,
            "fault_distance_km": fault_distance_km if esp32_reading and esp32_reading.fault_status else None,
            "isolation_confirmed": isolation_confirmed,
            "endpoint_name": "Industrial Estate",
            # The first point is the transformer/tap position. The route then
            # follows one radial 400 V distributor away from that point.
            "path": industrial_line_path,
            "faults": industrial_faults,
        },
    ]

    esp32_devices = Device.objects.filter(identifier__icontains='esp32', is_active=True)
    network_kpis = {
        "total_feeders": len(feeders),
        "online_feeders": sum(1 for f in feeders if f["status"] != "offline"),
        "total_length_km": sum(f["length_km"] for f in feeders),
        "sections_monitored": sum(len(f["sections"]) for f in feeders),
        "active_faults": sum(
            1 for feeder in feeders
            for device in feeder["devices"]
            if device["status"] == "fault"
        ),
        "devices_online": sum(1 for device in esp32_devices if device.is_online),
        "devices_total": esp32_devices.count(),
    }

    context = {
        "substation": substation,
        "feeders": feeders,
        "selected_feeder": selected_feeder,
        "all_distributors": all_distributors,
        "feeders_geojson": feeders_geojson,
        "GOOGLE_MAPS_API_KEY": settings.GOOGLE_MAPS_API_KEY,
        "network_kpis": network_kpis,
        "industrial_sensor_online": selectors.device_inventory()["online"],
    }
    return context


def distribution_network(request):
    """Render the configured distributor view without sample telemetry values."""
    now = timezone.now()
    substation = {
        'name': 'Chitawira Distribution Transformer',
        'transformer_id': 'TX-01',
        'source_voltage': '11 kV',
        'distribution_voltage': '400 V',
        'lat': -15.8103231,
        'lng': 35.0267171,
    }
    industrial_path = [
        [-15.8103231, 35.0267171], [-15.8137, 35.0289], [-15.8170, 35.0294],
    ]
    # These identifiers and names are the existing network-page configuration.
    # Only F1 has a configured route and distance; other measurements and
    # route lengths must come from the application database before display.
    feeders = [
        {'id': 'F1', 'name': 'Industrial distributor', 'endpoint_name': 'Industrial estate', 'length_km': 0.8},
        {'id': 'F2', 'name': 'Residential distributor', 'endpoint_name': 'Residential east', 'length_km': None},
        {'id': 'F3', 'name': 'Commercial distributor', 'endpoint_name': 'Commercial centre', 'length_km': None},
    ]
    selected_id = request.GET.get('feeder') or ''
    if selected_id not in {feeder['id'] for feeder in feeders}:
        selected_id = ''

    db_feeders = {feeder.code: feeder for feeder in Feeder.objects.prefetch_related('devices')}
    latest_readings = {}
    for device in Device.objects.filter(is_active=True).select_related('feeder').prefetch_related('readings'):
        reading = device.readings.order_by('-timestamp').first()
        latest_readings[device.identifier] = (device, reading)

    phase_names = ('r', 'y', 'b')
    for feeder in feeders:
        configured = db_feeders.get(feeder['id'])
        device = None
        reading = None
        if feeder['id'] == 'F1':
            device, reading = latest_readings.get('esp32-01', (None, None))
        elif configured:
            associated = configured.devices.filter(is_active=True).order_by('identifier').first()
            if associated:
                device = associated
                reading = latest_readings.get(device.identifier, (device, None))[1]

        fresh = bool(device and device.is_online and reading and
                     (now - reading.timestamp).total_seconds() <= DEVICE_OFFLINE_THRESHOLD_SECONDS)
        active_fault = bool(reading and reading.fault_status)
        voltage_values = [getattr(reading, f'phase_{phase}_voltage') for phase in phase_names] if fresh else []
        energized = bool(voltage_values and all(value > 0 for value in voltage_values))
        partial_voltage = bool(voltage_values and any(value > 0 for value in voltage_values) and not energized)
        if not fresh:
            state = 'offline' if device else 'unavailable'
        elif active_fault:
            state = 'fault'
        elif energized:
            state = 'ok'
        elif partial_voltage:
            state = 'warning'
        else:
            state = 'deenergized'

        feeder.update({
            'status': state,
            'status_label': {'ok': 'Energized', 'fault': 'Fault', 'warning': 'Partial voltage', 'offline': 'Offline',
                             'unavailable': 'Telemetry unavailable', 'deenergized': 'De-energized'}[state],
            'device': device,
            'device_online': bool(device and device.is_online),
            'reading': reading if fresh else None,
            'last_updated': reading.timestamp if reading else (device.last_seen if device else None),
            'load_pct': reading.system_load if fresh else None,
            'voltage': sum(voltage_values) / 3 if voltage_values else None,
            'current': sum(getattr(reading, f'phase_{phase}_current') for phase in phase_names) / 3 if fresh else None,
            'power': reading.active_power if fresh else None,
            'phase_values': {
                phase.upper(): {
                    'voltage': getattr(reading, f'phase_{phase}_voltage') if fresh else None,
                    'current': getattr(reading, f'phase_{phase}_current') if fresh else None,
                } for phase in phase_names
            },
            'feeder_record': configured,
        })

    selected_feeder = next((feeder for feeder in feeders if feeder['id'] == selected_id), None)
    if selected_feeder is None:
        selected_feeder = feeders[0]

    active_faults = selectors.current_fault_readings()
    active_fault_ids = {reading.pk for reading in active_faults}
    all_readings = list(SensorReading.objects.select_related('device', 'device__feeder').order_by('-timestamp')[:80])
    recent_faults = []
    for reading in (row for row in all_readings if row.fault_status):
        if reading.device.identifier == 'esp32-01':
            distributor = 'F1'
        elif reading.device.feeder_id:
            distributor = reading.device.feeder.code
        else:
            distributor = reading.device.identifier
        recent_faults.append({
            'id': reading.pk,
            'timestamp': reading.timestamp,
            'device_name': reading.device.name or reading.device.identifier,
            'device_identifier': reading.device.identifier,
            'distributor': distributor,
            'fault_type': reading.fault_type or 'Fault',
            'status': 'Active' if reading.pk in active_fault_ids else 'Cleared',
        })
        if len(recent_faults) == 8:
            break

    active_distributors = sum(1 for feeder in feeders if feeder['status'] in ('ok', 'fault', 'warning'))
    esp32_devices = Device.objects.filter(identifier__icontains='esp32', is_active=True)
    online_devices = sum(1 for device in esp32_devices if device.is_online)
    total_route_length = None  # The configured F2/F3 route lengths are not available.
    map_reading = feeders[0]['reading']
    last_relay_ack = RelayResetCommand.objects.filter(
        device__identifier='esp32-01', acknowledged_at__isnull=False
    ).order_by('-acknowledged_at').first()
    isolation_confirmed = bool(
        map_reading and map_reading.fault_status
        and last_relay_ack and last_relay_ack.relay_state == 'isolated'
    )
    map_faults = []
    if map_reading and map_reading.fault_status and map_reading.fault_distance is not None:
        distance_km = max(0, min(float(map_reading.fault_distance), 0.8))
        map_faults.append({
            'distance_km': distance_km,
            'label': f'{map_reading.fault_type or "Fault"} at {distance_km:.2f} km from TX-01',
        })
    geo_data = [{
        'id': 'F1', 'name': feeders[0]['name'], 'status': feeders[0]['status'],
        'load_pct': feeders[0]['load_pct'], 'source_voltage': '11 kV',
        'distribution_voltage': '400 V', 'length_km': 0.8,
        'fault_distance_km': (feeders[0]['reading'].fault_distance
                              if feeders[0]['reading'] and feeders[0]['reading'].fault_status
                              and feeders[0]['reading'].fault_distance is not None else None),
        'isolation_confirmed': isolation_confirmed,
        'faults': map_faults,
        'endpoint_name': feeders[0]['endpoint_name'], 'path': industrial_path,
    }]
    details = selected_feeder
    context = {
        'substation': substation, 'feeders': feeders,
        'selected_feeder': selected_feeder, 'all_distributors': not selected_id,
        'selected_details': details, 'recent_faults': recent_faults,
        'feeders_geojson': geo_data,
        'GOOGLE_MAPS_API_KEY': settings.GOOGLE_MAPS_API_KEY,
        'network_kpis': {
            'total_feeders': len(feeders), 'online_feeders': active_distributors,
            'total_length_km': total_route_length, 'sections_monitored': None,
            'active_faults': len(active_faults), 'devices_online': online_devices,
            'devices_total': esp32_devices.count(),
        },
        'industrial_sensor_online': selectors.device_inventory()['online'],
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

    filter_errors = _fault_filter_date_errors(request.GET)
    if filter_errors:
        qs = qs.none()

    # Summary cards
    total_events = qs.count()
    current_fault_ids = [reading.pk for reading in selectors.current_fault_readings()]
    active_faults = qs.filter(pk__in=current_fault_ids).count()
    cleared_faults = total_events - active_faults

    chart_data_qs = qs.filter(fault_status=True).annotate(day=TruncDay('timestamp')).values('day').annotate(count=Count('id')).order_by('day')
    history_chart_data = [{'period': item['day'].date().isoformat(), 'count': item['count']} for item in chart_data_qs]

    # Pagination
    paginator = Paginator(qs, 8)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    top_locations = qs.exclude(fault_location='').values('fault_location').annotate(count=Count('id')).order_by('-count')[:5]

    # Sort links need the current filters minus 'sort'/'page' so clicking a
    # column header toggles sort without dropping active filters.
    base_params = request.GET.copy()
    base_params.pop('sort', None)
    base_params.pop('page', None)
    current_sort = request.GET.get('sort', selectors.DEFAULT_FAULT_SORT)

    severity_stats = selectors.severity_breakdown(qs)
    severity_total = sum(row['count'] for row in severity_stats)
    for row in severity_stats:
        row['percent'] = round(row['count'] * 100 / severity_total, 1) if severity_total else 0
    page_params = request.GET.copy()
    page_params.pop('page', None)
    page_qs = page_params.urlencode()
    page_numbers = range(max(1, page_obj.number - 2), min(page_obj.paginator.num_pages, page_obj.number + 2) + 1)
    fault_types = (SensorReading.objects.exclude(fault_type='').values_list('fault_type', flat=True).distinct().order_by('fault_type'))

    return render(request, 'monitoring/fault_history.html', {
        'page_obj': page_obj,
        'total_events': total_events,
        'active_faults': active_faults,
        'recent_count': total_events,
        'filters': request.GET,
        'filter_errors': filter_errors,
        'history_chart_data': history_chart_data,
        'cleared_faults': cleared_faults,
        'current_fault_ids': current_fault_ids,
        'system_availability': selectors.system_availability(),
        'top_locations': top_locations,
        'severity_breakdown': severity_stats,
        'severity_total': severity_total,
        'severity_choices': SensorReading.SEVERITY_CHOICES,
        'feeders': Feeder.objects.all(),
        'fault_types': fault_types,
        'base_qs': base_params.urlencode(),
        'page_qs': page_qs,
        'page_numbers': page_numbers,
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


def _fault_filter_date_errors(params):
    errors = []
    start_raw, end_raw = params.get('start_date'), params.get('end_date')
    start_date = parse_date(start_raw) if start_raw else None
    end_date = parse_date(end_raw) if end_raw else None
    if start_raw and not start_date:
        errors.append('Enter a valid start date.')
    if end_raw and not end_date:
        errors.append('Enter a valid end date.')
    if start_date and end_date and end_date < start_date:
        errors.append('End date must be the same as or later than start date.')
    return errors


def export_faults_csv(request):
    date_errors = _fault_filter_date_errors(request.GET)
    if date_errors:
        return HttpResponseBadRequest(' '.join(date_errors))
    qs = selectors.fault_queryset(request.GET)
    current_fault_ids = {reading.pk for reading in selectors.current_fault_readings()}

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
            'Active' if r.pk in current_fault_ids else 'Cleared' if r.fault_status else 'No fault',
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
        'generated_at': timezone.localtime().strftime('%d %b %Y, %H:%M'),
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
