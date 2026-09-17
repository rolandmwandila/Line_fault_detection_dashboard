FAULTWATCH NETWORK SETTINGS CHANGES

Changed files:
- monitoring/views.py
- monitoring/urls.py
- faultwatch/settings.py
- templates/base.html
- templates/includes/sidebar.html
- templates/monitoring/settings.html
- monitoring/static/monitoring/js/settings.js
- monitoring/static/monitoring/css/style.css

What changed:
1. Added /settings/ page with live ESP32/dashboard network information.
2. Added /api/network-info/ endpoint used by the Settings page.
3. Added automatic display of the dashboard PC's detected LAN IPv4 addresses.
4. Added ESP32 hostname display: faultwatch.local.
5. Settings page explains the Wi-Fi change workflow.
6. Added the Settings navigation link.
7. Added network-info API to the shared JavaScript configuration.
8. ALLOWED_HOSTS allows LAN access for this development/demo deployment.

Run Django for ESP32 access:
    python manage.py runserver 0.0.0.0:8000

The ESP32 code 17_DASH_VC_TEST.ino already performs automatic dashboard discovery:
- tries faultwatch-pc.local first
- then scans the local /24 network for Django on port 8000

Important:
- Keep the ESP32 and the dashboard PC on the same Wi-Fi/LAN.
- Windows Firewall must allow inbound TCP port 8000 for Python/Django.
- No dashboard IP needs to be entered manually in the Settings page.
