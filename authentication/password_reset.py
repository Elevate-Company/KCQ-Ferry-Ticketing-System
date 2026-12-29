"""
Forgot password for staff: email a one-time link, then let them set a new password.

The link points to the staff app's /reset-password page and works once, for
PASSWORD_RESET_TIMEOUT seconds. It stops working as soon as the password changes.
"""
import logging

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .models import Account

logger = logging.getLogger(__name__)


def reset_link(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return f'{settings.STAFF_APP_URL}/reset-password?uid={uid}&token={token}'


def send_reset_email(user):
    """Send the reset link. Returns False if the email could not be sent."""
    context = {
        'name': user.first_name or user.username,
        'username': user.username,
        'link': reset_link(user),
        'minutes': settings.PASSWORD_RESET_TIMEOUT // 60,
    }
    message = EmailMultiAlternatives(
        subject='Reset your KCQ Express staff password',
        body=render_to_string('authentication/email/password_reset.txt', context),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    message.attach_alternative(render_to_string('authentication/email/password_reset.html', context), 'text/html')
    try:
        message.send()
        return True
    except Exception:
        logger.exception('Could not send password reset email to account %s', user.pk)
        return False


def user_from_link(uid, token):
    """The account the link belongs to, or None if the link is wrong, used or expired."""
    try:
        pk = force_str(urlsafe_base64_decode(uid or ''))
        user = Account.objects.get(pk=pk, is_active=True)
    except (ValueError, TypeError, OverflowError, Account.DoesNotExist):
        return None
    return user if default_token_generator.check_token(user, token or '') else None
