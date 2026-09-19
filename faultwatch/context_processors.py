from django.core.cache import cache
from django.utils import timezone

# Keep the global chrome (topbar health badge, notification bell) cheap by
# caching the summary for a few seconds instead of re-aggregating on every
# single request across every page, including admin.
GLOBAL_SUMMARY_CACHE_KEY = 'topbar:global-summary'
GLOBAL_SUMMARY_CACHE_SECONDS = 5


def _global_summary():
    cached = cache.get(GLOBAL_SUMMARY_CACHE_KEY)
    if cached is not None:
        return cached

    summary = {
        'system_health': 'healthy',
        'active_faults': 0,
        'notifications': [],
    }
    try:
        # Imported lazily so this module can be safely referenced from
        # settings.py before the app registry is fully ready.
        from monitoring import selectors

        data = selectors.dashboard_summary()
        summary['system_health'] = data['system_health']
        summary['active_faults'] = data['active_faults']
        summary['notifications'] = [
            event for event in selectors.recent_events(limit=8)
            if event['level'] == 'critical'
        ][:5]
    except Exception:
        # Tables may not exist yet (fresh install before migrate), or the
        # DB may be briefly unavailable — never break page rendering over it.
        pass

    cache.set(GLOBAL_SUMMARY_CACHE_KEY, summary, GLOBAL_SUMMARY_CACHE_SECONDS)
    return summary


def topbar_context(request):
    now = timezone.localtime()
    summary = _global_summary()
    return {
        'current_date': now.strftime('%a, %d %b %Y'),
        'current_time': now.strftime('%H:%M:%S'),
        'global_system_health': summary['system_health'],
        'global_active_faults': summary['active_faults'],
        'global_notifications': summary['notifications'],
    }
