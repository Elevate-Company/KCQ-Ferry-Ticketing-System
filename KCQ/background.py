"""
Run slow work (sending email) after the response, so a slow email service never
keeps staff or passengers waiting on a spinner or holds up a payment.
"""
import logging
import threading

from django.conf import settings
from django.db import connections

logger = logging.getLogger(__name__)


def run_in_background(func, *args):
    if not settings.EMAIL_IN_BACKGROUND:  # tests check the email right away
        func(*args)
        return

    def job():
        try:
            func(*args)
        except Exception:
            logger.exception('Background job %s failed', getattr(func, '__name__', func))
        finally:
            connections.close_all()  # this thread's database connection

    threading.Thread(target=job, daemon=True).start()

