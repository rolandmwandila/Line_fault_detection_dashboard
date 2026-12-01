"""Database-backed, sample-compatible FaultWatch history PDF reports."""

from datetime import datetime, time, timedelta
from html import escape

from django.db.models import Avg, Max, Min, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas
from reportlab.graphics.widgets.markers import makeMarker
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from monitoring import selectors
from monitoring.models import Device, FaultIncident, SensorReading

OFFLINE_AFTER_SECONDS = 60
INCIDENT_GROUP_SECONDS = 120
SEVERITY_LABELS = {
    SensorReading.SEVERITY_CRITICAL: 'Critical',
    SensorReading.SEVERITY_MAJOR: 'Major',
    SensorReading.SEVERITY_MINOR: 'Minor',
}
SEVERITY_PRIORITY = {
    SensorReading.SEVERITY_CRITICAL: 3,
    SensorReading.SEVERITY_MAJOR: 2,
    SensorReading.SEVERITY_MINOR: 1,
}

GREEN = colors.HexColor('#0d5c40')
INK = colors.black
RULE = colors.HexColor('#444444')
BODY = ParagraphStyle(
    'ReportBody', fontName='Times-Roman', fontSize=12, leading=18,
    alignment=TA_JUSTIFY, spaceAfter=6,
)
HEADING = ParagraphStyle(
    'ReportHeading', parent=BODY, fontName='Times-Bold', fontSize=14,
    leading=21, alignment=0, spaceBefore=12, spaceAfter=4, keepWithNext=1,
)
BULLET = ParagraphStyle(
    'ReportBullet', parent=BODY, leftIndent=20, bulletIndent=6, spaceAfter=2,
)
CAPTION = ParagraphStyle(
    'ReportCaption', parent=BODY, fontName='Times-Italic', fontSize=10.5,
    leading=16, alignment=TA_CENTER, spaceBefore=4, spaceAfter=12,
)
CELL = ParagraphStyle('ReportCell', fontName='Times-Roman', fontSize=10.5, leading=15)
CELL_HEADER = ParagraphStyle('ReportCellHeader', parent=CELL, fontName='Times-Bold')
SUBTITLE = ParagraphStyle('ReportSubtitle', parent=BODY, alignment=TA_CENTER, spaceAfter=2)
TITLE = ParagraphStyle(
    'ReportTitle', parent=BODY, fontName='Times-Bold', fontSize=22,
    leading=30, alignment=TA_CENTER, spaceAfter=2,
)


def _plain_params(params):
    return {key: params.get(key, '') for key in params}


def _normalise_filter_dates(params):
    values = _plain_params(params)
    if not values.get('start_date'):
        values['start_date'] = values.get('date_from', '')
    if not values.get('end_date'):
        values['end_date'] = values.get('date_to', '')
    return values


def _parse_report_date(raw_value, label):
    if not raw_value:
        return None
    value = parse_date(raw_value)
    if value is None:
        raise ValueError(f'Enter a valid {label} date.')
    return value


def _reading_queryset(params):
    readings = SensorReading.objects.select_related('device', 'device__feeder')
    if params.get('fault_type'):
        readings = readings.filter(fault_type__icontains=params['fault_type'])
    if params.get('location'):
        readings = readings.filter(fault_location__icontains=params['location'])
    if params.get('severity'):
        if params['severity'] == 'unclassified':
            readings = readings.filter(Q(severity='') | Q(severity__isnull=True))
        else:
            readings = readings.filter(severity=params['severity'])
    if params.get('status') == 'active':
        readings = readings.filter(fault_status=True)
    if params.get('feeder'):
        readings = readings.filter(device__feeder_id=params['feeder'])
    if params.get('device'):
        readings = readings.filter(
            Q(device__identifier__iexact=params['device']) | Q(device__id=params['device'])
        )
    if params.get('search'):
        search = params['search']
        readings = readings.filter(
            Q(fault_type__icontains=search)
            | Q(fault_location__icontains=search)
            | Q(cause__icontains=search)
            | Q(root_cause__icontains=search)
            | Q(device__name__icontains=search)
            | Q(device__identifier__icontains=search)
            | Q(device__feeder__code__icontains=search)
            | Q(device__feeder__name__icontains=search)
        )
    return readings


def _local_midnight(value):
    return timezone.make_aware(datetime.combine(value, time.min), timezone.get_current_timezone())


def _local_date(value):
    return timezone.localtime(value).date()


def _resolve_period(params, fault_queryset, reading_queryset):
    start_date = _parse_report_date(params.get('start_date'), 'start')
    end_date = _parse_report_date(params.get('end_date'), 'end')
    if start_date and end_date and end_date < start_date:
        raise ValueError('End date must be the same as or later than start date.')

    fault_bounds = fault_queryset.aggregate(
        first=Min('start_timestamp'), last=Max('start_timestamp'),
    )
    reading_bounds = reading_queryset.aggregate(first=Min('timestamp'), last=Max('timestamp'))
    first_dates = [
        _local_date(value)
        for value in (fault_bounds['first'], reading_bounds['first'])
        if value is not None
    ]
    last_dates = [
        _local_date(value)
        for value in (fault_bounds['last'], reading_bounds['last'])
        if value is not None
    ]
    if start_date is None:
        start_date = min(first_dates) if first_dates else timezone.localdate()
    if end_date is None:
        end_date = max(last_dates) if last_dates else timezone.localdate()
    if end_date < start_date:
        if params.get('start_date'):
            end_date = start_date
        else:
            start_date = end_date
    return start_date, end_date


def _group_faults(faults):
    """Coalesce fault incidents from the same distributor within two minutes."""
    groups = []
    for fault in faults.order_by('device_id', 'start_timestamp', 'pk'):
        timestamp = fault.start_timestamp
        if (
            groups
            and groups[-1]['device_id'] == fault.device_id
            and (timestamp - groups[-1]['last_timestamp']).total_seconds() <= INCIDENT_GROUP_SECONDS
        ):
            group = groups[-1]
            group['last_timestamp'] = timestamp
            group['faults'].append(fault)
            group['active'] = group['active'] or fault.active
            if SEVERITY_PRIORITY.get(fault.severity, 0) > SEVERITY_PRIORITY.get(group['severity'], 0):
                group['severity'] = fault.severity
            continue
        groups.append({
            'device_id': fault.device_id,
            'first_timestamp': timestamp,
            'last_timestamp': timestamp,
            'faults': [fault],
            'active': fault.active,
            'severity': fault.severity,
        })
    return groups


def _estimate_uptime(readings, start, end, now):
    active_end = min(end, now)
    duration = (active_end - start).total_seconds()
    if duration <= 0 or not readings:
        return None
    covered_until = start
    covered_seconds = 0.0
    for timestamp in readings:
        interval_start = max(timestamp, start)
        interval_end = min(timestamp + timedelta(seconds=OFFLINE_AFTER_SECONDS), active_end)
        if interval_end <= interval_start:
            continue
        if interval_start > covered_until:
            covered_until = interval_start
        if interval_end > covered_until:
            covered_seconds += (interval_end - covered_until).total_seconds()
            covered_until = interval_end
    return round(min(100.0, covered_seconds * 100.0 / duration), 1)


def build_report_data(params, generated_at=None):
    """Build the report's plain-data payload from the current history filters."""
    params = _normalise_filter_dates(params)
    base_params = dict(params)
    base_params.pop('start_date', None)
    base_params.pop('end_date', None)
    base_params.pop('date_from', None)
    base_params.pop('date_to', None)

    base_faults = selectors.fault_queryset(base_params)
    base_readings = _reading_queryset(base_params)
    start_date, end_date = _resolve_period(params, base_faults, base_readings)
    period_start = _local_midnight(start_date)
    period_end = _local_midnight(end_date + timedelta(days=1))

    faults = selectors.fault_queryset({
        **params, 'start_date': start_date.isoformat(), 'end_date': end_date.isoformat(),
    })
    readings = _reading_queryset(base_params).filter(
        timestamp__gte=period_start, timestamp__lt=period_end,
    )
    reading_values = list(readings.order_by('timestamp').values(
        'device_id', 'timestamp', 'system_load', 'frequency', 'energy_kwh', 'fault_status',
    ))
    fault_groups = _group_faults(faults)
    generated_at = generated_at or timezone.now()
    generated_local = timezone.localtime(generated_at)

    severity_counts = {'Critical': 0, 'Major': 0, 'Minor': 0}
    for group in fault_groups:
        label = SEVERITY_LABELS.get(group['severity'])
        if label:
            severity_counts[label] += 1
        else:
            severity_counts.setdefault('Unclassified', 0)
            severity_counts['Unclassified'] += 1

    days = {}
    current_day = start_date
    while current_day <= end_date:
        days[current_day] = 0
        current_day += timedelta(days=1)
    for item in reading_values:
        if not item['fault_status']:
            continue
        day = _local_date(item['timestamp'])
        if day in days:
            days[day] += 1

    measurement_summary = readings.aggregate(
        avg_load=Avg('system_load'),
        peak_load=Max('system_load'),
        energy=Sum('energy_kwh'),
        avg_frequency=Avg('frequency'),
        min_frequency=Min('frequency'),
        max_frequency=Max('frequency'),
    )
    average_frequency = measurement_summary['avg_frequency']
    if measurement_summary['min_frequency'] is None:
        frequency_range = None
    else:
        frequency_range = (
            f"{measurement_summary['min_frequency']:.1f} to "
            f"{measurement_summary['max_frequency']:.1f} Hz"
        )

    devices = list(Device.objects.select_related('feeder').order_by('name'))
    readings_by_device = {device.pk: [] for device in devices}
    energy_by_device = {device.pk: 0.0 for device in devices}
    for row in reading_values:
        readings_by_device.setdefault(row['device_id'], []).append(row['timestamp'])
        energy_by_device[row['device_id']] = energy_by_device.get(row['device_id'], 0.0) + (
            row['energy_kwh'] or 0.0
        )
    faults_by_device = {}
    for group in fault_groups:
        faults_by_device[group['device_id']] = faults_by_device.get(group['device_id'], 0) + 1
    report_devices = []
    for device in devices:
        device_readings = readings_by_device.get(device.pk, [])
        distributor = (
            device.feeder.name if device.feeder
            else device.location or 'Unassigned distributor'
        )
        uptime = _estimate_uptime(device_readings, period_start, period_end, generated_at)
        report_devices.append([
            device.name or device.identifier,
            distributor,
            f'{len(device_readings):,}',
            f"{faults_by_device.get(device.pk, 0):,}",
            f"{energy_by_device.get(device.pk, 0.0):,.3f}" if device_readings else 'N/A',
            f'{uptime:.1f}%' if uptime is not None else 'N/A',
        ])

    offline_faults = []
    for group in fault_groups:
        if not group['active']:
            continue
        device = next((item for item in devices if item.pk == group['device_id']), None)
        online = bool(
            device and device.is_active and device.last_seen
            and (generated_at - device.last_seen).total_seconds() <= OFFLINE_AFTER_SECONDS
        )
        if not online:
            incident = group['faults'][0]
            distributor_name = (
                device.feeder.name if device and device.feeder
                else (device.location if device else '') or 'Unassigned distributor'
            )
            offline_faults.append(
                f'{distributor_name}: {incident.fault_type or "Active fault"} (unverified)'
            )

    report_filters = [
        f"Fault type: {params['fault_type']}" if params.get('fault_type') else '',
        f"Severity: {params['severity']}" if params.get('severity') else '',
        f"Status: {params['status']}" if params.get('status') else '',
        f"Search: {params['search']}" if params.get('search') else '',
    ]
    active_filters = [value for value in report_filters if value]
    range_label = f'{start_date:%d %b %Y} to {end_date:%d %b %Y}'
    scope = f'{range_label} · {faults.count():,} matching fault record(s)'
    if active_filters:
        scope += ' · ' + ' · '.join(active_filters)

    data = {
        'scope': scope,
        'period': range_label,
        'generated': generated_local.strftime('%d %b %Y, %H:%M %Z'),
        'readings': len(reading_values),
        'faults': len(fault_groups),
        'severity': severity_counts,
        'daily': [
            (day.strftime('%d %b %Y'), count)
            for day, count in days.items()
        ],
        'avg_load': measurement_summary['avg_load'],
        'peak_load': measurement_summary['peak_load'],
        'energy': measurement_summary['energy'],
        'freq': average_frequency,
        'freq_range': frequency_range,
        'devices': report_devices,
        'offline_faults': offline_faults,
    }
    return data, start_date, end_date


def operator_paragraphs(value):
    """Return one justified paragraph or a bullet per non-empty input line."""
    lines = [line.strip() for line in (value or '').splitlines() if line.strip()]
    if not lines:
        return [Paragraph('None reported.', BODY)]
    if len(lines) == 1:
        return [Paragraph(escape(lines[0]), BODY)]
    return [
        Paragraph(escape(line), BULLET, bulletText='\u2022')
        for line in lines
    ]


def _na(value, unit=''):
    return 'N/A' if value is None else f'{value}{unit}'


def _table(rows, widths, header=True):
    data = []
    for row_index, row in enumerate(rows):
        style = CELL_HEADER if header and row_index == 0 else CELL
        data.append([Paragraph(escape(str(value)), style) for value in row])
    table = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    table.setStyle(TableStyle([
        ('LINEABOVE', (0, 0), (-1, 0), 1.0, INK),
        ('LINEBELOW', (0, 0), (-1, 0), 0.6, INK),
        ('LINEBELOW', (0, -1), (-1, -1), 1.0, INK),
        ('LINEBELOW', (0, 1), (-1, -2), 0.25, colors.HexColor('#bbbbbb')),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    return table


def _bar_chart(labels, values, color, width=15.5 * cm, height=6.2 * cm):
    drawing = Drawing(width, height)
    chart = VerticalBarChart()
    chart.x, chart.y = 40, 28
    chart.width, chart.height = width - 55, height - 45
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.bars[0].fillColor = color
    chart.bars[0].strokeColor = None
    chart.categoryAxis.labels.fontName = chart.valueAxis.labels.fontName = 'Times-Roman'
    chart.categoryAxis.labels.fontSize = chart.valueAxis.labels.fontSize = 9
    chart.categoryAxis.labels.angle = 30 if len(labels) > 6 else 0
    chart.categoryAxis.labels.dy = -6 if len(labels) > 6 else 0
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max(values, default=0) or 1
    chart.valueAxis.visibleGrid = 1
    chart.valueAxis.gridStrokeColor = colors.HexColor('#dddddd')
    chart.barWidth = 12
    drawing.add(chart)
    return drawing


def _line_chart(labels, values, width=15.5 * cm, height=6.2 * cm):
    drawing = Drawing(width, height)
    chart = LinePlot()
    chart.x, chart.y = 48, 36
    chart.width, chart.height = width - 63, height - 52
    chart.data = [[(index, value) for index, value in enumerate(values)]]
    chart.joinedLines = 1
    chart.lines[0].strokeColor = GREEN
    chart.lines[0].strokeWidth = 2
    chart.lines[0].fillColor = colors.HexColor('#dcebe6')
    chart.lines[0].inFill = 1
    chart.lines[0].symbol = makeMarker('FilledCircle')
    chart.lines[0].symbol.size = 4

    chart.xValueAxis.valueMin = 0
    chart.xValueAxis.valueMax = max(1, len(labels) - 1)
    tick_step = max(1, (len(labels) - 1 + 5) // 6)
    tick_indexes = list(range(0, len(labels), tick_step))
    if labels and tick_indexes[-1] != len(labels) - 1:
        tick_indexes.append(len(labels) - 1)
    chart.xValueAxis.valueSteps = tick_indexes or [0]
    chart.xValueAxis.labelTextFormat = lambda value: labels[int(round(value))]
    chart.xValueAxis.labels.fontName = 'Times-Roman'
    chart.xValueAxis.labels.fontSize = 8
    chart.xValueAxis.labels.dy = -5
    chart.xValueAxis.visibleGrid = 1
    chart.xValueAxis.gridStrokeColor = colors.HexColor('#e5e9e7')

    chart.yValueAxis.valueMin = 0
    chart.yValueAxis.valueMax = max(values, default=0) or 1
    chart.yValueAxis.labels.fontName = 'Times-Roman'
    chart.yValueAxis.labels.fontSize = 9
    chart.yValueAxis.visibleGrid = 1
    chart.yValueAxis.gridStrokeColor = colors.HexColor('#dddddd')
    drawing.add(chart)
    return drawing


def _captioned_table(table, caption):
    return KeepTogether([table, Paragraph(escape(caption), CAPTION)])


def _captioned_figure(drawing, caption):
    return KeepTogether([drawing, Paragraph(escape(caption), CAPTION)])


class _NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._page_states = []

    def showPage(self):
        self._page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        page_count = len(self._page_states)
        for state in self._page_states:
            self.__dict__.update(state)
            self._draw_footer(page_count)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count):
        page_width, _ = A4
        self.setFont('Times-Roman', 10)
        self.setStrokeColor(RULE)
        self.line(2.5 * cm, 1.9 * cm, page_width - 2.5 * cm, 1.9 * cm)
        self.drawString(
            2.5 * cm, 1.4 * cm,
            'FaultWatch Distribution Monitoring | Confidential',
        )
        self.drawRightString(
            page_width - 2.5 * cm, 1.4 * cm,
            f'Page {self._pageNumber} of {page_count}',
        )


def build_report(path, data, notes):
    """Render the ReportLab flowables using the supplied sample's layout."""
    document = BaseDocTemplate(
        path,
        pagesize=A4,
        leftMargin=2.5 * cm,
        rightMargin=2.5 * cm,
        topMargin=2.5 * cm,
        bottomMargin=2.5 * cm,
        title='FaultWatch Fault and Performance Report',
        author=notes['operator'],
    )
    frame = Frame(
        document.leftMargin, document.bottomMargin, document.width, document.height,
        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='report',
    )
    document.addPageTemplates([PageTemplate(id='report', frames=[frame])])
    story = [
        Spacer(1, 14),
        Paragraph('FaultWatch', SUBTITLE),
        Paragraph('Electrical Fault and Performance Report', TITLE),
        Paragraph(escape(data['scope']), SUBTITLE),
        Spacer(1, 10),
        _captioned_table(
            _table([
                ['Prepared by', notes['operator']],
                ['Worker ID', notes['worker_id']],
                ['Generated', data['generated']],
                ['Period', data['period']],
            ], [4 * cm, document.width - 4 * cm], header=False),
            'Table 1. Report details.',
        ),
        Paragraph('1. Executive Summary', HEADING),
    ]
    load_summary = (
        f"Average system load was {_na(data['avg_load'], '%')} with a peak of "
        f"{_na(data['peak_load'], '%')}, and total energy consumption was "
        f"{_na(data['energy'], ' kWh')}."
    )
    summary = (
        f"This report covers {escape(data['period'])}. The system recorded "
        f"{data['readings']:,} telemetry reading(s) across {len(data['devices'])} "
        f"monitored device(s) and detected {data['faults']:,} grouped fault "
        f"incident(s). Repeated incidents from the same distributor within two "
        f"minutes are counted as one incident. {escape(load_summary)}"
    )
    if data['offline_faults']:
        summary += ' Active faults on devices without a packet in more than 60 seconds are unverified: '
        summary += escape('; '.join(data['offline_faults'])) + '.'
    story.append(Paragraph(summary, BODY))

    story.extend([
        Paragraph('2. Fault Statistics', HEADING),
        Paragraph(
            'Table 2 lists the detected faults by severity. Figure 1 shows the '
            'daily count of fault-flagged readings, and Figure 2 presents the '
            'grouped incident severity distribution.',
            BODY,
        ),
    ])
    severity = data['severity']
    total_severity = sum(severity.values())
    severity_rows = [['Severity', 'Count', 'Share']]
    for label, count in severity.items():
        share = count / total_severity if total_severity else 0
        severity_rows.append([label, f'{count:,}', f'{share:.1%}'])
    story.append(_captioned_table(
        _table(severity_rows, [document.width * 0.5, document.width * 0.25, document.width * 0.25]),
        'Table 2. Faults by severity.',
    ))
    daily_labels, daily_values = zip(*data['daily']) if data['daily'] else ([], [])
    story.append(_captioned_figure(
        _line_chart(list(daily_labels), list(daily_values)),
        'Figure 1. Daily count of fault-flagged readings.',
    ))
    story.append(_captioned_figure(
        _bar_chart(list(severity), list(severity.values()), colors.HexColor('#b3302c'), height=5.2 * cm),
        'Figure 2. Grouped faults by severity.',
    ))

    for heading, key in (
        ('3. Root Cause Analysis', 'causes'),
        ('4. Corrections Made', 'corrections'),
        ('5. Limitations', 'limitations'),
        ('6. Recommendations', 'recommendations'),
    ):
        story.append(Paragraph(heading, HEADING))
        story.extend(operator_paragraphs(notes[key]))

    story.extend([
        Paragraph('7. System Performance Summary', HEADING),
        _captioned_table(
            _table([
                ['Measure', 'Value'],
                ['Average load', _na(data['avg_load'], ' %')],
                ['Peak load', _na(data['peak_load'], ' %')],
                ['Total energy', _na(data['energy'], ' kWh')],
                ['Average frequency', _na(data['freq'], ' Hz')],
                ['Frequency range', _na(data['freq_range'])],
            ], [document.width * 0.6, document.width * 0.4]),
            'Table 3. System performance for the period.',
        ),
        Paragraph('8. Device Statistics', HEADING),
    ])
    device_rows = [[
        'Device', 'Distributor', 'Readings', 'Faults', 'Energy (kWh)', 'Est. uptime',
    ]]
    device_rows.extend(data['devices'] or [[
        'N/A', 'N/A', '0', '0', 'N/A', 'N/A',
    ]])
    story.append(_captioned_table(
        _table(
            device_rows,
            [
                document.width * 0.22, document.width * 0.22,
                document.width * 0.14, document.width * 0.12,
                document.width * 0.16, document.width * 0.14,
            ],
        ),
        'Table 4. Readings, faults and uptime by device.',
    ))
    story.append(KeepTogether([
        Paragraph('9. Sign-off', HEADING),
        Paragraph(
            f"Report prepared and signed by {escape(notes['operator'])} "
            f"(Worker ID {escape(notes['worker_id'])}).",
            BODY,
        ),
        Spacer(1, 8),
        Paragraph(
            f'<font name="Times-Italic" size="16">{escape(notes["signature"])}</font>',
            ParagraphStyle('Signature', parent=BODY, alignment=0),
        ),
        Table([['']], colWidths=[7 * cm], style=[
            ('LINEABOVE', (0, 0), (-1, 0), 0.6, INK),
        ]),
        Paragraph('Typed signature', ParagraphStyle('SignatureLabel', parent=BODY, fontSize=10, leading=15)),
    ]))
    document.build(story, canvasmaker=_NumberedCanvas)
