import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'faultwatch.settings')
import django
django.setup()
from django.urls import get_resolver
resolver = get_resolver()
print('Namespaces:', list(resolver.namespace_dict.keys()))
print('Reverse dict entries count:', len(resolver.reverse_dict))
for k in resolver.reverse_dict.keys():
    print(repr(k))
