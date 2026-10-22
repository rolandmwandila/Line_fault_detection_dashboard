document.addEventListener('DOMContentLoaded', () => {
    if (!document.querySelector('[data-devices-page]')) return;
    const api = (window.FaultWatch?.config?.urls?.devicesApi) || '/api/devices/';

    function render(data) {
        const online = Boolean(data.online);
        document.querySelectorAll('[data-online]').forEach(el => { el.dataset.online = online ? 'true' : 'false'; });
        document.querySelectorAll('[data-controller-status], [data-component-status]').forEach(el => { el.textContent = online ? 'Online' : 'Offline'; });
        const label = document.querySelector('[data-connection-label]');
        if (label) label.textContent = online ? 'ESP32-S3 online' : 'ESP32-S3 offline';
        const lastSeen = document.querySelector('[data-last-seen]');
        if (lastSeen) lastSeen.textContent = data.last_seen ? `Last seen ${new Date(data.last_seen).toLocaleTimeString()}` : 'No heartbeat received';
    }

    async function refresh() {
        try {
            const response = await fetch(api, { cache: 'no-store' });
            if (response.ok) render(await response.json());
        } catch (_) {
            render({ online: false, last_seen: null });
        }
    }
    window.FaultWatch.registerRefresh(refresh);
});
