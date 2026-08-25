import json, urllib.request

# Default to Daphne ASGI server for live websocket updates.
url = 'http://127.0.0.1:8001/api/readings/'

payload = {
    'device_identifier': 'esp32-02',
    'phase_r_voltage': 220.1,
    'phase_y_voltage': 221.2,
    'phase_b_voltage': 219.9,
    'phase_r_current': 11.0,
    'phase_y_current': 10.5,
    'phase_b_current': 10.8,
    'frequency': 50.0,
    'power_factor': 0.97,
    'active_power': 24.0,
    'system_load': 48.2,
    'fault_status': True,
    'fault_type': 'Line fault Y',
    'fault_distance': 1.8,
    'fault_location': 'Pole 7',
    'timestamp': '2026-08-05T19:30:00Z',
}
req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers={'Content-Type':'application/json'})
with urllib.request.urlopen(req, timeout=10) as resp:
    print('HTTP POST status', resp.status)
    print(resp.read().decode('utf-8'))
