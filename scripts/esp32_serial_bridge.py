#!/usr/bin/env python3
"""Forward newline-delimited ESP32 measurements from USB serial to FaultWatch.

The ESP32 should print one JSON object per line at 115200 baud.  The three
phase keys use the API's names; single-phase ``voltage`` and ``current`` are
also accepted and copied to all phases.

Example ESP32 output::

    {"voltage": 229.8, "current": 4.2, "frequency": 50.0,
     "power_factor": 0.96, "active_power": 925, "system_load": 18.5,
     "fault_status": false}

Run this while Django is running::

    .\\.venv\\Scripts\\python.exe scripts\\esp32_serial_bridge.py
"""
import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import serial
from serial.tools import list_ports


DEFAULT_URL = 'http://127.0.0.1:8000/api/readings/'


def find_esp32_port():
    """Return the first likely USB serial device, if one is available."""
    ports = list(list_ports.comports())
    preferred = ('esp32', 'cp210', 'ch340', 'ch341', 'ch343', 'usb serial', 'usb-enhanced')
    for port in ports:
        label = f'{port.description} {port.manufacturer or ""}'.lower()
        if any(name in label for name in preferred):
            return port.device
    return ports[0].device if len(ports) == 1 else None


def as_number(data, key, default=0.0):
    value = data.get(key, default)
    return float(value) if value not in (None, '') else default


def as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def parse_reading(line):
    """Validate an ESP32 JSON line and translate it to the API payload."""
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError('JSON line must be an object')

    voltage = as_number(data, 'voltage', 0.0)
    current = as_number(data, 'current', 0.0)
    fault_status = as_bool(data.get('fault_status', False))
    payload = {
        'phase_r_voltage': as_number(data, 'phase_r_voltage', voltage),
        'phase_y_voltage': as_number(data, 'phase_y_voltage', voltage),
        'phase_b_voltage': as_number(data, 'phase_b_voltage', voltage),
        'phase_r_current': as_number(data, 'phase_r_current', current),
        'phase_y_current': as_number(data, 'phase_y_current', current),
        'phase_b_current': as_number(data, 'phase_b_current', current),
        'frequency': as_number(data, 'frequency', 50.0),
        'power_factor': as_number(data, 'power_factor', 1.0),
        'active_power': as_number(data, 'active_power', 0.0),
        'system_load': as_number(data, 'system_load', 0.0),
        'fault_status': fault_status,
        'fault_type': str(data.get('fault_type', '')) if fault_status else '',
        'fault_distance': data.get('fault_distance') if fault_status else None,
        'fault_location': str(data.get('fault_location', '')) if fault_status else '',
    }
    return payload


def post_reading(url, identifier, payload):
    body = dict(payload, device_identifier=identifier,
                timestamp=datetime.now(timezone.utc).isoformat())
    request = urllib.request.Request(
        url, data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', help='COM port (auto-detected when omitted)')
    parser.add_argument('--baud', type=int, default=115200)
    parser.add_argument('--device-identifier', default='esp32-01')
    parser.add_argument('--url', default=DEFAULT_URL)
    parser.add_argument('--reconnect-delay', type=float, default=3)
    args = parser.parse_args()

    port = args.port or find_esp32_port()
    if not port:
        raise SystemExit('No ESP32 serial port detected. Specify it with --port COMx.')

    print(f'ESP32 bridge: {port} @ {args.baud} -> {args.url} ({args.device_identifier})')
    while True:
        try:
            with serial.Serial(port, args.baud, timeout=1) as device:
                print(f'Connected to {port}; waiting for JSON lines.')
                device.reset_input_buffer()
                while True:
                    raw = device.readline()
                    if not raw:
                        continue
                    line = raw.decode('utf-8', errors='replace').strip()
                    if not line or line.startswith('#'):
                        continue
                    try:
                        payload = parse_reading(line)
                        status = post_reading(args.url, args.device_identifier, payload)
                        print(f'OK HTTP {status}: {payload["phase_r_voltage"]:.1f} V, '
                              f'{payload["phase_r_current"]:.2f} A')
                    except (ValueError, TypeError, json.JSONDecodeError) as error:
                        print(f'Skipped invalid reading: {error} | {line[:160]}')
                    except (urllib.error.URLError, urllib.error.HTTPError) as error:
                        print(f'Could not send reading: {error}')
        except serial.SerialException as error:
            print(f'Serial connection error: {error}')
        except KeyboardInterrupt:
            print('\nBridge stopped.')
            return
        print(f'Retrying in {args.reconnect_delay:g} seconds...')
        time.sleep(args.reconnect_delay)


if __name__ == '__main__':
    main()
