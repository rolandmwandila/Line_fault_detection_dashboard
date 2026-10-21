#!/usr/bin/env python3
"""Forward FaultWatch MQTT telemetry to the existing Django REST API.

Architecture:
    ESP32-S3 -> MQTT broker -> this bridge -> /api/readings/ -> Django/dashboard

Run from the FaultWatch project directory while Django is running:
    .\\.venv\\Scripts\\python.exe scripts\\mqtt_to_http.py

Defaults:
    broker: 127.0.0.1:1883
    topic:  faultwatch/+/telemetry
    API:    http://127.0.0.1:8000/api/readings/
"""

import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import paho.mqtt.client as mqtt


def as_number(data, key, default=0.0):
    value = data.get(key, default)
    return float(value) if value not in (None, '') else default


def as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def normalize_payload(data):
    if not isinstance(data, dict):
        raise ValueError('MQTT payload must be a JSON object')

    identifier = str(data.get('device_identifier') or 'esp32-01')
    fault_status = as_bool(data.get('fault_status', False))

    payload = {
        'device_identifier': identifier,
        'phase_r_voltage': as_number(data, 'phase_r_voltage'),
        'phase_y_voltage': as_number(data, 'phase_y_voltage'),
        'phase_b_voltage': as_number(data, 'phase_b_voltage'),
        'phase_r_current': as_number(data, 'phase_r_current'),
        'phase_y_current': as_number(data, 'phase_y_current'),
        'phase_b_current': as_number(data, 'phase_b_current'),
        'frequency': as_number(data, 'frequency', 50.0),
        'power_factor': as_number(data, 'power_factor', 1.0),
        'active_power': as_number(data, 'active_power'),
        'system_load': as_number(data, 'system_load'),
        'fault_status': fault_status,
        'fault_type': str(data.get('fault_type', '')) if fault_status else '',
        'fault_distance': data.get('fault_distance') if fault_status else None,
        'fault_location': str(data.get('fault_location', '')) if fault_status else '',
        'timestamp': data.get('timestamp') or datetime.now(timezone.utc).isoformat(),
    }
    return payload


def post_reading(url, payload):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode('utf-8', errors='replace')
        return response.status, body


def post_acknowledgement(url, payload):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST',
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, response.read().decode('utf-8', errors='replace')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--broker', default='127.0.0.1', help='MQTT broker IP/hostname')
    parser.add_argument('--port', type=int, default=1883, help='MQTT broker port')
    parser.add_argument('--topic', default='faultwatch/+/telemetry', help='MQTT topic/filter')
    parser.add_argument('--api-url', default='http://127.0.0.1:8000/api/readings/', help='Django telemetry endpoint')
    parser.add_argument('--ack-api-url', default='http://127.0.0.1:8000/api/relay-reset-acknowledgements/', help='Django command acknowledgement endpoint')
    parser.add_argument('--client-id', default='faultwatch-dashboard-bridge', help='MQTT client ID')
    parser.add_argument('--reconnect-delay', type=float, default=3.0)
    args = parser.parse_args()

    print('========================================')
    print('FAULTWATCH MQTT -> HTTP BRIDGE')
    print('========================================')
    print(f'Broker : {args.broker}:{args.port}')
    print(f'Topic  : {args.topic}')
    print(f'API    : {args.api_url}')
    print()

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=args.client_id,
        clean_session=True,
    )

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f'MQTT: connection failed: {reason_code}')
            return
        print(f'MQTT: CONNECTED to {args.broker}:{args.port}')
        result, mid = client.subscribe([(args.topic, 0), ('faultwatch/+/ack', 1)])
        if result == mqtt.MQTT_ERR_SUCCESS:
            print(f'MQTT: subscribed to {args.topic} and faultwatch/+/ack')
        else:
            print(f'MQTT: subscribe failed: {mqtt.error_string(result)}')

    def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
        print(f'MQTT: disconnected: {reason_code}')

    def on_message(client, userdata, message):
        try:
            raw = message.payload.decode('utf-8')
            data = json.loads(raw)
            if message.topic.endswith('/ack'):
                required = ('command_id', 'status', 'result_code')
                if not all(data.get(key) for key in required):
                    raise ValueError('acknowledgement is missing required fields')
                ack_status, _body = post_acknowledgement(args.ack_api_url, data)
                print(f"ACK: {message.topic} -> HTTP {ack_status} | {data['command_id']} | {data['status']}")
                return
            payload = normalize_payload(data)
            status, _body = post_reading(args.api_url, payload)
            print(
                f'OK: {message.topic} -> HTTP {status} | '
                f"{payload['device_identifier']} | "
                f"R={payload['phase_r_current']:.3f} A "
                f"Y={payload['phase_y_current']:.3f} A "
                f"B={payload['phase_b_current']:.3f} A | "
                f"fault={payload['fault_type'] or 'NONE'}"
            )
        except json.JSONDecodeError as exc:
            print(f'SKIP: invalid JSON on {message.topic}: {exc}')
        except (ValueError, TypeError) as exc:
            print(f'SKIP: invalid telemetry: {exc}')
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            print(f'HTTP: could not send reading to Django: {exc}')
        except Exception as exc:
            print(f'ERROR: {type(exc).__name__}: {exc}')

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    while True:
        try:
            print(f'MQTT: connecting to {args.broker}:{args.port} ...')
            client.connect(args.broker, args.port, keepalive=60)
            client.loop_forever(retry_first_connection=True)
        except KeyboardInterrupt:
            print('\nMQTT bridge stopped.')
            try:
                client.disconnect()
            except Exception:
                pass
            return
        except Exception as exc:
            print(f'MQTT: connection error: {type(exc).__name__}: {exc}')
            print(f'Retrying in {args.reconnect_delay:g} seconds...')
            time.sleep(args.reconnect_delay)


if __name__ == '__main__':
    main()
