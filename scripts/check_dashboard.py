import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'faultwatch.settings')
import django
django.setup()
from django.test import Client
c = Client()
resp = c.get('/', HTTP_HOST='127.0.0.1:8000')
print('Status code:', resp.status_code)
print(resp.content.decode('utf-8')[:1000])
