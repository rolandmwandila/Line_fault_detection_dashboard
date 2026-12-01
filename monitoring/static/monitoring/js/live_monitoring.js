/**
 * live_monitoring.js — Live Monitoring page only.
 */
document.addEventListener('DOMContentLoaded', () => {
    if (!document.querySelector('[data-live-filter-form]')) return; // Not on the live monitoring page.

    const escapeHtml = (window.FaultWatch && window.FaultWatch.escapeHtml) || (v => v);
    const bootstrap = (window.FaultWatch && window.FaultWatch.liveBootstrap) || { history: [], selectedFeeder: '', selectedDevice: '' };
    const historySeries = [...(bootstrap.history || [])];
    let chartRangeMinutes = 5;
    let eventFilter = 'all';
    let trendChart = null;
    let inspectedReading = bootstrap.latestReading || historySeries[historySeries.length - 1] || null;
    let freshnessDismissed = false;
    let wasStale = false;

    function pointsInRange() {
        const newest = historySeries.length ? new Date(historySeries[historySeries.length - 1].timestamp).getTime() : Date.now();
        const cutoff = newest - chartRangeMinutes * 60000;
        return historySeries.filter(point => new Date(point.timestamp).getTime() >= cutoff);
    }

    function inspectTrendPoint(reading) {
        const selected = reading || bootstrap.latestReading;
        inspectedReading = selected;
        renderWaveform(selected);
        updatePhaseTable(selected);
        const timestamp = document.getElementById('fw-trend-timestamp');
        if (timestamp) timestamp.textContent = selected?.timestamp
            ? new Date(selected.timestamp).toLocaleString([], { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' })
            : 'Unavailable';
    }

    function renderPhaseTrends(points) {
        const phases = [['r', 'phase_r_voltage'], ['y', 'phase_y_voltage'], ['b', 'phase_b_voltage']];
        phases.forEach(([phase, field]) => {
            const polyline = document.getElementById(`fw-spark-${phase}`);
            if (!polyline) return;
            const values = points.map(point => Number(point[field])).filter(Number.isFinite);
            if (!values.length) { polyline.setAttribute('points', ''); return; }
            const min = Math.min(...values), max = Math.max(...values), span = max - min || 1;
            polyline.setAttribute('points', values.map((value, index) => `${values.length === 1 ? 75 : index * 150 / (values.length - 1)},${21 - ((value - min) / span) * 18}`).join(' '));
        });
    }

    function renderTrendChart() {
        const canvas = document.getElementById('fw-live-trend');
        if (!canvas || typeof Chart === 'undefined') return;
        const points = pointsInRange();
        const empty = document.getElementById('fw-trend-empty');
        if (empty) empty.hidden = points.length > 0;
        const datasets = [
            ['R Voltage', 'phase_r_voltage', '#e94141', 'voltage'], ['Y Voltage', 'phase_y_voltage', '#edb900', 'voltage'], ['B Voltage', 'phase_b_voltage', '#1673e6', 'voltage'],
            ['R Current', 'phase_r_current', '#f08a8a', 'current'], ['Y Current', 'phase_y_current', '#f4d879', 'current'], ['B Current', 'phase_b_current', '#7eb6f8', 'current'],
        ].map(([label, field, color, axis]) => ({ label, data: points.map(point => point[field] == null ? null : Number(point[field])), borderColor: color, backgroundColor: color, borderWidth: 1.5, pointRadius: 0, tension: .25, spanGaps: true, yAxisID: axis }));
        const labels = points.map(point => new Date(point.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }));
        if (!trendChart) trendChart = new Chart(canvas, { type: 'line', data: { labels, datasets }, options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false }, onHover: (_event, activeElements) => { const index = activeElements[0]?.index; if (index != null) inspectTrendPoint(pointsInRange()[index]); }, plugins: { legend: { display: false } }, scales: { x: { grid: { color: 'rgba(120,145,132,.14)' }, ticks: { maxTicksLimit: 7, color: '#687a71', font: { size: 12 } } }, voltage: { type: 'linear', position: 'left', title: { display: true, text: 'Voltage (V)', color: '#53675d', font: { size: 12 } }, grid: { color: 'rgba(120,145,132,.14)' }, ticks: { color: '#687a71', font: { size: 12 } } }, current: { type: 'linear', position: 'right', title: { display: true, text: 'Current (A)', color: '#53675d', font: { size: 12 } }, grid: { drawOnChartArea: false }, ticks: { color: '#687a71', font: { size: 12 } } } } } });
        else { trendChart.data.labels = labels; trendChart.data.datasets.forEach((dataset, index) => { dataset.data = datasets[index].data; }); trendChart.update('none'); }
        renderPhaseTrends(points);
    }

    let waveformChart = null;
    let waveformMode = 'voltage';
    const measuredNumber = value => value != null && value !== '' && Number.isFinite(Number(value)) ? Number(value) : null;

    function renderWaveform(reading) {
        const canvas = document.getElementById('fw-phase-waveform');
        if (!canvas || typeof Chart === 'undefined') return;
        const frequency = measuredNumber(reading?.frequency);
        const period = frequency > 0 ? 1000 / frequency : 20;
        const labels = Array.from({ length: 73 }, (_, index) => (index * period / 72).toFixed(2));
        const colors = ['#e94141', '#dba600', '#1673e6'];
        let available = false;
        let peakLimit = 0;
        const datasets = ['r', 'y', 'b'].map((phase, index) => {
            const rms = measuredNumber(reading?.[`phase_${phase}_${waveformMode}`]);
            if (rms != null) {
                available = true;
                peakLimit = Math.max(peakLimit, rms * Math.sqrt(2));
            }
            return { label: `Phase ${phase.toUpperCase()}`, data: labels.map((_, sample) => rms == null ? null : rms * Math.sqrt(2) * Math.sin((sample * 5 + index * 120) * Math.PI / 180)), borderColor: colors[index], borderWidth: 2, pointRadius: 0, tension: .2 };
        });
        document.getElementById('fw-waveform-empty').hidden = available;
        const style = getComputedStyle(document.documentElement);
        const ink = style.getPropertyValue('--muted').trim() || '#687a71';
        const axisLimit = Math.ceil((peakLimit || 1) * 1.15 * 10) / 10;
        if (!waveformChart) {
            waveformChart = new Chart(canvas, { type: 'line', data: { labels, datasets }, options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false }, plugins: { legend: { display: false } }, layout: { padding: { top: 4, right: 4, bottom: 0, left: 0 } }, scales: { x: { title: { display: false }, ticks: { color: ink, maxTicksLimit: 5, font: { size: 9 }, maxRotation: 0 }, grid: { color: 'rgba(120,145,132,.12)' } }, y: { min: -axisLimit, max: axisLimit, title: { display: false }, ticks: { color: ink, maxTicksLimit: 4, font: { size: 9 }, callback: value => Number(value).toFixed(waveformMode === 'current' ? 2 : 0) }, grid: { color: 'rgba(120,145,132,.12)' } } } } });
        } else { waveformChart.data.labels = labels; waveformChart.data.datasets = datasets; }
        waveformChart.options.scales.y.min = -axisLimit;
        waveformChart.options.scales.y.max = axisLimit;
        waveformChart.update('none');
    }
    document.querySelectorAll('[data-live-waveform]').forEach(button => button.addEventListener('click', () => {
        waveformMode = button.dataset.liveWaveform;
        document.querySelectorAll('[data-live-waveform]').forEach(item => { const active = item === button; item.classList.toggle('is-active', active); item.setAttribute('aria-pressed', String(active)); });
        renderWaveform(inspectedReading || bootstrap.latestReading);
    }));

    function updatePhaseTable(reading) {
        ['r', 'y', 'b'].forEach(phase => {
            const voltage = measuredNumber(reading?.[`phase_${phase}_voltage`]);
            const current = measuredNumber(reading?.[`phase_${phase}_current`]);
            const factor = measuredNumber(reading?.power_factor);
            const power = voltage != null && current != null && factor != null ? voltage * current * factor : null;
            [['voltage', voltage, 1], ['current', current, 3], ['power', power, 2]].forEach(([field, value, digits]) => {
                const cell = document.getElementById(`fw-${field}-${phase}`);
                if (cell) cell.textContent = value == null ? '—' : value.toFixed(digits);
            });
        });
        const voltages = ['r', 'y', 'b'].map(phase => measuredNumber(reading?.[`phase_${phase}_voltage`]));
        const unbalance = document.getElementById('fw-voltage-unbalance');
        if (unbalance) {
            const average = voltages.every(value => value != null) ? voltages.reduce((sum, value) => sum + value, 0) / 3 : 0;
            const maximumDeviation = average > 0 ? Math.max(...voltages.map(value => Math.abs(value - average))) : null;
            unbalance.textContent = maximumDeviation == null ? '—' : `${(maximumDeviation / average * 100).toFixed(1)}%`;
        }
        const updated = document.getElementById('fw-phase-updated');
        if (updated) updated.textContent = reading?.timestamp ? new Date(reading.timestamp).toLocaleString() : 'Unavailable';
        const freshness = document.getElementById('fw-phase-freshness');
        if (freshness) { const stale = !reading?.timestamp || !bootstrap.deviceOnline || Date.now() - new Date(reading.timestamp).getTime() > 120000; freshness.textContent = stale ? 'Stale or unavailable' : 'Current reading'; freshness.classList.toggle('is-stale', stale); }
    }

    function updateKpis(reading) {
        const set = (id, value) => { const node = document.getElementById(id); if (node) node.textContent = value; };
        const value = (key, digits, suffix) => reading && Number.isFinite(Number(reading[key])) ? `${Number(reading[key]).toFixed(digits)}${suffix}` : '—';
        set('fw-kpi-power', value('active_power', 1, ' W')); set('fw-kpi-load', value('system_load', 1, '%'));
        set('fw-kpi-frequency', value('frequency', 2, ' Hz')); set('fw-kpi-energy', value('energy_kwh', 3, ' kWh'));
        set('fw-kpi-factor', value('power_factor', 2, ''));
    }

    function renderFaultPanel(reading) {
        const card = document.querySelector('[data-alarm-card]');
        const fault = Boolean(reading && reading.fault_status);
        const age = reading?.timestamp ? Date.now() - new Date(reading.timestamp).getTime() : Infinity;
        const current = Boolean(reading && bootstrap.deviceOnline && age <= 120000);
        const state = fault ? 'is-fault' : current ? 'is-clear' : 'is-unavailable';
        if (card) {
            card.classList.remove('is-fault', 'is-clear', 'is-unavailable', 'is-stale');
            card.classList.add(state);
        }
        const badge = document.getElementById('fw-fault-badge');
        if (badge) { badge.classList.remove('is-fault', 'is-clear', 'is-unavailable'); badge.classList.add(state); badge.textContent = !current ? 'Current state unverified' : fault ? 'Detected' : 'No active fault'; }
        const setText = (id, text) => { const node = document.getElementById(id); if (node) node.textContent = text; };
        setText('fw-fault-heading', fault && current ? 'ACTIVE FAULT' : fault ? 'LAST RECORDED FAULT' : 'FAULT STATUS');
        setText('fw-fault-type', fault ? (reading.fault_type || 'Electrical fault') : current ? 'No active fault' : '—');
        setText('fw-fault-label', fault ? (reading.fault_location || 'Reported fault') : current ? 'Latest reading reports no active fault' : 'Fault state unavailable; last report is not current');
        setText('fw-fault-distance', fault && reading.fault_distance != null && Number.isFinite(Number(reading.fault_distance)) ? `${Number(reading.fault_distance).toFixed(2)} km` : '—');
        setText('fw-fault-time', fault && reading.timestamp ? new Date(reading.timestamp).toLocaleTimeString() : '—');
        setText('fw-fault-date', fault && reading.timestamp ? new Date(reading.timestamp).toLocaleDateString() : '');
        setText('fw-fault-updated', `Last reading: ${reading?.timestamp ? new Date(reading.timestamp).toLocaleTimeString() : 'Unavailable'}`);
        if (reading && (reading.device_name || reading.device_identifier)) setText('fw-device-name', reading.device_name || reading.device_identifier);
        const marker = document.getElementById('fw-line-reported-fault');
        if (marker) marker.hidden = !fault;
        const diagram = document.getElementById('fw-feeder-diagram');
        if (diagram) { diagram.classList.toggle('has-fault', fault); diagram.classList.toggle('is-offline', !bootstrap.deviceOnline); }
    }

    function updateFreshness(timestamp) {
        const banner = document.getElementById('fw-live-stale');
        const title = document.getElementById('fw-stale-title');
        const ageLabel = document.getElementById('fw-stale-age');
        const description = document.getElementById('fw-stale-description');
        const lastPacket = document.getElementById('fw-last-packet');
        const ageMs = timestamp ? Date.now() - new Date(timestamp).getTime() : Infinity;
        const stale = !Number.isFinite(ageMs) || ageMs > 120000 || !bootstrap.deviceOnline;
        if (stale !== wasStale) freshnessDismissed = false;
        wasStale = stale;
        if (banner) banner.hidden = !stale || freshnessDismissed;
        const ageMinutes = Number.isFinite(ageMs) ? Math.max(0, Math.floor(ageMs / 60000)) : null;
        if (title) title.childNodes[0].textContent = !bootstrap.deviceOnline ? 'OFFLINE' : !Number.isFinite(ageMs) ? 'WAITING FOR TELEMETRY' : 'STALE DATA';
        const ageText = ageMinutes == null ? '' : ageMinutes >= 60 ? `${Math.floor(ageMinutes / 60)}h ${ageMinutes % 60}m` : `${ageMinutes}m`;
        if (ageLabel) ageLabel.textContent = ageText ? `· Last data ${ageText} ago` : '';
        if (description) description.textContent = !bootstrap.deviceOnline ? "The device isn't reporting. Values shown are from its last received reading." : !Number.isFinite(ageMs) ? 'Waiting for a current reading from the monitoring device.' : 'Telemetry is outside the live freshness window. Values shown are from the last received reading.';
        if (lastPacket) lastPacket.textContent = timestamp ? new Date(timestamp).toLocaleString() : 'Unavailable';
        const indicator = document.getElementById('fw-live-indicator');
        if (indicator) { indicator.classList.toggle('is-offline', !bootstrap.deviceOnline); indicator.querySelector('span').textContent = bootstrap.deviceOnline ? 'Live view' : 'Offline'; }
    }

    document.querySelector('[data-dismiss-live-stale]')?.addEventListener('click', () => {
        freshnessDismissed = true;
        const banner = document.getElementById('fw-live-stale');
        if (banner) banner.hidden = true;
    });

    document.querySelectorAll('[data-chart-range]').forEach(button => button.addEventListener('click', () => {
        chartRangeMinutes = Number(button.dataset.chartRange) || 5;
        document.querySelectorAll('[data-chart-range]').forEach(item => { const active = item === button; item.classList.toggle('is-active', active); item.setAttribute('aria-pressed', active ? 'true' : 'false'); });
        renderTrendChart();
    }));
    document.querySelector('[data-jump-latest]')?.addEventListener('click', () => {
        chartRangeMinutes = 1;
        document.querySelectorAll('[data-chart-range]').forEach(item => {
            const active = Number(item.dataset.chartRange) === chartRangeMinutes;
            item.classList.toggle('is-active', active);
            item.setAttribute('aria-pressed', String(active));
        });
        renderTrendChart();
        inspectTrendPoint(historySeries[historySeries.length - 1] || bootstrap.latestReading);
    });
    document.querySelectorAll('[data-event-filter]').forEach(button => button.addEventListener('click', () => {
        eventFilter = button.dataset.eventFilter;
        document.querySelectorAll('[data-event-filter]').forEach(item => {
            const active = item === button;
            item.classList.toggle('is-active', active);
            item.setAttribute('aria-pressed', String(active));
        });
        document.querySelectorAll('#timeline-events [data-event-kind]').forEach(item => { item.hidden = eventFilter !== 'all' && item.dataset.eventKind !== eventFilter; });
    }));
    document.querySelectorAll('[data-event-view]').forEach(button => button.addEventListener('click', () => {
        const view = button.dataset.eventView;
        document.querySelectorAll('[data-event-view]').forEach(item => {
            const active = item === button;
            item.classList.toggle('is-active', active);
            item.setAttribute('aria-pressed', String(active));
        });
        document.querySelectorAll('[data-event-panel]').forEach(panel => {
            const active = panel.dataset.eventPanel === view;
            panel.classList.toggle('is-active', active);
            panel.setAttribute('aria-hidden', String(!active));
            panel.inert = !active;
        });
    }));
    renderTrendChart();

    /* ---------------------------------------------------------------------
     * Filters: plain form auto-submit keeps this reliable — the server is
     * the single source of truth for filtered data, no client/server drift.
     * ------------------------------------------------------------------- */
    const filterForm = document.querySelector('[data-live-filter-form]');
    const feederSelect = document.querySelector('[data-filter-feeder]');
    const deviceFeederMap = JSON.parse(document.getElementById('live-device-feeder-map')?.textContent || '{}');

    feederSelect?.addEventListener('change', () => { filterForm?.querySelector('[data-selected-device]')?.remove(); filterForm?.submit(); });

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
        } else {
            timelineEl.innerHTML = timelineReadings.slice(0, MAX_TIMELINE).map(item => {
                const date = new Date(item.timestamp);
                const fault = Boolean(item.fault_status);
                const title = fault ? (item.fault_type || 'Electrical fault') : 'Normal measurement';
                const detail = fault
                    ? [item.fault_location || 'Fault detected', item.fault_distance != null ? `${Number(item.fault_distance).toFixed(2)} km` : ''].filter(Boolean).join(' · ')
                    : `R ${Number(item.phase_r_voltage).toFixed(1)} V · Y ${Number(item.phase_y_voltage).toFixed(1)} V · B ${Number(item.phase_b_voltage).toFixed(1)} V · Load ${Number(item.system_load).toFixed(1)}%`;
                return `<li class="timeline-row ${fault ? 'is-fault' : 'is-normal'}" data-event-kind="${fault ? 'fault' : 'measurement'}" data-reading-id="${escapeHtml(item.id)}"><span class="timeline-marker"></span><time class="event-time">${escapeHtml(date.toLocaleTimeString())}<small>${escapeHtml(date.toLocaleDateString())}</small></time><div class="event-content"><strong>${escapeHtml(title)}</strong><small>${escapeHtml(detail)}</small></div><span class="event-pill ${fault ? 'is-fault' : 'is-normal'}">${fault ? 'FAULT' : 'MEASUREMENT'}</span></li>`;
            }).join('');
        }
        timelineEl.querySelectorAll('[data-event-kind]').forEach(item => { item.hidden = eventFilter !== 'all' && item.dataset.eventKind !== eventFilter; });
    }

    function setDeviceState(online) {
        bootstrap.deviceOnline = Boolean(online);
        const device = document.getElementById('live-device-state');
        if (device) { device.textContent = online ? 'Online' : 'Disconnected'; device.className = `live-inline-status ${online ? 'is-online' : 'is-offline'}`; }
        const footer = document.querySelector('[data-esp32-footer] [data-esp32-status]');
        if (footer) { footer.textContent = online ? 'Connected' : 'Disconnected'; footer.classList.toggle('healthy', online); }
        const deviceStatus = document.getElementById('fw-device-status');
        if (deviceStatus) deviceStatus.textContent = online ? 'Reporting' : 'Not reporting';
        document.getElementById('fw-feeder-diagram')?.classList.toggle('is-offline', !online);
        updateFreshness(bootstrap.latestReading?.timestamp);
        renderFaultPanel(bootstrap.latestReading);
    }

    function setUnavailableState() {
        const message = document.getElementById('live-alarm');
        const badge = document.getElementById('system-health-badge');
        if (message) { message.className = 'live-alarm-message is-warning'; message.textContent = bootstrap.deviceOnline ? 'Telemetry is stale. Current alarm state unavailable.' : 'Monitoring device disconnected. Current alarm state unavailable.'; }
        if (badge) { badge.textContent = bootstrap.deviceOnline ? 'Stale telemetry' : 'Offline'; badge.className = 'live-status-tag is-warning'; }
        document.querySelector('[data-alarm-card]')?.classList.add('is-stale');
        updateFreshness(bootstrap.latestReading?.timestamp);
        updatePhaseTable(bootstrap.latestReading);
        renderFaultPanel(bootstrap.latestReading);
    }

    function updateLiveFields(reading) {
        bootstrap.latestReading = reading;
        inspectedReading = reading;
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
        updatePhaseTable(reading);
        renderWaveform(reading);
        updateKpis(reading);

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

        updateFreshness(reading.timestamp);

        lastUpdateAt = new Date(reading.timestamp);
        const updatedAtEl = document.querySelector('[data-live-updated-at]');
        if (updatedAtEl) updatedAtEl.textContent = lastUpdateAt.toLocaleTimeString();
        const footerTime = document.querySelector('[data-last-update]');
        if (footerTime) footerTime.textContent = lastUpdateAt.toLocaleTimeString();
        historySeries.push(reading);
        if (historySeries.length > MAX_POINTS * 10) historySeries.splice(0, historySeries.length - MAX_POINTS * 10);
        renderTrendChart();
    }

    function renderAlarm(reading) {
        const alarmBox = document.getElementById('live-alarm');
        if (!reading) return;

        if (reading.fault_status) {
            const faultType = reading.fault_type || 'Unknown fault';
            const location = reading.fault_location || 'unknown location';
            const distance = reading.fault_distance != null
                ? ` · Distance: ${Number(reading.fault_distance).toFixed(2)} km`
                : '';
            const device = reading.device_name || reading.device_identifier || `Device ${reading.device || ''}`;
            if (alarmBox) { alarmBox.className = 'live-alarm-message is-fault'; alarmBox.textContent = `Active fault: ${faultType} · ${location}${distance} · ${device}`; }
        } else {
            if (alarmBox) { alarmBox.className = 'live-alarm-message is-normal'; alarmBox.textContent = 'No active alarm.'; }
        }
        renderFaultPanel(reading);
        if (!timelineReadings.some(item => String(item.id) === String(reading.id))) {
            timelineReadings.unshift(reading);
            timelineReadings.splice(MAX_TIMELINE);
            renderTimeline();
        }
    }

    // "Xs ago" style freshness indicator, independent of new data arriving.
    renderTimeline();
    setDeviceState(bootstrap.deviceOnline);
    if (bootstrap.latestReading) updateLiveFields(bootstrap.latestReading);
    else { updatePhaseTable(null); renderWaveform(null); }
    setInterval(() => { updateFreshness(bootstrap.latestReading?.timestamp); updatePhaseTable(bootstrap.latestReading); renderFaultPanel(bootstrap.latestReading); }, 10000);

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
                if (!reading) { bootstrap.latestReading = null; inspectedReading = null; updatePhaseTable(null); renderWaveform(null); updateKpis(null); setUnavailableState(); return; }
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
    window.FaultWatch.registerRefresh(pollLiveSnapshot);

    if (bootstrap.latestReading?.timestamp) lastUpdateAt = new Date(bootstrap.latestReading.timestamp);
    if (!bootstrap.latestReading || !bootstrap.deviceOnline) setUnavailableState();
});
