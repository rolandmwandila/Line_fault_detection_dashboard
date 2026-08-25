# Phase 2 — Dashboard & Live Monitoring Redesign

This phase focused on turning the Dashboard and Live Monitoring pages from
mostly-static mockups into pages backed by real, queryable data, plus a
first pass at the shared UI chrome (dark mode, notifications).

## Why some backend/model changes were necessary

Several KPIs you asked for (Active Feeders, Online/Offline Devices, Peak
Load, Total Energy Consumption, System Health) had no underlying data to
compute from — there was no `Feeder` entity and no device heartbeat. Those
were added here rather than deferred, since the rest of the phase depends
on them.

## What changed

### Data model (`monitoring/models.py`, migration `0004`)
- New `Feeder` model (code, name, substation, capacity, status).
- `Device.feeder` (FK), `Device.last_seen` (heartbeat) + `Device.is_online`
  property (online if seen within the last 2 minutes).
- `SensorReading.energy_kwh` — incremental energy per sample, computed
  server-side in `SensorReadingSerializer.create()` by integrating
  `active_power` over the elapsed time since the device's previous
  reading. Two DB indexes added for the queries the dashboard now runs
  (`-timestamp`, `fault_status + -timestamp`).

### Architecture (`monitoring/selectors.py` — new file)
All KPI/query logic (health scoring, device/feeder counts, load & energy
aggregates, the event feed, historical series for charts) now lives in one
place instead of being recomputed slightly differently in every view. This
directly addresses the duplication that existed across
`fault_history` / `export_faults_csv` / `reports` in the original
`views.py` — those are untouched for now (Phase 3/4), but new code follows
the pattern going forward.

### Backend
- `DashboardAPIView` now returns real KPIs for polling (health, feeders,
  devices, faults, energy, load, frequency, trend arrays, events).
- Two new endpoints: `api/live/history/` (historical chart series filtered
  by feeder/device/range) and `api/live/snapshot/` (latest reading for a
  filter, used by the freshness indicator).
- `faultwatch/context_processors.py` now also supplies a cached (5s TTL)
  global health/notification summary so the topbar badge and bell aren't
  hardcoded on every page.

### Frontend
- **Dashboard**: real KPI grid (System Health, Active Feeders, Devices
  Online/Offline, Active Faults, Total Energy, Avg/Peak Load, Frequency)
  with sparklines, a health-aware banner (the old hardcoded "Active Fault"
  banner that showed even with no fault is gone), a live Recent Events
  panel, and a network status diagram that reflects real offline/fault
  state.
- **Live Monitoring**: feeder/device/time-range filter bar (server-side,
  auto-submitting — reliable over a client-side partial-reload approach),
  four SVG gauges (voltage, current, frequency, power factor), a device
  online/offline indicator with a "last update" ticker, and the voltage
  chart is now seeded from real historical data before the WebSocket feed
  continues it live.
- **Shared chrome**: dark/light theme toggle (persisted, applied
  pre-paint to avoid a flash), a working notification dropdown, sidebar
  collapse logic moved out of `dashboard.js` into a new `shell.js` so
  page-specific scripts (`dashboard.js`, `live_monitoring.js`) only run on
  their own page.
- New CSS section appended to `style.css` (not rewritten — your green/gold
  palette is unchanged) covering dark mode, the KPI grid, gauges, the
  filter bar, and notifications.

### Sample data
`generate_sample_data` now creates 3 feeders and 4 devices (one is left
offline on purpose) with realistic energy accumulation, so the new KPIs
have something to show. Re-run it after migrating.

## How to verify locally

This sandbox has no network access, so none of this could be run against
a live Django server here — please verify with:

```powershell
# from the project root
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py generate_sample_data
.\.venv\Scripts\python.exe manage.py createsuperuser   # optional, for /admin/

# Sanity-check every page returns 200 (this script already existed in your repo):
.\.venv\Scripts\python.exe scripts\check_pages.py

# Start the ASGI server for WebSocket live updates:
.\.venv\Scripts\daphne.exe -b 127.0.0.1 -p 8001 faultwatch.asgi:application
```

Then open `http://127.0.0.1:8001/` and `http://127.0.0.1:8001/live/`.
To see the live gauges/chart move, run `scripts\post_http.py` (or
`post_sample_reading.py`) a few times while the Live Monitoring page is
open — it posts against `esp32-01`, one of the seeded devices, so it'll
show up immediately.

If anything doesn't render as expected, the most likely culprits are in
`monitoring/selectors.py` (all KPI math lives there) or the two rewritten
templates — everything else is plumbing around those.

## Known gaps / what's next
- `duration_seconds` on a fault is only meaningful once populated — live
  ESP32 ingestion doesn't compute it yet (would need a "fault cleared"
  event to close out an open fault and calculate elapsed time). Sample
  data fills it in directly for demo purposes.
- PDF/CSV reports (cover page, charts, executive summary) are Phase 4.
- The topbar's static status strip (ESP32/Database/Network/Latency in
  `statusbar.html`) is still decorative; wiring it to real health is a
  small follow-up if wanted.

---

# Phase 3 — Fault Analysis Module

Turns the existing Fault History page into the full module you asked
for: every requested table column, search + sorting on top of the
existing filters, and a proper Fault Detail page (previously clicking a
fault went nowhere).

## What changed

### Data model (`monitoring/models.py`, migration `0005`)
- `SensorReading` gains `severity` (critical/major/minor), `cause`,
  `root_cause`, `corrective_action`, and `duration_seconds`.
- New `fault_id` property (`FLT-00001` style) used throughout the UI and
  the CSV export instead of a raw database id.

### Backend (`monitoring/selectors.py`, `monitoring/views.py`)
- `selectors.fault_queryset()` consolidates filtering — this is the
  duplication called out in the original Phase 1 analysis (the same
  filter logic was copy-pasted between `fault_history()` and
  `export_faults_csv()`); both now call the same function, so a new
  filter only needs to be added once. Extends the existing date/type/
  location/status/device/phase filters with **free-text search**,
  **severity filter**, **feeder filter**, and **column sorting**.
- `selectors.severity_breakdown()` for the new distribution panel.
- `selectors.fault_detail_context()` — a fault plus its device's
  readings in the surrounding 30 minutes (for the timeline chart) and
  the nearest normal readings immediately before/after it (for the
  before/after comparison).
- New `fault_detail` view + URL (`history/<id>/`).
- `export_faults_csv` rewritten to the full column set: Fault ID, Date,
  Time, Fault Type, Voltage (R/Y/B), Current (R/Y/B), Affected Feeder,
  Location, Duration, Severity, Status, Cause.

### Sample data
`generate_sample_data` now draws from three example fault profiles
(critical/major/minor, each with a cause/root cause/corrective action)
so the new columns and detail page have realistic content instead of
blank fields.

### Frontend
- **Fault history table**: every column from the spec, Fault ID links to
  the detail page, sortable headers (Date/Time, Fault Type, Duration,
  Severity — click to toggle asc/desc, filters are preserved), a search
  box, and severity/feeder filter dropdowns.
- **New "Faults by severity" panel** next to the existing "Top fault
  locations" panel.
- **New Fault Detail page**: description, root cause, suggested
  corrective action, key facts (date/time, location, distance,
  duration), a 30-minute timeline chart (voltage + current), and a
  before/after voltage & current comparison card.
- Sidebar's "Fault Analysis" link was pointing at `#`; it now points at
  this module.

## How to verify locally

Same as Phase 2 — after `migrate` and `generate_sample_data`:

```powershell
.\.venv\Scripts\python.exe scripts\check_pages.py
```

Then open `/history/`, try the search box, click a column header to sort,
filter by severity, and click a `FLT-xxxxx` link to reach the detail page.

## Known gaps / what's next
- PDF/CSV **reports** (cover page, exec summary, charts, page-numbered
  footer) are Phase 4 — `reports.html` is still the redirect stub.
- `duration_seconds` limitation noted above still applies.

---

# Phase 4 — Reports (PDF + CSV)

Replaces the placeholder Reports page and the old bare-bones PDF/CSV
export with real daily/weekly/monthly/custom reports.

## What changed

### New module: `monitoring/reports.py`
Deliberately decoupled from Django — it takes plain dicts/lists and
returns PDF bytes / CSV text, nothing else. This mattered in practice:
this sandbox had no network access to install Django, but `reportlab`
happened to already be present, so this module could be run and verified
standalone (`python -m monitoring.reports`, see its `__main__` block)
without a working Django install. The generated PDF was rendered to PNG
and visually inspected page-by-page before being wired into the view —
see the three preview images shared during that step if you have the
conversation history; the layout matches what's shipped here.

**PDF report** (`render_fault_report_pdf`): cover page (logo placeholder,
title, period, generated timestamp), executive summary paragraph, fault
statistics (table + pie chart), a faults-over-time bar chart, root cause
analysis table, rule-based recommendations, system performance summary,
a device statistics table, and a "Page X of Y" + confidentiality footer
on every page after the cover (`NumberedCanvas`, the standard two-pass
reportlab technique for page counts that aren't known until the whole
document is built).

**CSV report** (`render_report_csv`): one file, four sections as
specified — Summary, Fault History, Device Statistics, Raw Measurements
— separated by header rows, rather than four separate downloads.

### Backend (`monitoring/selectors.py`, `monitoring/views.py`)
- `report_period_bounds()` resolves `daily` / `weekly` / `monthly` /
  `custom` (+ optional explicit dates) into a concrete date range.
- `report_summary()` aggregates totals, severity breakdown, top
  causes/locations, load & energy stats, frequency range, the daily
  fault trend, and per-device stats for that range.
- `report_recommendations()` — plain rule-based logic (critical faults
  present, a repeated top cause, high peak load, frequency excursions),
  not an opaque black box.
- `reports_view` now renders a real preview instead of redirecting into
  fault history; `export_reports_csv`/`export_reports_pdf` both build
  from the same `_report_context()` helper so the two exports and the
  page preview always agree for the same filters.

### Frontend
- **New Reports page**: report-type selector with date pickers that only
  appear for "Custom range", a KPI preview, fault trend chart, severity
  breakdown, top-causes table, device statistics table, and CSV/PDF
  download links.
- Reports now has its **own sidebar entry**, separate from Fault History
  (previously "Fault History & Reports" was one combined link and
  `reports.html` was a 2-line stub that redirected back into it).
- Fixed a real bug while doing this: Fault History's "Quick reports"
  links passed `start_date`/`end_date` but no `report_type`, and the new
  `reports_view` defaults to `daily` (which ignores explicit dates) — so
  those links would have silently generated a report for *today* instead
  of the filtered range. Fixed by adding `report_type=custom` to them.

## Known simplifications (documented, not hidden)
- **Device uptime** in reports/CSV is approximated as "share of in-range
  readings that weren't flagged as a fault" — a real uptime figure needs
  continuous heartbeat history, which isn't stored (see the Phase 2 note
  on `Device.last_seen` being a point-in-time heartbeat, not a log).
- **Fault `duration_seconds`** is still only populated by the sample data
  generator; live ingestion doesn't compute it (would need a "fault
  cleared" event — noted in Phase 3).
- The report's "logo" is a styled text placeholder (`FaultWatch` on a
  gold background), not an image — there's no logo asset in the project
  to embed. Swapping in a real logo file is a small follow-up
  (`reportlab.platypus.Image` in `_cover_page()`).

## How to verify locally

Same as before — after `migrate` and `generate_sample_data`:

```powershell
.\.venv\Scripts\python.exe scripts\check_pages.py
```

Then open `/reports/`, try each report type, and download both the CSV
and PDF. You can also sanity-check the PDF/CSV generation in isolation,
without Django at all:

```powershell
.\.venv\Scripts\python.exe -m monitoring.reports
```

This writes `/tmp/report_smoke_test.pdf` and `.csv` (or the OS temp dir
on Windows) using synthetic data — useful for confirming your reportlab
install renders correctly before chasing a Django-specific issue.

## What's left from the original request
All four phases are now done. Remaining nice-to-haves, not blocking:
- Wiring the topbar's static status strip (ESP32/Database/Network/
  Latency) to real health data.
- A real logo asset for the PDF cover page.
- Computing `duration_seconds` from live data via a "fault cleared" event
  instead of only in sample data.
- Dedicated "Distribution Network" and "Devices" pages — currently dead
  `#` links in the sidebar, out of scope for the four phases covered here.


