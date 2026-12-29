import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from api.models import FerryBoat, Passenger, Ticket, Trip
from authentication.models import Account
from website.models import Advisory, Booking, BookingRequest, FAQ, LegalPage
from website.payments import PaymentError
from website.services import SYSTEM_USERNAME

PUBLIC = '/api/public'


@override_settings(DEBUG=True, PAYMENT_GATEWAY='test', BOOKING_HOLD_MINUTES=15,
                   ONLINE_BOOKING_CUTOFF_MINUTES=60, WEBSITE_URL='http://site.test',
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class WebsiteTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = Account.objects.create_user(username='staff1', password='test-only-pass')
        self.boat = FerryBoat.objects.create(name='KCQ Express 1', capacity=40)
        self.dep = timezone.now() + timedelta(days=1)
        self.trip = self.make_trip('Ormoc', 'Camotes', self.dep, seats=4)
        self.back = self.make_trip('Camotes', 'Ormoc', self.dep + timedelta(hours=5), seats=4)
        self.client = APIClient()

    def make_trip(self, origin, destination, dep, seats=4):
        return Trip.objects.create(ferry_boat=self.boat, origin=origin, destination=destination,
                                   departure_time=dep, arrival_time=dep + timedelta(hours=2),
                                   available_seats=seats, created_by=self.staff)

    def book(self, passengers=None, trip=None, return_trip=None, **extra):
        body = {
            'trip_id': (trip or self.trip).id,
            'passengers': passengers or [{'name': 'Juan Dela Cruz', 'age_group': 'adult'}],
            'contact': {'email': 'juan@example.com', 'mobile': '0917 123 4567'},
            'agree_terms': True,
        }
        if return_trip:
            body['return_trip_id'] = return_trip.id
        body.update(extra)
        return self.client.post(f'{PUBLIC}/bookings/', body, format='json')

    def keyed(self, key):
        return {'HTTP_X_BOOKING_KEY': key}


class SearchTests(WebsiteTestBase):
    def test_search_lists_trips_with_seats(self):
        day = timezone.localtime(self.dep).date().isoformat()
        r = self.client.get(f'{PUBLIC}/trips/', {'origin': 'ormoc', 'destination': 'Camotes', 'date': day})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.data['trips']), 1)
        trip = r.data['trips'][0]
        self.assertEqual(trip['seats_left'], 4)
        self.assertEqual(trip['state'], 'available')
        self.assertEqual(len(r.data['dates']), 7)

    def test_suspended_trip_cannot_be_booked(self):
        a = Advisory.objects.create(title='Rough seas', severity=Advisory.SUSPENDED, summary='x')
        a.trips.add(self.trip)
        r = self.book()
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.data['code'], 'trip_suspended')

    def test_trip_inside_cutoff_is_closed(self):
        soon = self.make_trip('Ormoc', 'Camotes', timezone.now() + timedelta(minutes=30))
        r = self.book(trip=soon)
        self.assertEqual(r.data['code'], 'trip_closed')

    def test_site_endpoint(self):
        r = self.client.get(f'{PUBLIC}/site/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['fares']['base'], '480.00')
        names = [p['name'] for p in r.data['ports']]
        self.assertEqual(names, ['Camotes', 'Ormoc'])
        infant = next(t for t in r.data['fares']['types'] if t['code'] == 'infant')
        self.assertEqual(infant['price'], '0.00')

    def test_site_connections_list_only_routes_with_upcoming_trips(self):
        self.make_trip('Bokok', 'Ormoc', self.dep)
        self.make_trip(' esperanza ', 'Ormoc', self.dep)  # names are matched like `ports`
        self.make_trip('Esperanza', 'Ormoc', self.dep + timedelta(days=1))
        self.make_trip('Ormoc', 'Esperanza', self.dep)
        self.make_trip('Ormoc', 'Bokok', timezone.now() - timedelta(days=1))  # already left
        r = self.client.get(f'{PUBLIC}/site/')
        pairs = [(c['origin'], c['destination']) for c in r.data['connections']]
        self.assertIn(('Bokok', 'Ormoc'), pairs)
        self.assertNotIn(('Ormoc', 'Bokok'), pairs)
        # Each pair once, spelled exactly as in `ports`.
        port_names = {p['name'] for p in r.data['ports']}
        self.assertTrue(all(o in port_names and d in port_names for o, d in pairs), pairs)
        self.assertEqual([(o.lower(), d.lower()) for o, d in pairs],
                         [('bokok', 'ormoc'), ('camotes', 'ormoc'), ('esperanza', 'ormoc'),
                          ('ormoc', 'camotes'), ('ormoc', 'esperanza')])
        self.assertNotIn(('bokok', 'esperanza'), [(o.lower(), d.lower()) for o, d in pairs])


class BookingTests(WebsiteTestBase):
    def test_booking_holds_seats_and_prices_by_type(self):
        r = self.book([{'name': 'Juan Dela Cruz', 'age_group': 'adult', 'seat': '3'},
                       {'name': 'Ana Dela Cruz', 'age_group': 'child'},
                       {'name': 'Bea Dela Cruz', 'age_group': 'infant'}])
        self.assertEqual(r.status_code, 201, r.data)
        b = r.data['booking']
        self.assertEqual(b['status'], 'PENDING_PAYMENT')
        self.assertEqual(b['total_amount'], '720.00')  # 480 + 240 + 0
        self.assertEqual([p['seats']['OUT'] for p in b['passengers']], ['3', '1', '2'])
        seats = self.client.get(f'{PUBLIC}/trips/{self.trip.id}/seats/').data
        self.assertEqual(seats['taken'], ['1', '2', '3'])

    def test_held_seat_blocks_others_online_and_at_the_counter(self):
        self.book([{'name': 'Juan', 'age_group': 'adult', 'seat': '2'}])
        r = self.book([{'name': 'Pedro', 'age_group': 'adult', 'seat': '2'}])
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.data['code'], 'seat_taken')
        # Staff app
        staff = APIClient()
        staff.force_authenticate(self.staff)
        booked = staff.get(f'/api/trips/{self.trip.id}/booked-seats/').data['booked_seats']
        self.assertIn('2', booked)
        passenger = Passenger.objects.create(name='Walk-in')
        r = staff.post('/api/tickets/', {
            'trip_id': self.trip.id, 'passenger_id': passenger.id, 'ticket_number': 'C-1', 'seat_number': '2',
            'age_group': 'adult', 'payment_method': 'CASH', 'cash_amount': 480,
        }, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('booked online', str(r.data))

    def test_children_need_an_adult(self):
        r = self.book([{'name': 'Ana', 'age_group': 'child'}])
        self.assertEqual(r.status_code, 400)

    def test_terms_must_be_accepted(self):
        r = self.book(agree_terms=False)
        self.assertEqual(r.data['field'], 'agree_terms')

    def test_not_enough_seats(self):
        r = self.book([{'name': f'P{i}', 'age_group': 'adult'} for i in range(5)])
        self.assertEqual(r.status_code, 409)

    def test_booking_needs_its_key(self):
        ref = self.book().data['booking']['reference']
        self.assertEqual(self.client.get(f'{PUBLIC}/bookings/{ref}/').status_code, 404)
        self.assertEqual(self.client.get(f'{PUBLIC}/bookings/{ref}/', **self.keyed('wrong')).status_code, 404)

    def test_expired_hold_frees_seats_and_refuses_payment(self):
        r = self.book([{'name': 'Juan', 'age_group': 'adult', 'seat': '1'}])
        ref, key = r.data['booking']['reference'], r.data['access_key']
        Booking.objects.filter(reference=ref).update(hold_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(f'{PUBLIC}/trips/{self.trip.id}/seats/').data['taken'], [])
        r = self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': 'gcash'}, format='json', **self.keyed(key))
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.data['code'], 'hold_expired')
        r = self.client.get(f'{PUBLIC}/bookings/{ref}/', **self.keyed(key))
        self.assertEqual(r.data['status'], 'EXPIRED')

    def test_cancel_releases_the_hold(self):
        r = self.book([{'name': 'Juan', 'age_group': 'adult', 'seat': '1'}])
        ref, key = r.data['booking']['reference'], r.data['access_key']
        self.client.post(f'{PUBLIC}/bookings/{ref}/cancel/', **self.keyed(key))
        self.assertEqual(self.client.get(f'{PUBLIC}/trips/{self.trip.id}/seats/').data['taken'], [])


class PaymentTests(WebsiteTestBase):
    def pay(self, passengers=None, return_trip=None, method='gcash'):
        r = self.book(passengers, return_trip=return_trip)
        ref, key = r.data['booking']['reference'], r.data['access_key']
        r = self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': method}, format='json', **self.keyed(key))
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['checkout_url'], f'http://site.test/pay/test/{ref}')
        # Run the after-commit e-ticket email the way a real request would.
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(f'{PUBLIC}/bookings/{ref}/test-pay/', {'result': 'paid'}, format='json',
                                 **self.keyed(key))
        return ref, key, r

    def test_website_and_counter_share_seats_across_routes_on_one_sailing(self):
        sibling = self.make_trip('Esperanza', self.trip.destination, self.dep + timedelta(hours=1))
        Trip.objects.filter(pk__in=[self.trip.pk, sibling.pk]).update(sailing_group=uuid4())

        staff = APIClient()
        staff.force_authenticate(self.staff)
        passenger = Passenger.objects.create(name='Counter Passenger')

        def sell(seat, number, trip=None, auto_assign=False):
            return staff.post('/api/tickets/', {
                'trip_id': (trip or self.trip).pk, 'passenger_id': passenger.pk, 'seat_number': seat,
                'ticket_number': number, 'age_group': 'adult', 'payment_method': 'CASH', 'cash_amount': 480,
                'auto_assign_seat': auto_assign,
            }, format='json')

        def seats(trip):
            return self.client.get(f'{PUBLIC}/trips/{trip.pk}/seats/').data['taken']

        held = self.book([{'name': 'First Passenger', 'age_group': 'adult', 'seat': '2'}], trip=sibling)
        self.assertEqual(held.status_code, 201)
        self.assertEqual(seats(self.trip), ['2'])
        self.assertEqual(staff.get(f'/api/trips/{self.trip.pk}/booked-seats/').data['booked_seats'], ['2'])
        self.assertEqual(sell('2', 'COUNTER-1').status_code, 400)
        rejected = self.book([{'name': 'Second Passenger', 'age_group': 'adult', 'seat': '2'}])
        self.assertEqual(rejected.data['code'], 'seat_taken')

        ref, key = held.data['booking']['reference'], held.data['access_key']
        self.client.post(f'{PUBLIC}/bookings/{ref}/cancel/', **self.keyed(key))
        self.assertEqual(sell('2', 'COUNTER-1').status_code, 201)
        self.assertEqual(seats(sibling), ['2'])

        _, _, confirmed = self.pay([{'name': 'Paid Passenger', 'age_group': 'adult', 'seat': '1'}])
        self.assertEqual(confirmed.data['status'], Booking.CONFIRMED)
        self.assertEqual(seats(sibling), ['1', '2'])
        self.assertEqual(seats(self.back), [])
        self.assertEqual(sell('1', 'COUNTER-2', sibling).status_code, 400)
        self.assertEqual(sell('5', 'COUNTER-2').status_code, 400)
        final_hold = self.book([{'name': 'Pending Passenger', 'age_group': 'adult', 'seat': '3'}], trip=sibling)
        self.assertEqual(final_hold.status_code, 201)
        auto_sale = sell('', 'COUNTER-2', auto_assign=True)
        self.assertEqual(auto_sale.status_code, 201, auto_sale.data)
        self.assertEqual(auto_sale.data['seat_number'], '4')
        self.assertEqual(seats(sibling), ['1', '2', '3', '4'])
        sold_out = sell('', 'COUNTER-3', sibling, auto_assign=True)
        self.assertEqual(sold_out.status_code, 400)
        self.assertIn('No seats are available', str(sold_out.data))

    def test_staff_feed_only_lists_confirmed_bookings_with_issued_tickets(self):
        url = '/api/booking-notifications/'
        self.assertEqual(self.client.get(url).status_code, 401)
        staff = APIClient()
        token = Token.objects.create(user=self.staff)
        staff.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')

        self.assertEqual(self.book().status_code, 201)
        self.assertEqual(staff.get(url).data, [])

        ref, key, response = self.pay(return_trip=self.back)
        self.assertEqual(response.data['status'], Booking.CONFIRMED)
        self.client.post(f'{PUBLIC}/bookings/{ref}/test-pay/', {'result': 'paid'}, format='json', **self.keyed(key))
        feed = staff.get(url)
        self.assertEqual(feed.status_code, 200)
        self.assertIn('no-store', feed['Cache-Control'])
        self.assertEqual(len(feed.data), 1)
        notification = feed.data[0]
        self.assertEqual(set(notification), {'reference', 'paid_at', 'origin', 'destination', 'ticket_count'})
        self.assertEqual(notification['reference'], ref)
        self.assertEqual(notification['origin'], 'Ormoc')
        self.assertEqual(notification['destination'], 'Camotes')
        self.assertEqual(notification['ticket_count'], 2)

    def test_paid_booking_becomes_staff_tickets(self):
        ref, key, r = self.pay([{'name': 'Juan', 'age_group': 'adult'}, {'name': 'Lola', 'age_group': 'senior'}],
                               return_trip=self.back)
        self.assertEqual(r.data['status'], 'CONFIRMED')
        self.assertEqual(r.data['total_amount'], '1728.00')  # (480 + 384) x 2 trips
        self.assertEqual(len(r.data['tickets']), 4)
        tickets = Ticket.objects.filter(ticket_number__startswith=ref).order_by('ticket_number')
        self.assertEqual([t.ticket_number for t in tickets], [f'{ref}-{n}' for n in range(1, 5)])
        self.assertEqual(sorted(str(t.price) for t in tickets), ['384.00', '384.00', '480.00', '480.00'])
        self.assertTrue(all(t.created_by.username == SYSTEM_USERNAME for t in tickets))
        self.assertTrue(all(t.payment_method == 'GCASH' for t in tickets))
        # Same person on both trips = one passenger record
        self.assertEqual(Passenger.objects.filter(name='Juan').count(), 1)
        # E-ticket email with a QR per ticket
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['juan@example.com'])
        self.assertEqual(len(mail.outbox[0].attachments), 4)

    def test_eticket_email_has_both_templates_and_plain_names(self):
        ref, key, r = self.pay([{'name': "Ana O'Neil", 'age_group': 'adult'}])
        email = mail.outbox[0]
        self.assertIn(ref, email.subject)
        self.assertIn("Ana O'Neil", email.body)  # plain text is not HTML-escaped
        self.assertNotIn('&#x27;', email.body)
        html = email.alternatives[0][0]
        self.assertEqual(email.alternatives[0][1], 'text/html')
        self.assertIn('Your booking is confirmed', html)
        self.assertIn('Ana O&#x27;Neil', html)  # the HTML version still escapes

    def test_confirm_is_idempotent(self):
        ref, key, _ = self.pay()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f'{PUBLIC}/bookings/{ref}/test-pay/', {'result': 'paid'}, format='json',
                             **self.keyed(key))
        self.assertEqual(Ticket.objects.filter(ticket_number__startswith=ref).count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_scanner_boards_an_online_ticket(self):
        ref, key, r = self.pay()
        staff = APIClient()
        staff.force_authenticate(self.staff)
        number = r.data['tickets'][0]['ticket_number']
        Trip.objects.filter(pk=self.trip.pk).update(departure_time=timezone.now() + timedelta(hours=1))
        scan = staff.post('/api/tickets/validate-scan/', {'ticket_number': number}, format='json')
        self.assertTrue(scan.data['valid'])
        r = self.client.get(f'{PUBLIC}/bookings/{ref}/', **self.keyed(key))
        self.assertTrue(r.data['used'])

    def test_lookup_by_reference_and_email_or_mobile(self):
        ref, _, _ = self.pay()
        r = self.client.post(f'{PUBLIC}/bookings/lookup/', {'reference': ref.lower(), 'contact': 'JUAN@example.com'},
                             format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['access_key'])
        r = self.client.post(f'{PUBLIC}/bookings/lookup/', {'reference': ref, 'contact': '+63 917 123 4567'},
                             format='json')
        self.assertEqual(r.status_code, 200)
        r = self.client.post(f'{PUBLIC}/bookings/lookup/', {'reference': ref, 'contact': 'other@example.com'},
                             format='json')
        self.assertEqual(r.status_code, 404)

    def test_lookup_by_ticket_number_still_requires_booking_contact(self):
        ref, _, paid = self.pay()
        ticket_number = paid.data['tickets'][0]['ticket_number']
        r = self.client.post(f'{PUBLIC}/bookings/lookup/',
                             {'reference': ticket_number.lower(), 'contact': '+63 917 123 4567'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['booking']['reference'], ref)
        r = self.client.post(f'{PUBLIC}/bookings/lookup/',
                             {'reference': ticket_number, 'contact': 'other@example.com'}, format='json')
        self.assertEqual(r.status_code, 404)

    def test_paid_after_seat_was_resold_moves_seat(self):
        r = self.book([{'name': 'Juan', 'age_group': 'adult', 'seat': '1'}])
        ref, key = r.data['booking']['reference'], r.data['access_key']
        self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': 'card'}, format='json', **self.keyed(key))
        Booking.objects.filter(reference=ref).update(hold_expires_at=timezone.now() - timedelta(seconds=1))
        Ticket.objects.create(trip=self.trip, passenger=Passenger.objects.create(name='Walk-in'),
                              ticket_number='C-9', seat_number='1', age_group='adult', created_by=self.staff)
        r = self.client.post(f'{PUBLIC}/bookings/{ref}/test-pay/', {'result': 'paid'}, format='json', **self.keyed(key))
        self.assertEqual(r.data['status'], 'CONFIRMED')
        self.assertEqual(r.data['tickets'][0]['seat_number'], '2')

    def test_suspended_booking_can_request_refund(self):
        ref, key, _ = self.pay()
        Advisory.objects.create(title='Rough seas', severity=Advisory.SUSPENDED, summary='x').trips.add(self.trip)
        r = self.client.get(f'{PUBLIC}/bookings/{ref}/', **self.keyed(key))
        self.assertEqual(r.data['suspension']['title'], 'Rough seas')
        r = self.client.post(f'{PUBLIC}/bookings/{ref}/requests/', {'kind': 'refund'}, format='json',
                             **self.keyed(key))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(BookingRequest.objects.get().kind, 'REFUND')

    def test_test_pay_is_off_without_debug(self):
        r = self.book()
        ref, key = r.data['booking']['reference'], r.data['access_key']
        with self.settings(DEBUG=False):
            r = self.client.post(f'{PUBLIC}/bookings/{ref}/test-pay/', {'result': 'paid'}, format='json',
                                 **self.keyed(key))
        self.assertEqual(r.status_code, 404)
        self.assertFalse(Ticket.objects.filter(ticket_number__startswith=ref).exists())


@override_settings(PAYMENT_GATEWAY='paymongo', PAYMONGO_SECRET_KEY='sk_test_x', PAYMONGO_WEBHOOK_SECRET='whsk_test')
class PayMongoTests(WebsiteTestBase):
    def signed(self, body, secret='whsk_test'):
        raw = json.dumps(body).encode()
        sig = hmac.new(secret.encode(), b'1700000000.' + raw, hashlib.sha256).hexdigest()
        return raw, f't=1700000000,te={sig},li='

    def test_checkout_and_webhook_confirm(self):
        r = self.book()
        ref, key = r.data['booking']['reference'], r.data['access_key']
        created = {'data': {'id': 'cs_123', 'attributes': {'checkout_url': 'https://checkout.paymongo.com/cs_123'}}}
        with mock.patch('website.payments.PayMongoGateway._request', return_value=created) as req:
            r = self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': 'paymaya'}, format='json',
                                 **self.keyed(key))
        self.assertEqual(r.data['checkout_url'], 'https://checkout.paymongo.com/cs_123')
        sent = req.call_args.args[2]['data']['attributes']
        self.assertEqual(sent['line_items'][0]['amount'], 48000)
        self.assertEqual(sent['payment_method_types'], ['paymaya'])

        event = {'data': {'attributes': {'type': 'checkout_session.payment.paid', 'livemode': False,
                                         'data': {'id': 'cs_123', 'attributes': {'reference_number': ref}}}}}
        session = {'data': {'attributes': {'payments': [
            {'id': 'pay_abc', 'attributes': {'status': 'paid', 'source': {'type': 'paymaya'}}}]}}}
        raw, header = self.signed(event)
        _, forged = self.signed(event, secret='someone-else')
        with mock.patch('website.payments.PayMongoGateway._request', return_value=session):
            bad = self.client.generic('POST', f'{PUBLIC}/payments/paymongo/webhook/', raw,
                                      content_type='application/json', HTTP_PAYMONGO_SIGNATURE=forged)
            self.assertEqual(bad.status_code, 401)
            ok = self.client.generic('POST', f'{PUBLIC}/payments/paymongo/webhook/', raw,
                                     content_type='application/json', HTTP_PAYMONGO_SIGNATURE=header)
        self.assertEqual(ok.status_code, 200)
        booking = Booking.objects.get(reference=ref)
        self.assertEqual(booking.status, Booking.CONFIRMED)
        self.assertEqual(booking.payment_reference, 'pay_abc')
        self.assertEqual(Ticket.objects.get(ticket_number=f'{ref}-1').payment_method, 'MAYA')

    def test_status_poll_confirms_when_webhook_is_missed(self):
        r = self.book()
        ref, key = r.data['booking']['reference'], r.data['access_key']
        Booking.objects.filter(reference=ref).update(checkout_session_id='cs_9', payment_gateway='paymongo',
                                                     payment_method='card')
        session = {'data': {'attributes': {'payments': [
            {'id': 'pay_9', 'attributes': {'status': 'paid', 'source': {'type': 'card'}}}]}}}
        with mock.patch('website.payments.PayMongoGateway._request', return_value=session):
            r = self.client.get(f'{PUBLIC}/bookings/{ref}/', **self.keyed(key))
        self.assertEqual(r.data['status'], 'CONFIRMED')
        self.assertEqual(Ticket.objects.get(ticket_number=f'{ref}-1').payment_method, 'CARD')

    @override_settings(PAYMONGO_LOCAL_SANDBOX=True, PAYMONGO_WEBHOOK_SECRET='', PAYMONGO_PAYMENT_METHODS=('qrph',))
    def test_qrph_sandbox_reconciles_on_return_and_records_ticket_payment(self):
        site = self.client.get(f'{PUBLIC}/site/').data['booking']
        self.assertTrue(site['paymongo_test_mode'])
        self.assertEqual(site['methods'], [{'code': 'qrph', 'label': 'QR Ph'}])
        booking = self.book()
        ref, key = booking.data['booking']['reference'], booking.data['access_key']
        with mock.patch('website.payments.PayMongoGateway._request', return_value={
            'data': {'id': 'cs_qrph', 'attributes': {'checkout_url': 'https://checkout.paymongo.com/cs_qrph'}}
        }) as request:
            response = self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': 'qrph'}, format='json',
                                        **self.keyed(key))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(request.call_args.args[2]['data']['attributes']['payment_method_types'], ['qrph'])
        with mock.patch('website.payments.PayMongoGateway._request', return_value={
            'data': {'attributes': {'payment_intent': {'id': 'pi_qrph', 'attributes': {'status': 'succeeded'}}}}
        }):
            response = self.client.get(f'{PUBLIC}/bookings/{ref}/', **self.keyed(key))
        self.assertEqual(response.data['status'], 'CONFIRMED')
        self.assertEqual(Ticket.objects.get(ticket_number=f'{ref}-1').payment_method, 'QRPH')

    def test_same_method_reuses_open_checkout(self):
        booking = self.book()
        ref, key = booking.data['booking']['reference'], booking.data['access_key']
        url = 'https://checkout.paymongo.com/cs_existing'
        Booking.objects.filter(reference=ref).update(checkout_session_id='cs_existing', payment_gateway='paymongo',
                                                     payment_method='card')
        session = {'data': {'attributes': {'status': 'active', 'checkout_url': url}}}
        with mock.patch('website.payments.PayMongoGateway._request', return_value=session) as request:
            response = self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': 'card'}, format='json',
                                        **self.keyed(key))
        self.assertEqual(response.data['checkout_url'], url)
        request.assert_called_once_with('GET', '/checkout_sessions/cs_existing')

    def test_cannot_switch_method_while_original_payment_is_processing(self):
        booking = self.book()
        ref, key = booking.data['booking']['reference'], booking.data['access_key']
        Booking.objects.filter(reference=ref).update(checkout_session_id='cs_processing', payment_gateway='paymongo',
                                                     payment_method='gcash')
        with (mock.patch('website.payments.PayMongoGateway.fetch_status', return_value={'status': 'pending'}),
              mock.patch('website.payments.PayMongoGateway.expire_checkout', side_effect=PaymentError),
              mock.patch('website.payments.PayMongoGateway.create_checkout') as create):
            response = self.client.post(f'{PUBLIC}/bookings/{ref}/pay/', {'method': 'card'}, format='json',
                                        **self.keyed(key))
        self.assertEqual(response.status_code, 409)
        create.assert_not_called()
        self.assertEqual(Booking.objects.get(reference=ref).checkout_session_id, 'cs_processing')

    def test_expiry_closes_abandoned_checkout(self):
        booking = self.book()
        ref = booking.data['booking']['reference']
        Booking.objects.filter(reference=ref).update(checkout_session_id='cs_abandoned', payment_gateway='paymongo',
                                                     hold_expires_at=timezone.now() - timedelta(seconds=1))
        with (mock.patch('website.payments.PayMongoGateway.fetch_status', return_value={'status': 'pending'}),
              mock.patch('website.payments.PayMongoGateway.expire_checkout') as expire):
            call_command('expire_website_checkouts')
        expire.assert_called_once()
        expired = Booking.objects.get(reference=ref)
        self.assertEqual(expired.status, Booking.EXPIRED)
        self.assertEqual(expired.checkout_session_id, '')


@override_settings(PAYMENT_GATEWAY='')
class PaymentsOffTests(WebsiteTestBase):
    def test_no_gateway_means_no_online_booking(self):
        r = self.book()
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.data['code'], 'payments_off')
        self.assertEqual(self.client.get(f'{PUBLIC}/site/').data['booking']['gateway'], 'none')

    @override_settings(PAYMENT_GATEWAY='test', DEBUG=False)
    def test_test_gateway_needs_debug(self):
        self.assertEqual(self.book().status_code, 503)


class ContentTests(WebsiteTestBase):
    def test_seeded_content_is_served(self):
        from django.core.management import call_command
        call_command('seed_website', stdout=open('nul' if __import__('os').name == 'nt' else '/dev/null', 'w'))
        self.assertTrue(FAQ.objects.exists())
        faqs = self.client.get(f'{PUBLIC}/faqs/').data['categories']
        self.assertEqual(len(faqs), 6)
        page = self.client.get(f'{PUBLIC}/pages/privacy/').data
        self.assertEqual(page['title'], 'Privacy notice')
        self.assertTrue(page['sections'][0]['paragraphs'])
        self.assertEqual(LegalPage.objects.count(), 3)
