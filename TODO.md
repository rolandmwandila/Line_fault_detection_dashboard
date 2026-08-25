# Device Comparison + Proteus Bridge — Task Tracker

## Goals
Provide a dedicated "Compare" page to view live readings from two different
devices side-by-side (e.g. the ESP32 hardware vs. a Proteus simulation), and a
serial bridge script to feed Proteus data (virtual COM port COM12) into the
existing `/api/readings/` ingestion endpoint.

## Tasks
- [x] 1. Add `pyserial` to `requirements.txt`
- [x] 2. Create `scripts/proteus_bridge.py` — configurable COM12 serial bridge
       (parses CSV or JSON lines, POSTs to `/api/readings/`)
- [ ] 3. Add `device_compare` view to `monitoring/views.py`
- [ ] 4. Add a compare helper to `monitoring/selectors.py`
- [ ] 5. Add `path('compare/', ...)` to `monitoring/urls.py`
- [ ] 6. Create `templates/monitoring/device_compare.html`
- [ ] 7. Create `monitoring/static/monitoring/js/device_compare.js`
- [ ] 8. Append compare-page styles to `monitoring/static/monitoring/css/style.css`
- [ ] 9. Add "Compare" nav link to `templates/includes/sidebar.html`
- [ ] 10. Verify compare page renders and bridge runs
