import re

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from api.models import Log
from .models import Account

LINK_RE = re.compile(r'https://staff\.example\.com/reset-password\?uid=([^&\s]+)&token=([^\s"<]+)')


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    STAFF_APP_URL='https://staff.example.com',
    DEFAULT_FROM_EMAIL='KCQ Express <noreply@kcqexpress.com>',
)
class ForgotPasswordTests(TestCase):
    def setUp(self):
        cache.clear()  # reset the rate limit between tests
        self.client = APIClient()
        self.user = Account.objects.create_user(
            'staff1', email='Staff1@Example.com', password='OldPassw0rd!', first_name='Ana')
        Token.objects.create(user=self.user)

    def ask(self, email):
        return self.client.post('/api/auth/password-reset/', {'email': email}, format='json')

    def link_from_email(self):
        match = LINK_RE.search(mail.outbox[-1].body)
        self.assertIsNotNone(match, mail.outbox[-1].body)
        return match.group(1), match.group(2)

    def test_sends_reset_email_with_both_templates(self):
        response = self.ask('staff1@example.com')  # any letter case
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, [self.user.email])
        self.assertEqual(email.from_email, 'KCQ Express <noreply@kcqexpress.com>')
        self.assertIn('Hi Ana', email.body)
        self.assertIn('expires in 60 minutes', email.body)
        self.assertNotIn('&amp;', email.body)  # the plain-text link must not be HTML-escaped
        html = email.alternatives[0][0]
        self.assertIn('Choose a new password', html)
        self.assertIn('staff1', html)
        log = Log.objects.latest('timestamp')
        self.assertEqual((log.action, log.model_name), ('OTHER', 'Account'))
        self.assertIn('Password reset link sent', log.details)

    def test_unknown_email_gets_same_answer_and_no_email(self):
        known = self.ask('staff1@example.com').data
        unknown = self.ask('nobody@example.com').data
        self.assertEqual(known, unknown)
        self.assertEqual(len(mail.outbox), 1)

    def test_inactive_account_gets_no_email(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.ask('staff1@example.com').status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_bad_email_is_refused(self):
        response = self.ask('not-an-email')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'Enter a valid email address.')

    def test_link_sets_new_password_once_and_logs_out_devices(self):
        self.ask('staff1@example.com')
        uid, token = self.link_from_email()

        check = self.client.get('/api/auth/password-reset/confirm/', {'uid': uid, 'token': token})
        self.assertEqual(check.status_code, 200)
        self.assertEqual(check.data['username'], 'staff1')

        body = {'uid': uid, 'token': token, 'new_password': 'NewPassw0rd!2', 'confirm_password': 'NewPassw0rd!2'}
        response = self.client.post('/api/auth/password-reset/confirm/', body, format='json')
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewPassw0rd!2'))
        self.assertFalse(Token.objects.filter(user=self.user).exists())
        self.assertIn('reset their password', Log.objects.latest('timestamp').details)

        login = self.client.post('/api/auth/login/', {'username': 'staff1', 'password': 'NewPassw0rd!2'}, format='json')
        self.assertEqual(login.status_code, 200)

        again = self.client.post('/api/auth/password-reset/confirm/', body, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertIn('invalid, already used or expired', again.data['error'])

    def test_wrong_or_broken_link_is_refused(self):
        for uid, token in [('bad', 'bad'), ('', ''), ('MQ', 'abc-123')]:
            response = self.client.get('/api/auth/password-reset/confirm/', {'uid': uid, 'token': token})
            self.assertEqual(response.status_code, 400)

    @override_settings(PASSWORD_RESET_TIMEOUT=0)
    def test_expired_link_is_refused(self):
        self.ask('staff1@example.com')
        uid, token = self.link_from_email()
        import time
        time.sleep(1)
        response = self.client.get('/api/auth/password-reset/confirm/', {'uid': uid, 'token': token})
        self.assertEqual(response.status_code, 400)

    def test_password_rules_and_mismatch(self):
        self.ask('staff1@example.com')
        uid, token = self.link_from_email()
        url = '/api/auth/password-reset/confirm/'
        mismatch = self.client.post(url, {'uid': uid, 'token': token, 'new_password': 'NewPassw0rd!2',
                                          'confirm_password': 'Other'}, format='json')
        self.assertEqual(mismatch.status_code, 400)
        self.assertEqual(mismatch.data['confirm_password'], ['Passwords do not match.'])
        weak = self.client.post(url, {'uid': uid, 'token': token, 'new_password': '123',
                                      'confirm_password': '123'}, format='json')
        self.assertEqual(weak.status_code, 400)
        self.assertTrue(weak.data['new_password'])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('OldPassw0rd!'))

    def test_requests_are_rate_limited(self):
        statuses = [self.ask('nobody@example.com').status_code for _ in range(21)]
        self.assertEqual(statuses[:20], [200] * 20)
        self.assertEqual(statuses[20], 429)
