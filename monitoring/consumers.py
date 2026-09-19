import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from .serializers import SensorReadingSerializer


class LiveMonitoringConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.group_name = 'monitoring_updates'
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def sensor_update(self, event):
        await self.send(text_data=json.dumps(event['payload']))


class DeviceTelemetryConsumer(AsyncWebsocketConsumer):
    """WebSocket endpoint used by ESP32 FaultWatch devices.

    The device sends one JSON object for each measurement.  The consumer
    validates/saves it through the same serializer used by the REST API and
    broadcasts the resulting reading to browser clients.
    """

    async def connect(self):
        self.device_identifier = None
        await self.accept()
        await self.send(text_data=json.dumps({
            'type': 'connected',
            'message': 'FaultWatch device WebSocket connected',
        }))

    async def disconnect(self, close_code):
        pass

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            await self.send(text_data=json.dumps({
                'type': 'error', 'message': 'Invalid JSON'
            }))
            return

        message_type = data.get('type', 'reading')
        if message_type == 'hello':
            self.device_identifier = data.get('device_identifier', 'esp32-01')
            await self.send(text_data=json.dumps({
                'type': 'hello_ack',
                'device_identifier': self.device_identifier,
            }))
            return

        if message_type != 'reading':
            await self.send(text_data=json.dumps({
                'type': 'error', 'message': 'Unknown message type'
            }))
            return

        identifier = data.get('device_identifier') or self.device_identifier or 'esp32-01'
        data['device_identifier'] = identifier
        serializer = SensorReadingSerializer(data=data)
        if not serializer.is_valid():
            await self.send(text_data=json.dumps({
                'type': 'error', 'message': 'Reading validation failed',
                'errors': serializer.errors,
            }, default=str))
            return

        reading = await database_sync_to_async(serializer.save)()
        serialized = SensorReadingSerializer(reading).data
        payload = {'type': 'new_reading', 'reading': serialized}

        await self.channel_layer.group_send(
            'monitoring_updates',
            {'type': 'sensor_update', 'payload': payload},
        )
        await self.send(text_data=json.dumps({
            'type': 'reading_ack',
            'reading_id': reading.id,
        }))
