"""
Payment gateways for online bookings.

- TestGateway: a fake checkout page on the website itself (/pay/test/<ref>) with
  "Pay" and "Fail" buttons. Local development only: needs PAYMENT_GATEWAY=test
  (run-dev.bat sets it) and DEBUG on.
- DisabledGateway: nothing configured, so online booking is off.
- PayMongoGateway: real GCash, Maya and card payments through PayMongo Checkout.
  Set PAYMENT_GATEWAY=paymongo, PAYMONGO_SECRET_KEY and PAYMONGO_WEBHOOK_SECRET.
  Use sk_test_ keys until you're ready to take real money.

The passenger is sent to the gateway's checkout_url, then back to the website.
A booking is confirmed by whichever comes first: the PayMongo webhook, or the
website asking for the booking's status (which checks the session with PayMongo).
"""
import base64
import hashlib
import hmac
import json
import secrets
import urllib.error
import urllib.request

from django.conf import settings
from .models import Booking


class PaymentError(Exception):
    pass


class TestGateway:
    name = 'test'

    def create_checkout(self, booking, method, success_url, cancel_url):
        if not settings.DEBUG:
            raise PaymentError('The test payment gateway only runs with DEBUG on.')
        session_id = 'test_' + secrets.token_hex(8)
        return {
            'id': session_id,
            'checkout_url': f'{settings.WEBSITE_URL}/pay/test/{booking.reference}',
        }

    def fetch_status(self, booking):
        # The test checkout page confirms the booking directly.
        return {'status': 'pending'}


class PayMongoGateway:
    name = 'paymongo'
    api = 'https://api.paymongo.com/v1'

    def _request(self, method, path, payload=None):
        if not settings.PAYMONGO_SECRET_KEY:
            raise PaymentError('PAYMONGO_SECRET_KEY is not set.')
        auth = base64.b64encode(f'{settings.PAYMONGO_SECRET_KEY}:'.encode()).decode()
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.api + path, data=data, method=method,
            headers={'Authorization': f'Basic {auth}', 'Content-Type': 'application/json',
                     'Accept': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                errors = json.loads(e.read().decode()).get('errors', [])
                detail = '; '.join(err.get('detail', '') for err in errors) or str(e)
            except Exception:
                detail = str(e)
            raise PaymentError(f'PayMongo: {detail}') from e
        except urllib.error.URLError as e:
            raise PaymentError(f'Could not reach PayMongo: {e.reason}') from e
        except (TimeoutError, ValueError) as e:
            raise PaymentError('PayMongo did not return a valid response.') from e

    def create_checkout(self, booking, method, success_url, cancel_url):
        trips = [booking.trip] + ([booking.return_trip] if booking.return_trip else [])
        route = ' and '.join(f'{t.origin} to {t.destination}' for t in trips)
        passengers = booking.items.filter(leg='OUT').count()
        body = {'data': {'attributes': {
            'line_items': [{
                'name': f'KCQ Express booking {booking.reference}',
                'description': f'{route} · {passengers} passenger{"s" if passengers != 1 else ""}',
                'amount': int(booking.total_amount * 100),  # centavos
                'currency': 'PHP',
                'quantity': 1,
            }],
            'payment_method_types': [method],
            'reference_number': booking.reference,
            'description': f'Ferry tickets {booking.reference}',
            'success_url': success_url,
            'cancel_url': cancel_url,
            'send_email_receipt': False,
            'show_description': True,
            'show_line_items': True,
        }}}
        data = self._request('POST', '/checkout_sessions', body)['data']
        return {'id': data['id'], 'checkout_url': data['attributes']['checkout_url']}

    def fetch_status(self, booking):
        if not booking.checkout_session_id:
            return {'status': 'pending'}
        attrs = self._request('GET', f'/checkout_sessions/{booking.checkout_session_id}')['data']['attributes']
        for payment in attrs.get('payments') or []:
            pattrs = payment.get('attributes', {})
            if pattrs.get('status') == 'paid':
                source = (pattrs.get('source') or {}).get('type')
                return {'status': 'paid', 'reference': payment.get('id', ''),
                        'method': source if source in dict(Booking.METHOD_CHOICES) else None}
        intent = (attrs.get('payment_intent') or {}).get('attributes', {})
        if intent.get('status') == 'succeeded':
            return {'status': 'paid', 'reference': attrs.get('payment_intent', {}).get('id', ''), 'method': None}
        return {'status': 'expired' if attrs.get('status') == 'expired' else 'pending',
                'checkout_url': attrs.get('checkout_url')}

    def expire_checkout(self, booking):
        self._request('POST', f'/checkout_sessions/{booking.checkout_session_id}/expire')

    @staticmethod
    def verify_signature(raw_body, header, livemode):
        """PayMongo-Signature: t=<timestamp>,te=<test sig>,li=<live sig>"""
        secret = settings.PAYMONGO_WEBHOOK_SECRET
        if not secret or not header:
            return False
        parts = dict(p.strip().split('=', 1) for p in header.split(',') if '=' in p)
        timestamp = parts.get('t')
        signature = parts.get('li' if livemode else 'te')
        if not timestamp or not signature:
            return False
        expected = hmac.new(secret.encode(), f'{timestamp}.'.encode() + raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)


class DisabledGateway:
    """No gateway configured: online booking is switched off."""
    name = 'none'

    def create_checkout(self, booking, method, success_url, cancel_url):
        raise PaymentError('Online payment is not set up.')

    def fetch_status(self, booking):
        return {'status': 'pending'}


def get_gateway():
    local_sandbox = (getattr(settings, 'PAYMONGO_LOCAL_SANDBOX', False) and settings.DEBUG
                     and settings.PAYMONGO_SECRET_KEY.startswith('sk_test_'))
    if (settings.PAYMENT_GATEWAY == 'paymongo' and settings.PAYMONGO_SECRET_KEY
            and (local_sandbox or settings.PAYMONGO_WEBHOOK_SECRET)):
        return PayMongoGateway()
    if settings.PAYMENT_GATEWAY == 'test' and settings.DEBUG:
        return TestGateway()
    return DisabledGateway()
