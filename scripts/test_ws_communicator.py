import os, sys, asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'faultwatch.settings')
import django
django.setup()

from channels.testing import WebsocketCommunicator
from faultwatch.asgi import application
from channels.layers import get_channel_layer

async def run_test():
    communicator = WebsocketCommunicator(application, '/ws/live/')
    connected, _ = await communicator.connect()
    print('WS connected:', connected)
    channel_layer = get_channel_layer()
    payload = {'type': 'sensor_update', 'payload': {'type': 'new_reading', 'reading': {'id': 12345, 'test': True}}}
    await channel_layer.group_send('monitoring_updates', payload)
    msg = await communicator.receive_json_from()
    print('Received via WS:', msg)
    await communicator.disconnect()

if __name__ == '__main__':
    asyncio.run(run_test())
