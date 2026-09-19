/**
 * dashboard.js — Overview page only. Cross-page chrome lives in shell.js.
 */
document.addEventListener('DOMContentLoaded', () => {
    // The dashboard page is identified by the hero banner + chart canvases.
    if (!document.querySelector('[data-hero-banner]')) return; // Not on the dashboard page.

    const config = (window.FaultWatch && window.FaultWatch.config) || { urls: {} };
    const dashboardApi = config.urls.dashboardApi || '/api/dashboard/';
    const bootstrap = window.FaultWatch.dashboardBootstrap || {
        loadTrend: [], frequencyTrend: [], voltageTrend: [], energyTrend: [],
        severityBreakdown: { critical: 0, major: 0, minor: 0 },
    };

    // Main "Load & Energy Trend" chart — dual area (load %) + energy line.
    const loadTrendCanvas = document.getElementById('load-trend-chart');
    let loadTrendChart = null;
    if (loadTrendCanvas) {
        loadTrendChart = new Chart(loadTrendCanvas, {
            type: 'line',
            data: {
                labels: bootstrap.loadTrend.map((_, i) => i + 1),
                datasets: [
                    {
                        label: 'System Load (%)',
                        data: bootstrap.loadTrend,
                        borderColor: '#16a34a',
                        backgroundColor: 'rgba(22, 163, 74, 0.12)',
                        tension: 0.3,
                        fill: true,
                        yAxisID: 'y',
                    },
                    {
                        label: 'Energy (kWh)',
                        data: bootstrap.energyTrend,
                        borderColor: '#0d3b2c',
                        backgroundColor: 'rgba(13, 59, 44, 0.06)',
                        tension: 0.3,
                        fill: true,
                        borderDash: [4, 3],
                        yAxisID: 'y1',
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: { duration: 300 },
                plugins: { legend: { display: true, position: 'top', labels: { usePointStyle: true, boxWidth: 8 } } },
                scales: {
                    x: {
                        min: 0,
                        max: Math.max(bootstrap.loadTrend.length - 1, 10),
                        ticks: { stepSize: 1 },
                        grid: { color: 'rgba(0,0,0,0.04)' },
                    },
                    y: {
                        min: 0,
                        max: 100,
                        beginAtZero: true,
                        grid: { color: 'rgba(0,0,0,0.05)' },
                        ticks: { callback: v => v + '%', stepSize: 20 },
                    },
                    y1: {
                        min: 0,
                        max: 100,
                        beginAtZero: true,
                        position: 'right',
                        grid: { drawOnChartArea: false },
                        ticks: { callback: v => v + 'kWh', stepSize: 20 },
                    },
                },
            },
        });
    }

    // Fault severity donut chart.
    const faultDonutCanvas = document.getElementById('fault-donut-chart');
    let faultDonutChart = null;
    if (faultDonutCanvas) {
        faultDonutChart = new Chart(faultDonutCanvas, {
            type: 'doughnut',
            data: {
                labels: ['Critical', 'Major', 'Minor'],
                datasets: [{
                    data: [
                        bootstrap.severityBreakdown.critical || 0,
                        bootstrap.severityBreakdown.major || 0,
                        bootstrap.severityBreakdown.minor || 0,
                    ],
                    backgroundColor: ['#e8503f', '#f5b400', '#16a34a'],
                    borderWidth: 0,
                    hoverOffset: 5,
                }],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                cutout: '68%',
                plugins: {
                    legend: { display: false },
                    tooltip: { callbacks: { label: ctx => ` ${ctx.label}: ${ctx.raw}` } },
                },
            },
        });
    }

    function setText(selector, value) {
        const el = document.querySelector(selector);
        if (el) el.textContent = value;
    }

    function renderFaultSeverity(critical, major, minor) {
        if (faultDonutChart) {
            faultDonutChart.data.datasets[0].data = [critical, major, minor];
            faultDonutChart.update('none');
        }
        const sevEls = {
            critical: document.querySelector('[data-sev="critical"]'),
            major: document.querySelector('[data-sev="major"]'),
            minor: document.querySelector('[data-sev="minor"]'),
        };
        if (sevEls.critical) sevEls.critical.textContent = critical;
        if (sevEls.major) sevEls.major.textContent = major;
        if (sevEls.minor) sevEls.minor.textContent = minor;
    }

    // Seed the severity list text from server-rendered bootstrap data.
    renderFaultSeverity(
        bootstrap.severityBreakdown.critical || 0,
        bootstrap.severityBreakdown.major || 0,
        bootstrap.severityBreakdown.minor || 0
    );

    function renderEvents(events) {
        const feed = document.querySelector('[data-event-feed]');
        if (!feed) return;
        const escapeHtml = (window.FaultWatch && window.FaultWatch.escapeHtml) || (v => v);
        if (!events.length) {
            feed.innerHTML = '<li class="event-empty">No recent events.</li>';
            return;
        }
        feed.innerHTML = events.map(evt => `
            <li class="event-item level-${escapeHtml(evt.level)}">
                <span class="event-dot"></span>
                <div>
                    <p>${escapeHtml(evt.message)}</p>
                    <time>${new Date(evt.timestamp).toLocaleTimeString()}</time>
                </div>
            </li>
        `).join('');
    }

    function renderSystemFault(faults, latest) {
        const summary = document.querySelector('[data-system-fault]');
        const fault = Array.isArray(faults) ? faults[0] : null;
        if (!summary) return;
        if (!latest || !latest.fault_status || !fault || !fault.fault_status) {
            summary.hidden = true;
            summary.textContent = '';
            return;
        }
        const faultType = fault.fault_type || 'Fault detected';
        const location = fault.fault_location ? ` · ${fault.fault_location}` : '';
        const distance = fault.fault_distance != null ? ` · ${Number(fault.fault_distance).toFixed(2)} km` : '';
        summary.hidden = false;
        summary.innerHTML = `Fault type: <strong>${escapeHtml(faultType)}</strong>${escapeHtml(location)}${escapeHtml(distance)}`;
    }

    function renderTopologyStatus(data) {
        const topology = document.querySelector('[data-topology-status]');
        const badge = document.querySelector('[data-topology-badge]');
        const line = document.querySelector('[data-topology-line]');
        const faultLine = document.querySelector('[data-topology-fault-line]');
        const faultMarker = document.querySelector('[data-topology-fault-marker]');
        if (!topology || !badge || !line) return;

        const status = data.no_power ? 'no_power' : data.latest && data.latest.fault_status ? 'fault' : 'ok';
        topology.dataset.topologyStatus = status;
        topology.classList.toggle('is-fault', status === 'fault');
        topology.classList.toggle('is-offline', status === 'no_power');
        topology.classList.toggle('is-healthy', status === 'ok');
        badge.classList.toggle('status-fault', status === 'fault');
        badge.classList.toggle('status-offline', status === 'no_power');
        badge.classList.toggle('status-healthy', status === 'ok');
        badge.textContent = status === 'fault' ? 'FAULT DETECTED' : status === 'no_power' ? 'NO POWER FLOWING' : 'NO FAULT';
        line.setAttribute('stroke', status === 'no_power' ? '#64748B' : '#16A34A');

        const activeFault = data.active_fault_details && data.active_fault_details[0];
        const faultDistance = activeFault && Number(activeFault.fault_distance);
        const faultX = Number.isFinite(faultDistance) ? 116 + (Math.max(0, Math.min(faultDistance, 0.8)) / 0.8) * (960 - 116) : 116;
        if (faultLine) {
            faultLine.setAttribute('x2', faultX.toFixed(1));
            faultLine.hidden = status !== 'fault' || !Number.isFinite(faultDistance);
        }
        if (faultMarker) {
            faultMarker.setAttribute('transform', `translate(${faultX.toFixed(1)} 0)`);
            faultMarker.hidden = status !== 'fault' || !Number.isFinite(faultDistance);
        }

        const faultSummary = document.querySelector('[data-topology-fault-summary]');
        const faultCallout = document.querySelector('[data-topology-callout]');
        const faultType = activeFault && (activeFault.fault_type || 'Fault');
        const hasFault = status === 'fault' && Number.isFinite(faultDistance);
        if (faultSummary) faultSummary.hidden = !hasFault;
        if (faultCallout) faultCallout.hidden = !hasFault;
        const faultTypeEl = document.querySelector('[data-topology-fault-type]');
        const faultDistanceEl = document.querySelector('[data-topology-fault-distance]');
        const calloutTypeEl = document.querySelector('[data-topology-fault-callout-type]');
        const calloutDistanceEl = document.querySelector('[data-topology-fault-callout-distance]');
        if (hasFault) {
            const formattedDistance = `${faultDistance.toFixed(2)} km`;
            if (faultTypeEl) faultTypeEl.textContent = `Fault Type: ${faultType}`;
            if (faultDistanceEl) faultDistanceEl.textContent = `Estimated Distance: ${formattedDistance}`;
            if (calloutTypeEl) calloutTypeEl.textContent = `${faultType} on monitored radial line`;
            if (calloutDistanceEl) calloutDistanceEl.textContent = `${formattedDistance} from supply`;
        }

        const latest = data.latest || {};
        const phaseSummary = data.phase_summary || {};
        const phaseValues = Object.values(phaseSummary);
        const average = metric => {
            const values = phaseValues.map(phase => Number(phase[metric])).filter(Number.isFinite);
            return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
        };
        const topologyValues = {
            load: Number(latest.system_load),
            voltage: average('voltage'),
            current: average('current'),
        };
        Object.entries(topologyValues).forEach(([metric, value]) => {
            const element = document.querySelector(`[data-topology-kpi="${metric}"]`);
            if (element) element.textContent = Number.isFinite(value) ? `${value.toFixed(1)}${metric === 'load' ? '%' : metric === 'voltage' ? ' V' : ' A'}` : '--';
        });

    }

    const escapeHtml = (window.FaultWatch && window.FaultWatch.escapeHtml) || (v => String(v ?? ''));

    let refreshInFlight = false;
    function refresh() {
        if (refreshInFlight || document.hidden) return;
        refreshInFlight = true;
        fetch(`${dashboardApi}?_=${Date.now()}`, { cache: 'no-store' })
            .then(res => {
                if (!res.ok) throw new Error(`Dashboard API returned ${res.status}`);
                return res.json();
            })
            .then(data => {
                // Hero banner stats (Feeders / Devices / Active faults / Faults today).
                document.querySelector('[data-kpi="active_feeders"]').textContent = data.active_feeders;
                document.querySelector('[data-kpi="online_devices"]').textContent = data.online_devices;
                document.querySelector('[data-kpi="active_faults"]').textContent = data.active_faults;
                document.querySelector('[data-kpi="faults_today"]').textContent = data.faults_today;
                if (data.latest_timestamp) {
                    setText('[data-kpi="latest_timestamp"]', new Date(data.latest_timestamp).toLocaleTimeString());
                }
                if (data.latest) {
                    setText('[data-kpi-text="current_load"]', Number(data.latest.system_load || 0).toFixed(1));
                    setText('[data-kpi-text="active_power"]', Number(data.latest.active_power || 0).toFixed(1));
                }
                const activeFault = data.active_fault_details && data.active_fault_details[0];
                setText(
                    '[data-kpi-text="fault_distance"]',
                    activeFault && activeFault.fault_distance != null
                        ? Number(activeFault.fault_distance).toFixed(2)
                        : '--'
                );
                // Hero banner side "System Health" card tone.
                const healthLabelEl = document.querySelector('[data-kpi-text="system_health_label"]');
                if (healthLabelEl) {
                    healthLabelEl.textContent = data.system_health === 'critical' ? 'Fault Active' : data.system_health === 'warning' ? 'Attention Needed' : 'Healthy';
                }

                const heroBanner = document.querySelector('[data-hero-banner]');
                if (heroBanner) {
                    heroBanner.className = `hero-banner hero-${data.system_health}`;
                    const heroTitle = document.querySelector('[data-hero-title]');
                    const heroSub = document.querySelector('[data-hero-sub]');
                    if (heroTitle) {
                        heroTitle.textContent = data.system_health === 'critical' ? 'Fault Active' : data.system_health === 'warning' ? 'Attention Needed' : 'Radial Distributor Operating Normally';
                    }
                    if (heroSub) {
                        heroSub.textContent = data.system_health === 'critical'
                            ? `${data.active_faults} active fault${data.active_faults === 1 ? '' : 's'} detected on the distribution line`
                            : data.system_health === 'warning'
                            ? `${data.offline_devices} device${data.offline_devices === 1 ? '' : 's'} offline · grid running in a degraded state`
                            : 'Live radial-distributor health and fault analytics from the feeder tap point.';
                    }
                }

                if (window.FaultWatch.setHealthBadge) window.FaultWatch.setHealthBadge(data.system_health);
                if (window.FaultWatch.setNotifications) window.FaultWatch.setNotifications(data.events.filter(e => e.level === 'critical'));
                renderTopologyStatus(data);

                // Three-phase summary is sourced from the latest ESP32 reading.
                if (data.phase_summary) {
                    ['r', 'y', 'b'].forEach(phase => {
                        const values = data.phase_summary[phase] || {};
                        const setPhase = (metric, digits) => {
                            const el = document.querySelector(`[data-phase="${phase}-${metric}"]`);
                            if (el && Number.isFinite(Number(values[metric]))) el.textContent = Number(values[metric]).toFixed(digits);
                        };
                        setPhase('voltage', 1);
                        setPhase('current', 1);
                        setPhase('power', 2);
                    });
                }

                if (loadTrendChart) {
                    loadTrendChart.data.labels = data.load_trend.map((_, i) => i + 1);
                    loadTrendChart.data.datasets[0].data = data.load_trend;
                    loadTrendChart.data.datasets[1].data = data.energy_trend;
                    // Keep a controlled, stable X window even as new samples arrive.
                    loadTrendChart.options.scales.x.max = Math.max(data.load_trend.length - 1, 10);
                    loadTrendChart.update('none');
                }

                if (data.severity_breakdown) {
                    renderFaultSeverity(
                        data.severity_breakdown.critical || 0,
                        data.severity_breakdown.major || 0,
                        data.severity_breakdown.minor || 0
                    );
                }

                renderSystemFault(data.active_fault_details || [], data.latest);

                if (data.fault_type_breakdown) {
                    Object.entries(data.fault_type_breakdown).forEach(([type, count]) => {
                        const el = document.querySelector(`[data-fault-type="${type}"]`);
                        if (el) el.textContent = count || 0;
                    });
                    if (window.FaultWatch.updateFaultTypeChart) {
                        window.FaultWatch.updateFaultTypeChart(data.fault_type_breakdown);
                    }
                }

                renderEvents(data.events);
            })
            .catch(err => console.error('Dashboard refresh failed', err))
            .finally(() => {
                refreshInFlight = false;
            });
    }

    const refreshIntervalMs = 5000;
    refresh();
    setInterval(refresh, refreshIntervalMs);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) refresh();
    });
});
