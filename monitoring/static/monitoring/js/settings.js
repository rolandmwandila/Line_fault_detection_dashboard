document.addEventListener('DOMContentLoaded', () => {
    const page = document.querySelector('[data-settings-page]');
    if (!page) return;

    const api = window.FaultWatch?.config?.urls?.networkInfoApi || '/api/network-info/';
    const setText = (selector, value) => {
        const el = document.querySelector(selector);
        if (el) el.textContent = value ?? '—';
    };

    async function refresh() {
        try {
            const response = await fetch(`${api}?_=${Date.now()}`, { cache: 'no-store' });
            if (!response.ok) throw new Error('network information unavailable');
            const data = await response.json();
            const online = Boolean(data.esp32_online);

            setText('[data-settings-device-status]', online ? 'Connected' : 'Disconnected');
            setText('[data-settings-device-connection]', online ? 'Connected' : 'Disconnected');
            setText('[data-settings-last-seen]', data.last_seen ? new Date(data.last_seen).toLocaleTimeString('en-GB') : 'No telemetry received');
            setText('[data-dashboard-host]', data.dashboard_host);
            setText('[data-dashboard-port]', data.dashboard_port);
            setText('[data-dashboard-api]', data.dashboard_api);
            setText('[data-dashboard-lan-ips]', data.lan_ips?.length ? data.lan_ips.join(', ') : 'Not detected');

            const status = document.querySelector('[data-settings-device-status]');
            status?.classList.toggle('online', online);
            status?.classList.toggle('offline', !online);
        } catch (_) {
            setText('[data-settings-device-status]', 'Unavailable');
            setText('[data-settings-device-connection]', 'Unavailable');
            document.querySelector('[data-settings-device-status]')?.classList.add('offline');
        }
    }

    window.FaultWatch.registerRefresh(refresh);
});
