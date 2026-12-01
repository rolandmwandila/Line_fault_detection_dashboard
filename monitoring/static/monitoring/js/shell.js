/**
 * shell.js — cross-page application chrome.
 * Handles the sidebar, theme toggle, notification dropdown, and the
 * ticking topbar clock. Page-specific logic (dashboard KPIs, live
 * monitoring gauges) lives in dashboard.js / live_monitoring.js instead.
 */
(function () {
    function readConfig() {
        const node = document.getElementById('app-config');
        if (!node) return { urls: {} };
        try {
            return JSON.parse(node.textContent);
        } catch (err) {
            console.error('Invalid app-config JSON', err);
            return { urls: {} };
        }
    }

    window.FaultWatch = window.FaultWatch || {};
    window.FaultWatch.config = readConfig();
    const refreshers = new Set();
    let refreshBusy = false;
    window.FaultWatch.registerRefresh = function (callback) {
        refreshers.add(callback);
        return () => refreshers.delete(callback);
    };
    async function globalRefresh() {
        if (refreshBusy || document.hidden) return;
        refreshBusy = true;
        const cycle = {};
        cycle.dashboard = () => cycle.dashboardPromise ||= (() => {
            const url = new URL(window.FaultWatch.config.urls.dashboardApi, window.location.href);
            url.searchParams.set('_', Date.now());
            const rangeButton = document.querySelector('[data-fault-range] button[aria-pressed="true"]');
            if (rangeButton) url.searchParams.set('fault_range', rangeButton.dataset.range);
            return fetch(url, {cache:'no-store'}).then(r => { if (!r.ok) throw new Error('Dashboard unavailable'); return r.json(); });
        })();
        cycle.devices = () => cycle.devicesPromise ||= fetch(window.FaultWatch.config.urls.devicesApi, {cache:'no-store'}).then(r => { if (!r.ok) throw new Error('Device status unavailable'); return r.json(); });
        try { await Promise.allSettled([...refreshers].map(fn => fn(cycle))); }
        finally { refreshBusy = false; }
    }
    window.FaultWatch.refreshNow = globalRefresh;
    const refreshTimer = setInterval(globalRefresh, 1000);
    document.addEventListener('visibilitychange', globalRefresh);
    window.addEventListener('pagehide', () => { clearInterval(refreshTimer); refreshers.clear(); }, {once:true});

    document.addEventListener('DOMContentLoaded', () => {
        const pageLabels = {
            dashboard: 'Dashboard',
            live_monitoring: 'Live Monitoring',
            distribution_network: 'Distribution Network',
            devices: 'Devices',
            fault_history: 'Fault History',
            fault_detail: 'Fault Detail',
            reports: 'Reports',
        };
        const pageName = document.body.dataset.page;
        const pageLabel = document.querySelector('[data-page-label]');
        if (pageLabel && pageLabels[pageName]) pageLabel.textContent = pageLabels[pageName];

        // Sidebar collapse
        const sidebarToggle = document.querySelector('[data-sidebar-toggle]');
        if (localStorage.getItem('faultwatch-sidebar-collapsed') === 'true') {
            document.body.classList.add('sidebar-collapsed');
        }
        sidebarToggle?.addEventListener('click', () => {
            document.body.classList.toggle('sidebar-collapsed');
            localStorage.setItem('faultwatch-sidebar-collapsed', document.body.classList.contains('sidebar-collapsed'));
        });

        // Theme toggle (attribute is already set pre-paint in base.html's inline script)
        const themeToggle = document.querySelector('[data-theme-toggle]');
        themeToggle?.addEventListener('click', () => {
            const current = document.documentElement.getAttribute('data-theme') || 'light';
            const next = current === 'dark' ? 'light' : 'dark';
            document.documentElement.setAttribute('data-theme', next);
            localStorage.setItem('faultwatch-theme', next);
        });

        // Notification dropdown
        const notifToggle = document.querySelector('[data-notification-toggle]');
        const notifPanel = document.querySelector('[data-notification-panel]');
        const topbar = notifPanel?.closest('.app-topbar');
        const liveStaleNotice = document.querySelector('.fw-live-page .fw-live-stale');
        const positionNotificationPanel = () => {
            if (!notifToggle || !notifPanel || notifPanel.hidden) return;
            const anchor = notifToggle.getBoundingClientRect();
            const viewportPadding = 12;
            const availableBelow = window.innerHeight - anchor.bottom - viewportPadding;
            const availableAbove = anchor.top - viewportPadding;
            const openAbove = availableBelow < 260 && availableAbove > availableBelow;
            const available = openAbove ? availableAbove : availableBelow;
            const maxHeight = Math.max(120, Math.min(430, available));
            const panelWidth = Math.min(420, window.innerWidth - 32);
            const right = Math.min(
                Math.max(viewportPadding, window.innerWidth - anchor.right),
                window.innerWidth - panelWidth - viewportPadding
            );
            notifPanel.style.position = 'fixed';
            notifPanel.style.right = `${right}px`;
            notifPanel.style.maxHeight = `${maxHeight}px`;
            notifPanel.style.top = openAbove
                ? `${Math.max(viewportPadding, anchor.top - maxHeight - 8)}px`
                : `${Math.min(anchor.bottom + 8, window.innerHeight - maxHeight - viewportPadding)}px`;
        };
        const setNotificationOpen = open => {
            if (!notifPanel || !notifToggle) return;
            notifPanel.hidden = !open;
            notifToggle.setAttribute('aria-expanded', String(open));
            if (topbar) topbar.style.zIndex = open ? '60' : '';
            if (liveStaleNotice) liveStaleNotice.style.zIndex = open ? '10' : '';
            if (open) positionNotificationPanel();
            else {
                notifPanel.style.position = '';
                notifPanel.style.right = '';
                notifPanel.style.maxHeight = '';
                notifPanel.style.top = '';
            }
        };
        window.addEventListener('resize', positionNotificationPanel);
        window.addEventListener('scroll', positionNotificationPanel, true);
        notifToggle?.addEventListener('click', (event) => {
            event.stopPropagation();
            setNotificationOpen(Boolean(notifPanel?.hidden));
        });
        document.addEventListener('click', (event) => {
            if (notifPanel && !notifPanel.hidden && !notifPanel.contains(event.target) && !notifToggle?.contains(event.target)) {
                setNotificationOpen(false);
            }
        });
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape' && notifPanel && !notifPanel.hidden) {
                setNotificationOpen(false);
                notifToggle?.focus();
            }
        });

        // Live clock — ticks locally between page loads instead of freezing
        // at the server-rendered timestamp.
        const clock = document.querySelector('[data-live-clock] strong');
        if (clock) {
            setInterval(() => {
                clock.textContent = new Date().toLocaleTimeString('en-GB', { hour12: false });
            }, 1000);
        }

        const devicesApi = window.FaultWatch.config.urls.devicesApi || '/api/devices/';
        function renderEsp32Status(online) {
            document.querySelectorAll('[data-esp32-status]').forEach((el) => {
                el.textContent = online ? 'Connected' : 'Disconnected';
                el.classList.toggle('healthy', online);
                el.classList.toggle('unhealthy', !online);
            });
            const dot = document.querySelector('[data-esp32-sidebar] .status-dot');
            if (dot) {
                dot.classList.toggle('status-online', online);
                dot.classList.toggle('status-offline', !online);
            }
        }
        async function refreshEsp32Status(cycle) {
            try {
                renderEsp32Status((await cycle.devices()).online);
            } catch (_) { /* Keep the last good state; the next shared cycle retries. */
            }
        }
        window.FaultWatch.registerRefresh(refreshEsp32Status);

        const dashboardApi = window.FaultWatch.config.urls.dashboardApi || '/api/dashboard/';
        const setStatus = (selector, value, healthy) => {
            const element = document.querySelector(selector);
            if (!element) return;
            element.textContent = value;
            element.classList.toggle('healthy', healthy);
            element.classList.toggle('unhealthy', !healthy);
        };
        async function refreshOperationalStatus(cycle) {
            const started = performance.now();
            try {
                const data = await cycle.dashboard();
                const latency = Math.round(performance.now() - started);
                setStatus('[data-api-latency]', `${latency} ms`, true);
                setStatus('[data-database-status]', 'Connected', true);
                setStatus('[data-network-status]', data.online_devices > 0 ? 'Connected' : 'No device', data.online_devices > 0);
                if (data.latest_timestamp) {
                    setStatus('[data-last-update]', new Date(data.latest_timestamp).toLocaleTimeString(), true);
                }
            } catch (error) {
                setStatus('[data-api-latency]', 'Unavailable', false);
                setStatus('[data-database-status]', 'Unavailable', false);
                setStatus('[data-network-status]', 'Unavailable', false);
            }
        }
        window.FaultWatch.registerRefresh(refreshOperationalStatus);

        async function refreshFaultNotifications(cycle) {
            try {
                const data = await cycle.dashboard();
                if (!Array.isArray(data.recent_fault_events)) {
                    throw new Error('Recent fault events are unavailable');
                }
                window.FaultWatch.setFaultNotifications(data.recent_fault_events);
            } catch (error) {
                console.error('Fault notification refresh failed', error);
            }
        }
        window.FaultWatch.registerRefresh(refreshFaultNotifications);

    });

    // Shared helper: apply a health level ('healthy' | 'warning' | 'critical')
    // to the topbar badge, used both on initial render and by page polling.
    window.FaultWatch.setHealthBadge = function (level) {
        const badge = document.querySelector('[data-health-badge]');
        const label = document.querySelector('[data-health-label]');
        if (!badge) return;
        badge.setAttribute('data-health-badge', level);
        if (label) {
            label.textContent = level === 'critical' ? 'Fault active' : level === 'warning' ? 'Attention needed' : 'System healthy';
        }
    };

    function escapeHtml(value) {
        const div = document.createElement('div');
        div.textContent = String(value ?? '');
        return div.innerHTML;
    }
    window.FaultWatch.escapeHtml = escapeHtml;

    window.FaultWatch.setFaultNotifications = function (incidents) {
        const list = document.querySelector('[data-notification-list]');
        const count = document.querySelector('[data-notification-count]');
        const title = document.querySelector('[data-notification-title]');
        const panel = document.querySelector('[data-notification-panel]');
        const recentFaults = Array.isArray(incidents) ? incidents : [];
        if (title) title.textContent = 'Recent Fault Events';
        panel?.classList.add('is-fault-feed');
        if (count) {
            count.hidden = !recentFaults.length;
            count.textContent = String(recentFaults.length);
        }
        if (list) {
            list.replaceChildren();
            if (!recentFaults.length) {
                const empty = document.createElement('li');
                empty.className = 'notification-empty';
                empty.textContent = 'No fault incidents recorded.';
                list.append(empty);
            } else {
                recentFaults.forEach(incident => {
                    if (typeof incident.detail_url !== 'string' || !incident.detail_url.startsWith('/') || incident.detail_url.startsWith('//')) {
                        console.error('Invalid fault incident detail URL', incident.detail_url);
                        return;
                    }
                    const item = document.createElement('li');
                    item.className = 'notification-fault-item';
                    const link = document.createElement('a');
                    link.className = 'notification-fault-link';
                    link.href = incident.detail_url;
                    const summary = document.createElement('span');
                    summary.className = 'notification-fault-summary';
                    const faultType = document.createElement('strong');
                    faultType.textContent = incident.fault_type || 'Fault';
                    const distributor = document.createElement('small');
                    distributor.textContent = incident.distributor || 'Unknown distributor';
                    summary.append(faultType, distributor);
                    const metadata = document.createElement('span');
                    metadata.className = 'notification-fault-meta';
                    const timestamp = new Date(incident.timestamp);
                    const time = document.createElement('time');
                    if (Number.isNaN(timestamp.getTime())) {
                        time.textContent = 'Time unavailable';
                    } else {
                        time.dateTime = timestamp.toISOString();
                        time.textContent = timestamp.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
                    }
                    const state = document.createElement('span');
                    state.className = `notification-fault-state${incident.active ? ' is-active' : ''}`;
                    state.textContent = incident.active ? 'Active' : 'Cleared';
                    metadata.append(time, state);
                    link.append(summary, metadata);
                    item.append(link);
                    list.append(item);
                });
            }
        }
    };
})();
