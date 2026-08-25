"""Verify the dashboard layout after the KPI-grid consolidation.

The overview page no longer shows the standalone KPI grid (System Health ->
System Frequency). Instead:
  * The hero banner (System Status) holds Feeders / Devices / Active faults /
    Faults today / Last update stats inline.
  * The Load & Energy Trend and Fault Statistics boxes sit side by side in a
    single row (equal widths).

Runs through Django's test client so no live server is required.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'faultwatch.settings')
import django
django.setup()

from django.test import Client

c = Client()
resp = c.get('/', HTTP_HOST='127.0.0.1:8000')
html = resp.content.decode('utf-8')

checks = {
    'HTTP 200': resp.status_code == 200,
    'System Status hero banner present': 'hero-banner' in html,
    'Active faults stat in hero': 'data-kpi="active_faults"' in html,
    'Faults today stat in hero': 'data-kpi="faults_today"' in html,
    'Devices stat in hero': 'data-kpi="online_devices"' in html,
    'Feeders stat in hero': 'data-kpi="active_feeders"' in html,
    'Load & Energy Trend box present': 'load-trend-chart' in html,
    'Fault Statistics box present': 'fault-donut-chart' in html,
}

# The old KPI grid should be gone entirely.
for removed in ['data-kpi-grid', 'data-kpi="total_energy_kwh"',
                'data-kpi="avg_load"', 'data-kpi="peak_load"',
                'data-kpi="frequency"', 'kpi-card']:
    checks[f'removed: {removed}'] = removed not in html

print(f'HTTP status: {resp.status_code}')
ok = True
for name, passed in checks.items():
    print(('PASS' if passed else 'FAIL') + ': ' + name)
    ok = ok and passed

print('ALL CHECKS PASSED' if ok else 'SOME CHECKS FAILED')
