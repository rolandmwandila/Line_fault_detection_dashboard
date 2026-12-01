"""Read-only query helpers shared across views and API endpoints.

Keeping this logic in one place avoids re-deriving the same KPIs with
slightly different (and drifting) filter logic in every view, which was
the main source of duplication in the original implementation.
"""
from datetime import datetime, timedelta

from django.db.models import Avg, CharField, Count, Max, Min, Q, Sum, Value
from django.db.models.functions import Cast, Replace, TruncDay
from django.utils import timezone
from django.utils.dateparse import parse_date

from .models import Device, Feeder, FaultIncident, SensorReading

# Frequency band used by the 12 VAC distribution network.
FREQUENCY_NOMINAL_LOW = 49.5
FREQUENCY_NOMINAL_HIGH = 50.5
MILLIAMPS_PER_AMP = 1_000

HEALTH_HEALTHY = 'healthy'
HEALTH_WARNING = 'warning'
HEALTH_CRITICAL = 'critical'


def reading_has_no_power(reading):
    """Return whether all monitored phases report zero voltage."""
    return bool(reading and all(
        voltage <= 0
        for voltage in (
            reading.phase_r_voltage,
            reading.phase_y_voltage,
            reading.phase_b_voltage,
        )
    ))


def device_inventory():
    """Return the ESP32-S3 monitoring kit and its heartbeat-derived status."""
    device = Device.objects.filter(identifier='esp32-01').first()
    if device is None:
        device = Device.objects.filter(is_active=True).order_by('-last_seen').first()
    online = bool(device and device.is_online)
    last_seen = device.last_seen if device else None
    status = 'online' if online else 'offline'
    components = [
        {'name': 'ESP32-S3 controller', 'role': 'USB telemetry controller', 'channel': 'COM17'},
        {'name': '4-channel relay module', 'role': 'Fault isolation relay', 'channel': 'Relay channels 1–4'},
        {'name': 'GSM module', 'role': 'Remote communications', 'channel': 'UART (to be assigned)'},
        {'name': 'GPS module', 'role': 'Location and time source', 'channel': 'UART (to be assigned)'},
        {'name': 'ACS712-5A — Neutral', 'role': 'Current sensor', 'channel': 'GPIO 1'},
        {'name': 'ACS712-5A — Line R', 'role': 'Current sensor', 'channel': 'GPIO 2'},
        {'name': 'ACS712-5A — Line Y', 'role': 'Current sensor', 'channel': 'GPIO 3'},
        {'name': 'ACS712-5A — Line B', 'role': 'Current sensor', 'channel': 'GPIO 4'},
        {'name': 'VCC <25 V — Line R', 'role': 'Voltage sensor', 'channel': 'GPIO 5'},
        {'name': 'VCC <25 V — Line Y', 'role': 'Voltage sensor', 'channel': 'GPIO 6'},
        {'name': 'VCC <25 V — Line B', 'role': 'Voltage sensor', 'channel': 'GPIO 7'},
    ]
    components = [
        {'name': 'ESP32-S3 controller', 'role': 'Wi-Fi telemetry controller', 'channel': 'Wi-Fi / HTTP API'},
        {'name': '4-channel relay module', 'role': 'Fault isolation relay', 'channel': 'Relay channels 1-4'},
        {'name': 'GSM module', 'role': 'Remote communications', 'channel': 'UART (to be assigned)'},
        {'name': 'GPS module', 'role': 'Location and time source', 'channel': 'UART (to be assigned)'},
        {'name': 'ACS712-5A - Neutral', 'role': 'AC current sensor', 'channel': 'GPIO 1'},
        {'name': 'ACS712-5A - Line R', 'role': 'AC current sensor', 'channel': 'GPIO 2'},
        {'name': 'ACS712-5A - Line Y', 'role': 'AC current sensor', 'channel': 'GPIO 3'},
        {'name': 'ACS712-5A - Line B', 'role': 'AC current sensor', 'channel': 'GPIO 4'},
        {'name': 'Isolated 12 VAC RMS sensor - Line R', 'role': 'AC voltage sensor', 'channel': 'GPIO 5'},
        {'name': 'Isolated 12 VAC RMS sensor - Line Y', 'role': 'AC voltage sensor', 'channel': 'GPIO 6'},
        {'name': 'Isolated 12 VAC RMS sensor - Line B', 'role': 'AC voltage sensor', 'channel': 'GPIO 7'},
    ]
    for component in components:
        component['status'] = status
    return {'controller': device, 'online': online, 'last_seen': last_seen, 'components': components}


def device_status_counts():
    """Return (online, offline) counts among active devices."""
    online = 0
    offline = 0
    for device in Device.objects.filter(is_active=True):
        if device.is_online:
            online += 1
        else:
            offline += 1
    return online, offline


def system_availability():
    """Return current telemetry availability from active device heartbeats."""
    total = Device.objects.filter(is_active=True).count()
    if not total:
        return None
    online, _ = device_status_counts()
    return round(online * 100 / total, 1)


def feeder_status_counts():
    total = Feeder.objects.count()
    online = Feeder.objects.filter(status=Feeder.STATUS_ONLINE).count()
    return online, total


def system_health(active_faults, offline_devices, latest_reading):
    """Very simple, explainable health scoring: critical > warning > healthy."""
    if active_faults > 0 or offline_devices > 0:
        return HEALTH_CRITICAL if active_faults > 0 else HEALTH_WARNING
    if reading_has_no_power(latest_reading):
        return HEALTH_WARNING
    if (latest_reading and latest_reading.frequency > 0
            and not (FREQUENCY_NOMINAL_LOW <= latest_reading.frequency <= FREQUENCY_NOMINAL_HIGH)):
        return HEALTH_WARNING
    return HEALTH_HEALTHY


def current_fault_readings():
    """Return one currently faulted latest reading per active device.

    Telemetry is stored every few seconds, so counting every historical fault
    sample would leave an alarm active even after a later healthy heartbeat.
    Historical rows remain available for fault trends and reports.
    """
    current_faults = []
    for device in Device.objects.filter(is_active=True):
        latest = device.readings.order_by('-timestamp').first()
        if latest and latest.fault_status:
            current_faults.append(latest)
    return current_faults


def fault_type_breakdown(since=None):
    """Count fault incidents, never repeated telemetry samples."""
    breakdown = {'lg': 0, 'll': 0, 'lll': 0, 'lllg': 0}
    incidents = FaultIncident.objects.all()
    if since is not None:
        incidents = incidents.filter(start_timestamp__gte=since)
    for fault_type in incidents.values_list('fault_type', flat=True):
        normalized = (fault_type or '').strip().lower()
        is_three_phase_ground = (
            'three-phase' in normalized and 'ground' in normalized
        ) or ('three phase' in normalized and 'ground' in normalized)
        if 'lllg' in normalized or is_three_phase_ground:
            breakdown['lllg'] += 1
        elif normalized == 'lll' or 'three-phase' in normalized or 'three phase' in normalized:
            breakdown['lll'] += 1
        elif 'llg' in normalized or 'ground' in normalized or 'lg' in normalized:
            breakdown['lg'] += 1
        elif 'll' in normalized or 'line' in normalized:
            breakdown['ll'] += 1
    return breakdown


def dashboard_summary():
    """Aggregate all figures the dashboard/overview needs in one pass."""
    now = timezone.now()
    today = timezone.localdate()
    last_24h = now - timedelta(hours=24)

    latest_reading = SensorReading.objects.select_related('device').order_by('-timestamp').first()
    current_series = []
    if latest_reading:
        current_series = list(
            SensorReading.objects.filter(
                device_id=latest_reading.device_id,
                timestamp__gte=now - timedelta(minutes=15),
            ).order_by('timestamp', 'id').values(
                'id', 'timestamp', 'phase_r_current', 'phase_y_current', 'phase_b_current', 'fault_status'
            )
        )

    active_fault_readings = current_fault_readings()
    active_faults = FaultIncident.objects.filter(active=True).count()
    faults_today = FaultIncident.objects.filter(start_timestamp__date=today).count()

    controller = Device.objects.filter(identifier='esp32-01', is_active=True).first()
    online_devices = int(bool(controller and controller.is_online))
    offline_devices = int(bool(controller)) - online_devices
    active_feeders, total_feeders = feeder_status_counts()

    window_qs = SensorReading.objects.filter(timestamp__gte=last_24h)
    load_stats = window_qs.aggregate(avg_load=Avg('system_load'), peak_load=Max('system_load'))
    total_energy_kwh = window_qs.aggregate(total=Sum('energy_kwh'))['total'] or 0.0

    recent_faults = FaultIncident.objects.select_related('device')[:6]

    # Mini trend series for sparkline cards: last 20 samples, oldest first.
    trend_qs = list(SensorReading.objects.order_by('-timestamp')[:20])
    trend_qs.reverse()
    load_trend = [round(r.system_load, 1) for r in trend_qs]
    frequency_trend = [round(r.frequency, 2) for r in trend_qs]
    trend_labels = [r.timestamp.strftime('%H:%M:%S') for r in trend_qs]
    voltage_trend = {
        'labels': trend_labels,
        'r': [round(r.phase_r_voltage, 2) for r in trend_qs],
        'y': [round(r.phase_y_voltage, 2) for r in trend_qs],
        'b': [round(r.phase_b_voltage, 2) for r in trend_qs],
    }
    current_trend = {
        'labels': trend_labels,
        'r': [round(r.phase_r_current * MILLIAMPS_PER_AMP, 1) for r in trend_qs],
        'y': [round(r.phase_y_current * MILLIAMPS_PER_AMP, 1) for r in trend_qs],
        'b': [round(r.phase_b_current * MILLIAMPS_PER_AMP, 1) for r in trend_qs],
    }
    phase_summary = {
        'r': {'voltage': latest_reading.phase_r_voltage, 'current': latest_reading.phase_r_current * MILLIAMPS_PER_AMP,
              'power': latest_reading.phase_r_voltage * latest_reading.phase_r_current},
        'y': {'voltage': latest_reading.phase_y_voltage, 'current': latest_reading.phase_y_current * MILLIAMPS_PER_AMP,
              'power': latest_reading.phase_y_voltage * latest_reading.phase_y_current},
        'b': {'voltage': latest_reading.phase_b_voltage, 'current': latest_reading.phase_b_current * MILLIAMPS_PER_AMP,
              'power': latest_reading.phase_b_voltage * latest_reading.phase_b_current},
    } if latest_reading else {'r': {}, 'y': {}, 'b': {}}
    energy_trend = [round(r.energy_kwh, 3) for r in trend_qs]

    health = system_health(active_faults, offline_devices, latest_reading)

    return {
        'latest_reading': latest_reading,
        'distribution_current_trend': current_series,
        'system_health': health,
        'active_faults': active_faults,
        'faults_today': faults_today,
        'online_devices': online_devices,
        'offline_devices': offline_devices,
        'total_devices': online_devices + offline_devices,
        'active_feeders': active_feeders,
        'total_feeders': total_feeders,
        'avg_load': round(load_stats['avg_load'] or 0.0, 1),
        'peak_load': round(load_stats['peak_load'] or 0.0, 1),
        'total_energy_kwh': round(total_energy_kwh, 2),
        'recent_faults': recent_faults,
        'load_trend': load_trend,
        'frequency_trend': frequency_trend,
        'voltage_trend': voltage_trend,
        'current_trend': current_trend,
        'phase_r': phase_summary['r'],
        'phase_y': phase_summary['y'],
        'phase_b': phase_summary['b'],
        'phase_summary': phase_summary,
        'no_power': reading_has_no_power(latest_reading),
        'energy_trend': energy_trend,
    }


def recent_events(limit=8):
    """A unified, human-readable event feed: faults and notable state changes."""
    events = []
    for reading in SensorReading.objects.select_related('device').order_by('-timestamp')[:limit]:
        if reading.fault_status:
            events.append({
                'reading_id': reading.pk,
                'timestamp': reading.timestamp,
                'level': 'critical',
                'message': f'{reading.fault_type or "Fault"} detected on {reading.fault_location or reading.device}',
            })
        else:
            events.append({
                'reading_id': reading.pk,
                'timestamp': reading.timestamp,
                'level': 'info',
                'message': f'Normal reading received from {reading.device}',
            })
    return events


def live_snapshot(feeder_id=None, device_id=None):
    """Latest reading plus filter option lists for the Live Monitoring page."""
    qs = SensorReading.objects.select_related('device', 'device__feeder').order_by('-timestamp')
    if device_id:
        qs = qs.filter(device_id=device_id)
    elif feeder_id:
        qs = qs.filter(device__feeder_id=feeder_id)

    latest_reading = qs.first()
    feeders = Feeder.objects.all()
    devices = Device.objects.filter(is_active=True).select_related('feeder')
    return latest_reading, feeders, devices


def compare_snapshot(device_a_id=None, device_b_id=None):
    """Latest reading for each of two devices plus the device filter list.

    Used by the dedicated Compare page to show two different devices
    (e.g. the ESP32 hardware and a Proteus simulation) side by side.
    """
    def latest_for(device_id):
        if not device_id:
            return None
        return (
            SensorReading.objects.select_related('device', 'device__feeder')
            .filter(device_id=device_id)
            .order_by('-timestamp')
            .first()
        )

    reading_a = latest_for(device_a_id)
    reading_b = latest_for(device_b_id)
    devices = Device.objects.filter(is_active=True).select_related('feeder')
    return reading_a, reading_b, devices


def historical_series(feeder_id=None, device_id=None, minutes=60, limit=200):
    """Historical points used to pre-seed the live chart before WS takes over."""
    since = timezone.now() - timedelta(minutes=minutes)
    qs = SensorReading.objects.filter(timestamp__gte=since).order_by('timestamp')
    if device_id:
        qs = qs.filter(device_id=device_id)
    elif feeder_id:
        qs = qs.filter(device__feeder_id=feeder_id)

    points = list(qs[:limit])
    return [
        {
            'timestamp': r.timestamp.isoformat(),
            'phase_r_voltage': r.phase_r_voltage,
            'phase_y_voltage': r.phase_y_voltage,
            'phase_b_voltage': r.phase_b_voltage,
            'phase_r_current': r.phase_r_current,
            'phase_y_current': r.phase_y_current,
            'phase_b_current': r.phase_b_current,
            'frequency': r.frequency,
            'power_factor': r.power_factor,
            'active_power': r.active_power,
            'system_load': r.system_load,
        }
        for r in points
    ]


# ---------------------------------------------------------------------------
# Fault Analysis (Phase 3)
# ---------------------------------------------------------------------------

FAULT_SORT_FIELDS = {
    'timestamp': 'start_timestamp',
    '-timestamp': '-start_timestamp',
    'severity': 'severity',
    '-severity': '-severity',
    'fault_type': 'fault_type',
    '-fault_type': '-fault_type',
    'duration': 'duration_seconds',
    '-duration': '-duration_seconds',
}
DEFAULT_FAULT_SORT = '-timestamp'


def fault_queryset(params):
    """Build the filtered/sorted fault-history queryset from GET params.

    Used by the fault history page, the CSV export, and (going forward)
    reports — kept in one place instead of re-implementing the same
    filters three times with slightly different logic.
    """
    qs = FaultIncident.objects.select_related('device', 'device__feeder').order_by('-start_timestamp')

    start_date = params.get('start_date')
    if start_date:
        parsed = parse_date(start_date)
        if parsed:
            qs = qs.filter(start_timestamp__date__gte=parsed)

    end_date = params.get('end_date')
    if end_date:
        parsed = parse_date(end_date)
        if parsed:
            qs = qs.filter(start_timestamp__date__lte=parsed)

    fault_type = params.get('fault_type')
    if fault_type:
        qs = qs.filter(fault_type__icontains=fault_type)

    location = params.get('location')
    if location:
        qs = qs.filter(fault_location__icontains=location)

    status = params.get('status')
    if status == 'active':
        qs = qs.filter(active=True)
    elif status == 'normal':
        qs = qs.filter(active=False)

    severity = params.get('severity')
    if severity:
        qs = qs.filter(Q(severity='') | Q(severity__isnull=True)) if severity == 'unclassified' else qs.filter(severity=severity)

    device = params.get('device')
    if device:
        qs = qs.filter(Q(device__identifier__iexact=device) | Q(device__id=device))

    feeder = params.get('feeder')
    if feeder:
        qs = qs.filter(device__feeder_id=feeder)

    phase = params.get('phase')
    if phase:
        qs = qs.filter(fault_type__icontains=phase.upper())

    search = params.get('search')
    if search:
        search_field = params.get('search_field', 'all')
        search_fields = {
            'fault_type': Q(fault_type__icontains=search),
            'cause': Q(cause__icontains=search) | Q(root_cause__icontains=search),
            'source': (
                Q(device__name__icontains=search)
                | Q(device__identifier__icontains=search)
                | Q(device__feeder__code__icontains=search)
                | Q(device__feeder__name__icontains=search)
            ),
            'location': Q(fault_location__icontains=search),
            'severity': Q(severity__icontains=search),
        }
        if search_field == 'fault_id':
            fault_id_search = search.upper().removeprefix('FLT-').replace('-', '')
            if fault_id_search:
                qs = qs.annotate(
                    _fault_id_search=Replace(
                        Cast('incident_id', CharField()),
                        Value('-'),
                        Value(''),
                    )
                ).filter(_fault_id_search__icontains=fault_id_search)
            else:
                qs = qs.none()
        elif search_field == 'status':
            normalized_status = search.strip().lower()
            if normalized_status == 'active':
                qs = qs.filter(active=True)
            elif normalized_status in {'cleared', 'normal', 'inactive'}:
                qs = qs.filter(active=False)
            else:
                qs = qs.none()
        elif search_field in search_fields:
            qs = qs.filter(search_fields[search_field])
        else:
            qs = qs.filter(
                Q(fault_type__icontains=search)
                | Q(fault_location__icontains=search)
                | Q(cause__icontains=search)
                | Q(root_cause__icontains=search)
                | Q(device__name__icontains=search)
                | Q(device__identifier__icontains=search)
                | Q(device__feeder__code__icontains=search)
                | Q(device__feeder__name__icontains=search)
                | Q(severity__icontains=search)
            )

    sort = FAULT_SORT_FIELDS.get(params.get('sort'), '-start_timestamp')
    qs = qs.order_by(sort)

    return qs


def severity_breakdown(qs=None):
    """Count of fault rows per severity, for the severity distribution chart."""
    base = qs if qs is not None else FaultIncident.objects.all()
    counts = (base.values('severity').annotate(count=Count('id')) if qs is not None
              else FaultIncident.objects.values('severity').annotate(count=Count('id')))
    by_severity = {row['severity'] or 'unclassified': row['count'] for row in counts}
    rows = [
        {'severity': label, 'count': by_severity.get(key, 0)}
        for key, label in SensorReading.SEVERITY_CHOICES
    ]
    if by_severity.get('unclassified'):
        rows.append({'severity': 'unclassified', 'count': by_severity['unclassified']})
    return rows


def fault_detail_context(pk):
    """Everything the Fault Detail page needs for a single fault reading."""
    fault = FaultIncident.objects.select_related('device', 'device__feeder').get(pk=pk)
    device = fault.device

    window = timedelta(minutes=30)
    timeline = list(
        SensorReading.objects.filter(
            device=device,
            timestamp__gte=fault.timestamp - window,
            timestamp__lte=fault.timestamp + window,
        ).order_by('timestamp')
    )

    before = (
        SensorReading.objects.filter(device=device, timestamp__lt=fault.timestamp, fault_status=False)
        .order_by('-timestamp')
        .first()
    )
    after = (
        SensorReading.objects.filter(device=device, timestamp__gt=fault.timestamp, fault_status=False)
        .order_by('timestamp')
        .first()
    )

    resolved_duration = fault.duration_seconds

    return {
        'fault': fault,
        'device': device,
        'timeline': timeline,
        'before': before,
        'after': after,
        'resolved_duration_seconds': resolved_duration,
    }


# ---------------------------------------------------------------------------
# Reports (Phase 4)
# ---------------------------------------------------------------------------

REPORT_TYPE_CHOICES = ['daily', 'weekly', 'monthly', 'custom']


def report_period_bounds(report_type, start_date_str=None, end_date_str=None):
    """Resolve a report_type + optional custom dates into a concrete date range.

    Returns (start_date, end_date, start_dt, end_dt, resolved_report_type).
    start_dt/end_dt are timezone-aware datetimes spanning the full days.
    """
    today = timezone.localdate()

    if report_type == 'weekly':
        start_date, end_date = today - timedelta(days=6), today
    elif report_type == 'monthly':
        start_date, end_date = today.replace(day=1), today
    elif report_type == 'custom':
        start_date = parse_date(start_date_str) if start_date_str else None
        end_date = parse_date(end_date_str) if end_date_str else None
        start_date = start_date or today
        end_date = end_date or today
    else:
        report_type = 'daily'
        start_date, end_date = today, today

    if end_date < start_date:
        start_date, end_date = end_date, start_date

    start_dt = timezone.make_aware(datetime.combine(start_date, datetime.min.time()))
    end_dt = timezone.make_aware(datetime.combine(end_date, datetime.max.time()))
    return start_date, end_date, start_dt, end_dt, report_type


def report_summary(start_dt, end_dt):
    """Aggregate everything a report (PDF or CSV) needs for a date range."""
    qs = SensorReading.objects.filter(timestamp__gte=start_dt, timestamp__lte=end_dt).select_related(
        'device', 'device__feeder'
    )
    fault_qs = FaultIncident.objects.filter(start_timestamp__gte=start_dt, start_timestamp__lte=end_dt).select_related('device', 'device__feeder')

    total_readings = qs.count()
    total_faults = fault_qs.count()

    severity_rows = fault_qs.values('severity').annotate(count=Count('id'))
    sev_map = {(row['severity'] or 'unclassified'): row['count'] for row in severity_rows}
    faults_by_severity = [
        {'severity': key, 'label': label, 'count': sev_map.get(key, 0)}
        for key, label in SensorReading.SEVERITY_CHOICES
    ]

    top_causes = list(
        fault_qs.exclude(cause='').values('cause').annotate(count=Count('id')).order_by('-count')[:5]
    )
    top_locations = list(
        fault_qs.exclude(fault_location='').values('fault_location').annotate(count=Count('id')).order_by('-count')[:5]
    )

    aggregates = qs.aggregate(
        avg_load=Avg('system_load'),
        peak_load=Max('system_load'),
        total_energy=Sum('energy_kwh'),
        freq_avg=Avg('frequency'),
        freq_min=Min('frequency'),
        freq_max=Max('frequency'),
    )

    trend_rows = fault_qs.annotate(day=TruncDay('start_timestamp')).values('day').annotate(count=Count('id')).order_by('day')
    daily_trend = [{'period': row['day'].date().isoformat(), 'count': row['count']} for row in trend_rows]

    device_stats = []
    for device in Device.objects.select_related('feeder'):
        device_qs = qs.filter(device=device)
        reading_count = device_qs.count()
        fault_count = fault_qs.filter(device=device).count()
        energy = device_qs.aggregate(total=Sum('energy_kwh'))['total'] or 0.0
        # Approximate uptime as the share of readings in-range that weren't
        # flagged as a fault. A true uptime figure would need a continuous
        # heartbeat history, which isn't stored yet — documented as a known
        # simplification.
        uptime_pct = round(100 * (reading_count - fault_count) / reading_count, 1) if reading_count else None
        device_stats.append({
            'identifier': device.identifier,
            'name': device.name,
            'feeder_code': device.feeder.code if device.feeder else '',
            'reading_count': reading_count,
            'fault_count': fault_count,
            'energy_kwh': round(energy, 2),
            'uptime_pct': uptime_pct,
        })

    return {
        'total_readings': total_readings,
        'total_faults': total_faults,
        'faults_by_severity': faults_by_severity,
        'top_causes': top_causes,
        'top_locations': top_locations,
        'avg_load': round(aggregates['avg_load'], 1) if aggregates['avg_load'] is not None else None,
        'peak_load': round(aggregates['peak_load'], 1) if aggregates['peak_load'] is not None else None,
        'total_energy_kwh': round(aggregates['total_energy'], 2) if aggregates['total_energy'] is not None else None,
        'freq_avg': round(aggregates['freq_avg'], 2) if aggregates['freq_avg'] is not None else None,
        'freq_min': round(aggregates['freq_min'] or 0.0, 2) if aggregates['freq_min'] is not None else None,
        'freq_max': round(aggregates['freq_max'] or 0.0, 2) if aggregates['freq_max'] is not None else None,
        'daily_trend': daily_trend,
        'device_stats': device_stats,
    }


def report_recommendations(summary):
    """Simple, explainable rule-based recommendations from a report_summary()."""
    recs = []
    if not summary['total_readings']:
        return ['No telemetry records are available for this period.']
    by_severity = {row['severity']: row['count'] for row in summary['faults_by_severity']}

    if by_severity.get('critical'):
        recs.append(
            f"{by_severity['critical']} critical fault(s) were recorded in this period. "
            "Prioritize on-site inspection of the affected feeders before the next peak-load window."
        )
    if summary['top_causes']:
        top = summary['top_causes'][0]
        if top['count'] >= 2:
            recs.append(
                f"\"{top['cause']}\" was the most frequent fault cause ({top['count']} occurrence(s)). "
                "Consider a targeted maintenance pass addressing this root cause."
            )
    if summary['peak_load'] is not None and summary['peak_load'] >= 85:
        recs.append(
            f"Peak load reached {summary['peak_load']}% of capacity. "
            "Evaluate load rebalancing across adjacent feeders to reduce overload risk."
        )
    if summary['freq_min'] is not None and (summary['freq_min'] < 49.5 or summary['freq_max'] > 50.5):
        recs.append(
            "Frequency excursions outside the 49.5-50.5 Hz nominal band were observed. "
            "Review generation/load balance for stability."
        )
    if not recs:
        recs.append("No significant issues detected in this period. Continue routine monitoring and scheduled maintenance.")
    return recs


def fault_rows_for_period(start_dt, end_dt):
    """Fault reading rows for the report's fault-history CSV section."""
    return (
        FaultIncident.objects.filter(start_timestamp__gte=start_dt, start_timestamp__lte=end_dt)
        .select_related('device', 'device__feeder')
        .order_by('start_timestamp')
    )


def raw_readings_for_period(start_dt, end_dt, limit=5000):
    """Raw measurement rows for the report's CSV export, capped to stay sane."""
    return (
        SensorReading.objects.filter(timestamp__gte=start_dt, timestamp__lte=end_dt)
        .select_related('device')
        .order_by('timestamp')[:limit]
    )


def recent_fault_events(limit=3):
    """Latest incident lifecycles, without repeating each fault telemetry sample."""
    from django.urls import reverse

    incidents = FaultIncident.objects.select_related('device', 'device__feeder').order_by('-start_timestamp', '-pk')[:limit]
    return [{
        'fault_type': incident.fault_type or 'Fault',
        'distributor': incident.device.feeder.name if incident.device.feeder else (incident.device.location or incident.device.name),
        'timestamp': incident.start_timestamp,
        'active': incident.active,
        'detail_url': reverse('monitoring:fault_detail', args=[incident.pk]),
    } for incident in incidents]
