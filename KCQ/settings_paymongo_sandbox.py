"""Loopback-only PayMongo test mode for the shared local staff database."""

from django.core.exceptions import ImproperlyConfigured
from dotenv import dotenv_values

from .settings import *  # noqa: F403


sandbox_credentials = dotenv_values(BASE_DIR / '.env.paymongo-sandbox', interpolate=False)
PAYMONGO_SECRET_KEY = sandbox_credentials.get('PAYMONGO_SECRET_KEY') or ''
if PAYMONGO_SECRET_KEY and not PAYMONGO_SECRET_KEY.startswith('sk_test_'):
    raise ImproperlyConfigured('The PayMongo sandbox requires a Secret Test Key.')
if DATABASES['default']['ENGINE'] != 'django.db.backends.sqlite3' or DATABASES['default']['NAME'] != BASE_DIR / 'db.sqlite3':
    raise ImproperlyConfigured('PayMongo test mode expects the original local staff database.')

PAYMENT_GATEWAY = 'paymongo'
PAYMONGO_LOCAL_SANDBOX = True
PAYMONGO_WEBHOOK_SECRET = ''
PAYMONGO_PAYMENT_METHODS = ('qrph',)
DEBUG = True
ALLOWED_HOSTS = ['127.0.0.1', 'localhost', '[::1]']
WEBSITE_URL = 'http://localhost:5173'
CORS_ALLOWED_ORIGINS = (WEBSITE_URL, 'http://localhost:3000', 'http://127.0.0.1:3000')
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
