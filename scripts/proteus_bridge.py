#!/usr/bin/env python3
"""proteus_bridge.py — Feed a Proteus simulation (virtual COM port) into FaultWatch.

The Proteus simulation exposes a virtual COM port (default COM2) on which it
writes measurement lines. This bridge reads those lines, parses them, and
POSTs each reading to the FaultWatch ingestion endpoint so the dashboard can
display the simulated data live alongside the real ESP32 hardware.

Supported input formats (configurable via --format):
  * csv   : comma-separated values in a fixed field order (default)
  * json  : one JSON object per line

CSV field order (matching the SensorReading model):
    phase_r_voltage, phase_y_voltage, phase_b_voltage,
    phase_r_current, phase_y_current, phase_b_current,
    frequency, power_factor, active_power, system_load,
    fault_status, fault_type, fault_distance, fault_location

JSON keys (case-insensitive) mirror the API payload keys, e.g.:
    {"phase_r_voltage": 220.1, "system_load": 48.2, "fault_status": false, ...}

Every reading is tagged with --device-identifier (default "proteus-sim") so it
is stored as a distinct device and can be compared against the ESP32 hardware.

Usage examples:
    python scripts/proteus_bridge.py                      # CSV on COM2
    python scripts/proteus_bridge.py --format json        # JSON lines on COM2
    python scripts/proteus_bridge.py --port COM5          # different port
"""
import argparse
import json
import time
import urllib.request
from datetime import datetime, timezone

try:
    import serial
except ImportError:
    serial = None
    print("WARNING: pyserial not installed. Run: pip install pyserial")


DEFAULT_DEVICE_IDENTIFIER = 'proteus-sim'
DEFAULT_PORT = 'COM2'
DEFAULT_BAUD = 9600


def parse_csv(raw):
    """Turn a comma-separated line into an API payload dict."""
    parts = [p.strip() for p in raw.split(',')]
    if len(parts) < 10:
        raise ValueError(f'Expected at least 10 fields, got {len(parts)}: {raw!r}')

    def num(idx, default=0.0):
        try:
            return float(parts[idx])
        except (ValueError, IndexError):
            return default

    def flag(idx, default=False):
        try:
            return parts[idx].strip().lower() in ('1', 'true', 'yes', 'on')
        except IndexError:
            return default

    payload = {
        'phase_r_voltage': num(0),
        'phase_y_voltage': num(1),
        'phase_b_voltage': num(2),
        'phase_r_current': num(3),
        'phase_y_current': num(4),
        'phase_b_current': num(5),
        'frequency': num(6),
        'power_factor': num(7),
        'active_power': num(8),
        'system_load': num(9),
        'fault_status': flag(10),
        'fault_type': parts[11].strip() if len(parts) > 11 else '',
        'fault_distance': num(12, 0.0) if len(parts) > 12 else None,
        'fault_location': parts[13].strip() if len(parts) > 13 else '',
    }
    if not payload['fault_status']:
        payload['fault_type'] = ''
        payload['fault_distance'] = None
        payload['fault_location'] = ''
    return payload


def parse_json(raw):
    """Turn a JSON line into an API payload dict."""
    obj = json.loads(raw)
    fault_status = bool(obj.get('fault_status', False))
    payload = {
        'phase_r_voltage': float(obj['phase_r_voltage']),
        'phase_y_voltage': float(obj.get('phase_y_voltage', obj['phase_r_voltage'])),
        'phase_b_voltage': float(obj.get('phase_b_voltage', obj['phase_r_voltage'])),
        'phase_r_current': float(obj.get('phase_r_current', 0.0)),
        'phase_y_current': float(obj.get('phase_y_current', 0.0)),
        'phase_b_current': float(obj.get('phase_b_current', 0.0)),
        'frequency': float(obj.get('frequency', 50.0)),
        'power_factor': float(obj.get('power_factor', 1.0)),
        'active_power': float(obj.get('active_power', 0.0)),
        'system_load': float(obj.get('system_load', 0.0)),
        'fault_status': fault_status,
        'fault_type': obj.get('fault_type', ''),
        'fault_distance': obj.get('fault_distance'),
        'fault_location': obj.get('fault_location', ''),
    }
    if not fault_status:
        payload['fault_type'] = ''
        payload['fault_distance'] = None
        payload['fault_location'] = ''
    return payload


def post_reading(url, device_identifier, payload):
    """POST a single reading to FaultWatch and return the HTTP status."""
    body = dict(payload)
    body['device_identifier'] = device_identifier
    # The serializer requires a timestamp; stamp the reading with the current
    # UTC time if the incoming line didn't already provide one.
    body.setdefault('timestamp', datetime.now(timezone.utc).isoformat())
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=DEFAULT_PORT, help=f'Serial port (default {DEFAULT_PORT})')
    parser.add_argument('--baud', type=int, default=DEFAULT_BAUD, help=f'Baud rate (default {DEFAULT_BAUD})')
    parser.add_argument('--format', choices=['csv', 'json'], default='csv',
                        help='Input line format from the simulation (default csv)')
    parser.add_argument('--device-identifier', default=DEFAULT_DEVICE_IDENTIFIER,
                        help=f'Device identifier to tag readings with (default {DEFAULT_DEVICE_IDENTIFIER})')
    parser.add_argument('--url', default='http://127.0.0.1:8000/api/readings/',
                        help='FaultWatch ingestion endpoint URL')
    parser.add_argument('--reconnect-delay', type=float, default=3.0,
                        help='Seconds to wait before retrying a failed connection')
    args = parser.parse_args()

    if serial is None:
        print('Cannot start: pyserial is not installed.')
        raise SystemExit(1)

    parse_fn = parse_json if args.format == 'json' else parse_csv
    print(f'Proteus bridge → {args.port} @ {args.baud} baud [{args.format}] '
          f'→ {args.url} (device={args.device_identifier})')

    while True:
        try:
            with serial.Serial(args.port, args.baud, timeout=1) as ser:
                print(f'Connected to {args.port}')
                ser.reset_input_buffer()
                # Use readline() in a loop and ignore empty reads caused by
                # timeouts. Iterating `for raw in ser` can raise
                # StopIteration when a timeout returns empty data, which
                # causes the with-block to exit and the script to reconnect
                # frequently when the device is quiet. This loop keeps the
                # port open and keeps trying for new data until a real
                # SerialException occurs (port removed) or the user stops.
                while True:
                    raw = ser.readline()
                    # Empty read (timeout) — keep the connection open and
                    # continue waiting for data instead of reconnecting.
                    if not raw:
                        continue
                    line = raw.decode('utf-8', errors='ignore').strip()
                    if not line or line.startswith('#'):
                        continue
                    try:
                        payload = parse_fn(line)
                    except Exception as exc:
                        print(f'  [skip] parse error: {exc}')
                        continue
                    try:
                        status = post_reading(args.url, args.device_identifier, payload)
                        print(f'  [ok]   HTTP {status} load={payload["system_load"]}')
                    except Exception as exc:
                        print(f'  [err]  POST failed: {exc}')
        except (serial.SerialException) as exc:
            print(f'Serial error: {exc}')
        except KeyboardInterrupt:
            print('\nStopped by user.')
            break

        print(f'Reconnecting in {args.reconnect_delay}s...')
        time.sleep(args.reconnect_delay)


if __name__ == '__main__':
    main()
