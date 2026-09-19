/**
 * live_monitoring.js — Live Monitoring page only.
 */
document.addEventListener('DOMContentLoaded', () => {
    if (!document.querySelector('[data-live-filter-form]')) return; // Not on the live monitoring page.

    const escapeHtml = (window.FaultWatch && window.FaultWatch.escapeHtml) || (v => v);
    const bootstrap = (window.FaultWatch && window.FaultWatch.liveBootstrap) || { history: [], selectedFeeder: '', selectedDevice: '' };

    /* ---------------------------------------------------------------------
     * Filters: plain form auto-submit keeps this reliable — the server is
     * the single source of truth for filtered data, no client/server drift.
     * ------------------------------------------------------------------- */
    const filterForm = document.querySelector('[data-live-filter-form]');
    const feederSelect = document.querySelector('[data-filter-feeder]');
    const deviceFeederMap = JSON.parse(document.getElementById('live-device-feeder-map')?.textContent || '{}');

    feederSelect?.addEventListener('change', () => filterForm?.submit());

    // Build a device -> feeder lookup for client-side WS filtering.
    function readingMatchesFilter(reading) {
        if (bootstrap.selectedDevice) {
            return String(reading.device) === String(bootstrap.selectedDevice);
        }
        if (bootstrap.selectedFeeder) {
            return deviceFeederMap[String(reading.device)] === String(bootstrap.selectedFeeder);
        }
        return true;
    }

    /* ---------------------------------------------------------------------
     * SVG gauges
     * ------------------------------------------------------------------- */
    function polarToCartesian(cx, cy, r, angleDeg) {
        const rad = (angleDeg - 90) * Math.PI / 180;
        return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
    }
    function describeArc(cx, cy, r, startAngle, endAngle) {
        const start = polarToCartesian(cx, cy, r, endAngle);
        const end = polarToCartesian(cx, cy, r, startAngle);
        const largeArcFlag = endAngle - startAngle <= 180 ? '0' : '1';
        return `M ${start.x} ${start.y} A ${r} ${r} 0 ${largeArcFlag} 0 ${end.x} ${end.y}`;
    }

    const gaugeRegistry = {};

    function isCurrentGauge(gauge) {
        return gauge.unit.indexOf('current-') === 0;
    }

    function toDisplayedGaugeValue(gauge, value) {
        return isCurrentGauge(gauge) ? value * 1000 : value;
    }

    function buildGauge(container) {
        const min = parseFloat(container.dataset.gaugeMin);
        const max = parseFloat(container.dataset.gaugeMax);
        const initial = parseFloat(container.dataset.gaugeValue) || min;
        const cx = 70, cy = 78, r = 58;
        const arcLength = Math.PI * r; // semicircle length

        const svgNs = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(svgNs, 'svg');
        svg.setAttribute('viewBox', '0 0 140 90');
        svg.setAttribute('width', '100%');
        svg.setAttribute('height', '100%');

        const bgPath = document.createElementNS(svgNs, 'path');
        bgPath.setAttribute('d', describeArc(cx, cy, r, -90, 90));
        bgPath.setAttribute('fill', 'none');
        bgPath.setAttribute('stroke', 'var(--line)');
        bgPath.setAttribute('stroke-width', '10');
        bgPath.setAttribute('stroke-linecap', 'round');

        const fgPath = document.createElementNS(svgNs, 'path');
        fgPath.setAttribute('d', describeArc(cx, cy, r, -90, 90));
        fgPath.setAttribute('fill', 'none');
        fgPath.setAttribute('stroke', '#16a34a');
        fgPath.setAttribute('stroke-width', '10');
        fgPath.setAttribute('stroke-linecap', 'round');

        svg.appendChild(bgPath);
        svg.appendChild(fgPath);
        container.appendChild(svg);

        const readingLabel = document.createElement('span');
        readingLabel.className = 'gauge-reading';
        container.appendChild(readingLabel);

        const gauge = { fgPath, arcLength, min, max, readingLabel, unit: container.dataset.gauge };
        gaugeRegistry[container.dataset.gauge] = gauge;
        setGaugeValue(gauge, toDisplayedGaugeValue(gauge, initial));
    }

    function gaugeColor(fraction) {
        if (fraction < 0.15 || fraction > 0.9) return '#e8503f';
        if (fraction < 0.3 || fraction > 0.75) return '#f5b400';
        return '#16a34a';
    }

    function setGaugeValue(gauge, value) {
        const clamped = Math.max(gauge.min, Math.min(gauge.max, value));
        const fraction = (clamped - gauge.min) / (gauge.max - gauge.min || 1);
        const dash = fraction * gauge.arcLength;
        gauge.fgPath.setAttribute('stroke-dasharray', `${dash} ${gauge.arcLength}`);
        gauge.fgPath.setAttribute('stroke', gaugeColor(fraction));
        // Frequency is shown with 2 decimals; everything else with 1.
        gauge.readingLabel.textContent = gauge.unit === 'frequency'
            ? value.toFixed(2)
            : `${value.toFixed(1)}${isCurrentGauge(gauge) ? ' mA' : ''}`;
    }

    document.querySelectorAll('[data-gauge]').forEach(buildGauge);

    /* Historical system-load values seed the live average-load gauge. */
    const liveLoadSeries = []; // used to recompute the "Avg Load" gauge live

    bootstrap.history.forEach(point => {
        liveLoadSeries.push(point.system_load);
    });
    const MAX_POINTS = 40;
    function trimSeries() {
        while (liveLoadSeries.length > MAX_POINTS) liveLoadSeries.shift();
    }
    trimSeries();

    function averageLoad() {
        if (!liveLoadSeries.length) return 0;
        return liveLoadSeries.reduce((sum, v) => sum + v, 0) / liveLoadSeries.length;
    }

    function pushReading(reading) {
        liveLoadSeries.push(reading.system_load);
        trimSeries();
    }

    /* ---------------------------------------------------------------------
     * Live field + gauge + alarm + "last updated" updates
     * ------------------------------------------------------------------- */
    let lastUpdateAt = null;

    function updateLiveFields(reading) {
        const fields = {
            'live-power': reading.active_power.toFixed(1),
            'live-energy': (reading.energy_kwh ?? 0).toFixed(3),
            'live-pf': reading.power_factor.toFixed(2),
        };
        Object.entries(fields).forEach(([id, text]) => {
            const el = document.getElementById(id);
            if (el) el.textContent = text;
        });

        const summarySourceEl = document.getElementById('summary-source');
        if (summarySourceEl) {
            summarySourceEl.textContent = reading.device_name || reading.device_identifier || 'ESP32 Device';
        }

        const summaryLoadEl = document.getElementById('summary-load');
        if (summaryLoadEl) {
            summaryLoadEl.textContent = `${Number(reading.system_load || 0).toFixed(1)}%`;
        }

        const summaryPowerEl = document.getElementById('summary-power');
        if (summaryPowerEl) {
            summaryPowerEl.textContent = `${Number(reading.active_power || 0).toFixed(1)} W`;
        }

        const summaryFaultEl = document.getElementById('summary-fault');
        if (summaryFaultEl) {
            summaryFaultEl.textContent = reading.fault_status ? (reading.fault_type || 'Detected') : 'None';
        }

        const statusBadge = document.getElementById('system-health-badge');
        if (statusBadge) {
            let status = 'Normal';
            let cssClass = '';
            if (reading.fault_status) {
                status = 'Fault';
                cssClass = 'is-danger';
            } else if ((reading.system_load || 0) > 80 || (reading.frequency || 0) < 49 || (reading.frequency || 0) > 51) {
                status = 'Warning';
                cssClass = 'is-warning';
            }
            statusBadge.textContent = status;
            statusBadge.classList.remove('is-warning', 'is-danger');
            if (cssClass) statusBadge.classList.add(cssClass);
        }

        const timelineEl = document.getElementById('timeline-events');
        if (timelineEl) {
            const timeText = lastUpdateAt ? new Date(reading.timestamp || lastUpdateAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'Now';
            const eventTitle = reading.fault_status ? (reading.fault_type || 'Fault detected') : 'Normal monitoring';
            const eventDetail = reading.fault_status
                ? `${reading.fault_location || 'System'} · ${Number(reading.fault_distance || 0).toFixed(2)} km`
                : `Load ${Number(reading.system_load || 0).toFixed(1)}% · Power ${Number(reading.active_power || 0).toFixed(1)} W`;

            timelineEl.innerHTML = `
                <li>
                    <span class="event-time">${escapeHtml(timeText)}</span>
                    <div class="event-content">
                        <strong>${escapeHtml(eventTitle)}</strong>
                        <small>${escapeHtml(eventDetail)}</small>
                    </div>
                </li>
                <li>
                    <span class="event-time">Status</span>
                    <div class="event-content">
                        <strong>${reading.fault_status ? 'Fault active' : 'System stable'}</strong>
                        <small>${reading.fault_status ? 'Alarm is currently engaged' : 'All monitored channels are within range'}</small>
                    </div>
                </li>
            `;
        }

        // All nine gauges, driven from the live reading.
        if (gaugeRegistry['voltage-r']) setGaugeValue(gaugeRegistry['voltage-r'], reading.phase_r_voltage);
        if (gaugeRegistry['voltage-y']) setGaugeValue(gaugeRegistry['voltage-y'], reading.phase_y_voltage);
        if (gaugeRegistry['voltage-b']) setGaugeValue(gaugeRegistry['voltage-b'], reading.phase_b_voltage);
        if (gaugeRegistry['current-r']) setGaugeValue(gaugeRegistry['current-r'], toDisplayedGaugeValue(gaugeRegistry['current-r'], reading.phase_r_current));
        if (gaugeRegistry['current-y']) setGaugeValue(gaugeRegistry['current-y'], toDisplayedGaugeValue(gaugeRegistry['current-y'], reading.phase_y_current));
        if (gaugeRegistry['current-b']) setGaugeValue(gaugeRegistry['current-b'], toDisplayedGaugeValue(gaugeRegistry['current-b'], reading.phase_b_current));
        if (gaugeRegistry.frequency) setGaugeValue(gaugeRegistry.frequency, reading.frequency);
        if (gaugeRegistry['total-load']) setGaugeValue(gaugeRegistry['total-load'], reading.system_load);
        if (gaugeRegistry['avg-load']) setGaugeValue(gaugeRegistry['avg-load'], averageLoad());

        renderAlarm(reading);

        lastUpdateAt = new Date(reading.timestamp);
        const updatedAtEl = document.querySelector('[data-live-updated-at]');
        if (updatedAtEl) updatedAtEl.textContent = lastUpdateAt.toLocaleTimeString();

        // Reflect device status in the footer status bar.
        const deviceStatusEl = document.querySelector('.js-device-status');
        if (deviceStatusEl) {
            deviceStatusEl.textContent = 'Online';
            deviceStatusEl.classList.add('healthy');
        }
    }

    function renderAlarm(reading) {
        const alarmBox = document.getElementById('live-alarm');
        const eventsList = document.getElementById('live-events');
        if (!alarmBox || !eventsList || !reading) return;

        const timestamp = reading.timestamp ? new Date(reading.timestamp).toLocaleTimeString() : 'just now';
        if (reading.fault_status) {
            const faultType = reading.fault_type || 'Unknown fault';
            const location = reading.fault_location || 'unknown location';
            const distance = reading.fault_distance != null
                ? ` · Distance: ${Number(reading.fault_distance).toFixed(2)} km`
                : '';
            const device = reading.device_name || reading.device_identifier || `Device ${reading.device || ''}`;
            alarmBox.className = 'alert alert-danger';
            alarmBox.textContent = `FAULT: ${faultType} · ${location}${distance} · ${device}`;
            eventsList.insertAdjacentHTML(
                'afterbegin',
                `<li class="list-group-item list-group-item-danger"><strong>${escapeHtml(timestamp)} - ${escapeHtml(faultType)}</strong><br>${escapeHtml(location)}${escapeHtml(distance)} · ${escapeHtml(device)}</li>`
            );
        } else {
            alarmBox.className = 'alert alert-success';
            alarmBox.textContent = 'No active alarm.';
            eventsList.insertAdjacentHTML(
                'afterbegin',
                `<li class="list-group-item">${escapeHtml(timestamp)} - Normal measurement</li>`
            );
        }
        while (eventsList.children.length > 6) eventsList.removeChild(eventsList.lastChild);
    }

    // "Xs ago" style freshness indicator, independent of new data arriving.
    setInterval(() => {
        if (!lastUpdateAt) return;
        const seconds = Math.round((Date.now() - lastUpdateAt.getTime()) / 1000);
        const deviceStatusEl = document.querySelector('.js-device-status');
        if (!deviceStatusEl) return;
        if (seconds > 120) {
            deviceStatusEl.textContent = 'Offline';
            deviceStatusEl.classList.remove('healthy');
        } else {
            deviceStatusEl.textContent = 'Online';
            deviceStatusEl.classList.add('healthy');
        }
    }, 5000);
    if (bootstrap.latestReading) {
        updateLiveFields(bootstrap.latestReading);
    }

    let lastReadingId = bootstrap.latestReading?.id || null;
    const snapshotUrl = window.FaultWatch?.config?.urls?.liveSnapshotApi || '/api/live/snapshot/';
    function pollLiveSnapshot() {
        const params = new URLSearchParams();
        if (bootstrap.selectedFeeder) params.set('feeder', bootstrap.selectedFeeder);
        if (bootstrap.selectedDevice) params.set('device', bootstrap.selectedDevice);
        const query = params.toString();
        fetch(query ? `${snapshotUrl}?${query}` : snapshotUrl)
            .then(response => response.json())
            .then(payload => {
                const reading = payload.reading;
                if (!reading || !readingMatchesFilter(reading) || reading.id === lastReadingId) return;
                lastReadingId = reading.id;
                pushReading(reading);
                updateLiveFields(reading);
            })
            .catch(err => console.error('Live snapshot refresh failed', err));
    }
    // FaultWatch now uses HTTP polling only. MQTT delivers ESP32 telemetry to
    // Django, and this page reads the latest value from the existing REST API.
    pollLiveSnapshot();
    setInterval(pollLiveSnapshot, 3000);

    // Seed the freshness indicator from the server-rendered latest reading.
    const initialTimestampEl = document.querySelector('[data-live-updated-at]');
    if (initialTimestampEl && initialTimestampEl.textContent.includes(':')) {
        // best-effort; real precision comes from the next WS/API update
        lastUpdateAt = new Date();
    }
});
