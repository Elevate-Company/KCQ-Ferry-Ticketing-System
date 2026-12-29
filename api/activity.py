"""
Activity Logs: one place to record what staff did, so the admin can check it later.
"""
from django.utils import timezone
from django.utils.formats import date_format

from api.models import Log


def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    return forwarded.split(',')[0].strip() or request.META.get('REMOTE_ADDR')


def record(request, action, model_name, object_id, details):
    return Log.objects.create(
        user=request.user, action=action, model_name=model_name, object_id=str(object_id),
        details=details, ip_address=client_ip(request),
    )


def when(value):
    """'Dec 29, 2026, 6:00 AM' in Manila time."""
    return date_format(timezone.localtime(value), 'M j, Y, g:i A')


def status_name(value):
    """'NOT_BOARDED' → 'Not boarded'."""
    return value.replace('_', ' ').capitalize()
