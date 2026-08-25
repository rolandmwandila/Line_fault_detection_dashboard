import os, sys, json
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'faultwatch.settings')
import django
django.setup()
from django.test import Client
from datetime import datetime, timezone

c = Client()
headers = {'HTTP_HOST': '127.0.0.1:8000'}
now = datetime.now(timezone.utc).isoformat()
payload = {
    'device_identifier': 'esp32-01',
    'phase_r_voltage': 230.5,
    'phase_y_voltage': 229.8,
    'phase_b_voltage': 231.0,
    'phase_r_current': 10.2,
    'phase_y_current': 9.8,
    'phase_b_current': 10.0,
    'frequency': 49.98,
    'power_factor': 0.98,
    'active_power': 22.5,
    'system_load': 45.2,
    'fault_status': True,
    'fault_type': 'Line fault R',
    'fault_distance': 2.5,
    'fault_location': 'Pole 12',
    'timestamp': now,
}
resp = c.post('/api/readings/', data=json.dumps(payload), content_type='application/json', **headers)
print('POST /api/readings/ status:', resp.status_code)
try:
    print('Response:', resp.json())
except Exception:
    print('Response content:', resp.content[:500])

resp2 = c.get('/api/dashboard/', **headers)
print('GET /api/dashboard/ status:', resp2.status_code)
try:
    print('Dashboard JSON:', json.dumps(resp2.json(), indent=2))
except Exception:
    print('Dashboard content:', resp2.content[:500])
