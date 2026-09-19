#!/usr/bin/env python3
"""Publish one sample FaultWatch MQTT reading for a connectivity test."""
import argparse, json
import paho.mqtt.publish as publish

parser = argparse.ArgumentParser()
parser.add_argument('--broker', default='127.0.0.1')
parser.add_argument('--port', type=int, default=1883)
parser.add_argument('--topic', default='faultwatch/test-esp32/telemetry')
args = parser.parse_args()

payload = {
    'type': 'reading',
    'device_identifier': 'mqtt-test',
    'phase_r_voltage': 12.0,
    'phase_y_voltage': 12.0,
    'phase_b_voltage': 12.0,
    'phase_r_current': 0.10,
    'phase_y_current': 0.10,
    'phase_b_current': 0.10,
    'frequency': 50.0,
    'power_factor': 1.0,
    'active_power': 3.6,
    'system_load': 3.6,
    'fault_status': False,
    'fault_type': '',
    'fault_distance': None,
    'fault_location': '',
}

publish.single(args.topic, json.dumps(payload), hostname=args.broker, port=args.port)
print(f'Published test reading to {args.broker}:{args.port}/{args.topic}')
