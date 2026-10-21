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
        const initial = parseFloat(container.dataset.gaugeValue);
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
        if (Number.isFinite(initial)) setGaugeValue(gauge, toDisplayedGaugeValue(gauge, initial));
        else readingLabel.textContent = '--';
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
    const liveLoadSeries = [];

    bootstrap.history.forEach(point => {
        if (Number.isFinite(Number(point.system_load))) liveLoadSeries.push(Number(point.system_load));
    });
    const MAX_POINTS = 40;
    function trimSeries() {
        while (liveLoadSeries.length > MAX_POINTS) liveLoadSeries.shift();
    }
    trimSeries();

    function averageLoad() {
        if (!liveLoadSeries.length) return null;
        return liveLoadSeries.reduce((sum, v) => sum + v, 0) / liveLoadSeries.length;
    }

    function pushReading(reading) {
        if (Number.isFinite(Number(reading.system_load))) liveLoadSeries.push(Number(reading.system_load));
        trimSeries();
    }

    /* ---------------------------------------------------------------------
     * Live field + gauge + alarm + "last updated" updates
     * ------------------------------------------------------------------- */
    let lastUpdateAt = null;

    const timelineReadings = [...(bootstrap.recentEvents || [])];
    const MAX_TIMELINE = 8;
    let lastTransportLatency = null;

    function renderTimeline() {
        const timelineEl = document.getElementById('timeline-events');
        if (!timelineEl) return;
        if (!timelineReadings.length) {
            timelineEl.innerHTML = '<li class="timeline-empty">No recorded telemetry events for this source.</li>';
            return;
        }
        timelineEl.innerHTML = timelineReadings.slice(0, MAX_TIMELINE).map(item => {
            const date = new Date(item.timestamp);
            const fault = Boolean(item.fault_status);
            const title = fault ? (item.fault_type || 'Electrical fault') : 'Normal measurement';
            const detail = fault
                ? [item.fault_location || 'Fault detected', item.fault_distance != null ? `${Number(item.fault_distance).toFixed(2)} km` : ''].filter(Boolean).join(' · ')
                : `R ${Number(item.phase_r_voltage).toFixed(1)} V · Y ${Number(item.phase_y_voltage).toFixed(1)} V · B ${Number(item.phase_b_voltage).toFixed(1)} V · Load ${Number(item.system_load).toFixed(1)}%`;
            return `<li class="timeline-row ${fault ? 'is-fault' : 'is-normal'}" data-reading-id="${escapeHtml(item.id)}"><span class="timeline-marker"></span><time class="event-time">${escapeHtml(date.toLocaleTimeString())}<small>${escapeHtml(date.toLocaleDateString())}</small></time><div class="event-content"><strong>${escapeHtml(title)}</strong><small>${escapeHtml(detail)}</small></div><span class="event-pill ${fault ? 'is-fault' : 'is-normal'}">${fault ? 'FAULT' : 'NORMAL'}</span></li>`;
        }).join('');
        const first = timelineReadings[0];
        const setText = (selector, value) => { const el = document.querySelector(selector); if (el) el.textContent = value; };
        setText('[data-latest-event-time]', new Date(first.timestamp).toLocaleTimeString());
        setText('[data-latest-event-title]', first.fault_status ? (first.fault_type || 'Electrical fault') : 'Normal measurement');
        setText('[data-latest-event-detail]', first.fault_status
            ? `${first.fault_location || 'Fault detected'}${first.fault_distance == null ? '' : ` · ${Number(first.fault_distance).toFixed(2)} km`}`
            : `Voltage and current measurement received from ${first.device_name || first.device_identifier || 'monitoring device'}.`);
        const pill = document.querySelector('[data-latest-event-pill]');
        if (pill) { pill.textContent = first.fault_status ? 'FAULT' : 'MEASUREMENT'; pill.className = `event-pill ${first.fault_status ? 'is-fault' : 'is-normal'}`; }
    }

    function setDeviceState(online) {
        bootstrap.deviceOnline = Boolean(online);
        const device = document.getElementById('live-device-state');
        if (device) { device.textContent = online ? 'Online' : 'Disconnected'; device.className = `live-inline-status ${online ? 'is-online' : 'is-offline'}`; }
        const footer = document.querySelector('[data-esp32-footer] [data-esp32-status]');
        if (footer) { footer.textContent = online ? 'Connected' : 'Disconnected'; footer.classList.toggle('healthy', online); }
    }

    function setUnavailableState() {
        const message = document.getElementById('live-alarm');
        const badge = document.getElementById('system-health-badge');
        if (message) { message.className = 'live-alarm-message is-warning'; message.textContent = bootstrap.deviceOnline ? 'Telemetry is stale. Current alarm state unavailable.' : 'Monitoring device disconnected. Current alarm state unavailable.'; }
        if (badge) { badge.textContent = bootstrap.deviceOnline ? 'Stale telemetry' : 'Offline'; badge.className = 'live-status-tag is-warning'; }
        document.querySelector('[data-alarm-card]')?.classList.add('is-stale');
    }

    function updateLiveFields(reading) {
        const fields = {
            'live-power': Number.isFinite(Number(reading.active_power)) ? Number(reading.active_power).toFixed(1) : '--',
            'live-energy': Number.isFinite(Number(reading.energy_kwh)) ? Number(reading.energy_kwh).toFixed(3) : '--',
            'live-frequency': Number.isFinite(Number(reading.frequency)) ? Number(reading.frequency).toFixed(2) : '--',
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
            summaryLoadEl.textContent = Number.isFinite(Number(reading.system_load)) ? `${Number(reading.system_load).toFixed(1)}%` : '--';
        }

        const summaryPowerEl = document.getElementById('summary-power');
        if (summaryPowerEl) {
            summaryPowerEl.textContent = Number.isFinite(Number(reading.active_power)) ? `${Number(reading.active_power).toFixed(1)} W` : '--';
        }

        const summaryFaultEl = document.getElementById('summary-fault');
        if (summaryFaultEl) {
            summaryFaultEl.textContent = reading.fault_status ? (reading.fault_type || 'Detected') : bootstrap.deviceOnline ? 'None' : 'Unavailable';
        }

        const statusBadge = document.getElementById('system-health-badge');
        if (statusBadge) {
            let status = 'Normal';
            let cssClass = '';
            if (reading.fault_status) {
                status = 'Fault';
                cssClass = 'is-danger';
            } else if (!bootstrap.deviceOnline || Date.now() - new Date(reading.timestamp).getTime() > 120000) {
                status = bootstrap.deviceOnline ? 'Stale telemetry' : 'Offline';
                cssClass = 'is-warning';
            } else if ((reading.system_load || 0) > 80 || (reading.frequency || 0) < 49 || (reading.frequency || 0) > 51) {
                status = 'Warning';
                cssClass = 'is-warning';
            }
            statusBadge.textContent = status;
            statusBadge.classList.remove('is-warning', 'is-danger');
            if (cssClass) statusBadge.classList.add(cssClass);
        }
        // Refresh the nine three-phase/load gauges from measured values.
        [['voltage-r', 'phase_r_voltage'], ['voltage-y', 'phase_y_voltage'], ['voltage-b', 'phase_b_voltage']].forEach(([gauge, key]) => { if (gaugeRegistry[gauge] && Number.isFinite(Number(reading[key]))) setGaugeValue(gaugeRegistry[gauge], Number(reading[key])); });
        [['current-r', 'phase_r_current'], ['current-y', 'phase_y_current'], ['current-b', 'phase_b_current']].forEach(([gauge, key]) => { if (gaugeRegistry[gauge] && Number.isFinite(Number(reading[key]))) setGaugeValue(gaugeRegistry[gauge], toDisplayedGaugeValue(gaugeRegistry[gauge], Number(reading[key]))); });
        if (gaugeRegistry['total-load'] && Number.isFinite(Number(reading.system_load))) setGaugeValue(gaugeRegistry['total-load'], Number(reading.system_load));
        if (gaugeRegistry['avg-load'] && Number.isFinite(averageLoad())) setGaugeValue(gaugeRegistry['avg-load'], averageLoad());

        renderAlarm(reading);
        const ageMs = Date.now() - new Date(reading.timestamp).getTime();
        const latency = document.getElementById('live-telemetry-latency');
        if (latency && Number.isFinite(ageMs)) latency.textContent = `${Math.max(0, Math.round(ageMs))} ms`;
        const alarmTime = document.querySelector('[data-alarm-time]');
        if (alarmTime && reading.timestamp) alarmTime.textContent = new Date(reading.timestamp).toLocaleTimeString();
        if (!reading.fault_status && (!bootstrap.deviceOnline || ageMs > 120000)) setUnavailableState();
        else document.querySelector('[data-alarm-card]')?.classList.remove('is-stale');

        lastUpdateAt = new Date(reading.timestamp);
        const updatedAtEl = document.querySelector('[data-live-updated-at]');
        if (updatedAtEl) updatedAtEl.textContent = lastUpdateAt.toLocaleTimeString();
        const footerTime = document.querySelector('[data-last-update]');
        if (footerTime) footerTime.textContent = lastUpdateAt.toLocaleTimeString();
    }

    function renderAlarm(reading) {
        const alarmBox = document.getElementById('live-alarm');
        if (!alarmBox || !reading) return;

        if (reading.fault_status) {
            const faultType = reading.fault_type || 'Unknown fault';
            const location = reading.fault_location || 'unknown location';
            const distance = reading.fault_distance != null
                ? ` · Distance: ${Number(reading.fault_distance).toFixed(2)} km`
                : '';
            const device = reading.device_name || reading.device_identifier || `Device ${reading.device || ''}`;
            alarmBox.className = 'live-alarm-message is-fault';
            alarmBox.textContent = `Active fault: ${faultType} · ${location}${distance} · ${device}`;
        } else {
            alarmBox.className = 'live-alarm-message is-normal';
            alarmBox.textContent = 'No active alarm.';
        }
        const card = document.querySelector('[data-alarm-card]');
        card?.classList.toggle('is-fault', Boolean(reading.fault_status));
        card?.classList.remove('is-stale');
        if (!timelineReadings.some(item => String(item.id) === String(reading.id))) {
            timelineReadings.unshift(reading);
            timelineReadings.splice(MAX_TIMELINE);
            renderTimeline();
        }
    }

    // "Xs ago" style freshness indicator, independent of new data arriving.
    setInterval(() => {
        if (!lastUpdateAt) { setUnavailableState(); return; }
        const seconds = Math.round((Date.now() - lastUpdateAt.getTime()) / 1000);
        if (seconds > 120 || !bootstrap.deviceOnline) setUnavailableState();
    }, 5000);
    renderTimeline();
    setDeviceState(bootstrap.deviceOnline);
    if (bootstrap.latestReading) updateLiveFields(bootstrap.latestReading);

    let lastReadingId = bootstrap.latestReading?.id || null;
    const snapshotUrl = window.FaultWatch?.config?.urls?.liveSnapshotApi || '/api/live/snapshot/';
    function pollLiveSnapshot() {
        const params = new URLSearchParams();
        if (bootstrap.selectedFeeder) params.set('feeder', bootstrap.selectedFeeder);
        if (bootstrap.selectedDevice) params.set('device', bootstrap.selectedDevice);
        const query = params.toString();
        const requestStartedAt = Date.now();
        fetch(query ? `${snapshotUrl}?${query}` : snapshotUrl, { cache: 'no-store' })
            .then(response => response.json())
            .then(payload => {
                setDeviceState(payload.device_online);
                const reading = payload.reading;
                if (!reading) { setUnavailableState(); return; }
                if (!readingMatchesFilter(reading)) return;
                const latency = document.getElementById('live-telemetry-latency');
                if (latency) latency.textContent = `${Math.max(0, Date.now() - requestStartedAt)} ms`;
                if (reading.id === lastReadingId) {
                    if (!payload.device_online || Date.now() - new Date(reading.timestamp).getTime() > 120000) setUnavailableState();
                    return;
                }
                lastReadingId = reading.id;
                pushReading(reading);
                updateLiveFields(reading);
            })
            .catch(err => { setDeviceState(false); setUnavailableState(); console.error('Live snapshot refresh failed', err); });
    }
    // FaultWatch now uses HTTP polling only. MQTT delivers ESP32 telemetry to
    // Django, and this page reads the latest value from the existing REST API.
    pollLiveSnapshot();
    setInterval(pollLiveSnapshot, 3000);

    if (bootstrap.latestReading?.timestamp) lastUpdateAt = new Date(bootstrap.latestReading.timestamp);
    if (!bootstrap.latestReading || !bootstrap.deviceOnline) setUnavailableState();
});
