from django.core.cache import cache
from .models import SystemNotification


def unread_notifications_count(request):
    """Context processor exposing count of unread system notifications for the current user."""
    try:
        if hasattr(request, 'user') and request.user.is_authenticated:
            cache_key = f"unread_notif_count:{request.user.id}"
            count = cache.get(cache_key)
            if count is None:
                count = SystemNotification.objects.filter(user=request.user, is_read=False).count()
                cache.set(cache_key, count, 15)
            return {'unread_notifications_count': count}
    except Exception:
        pass
    return {'unread_notifications_count': 0}

