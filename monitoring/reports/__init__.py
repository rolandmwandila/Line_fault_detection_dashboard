"""PDF/CSV report rendering, decoupled from Django views and models.

Every function here takes plain dicts/lists rather than querysets or model
instances, so this module can be exercised directly (see the __main__ block)
without a Django environment — useful in CI, and how it was verified while
building this without a live server available. The package also contains the
database-backed Fault History PDF report builder.
"""
import csv
import io
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.graphics.shapes import Drawing
from reportlab.graphics.charts.piecharts import Pie
from reportlab.graphics.charts.barcharts import VerticalBarChart

BRAND_GREEN = colors.HexColor('#0d3b2c')
BRAND_GREEN_DARK = colors.HexColor('#08251b')
BRAND_GOLD = colors.HexColor('#f5b400')
BRAND_MUTED = colors.HexColor('#6b7c74')
BRAND_LINE = colors.HexColor('#e3e9e6')
SEVERITY_COLORS = {
    'critical': colors.HexColor('#e8503f'),
    'major': colors.HexColor('#f5b400'),
    'minor': colors.HexColor('#16a34a'),
}


class NumberedCanvas(pdfcanvas.Canvas):
    """Adds a 'Page X of Y' + confidentiality footer to every page.

    Standard two-pass reportlab technique: buffer each page's state, then
    once the total page count is known, stamp the footer on every one.
    """

    def __init__(self, *args, **kwargs):
        pdfcanvas.Canvas.__init__(self, *args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(num_pages)
            pdfcanvas.Canvas.showPage(self)
        pdfcanvas.Canvas.save(self)

    def _draw_footer(self, page_count):
        if self._pageNumber == 1:
            return  # cover page has no footer
        width, _ = letter
        self.setStrokeColor(BRAND_LINE)
        self.setLineWidth(0.5)
        self.line(20 * mm, 18 * mm, width - 20 * mm, 18 * mm)
        self.setFont('Helvetica', 8)
        self.setFillColor(BRAND_MUTED)
        self.drawString(20 * mm, 12 * mm, 'FaultWatch Distribution Monitoring - Confidential')
        self.drawRightString(width - 20 * mm, 12 * mm, f'Page {self._pageNumber} of {page_count}')


def _styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle('ReportTitle', parent=styles['Title'], fontSize=26, textColor=colors.white, spaceAfter=6))
    styles.add(ParagraphStyle('CoverSub', parent=styles['Normal'], fontSize=12, textColor=colors.white, spaceAfter=4))
    styles.add(ParagraphStyle('SectionHeading', parent=styles['Heading1'], fontSize=15, textColor=BRAND_GREEN_DARK, spaceBefore=4, spaceAfter=10))
    styles.add(ParagraphStyle('SubHeading', parent=styles['Heading2'], fontSize=11.5, textColor=BRAND_GREEN, spaceBefore=10, spaceAfter=6))
    styles.add(ParagraphStyle('BodyText2', parent=styles['Normal'], fontSize=9.5, leading=14, textColor=colors.HexColor('#22302a')))
    styles.add(ParagraphStyle('Recommendation', parent=styles['Normal'], fontSize=9.5, leading=14, leftIndent=12, spaceAfter=6))
    styles.add(ParagraphStyle('OperatorBullet', parent=styles['Normal'], fontSize=9.5, leading=14, leftIndent=16, firstLineIndent=0, bulletIndent=3, spaceAfter=4, textColor=colors.HexColor('#22302a')))
    return styles


def _append_bullets(story, items, style):
    for item in items:
        story.append(Paragraph(escape(str(item)), style, bulletText='-'))


def _operator_items(value):
    items = []
    for line in value.splitlines():
        item = line.strip()
        if item.startswith(('- ', '* ', '• ')):
            item = item[2:].strip()
        elif len(item) > 2 and item[0].isdigit() and item[1:3] in ('. ', ') '):
            item = item[3:].strip()
        if item:
            items.append(item)
    return items


def _cover_page(story, doc):
    """Reserve a full first page; its artwork is drawn on the canvas."""
    # Frames reserve a small internal padding, so leave it clear of the edge.
    story.append(Spacer(1, doc.height - 12 * mm))
    story.append(PageBreak())


def _cover_background(cnv, doc, context):
    if cnv.getPageNumber() != 1:
        return
    width, height = letter
    cover_green = colors.HexColor('#003b1d')
    cover_gold = colors.HexColor('#866900')
    logo_gray = colors.HexColor('#404040')
    cnv.setFillColor(cover_green)
    cnv.rect(0, 0, width, height, fill=1, stroke=0)
    cnv.setFillColor(cover_gold)
    cnv.rect(0, height - 15 * mm, width, 15 * mm, fill=1, stroke=0)
    cnv.rect(0, 0, width, 15 * mm, fill=1, stroke=0)

    logo_w, logo_h = 150 * mm, 28 * mm
    logo_x, logo_y = (width - logo_w) / 2, 198 * mm
    cnv.setFillColor(logo_gray)
    cnv.setStrokeColor(colors.black)
    cnv.setLineWidth(1.5)
    cnv.roundRect(logo_x, logo_y, logo_w, logo_h, 6 * mm, fill=1, stroke=1)
    cnv.setFont('Helvetica-Bold', 28)
    cnv.setFillColor(colors.white)
    cnv.drawCentredString(width / 2 - 18 * mm, logo_y + 9.5 * mm, 'FAULT')
    cnv.setFillColor(BRAND_GOLD)
    cnv.drawCentredString(width / 2 + 42 * mm, logo_y + 9.5 * mm, 'WATCH')

    # Decorative lightning bolt behind the cover text.
    bolt_x = width / 2
    bolt = [(bolt_x - 11 * mm, 196 * mm), (bolt_x - 29 * mm, 137 * mm),
            (bolt_x - 10 * mm, 137 * mm), (bolt_x - 22 * mm, 99 * mm),
            (bolt_x + 21 * mm, 35 * mm), (bolt_x + 5 * mm, 99 * mm),
            (bolt_x + 14 * mm, 123 * mm), (bolt_x - 6 * mm, 157 * mm)]
    path = cnv.beginPath()
    path.moveTo(*bolt[0])
    for point in bolt[1:]:
        path.lineTo(*point)
    path.close()
    cnv.setFillColor(cover_gold)
    cnv.setStrokeColor(colors.black)
    cnv.setLineWidth(1.3)
    cnv.drawPath(path, fill=1, stroke=1)

    cnv.setFillColor(colors.white)
    cnv.setFont('Helvetica-Bold', 22)
    cnv.drawCentredString(width / 2, 177 * mm, 'Electrical Fault & Performance Report')
    cnv.setFont('Helvetica-Bold', 16)
    cnv.drawString(35 * mm, 143 * mm, context.get('period_label', 'Daily Report'))
    cnv.drawString(35 * mm, 128 * mm, f"Generated: {context['generated_at']}")
    cnv.setFont('Helvetica-Bold', 15)
    cnv.drawCentredString(width / 2, 88 * mm, 'Prepared by')
    operator_details = context.get('operator_details') or {}
    cnv.setFont('Helvetica-Bold', 14)
    cnv.drawCentredString(
        width / 2,
        74 * mm,
        operator_details.get('operator_name') or 'the FaultWatch Distribution Monitoring Team',
    )
    if operator_details.get('worker_id'):
        cnv.setFont('Helvetica', 10)
        cnv.drawCentredString(width / 2, 65 * mm, f"Worker ID: {operator_details['worker_id']}")
    if operator_details.get('signature'):
        cnv.setFont('Helvetica-Oblique', 11)
        cnv.drawCentredString(width / 2, 55 * mm, f"Signature: {operator_details['signature']}")


def _kv_table(rows, col_widths=(60 * mm, 60 * mm)):
    table = Table(rows, colWidths=list(col_widths))
    table.setStyle(TableStyle([
        ('FONTSIZE', (0, 0), (-1, -1), 9.5),
        ('TEXTCOLOR', (0, 0), (0, -1), BRAND_MUTED),
        ('FONTNAME', (1, 0), (1, -1), 'Helvetica-Bold'),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('LINEBELOW', (0, 0), (-1, -1), 0.5, BRAND_LINE),
    ]))
    return table


def _severity_pie(faults_by_severity):
    values = [row['count'] for row in faults_by_severity]
    if sum(values) == 0:
        return None
    drawing = Drawing(260, 170)
    pie = Pie()
    pie.x, pie.y = 60, 10
    pie.width, pie.height = 150, 150
    pie.data = values
    pie.labels = [f"{row['label']} ({row['count']})" for row in faults_by_severity]
    pie.slices.strokeWidth = 0.75
    pie.slices.strokeColor = colors.white
    for i, row in enumerate(faults_by_severity):
        pie.slices[i].fillColor = SEVERITY_COLORS.get(row['severity'], colors.grey)
    drawing.add(pie)
    return drawing


def _trend_bar(daily_trend):
    if not daily_trend:
        return None
    values = [row['count'] for row in daily_trend]
    labels = [row['period'][5:] for row in daily_trend]  # MM-DD
    drawing = Drawing(430, 190)
    chart = VerticalBarChart()
    chart.x, chart.y = 40, 40
    chart.width, chart.height = 370, 130
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.angle = 30
    chart.categoryAxis.labels.dy = -10
    chart.categoryAxis.labels.fontSize = 7
    chart.valueAxis.valueMin = 0
    chart.valueAxis.labels.fontSize = 7
    chart.bars[0].fillColor = BRAND_GREEN
    chart.barWidth = 8
    drawing.add(chart)
    return drawing


def render_fault_report_pdf(context):
    """Build the full PDF report. Returns raw PDF bytes.

    `context` shape:
      title, period_label, generated_at (str), summary (report_summary()
      dict), recommendations (list[str]), report_type (str)
    """
    styles = _styles()
    buffer = io.BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=letter, topMargin=22 * mm, bottomMargin=22 * mm,
                           leftMargin=20 * mm, rightMargin=20 * mm)
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id='normal')
    doc.addPageTemplates([PageTemplate(
        id='main', frames=[frame], onPage=lambda cnv, page_doc: _cover_background(cnv, page_doc, context)
    )])

    summary = context['summary']
    story = []
    _cover_page(story, doc)

    # Executive summary
    story.append(Paragraph('Executive Summary', styles['SectionHeading']))
    story.append(Paragraph(
        f"This report covers the period {context.get('period_range', context['period_label'])}. "
        "During this period the system recorded "
        f"{summary['total_readings']} telemetry readings across {len(summary['device_stats'])} monitored "
        f"device(s), with {summary['total_faults']} fault event(s) detected. Average system load was "
        f"{summary['avg_load']}% with a peak of {summary['peak_load']}%, and total energy consumption across "
        f"all feeders was {summary['total_energy_kwh']} kWh.",
        styles['BodyText2'],
    ))
    story.append(Spacer(1, 6 * mm))

    # Fault statistics
    story.append(Paragraph('Fault Statistics', styles['SectionHeading']))
    sev_rows = [['Severity', 'Count']] + [[row['label'], str(row['count'])] for row in summary['faults_by_severity']]
    sev_table = Table(sev_rows, colWidths=[40 * mm, 30 * mm])
    sev_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), BRAND_GREEN),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('GRID', (0, 0), (-1, -1), 0.5, BRAND_LINE),
        ('ALIGN', (1, 0), (1, -1), 'CENTER'),
    ]))
    pie = _severity_pie(summary['faults_by_severity'])
    if pie:
        combo = Table([[sev_table, pie]], colWidths=[80 * mm, 90 * mm])
        combo.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
        story.append(combo)
    else:
        story.append(sev_table)
        story.append(Paragraph('No faults were recorded in this period.', styles['BodyText2']))
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph('Faults Over Time', styles['SubHeading']))
    trend = _trend_bar(summary['daily_trend'])
    if trend:
        story.append(trend)
    else:
        story.append(Paragraph('No fault activity to chart for this period.', styles['BodyText2']))
    story.append(Spacer(1, 4 * mm))

    # Root cause analysis
    story.append(Paragraph('Root Cause Analysis', styles['SectionHeading']))
    if summary['top_causes']:
        cause_rows = [['Cause', 'Occurrences']] + [[row['cause'], str(row['count'])] for row in summary['top_causes']]
        cause_table = Table(cause_rows, colWidths=[110 * mm, 30 * mm])
        cause_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), BRAND_GREEN),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('GRID', (0, 0), (-1, -1), 0.5, BRAND_LINE),
            ('ALIGN', (1, 0), (1, -1), 'CENTER'),
        ]))
        story.append(cause_table)
    elif not (context.get('operator_details') or {}).get('fault_causes'):
        story.append(Paragraph('No fault causes recorded in this period.', styles['BodyText2']))
    operator_details = context.get('operator_details') or {}
    if operator_details.get('fault_causes'):
        story.append(Paragraph('Operator-reported causes', styles['SubHeading']))
        _append_bullets(story, _operator_items(operator_details['fault_causes']), styles['OperatorBullet'])
    story.append(Spacer(1, 6 * mm))

    if operator_details:
        story.append(Paragraph('Corrections Made', styles['SectionHeading']))
        correction_items = _operator_items(operator_details.get('corrections_made', ''))
        if correction_items:
            _append_bullets(story, correction_items, styles['OperatorBullet'])
        else:
            story.append(Paragraph('No corrections were recorded by the operator.', styles['BodyText2']))
        story.append(Spacer(1, 4 * mm))

        story.append(Paragraph('Limitations', styles['SectionHeading']))
        limitation_items = _operator_items(operator_details.get('limitations', ''))
        if limitation_items:
            _append_bullets(story, limitation_items, styles['OperatorBullet'])
        else:
            story.append(Paragraph('No limitations were recorded by the operator.', styles['BodyText2']))
        story.append(Spacer(1, 4 * mm))

    # Recommendations
    story.append(Paragraph('Recommendations', styles['SectionHeading']))
    _append_bullets(story, context['recommendations'], styles['OperatorBullet'])
    if operator_details.get('operator_recommendations'):
        story.append(Paragraph('Operator recommendations', styles['SubHeading']))
        _append_bullets(
            story,
            _operator_items(operator_details['operator_recommendations']),
            styles['OperatorBullet'],
        )
    story.append(Spacer(1, 6 * mm))

    # System performance summary
    story.append(Paragraph('System Performance Summary', styles['SectionHeading']))
    perf_rows = [
        ['Average Load', f"{summary['avg_load']}%"],
        ['Peak Load', f"{summary['peak_load']}%"],
        ['Total Energy Consumption', f"{summary['total_energy_kwh']} kWh"],
        ['Average Frequency', f"{summary['freq_avg']} Hz"],
        ['Frequency Range', f"{summary['freq_min']} - {summary['freq_max']} Hz" if summary['freq_min'] is not None else 'N/A'],
    ]
    story.append(_kv_table(perf_rows))
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph('Device Statistics', styles['SubHeading']))
    if summary['device_stats']:
        dev_rows = [['Device', 'Feeder', 'Readings', 'Faults', 'Energy (kWh)', 'Est. Uptime']]
        for row in summary['device_stats']:
            dev_rows.append([
                row['name'], row['feeder_code'] or '-', str(row['reading_count']), str(row['fault_count']),
                str(row['energy_kwh']), f"{row['uptime_pct']}%" if row['uptime_pct'] is not None else 'N/A',
            ])
        dev_table = Table(dev_rows, colWidths=[38 * mm, 22 * mm, 22 * mm, 20 * mm, 28 * mm, 24 * mm])
        dev_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), BRAND_GREEN),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('GRID', (0, 0), (-1, -1), 0.5, BRAND_LINE),
            ('ALIGN', (2, 0), (-1, -1), 'CENTER'),
        ]))
        story.append(dev_table)

    doc.build(story, canvasmaker=NumberedCanvas)
    return buffer.getvalue()


def render_report_csv(context):
    """Combined multi-section CSV: Summary, Fault History, Raw Measurements,
    Device Statistics — one file, one download, per the spec.
    """
    output = io.StringIO()
    writer = csv.writer(output)
    summary = context['summary']

    writer.writerow(['FaultWatch Report'])
    writer.writerow(['Period', context['period_label']])
    writer.writerow(['Generated', context['generated_at']])
    writer.writerow([])

    writer.writerow(['-- Summary --'])
    writer.writerow(['Total Readings', summary['total_readings']])
    writer.writerow(['Total Faults', summary['total_faults']])
    for row in summary['faults_by_severity']:
        writer.writerow([f"Faults ({row['label']})", row['count']])
    writer.writerow(['Average Load (%)', summary['avg_load']])
    writer.writerow(['Peak Load (%)', summary['peak_load']])
    writer.writerow(['Total Energy (kWh)', summary['total_energy_kwh']])
    writer.writerow(['Average Frequency (Hz)', summary['freq_avg']])
    writer.writerow([])

    writer.writerow(['-- Fault History --'])
    writer.writerow(['Fault ID', 'Date', 'Time', 'Fault Type', 'Voltage (R/Y/B)', 'Current (R/Y/B)',
                      'Affected Feeder', 'Location', 'Duration (s)', 'Severity', 'Cause'])
    for row in context['fault_rows']:
        writer.writerow(row)
    writer.writerow([])

    writer.writerow(['-- Device Statistics --'])
    writer.writerow(['Device', 'Feeder', 'Readings', 'Faults', 'Energy (kWh)', 'Est. Uptime (%)'])
    for row in summary['device_stats']:
        writer.writerow([row['name'], row['feeder_code'], row['reading_count'], row['fault_count'],
                          row['energy_kwh'], row['uptime_pct']])
    writer.writerow([])

    writer.writerow(['-- Raw Measurements --'])
    writer.writerow(['Timestamp', 'Device', 'Voltage R', 'Voltage Y', 'Voltage B', 'Current R', 'Current Y',
                      'Current B', 'Frequency', 'Power Factor', 'Active Power (W)', 'System Load (%)',
                      'Energy (kWh)', 'Fault Status'])
    for row in context['raw_rows']:
        writer.writerow(row)

    return output.getvalue()


if __name__ == '__main__':
    # Standalone smoke test — run with: python3 monitoring/reports.py
    # Exercises the exact code path used by the Django view, with synthetic
    # data, so it can be verified without a running Django server.
    synthetic_summary = {
        'total_readings': 480,
        'total_faults': 6,
        'faults_by_severity': [
            {'severity': 'critical', 'label': 'Critical', 'count': 1},
            {'severity': 'major', 'label': 'Major', 'count': 2},
            {'severity': 'minor', 'label': 'Minor', 'count': 3},
        ],
        'top_causes': [
            {'cause': 'Insulation breakdown', 'count': 2},
            {'cause': 'Sustained overload', 'count': 2},
            {'cause': 'Transient disturbance', 'count': 2},
        ],
        'top_locations': [{'fault_location': 'Section A', 'count': 3}],
        'avg_load': 62.4,
        'peak_load': 88.1,
        'total_energy_kwh': 143.27,
        'freq_avg': 49.98,
        'freq_min': 49.6,
        'freq_max': 50.3,
        'daily_trend': [
            {'period': '2026-08-01', 'count': 1},
            {'period': '2026-08-02', 'count': 2},
            {'period': '2026-08-03', 'count': 0},
            {'period': '2026-08-04', 'count': 3},
        ],
        'device_stats': [
            {'identifier': 'esp32-01', 'name': 'Monitor Unit 1', 'feeder_code': 'FDR-01',
             'reading_count': 120, 'fault_count': 2, 'energy_kwh': 41.2, 'uptime_pct': 98.3},
            {'identifier': 'esp32-04', 'name': 'Monitor Unit 4', 'feeder_code': 'FDR-02',
             'reading_count': 0, 'fault_count': 0, 'energy_kwh': 0.0, 'uptime_pct': None},
        ],
    }
    test_context = {
        'title': 'Electrical Fault &amp; Performance Report',
        'period_label': 'Weekly Report: 01 Aug 2026 - 07 Aug 2026',
        'period_range': '01 Aug 2026 to 07 Aug 2026',
        'generated_at': datetime.now().strftime('%d %b %Y, %H:%M'),
        'summary': synthetic_summary,
        'recommendations': [
            '1 critical fault(s) were recorded in this period. Prioritize on-site inspection.',
            'Peak load reached 88.1% of capacity. Evaluate load rebalancing.',
        ],
        'fault_rows': [
            ['FLT-00042', '2026-08-03', '14:22:10', 'Line-to-ground', '231.0/229.4/230.1',
             '18.2/17.9/18.0', 'FDR-01', 'Section A', '95', 'Critical', 'Insulation breakdown'],
        ],
        'raw_rows': [
            ['2026-08-03T14:22:10+00:00', 'esp32-01', 231.0, 229.4, 230.1, 18.2, 17.9, 18.0, 49.9, 0.97, 22.1, 61.4, 0.011, False],
        ],
    }

    smoke_dir = Path('tmp/pdfs')
    smoke_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = smoke_dir / 'report_smoke_test.pdf'
    pdf_bytes = render_fault_report_pdf(test_context)
    with pdf_path.open('wb') as f:
        f.write(pdf_bytes)
    print(f'PDF generated: {len(pdf_bytes)} bytes')

    csv_text = render_report_csv(test_context)
    with (smoke_dir / 'report_smoke_test.csv').open('w', newline='') as f:
        f.write(csv_text)
    print(f'CSV generated: {len(csv_text)} chars')
