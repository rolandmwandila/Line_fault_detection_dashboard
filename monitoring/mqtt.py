"""Small MQTT publisher used by the dashboard command API."""

import json

from django.conf import settings


def reset_command_topic(device_identifier):
    return f'faultwatch/{device_identifier}/command'


def publish_reset_command(device_identifier, command_id):
    """Publish one QoS 1 reset request and raise RuntimeError when unavailable."""
    try:
        import paho.mqtt.publish as publish
    except ImportError as exc:  # makes a deployment error clear without hiding it
        raise RuntimeError('paho-mqtt is not installed') from exc

    payload = json.dumps({'command': 'reset_relay', 'command_id': str(command_id)})
    try:
        publish.single(
            reset_command_topic(device_identifier), payload=payload, qos=1,
            hostname=settings.FAULTWATCH_MQTT_HOST, port=settings.FAULTWATCH_MQTT_PORT,
        )
    except Exception as exc:
        raise RuntimeError(f'MQTT publish failed: {exc}') from exc
