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
    let waveformChart = null;
    let loadTrendDashboardChart = null;
    window.FaultWatch.waveformChart = null;

    const resetPanel = document.querySelector('[data-reset-panel]');
    const resetButton = document.querySelector('[data-reset-relay]');
    const resetStatus = document.querySelector('[data-reset-status]');
    const checkResetButton = document.querySelector('[data-check-reset]');
    let resetPollTimer = null;
    let lastResetCommandUrl = null;
    const csrfToken = () => (document.cookie.match(/(?:^|; )csrftoken=([^;]*)/) || [])[1];
    const setResetStatus = command => {
        if (!resetStatus) return;
        const text = command.status === 'timeout'
            ? 'Outcome unconfirmed. Check this command before submitting another reset.'
            : (command.detail || command.result_code || command.status);
        const diagnostic = [command.command_id && `Command ${command.command_id}`, command.created_at && new Date(command.created_at).toLocaleString()].filter(Boolean).join(' · ');
        resetStatus.textContent = `${command.status}: ${text}${command.relay_state ? ` Relay state: ${command.relay_state}.` : ''}${diagnostic ? ` ${diagnostic}.` : ''}`;
        resetStatus.className = `relay-reset-status is-${command.status}`;
        if (checkResetButton) checkResetButton.hidden = !['timeout', 'unknown'].includes(command.status);
    };
    const pollResetCommand = url => {
        if (resetPollTimer) clearTimeout(resetPollTimer);
        fetch(url, { cache: 'no-store' })
            .then(response => response.json())
            .then(data => {
                setResetStatus(data);
                if (['pending', 'accepted'].includes(data.status)) resetPollTimer = setTimeout(() => pollResetCommand(url), 1000);
                else if (data.status === 'timeout') { if (resetButton) resetButton.disabled = true; }
                else if (resetButton) resetButton.disabled = false;
            })
            .catch(() => { if (resetStatus) resetStatus.textContent = 'Unable to retrieve the command result.'; if (resetButton) resetButton.disabled = false; });
    };
    if (resetButton && resetPanel) {
        resetButton.addEventListener('click', () => {
            const commandId = window.crypto && crypto.randomUUID ? crypto.randomUUID() : null;
            resetButton.disabled = true;
            if (resetStatus) resetStatus.textContent = 'Sending reset command…';
            fetch(resetPanel.dataset.resetUrl, {
                method: 'POST', credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() || '' },
                body: JSON.stringify(commandId ? { command_id: commandId } : {}),
            })
                .then(response => response.json())
                .then(data => {
                    setResetStatus(data);
                    if (data.command_id) lastResetCommandUrl = `/api/relay-reset-commands/${data.command_id}/`;
                    if (data.command_id && ['pending', 'accepted'].includes(data.status)) pollResetCommand(lastResetCommandUrl);
                    else if (data.status === 'timeout' || data.status === 'pending' || data.status === 'accepted') resetButton.disabled = true;
                    else resetButton.disabled = false;
                })
                .catch(() => { if (resetStatus) resetStatus.textContent = 'The reset command could not be sent.'; resetButton.disabled = false; });
        });
        if (checkResetButton) checkResetButton.addEventListener('click', () => {
            if (lastResetCommandUrl) pollResetCommand(lastResetCommandUrl);
        });
    }

    // The lower dashboard load trend is rendered in dashboard.html.
    // This shell script only maintains it when the canvas is present.
    // Chart instances are created once by the dashboard template.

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
                    setText('[data-kpi-text="current_load"]', data.latest.system_load == null ? '--' : Number(data.latest.system_load).toFixed(1));
                    setText('[data-kpi-text="active_power"]', data.latest.active_power == null ? '--' : Number(data.latest.active_power).toFixed(1));
                    bootstrap.latest = data.latest;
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
                        const loadEl = document.querySelector(`[data-phase="${phase}-load"]`);
                        if (loadEl) loadEl.textContent = '--';
                    });
                }

                const faultTotal = Object.values(data.fault_type_breakdown || {}).reduce((sum, value) => sum + Number(value || 0), 0);
                ['lg', 'll', 'lll'].forEach(type => {
                    const count = Number((data.fault_type_breakdown || {})[type] || 0);
                    const percent = document.querySelector(`[data-fault-pct="${type}"]`);
                    if (percent) percent.textContent = faultTotal ? `${(count * 100 / faultTotal).toFixed(1)}%` : '0%';
                });

                const phaseTrend = data.voltage_trend;
                waveformChart = window.FaultWatch.waveformChart;
                if (waveformChart && phaseTrend) {
                    const phases = ['r', 'y', 'b'];
                    const currentMode = window.FaultWatch.waveformMode === 'current';
                    const trend = currentMode ? data.current_trend : phaseTrend;
                    phases.forEach((phase, index) => {
                        const values = Array.isArray(trend[phase]) ? trend[phase] : [];
                        const rms = values.length ? Number(values[values.length - 1]) : null;
                        if (Number.isFinite(rms)) waveformChart.data.datasets[index].data = Array.from({ length: 73 }, (_, point) => rms * Math.sqrt(2) * Math.sin((point * 5 + [0, 120, 240][index]) * Math.PI / 180) / (currentMode ? 1000 : 1));
                    });
                    waveformChart.update('none');
                }
                if (loadTrendDashboardChart && Array.isArray(data.load_trend)) {
                    loadTrendDashboardChart.data.labels = data.load_trend.map((_, index) => index + 1);
                    loadTrendDashboardChart.data.datasets[0].data = data.load_trend;
                    loadTrendDashboardChart.update('none');
                }
                if (window.FaultWatch.initDashboardSatelliteMap) window.FaultWatch.refreshDashboardMap?.(data.latest);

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
