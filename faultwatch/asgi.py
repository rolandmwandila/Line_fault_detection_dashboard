import os

# Configure Django settings FIRST
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "faultwatch.settings")

# Initialize Django
from django.core.asgi import get_asgi_application

django_asgi_app = get_asgi_application()

# Only import Channels/WebSocket routing AFTER Django is initialized
from channels.routing import ProtocolTypeRouter, URLRouter
from faultwatch.routing import websocket_urlpatterns


application = ProtocolTypeRouter({
    "http": django_asgi_app,

    "websocket": URLRouter(
        websocket_urlpatterns
    ),
})