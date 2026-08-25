import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'faultwatch.settings')
import django
django.setup()
from django.test import Client
c = Client()
hosts = {'HTTP_HOST': '127.0.0.1:8000'}
paths = ['/', '/live/', '/history/', '/reports/', '/history/export/', '/reports/export/', '/reports/export/pdf/']
for p in paths:
    try:
        resp = c.get(p, **hosts)
        print(p, resp.status_code)
        if resp.status_code >= 400:
            print(resp.content.decode('utf-8')[:500])
    except Exception as e:
        print(p, 'ERROR', e)
