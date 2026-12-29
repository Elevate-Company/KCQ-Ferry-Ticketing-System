from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from authentication.models import Account
from api.models import FerryBoat, Log, Passenger, Ticket, Trip


class TicketTestBase(TestCase):
    def setUp(self):
        self.user = Account.objects.create_user(username='staff1', password='test-only-pass')
        self.boat = FerryBoat.objects.create(name='KCQ Express I', capacity=40)
        departure = timezone.now() + timedelta(days=1)
        self.trip = Trip.objects.create(
            ferry_boat=self.boat, origin='Batangas', destination='Calapan',
            departure_time=departure, arrival_time=departure + timedelta(hours=2, minutes=30),
            available_seats=40, created_by=self.user,
        )
        self.passenger = Passenger.objects.create(name='Juan Dela Cruz')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._seat = 0

    def make_ticket(self, age_group='adult', **extra):
        self._seat += 1
        return Ticket.objects.create(
            trip=self.trip, passenger=self.passenger, ticket_number=f'T-{self._seat}',
            seat_number=str(self._seat), age_group=age_group, created_by=self.user, **extra,
        )


class FareTests(TicketTestBase):
    def test_fare_by_age_group(self):
        expected = {
            'adult': ('480.00', '0.00'),
            'student': ('384.00', '96.00'),
            'senior': ('384.00', '96.00'),
            'child': ('240.00', '240.00'),
            'infant': ('0.00', '480.00'),
        }
        for age_group, (price, discount) in expected.items():
            with self.subTest(age_group=age_group):
                ticket = self.make_ticket(age_group)
                self.assertEqual(ticket.price, Decimal(price))
                self.assertEqual(ticket.discount, Decimal(discount))

    def test_server_ignores_a_posted_price(self):
        # Checkout used to send 400 for infants because `0 || 400` is 400.
        ticket = self.make_ticket('infant', price=Decimal('400.00'), discount=Decimal('40.00'))
        self.assertEqual(ticket.price, Decimal('0.00'))

    def test_later_saves_keep_the_price_paid(self):
        ticket = self.make_ticket('adult')
        Ticket.objects.filter(pk=ticket.pk).update(price=Decimal('360.00'))  # e.g. an older fare
        ticket.refresh_from_db()
        ticket.boarding_status = 'CANCELLED'
        ticket.save()
        ticket.refresh_from_db()
        self.assertEqual(ticket.price, Decimal('360.00'))


class BoardingStatusTests(TicketTestBase):
    def patch_status(self, ticket, new_status):
        return self.client.patch(
            f'/api/passengers/{self.passenger.id}/update-ticket-boarding-status/',
            {'boarding_status': new_status, 'ticket_number': ticket.ticket_number},
            format='json',
        )

    def test_cannot_board_by_hand(self):
        for start in ('NOT_BOARDED', 'CANCELLED'):
            with self.subTest(start=start):
                ticket = self.make_ticket(boarding_status=start)
                response = self.patch_status(ticket, 'BOARDED')
                self.assertEqual(response.status_code, 400)
                ticket.refresh_from_db()
                self.assertEqual(ticket.boarding_status, start)

    def test_can_cancel_by_hand(self):
        ticket = self.make_ticket()
        response = self.patch_status(ticket, 'CANCELLED')
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.boarding_status, 'CANCELLED')

    def test_cancelling_gives_the_seat_back(self):
        from website.services import seats_left
        ticket = self.make_ticket()
        self.assertEqual(seats_left(self.trip), 39)
        self.patch_status(ticket, 'CANCELLED')
        self.assertEqual(seats_left(self.trip), 40)
        booked = self.client.get(f'/api/trips/{self.trip.id}/booked-seats/').data['booked_seats']
        self.assertNotIn(ticket.seat_number, booked)
        self.assertEqual(self.client.get('/api/trips/seats-left/').data[self.trip.id], 40)

        # The same seat can be sold again.
        response = self.client.post('/api/tickets/', {
            'trip_id': self.trip.id, 'passenger_id': self.passenger.id, 'ticket_number': 'RESOLD-1',
            'seat_number': ticket.seat_number, 'age_group': 'adult', 'payment_method': 'CASH', 'cash_amount': 480,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(seats_left(self.trip), 39)

    def test_cannot_restore_a_cancelled_ticket_whose_seat_was_resold(self):
        ticket = self.make_ticket(boarding_status='CANCELLED')
        Ticket.objects.create(trip=self.trip, passenger=self.passenger, ticket_number='RESOLD-2',
                              seat_number=ticket.seat_number, age_group='adult', created_by=self.user)
        response = self.patch_status(ticket, 'NOT_BOARDED')
        self.assertEqual(response.status_code, 400)
        self.assertIn('sold again', response.data['detail'])
        ticket.refresh_from_db()
        self.assertEqual(ticket.boarding_status, 'CANCELLED')

        response = self.client.patch(f'/api/tickets/{ticket.ticket_number}/', {'boarding_status': 'NOT_BOARDED'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_can_restore_a_cancelled_ticket_when_its_seat_is_free(self):
        ticket = self.make_ticket(boarding_status='CANCELLED')
        response = self.patch_status(ticket, 'NOT_BOARDED')
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.boarding_status, 'NOT_BOARDED')

    def test_boarded_is_locked(self):
        ticket = self.make_ticket(boarding_status='BOARDED')
        response = self.patch_status(ticket, 'CANCELLED')
        self.assertEqual(response.status_code, 400)

    def scan(self, ticket, departure):
        Trip.objects.filter(pk=self.trip.pk).update(departure_time=departure)
        response = self.client.post('/api/tickets/validate-scan/', {'ticket_number': ticket.ticket_number}, format='json')
        ticket.refresh_from_db()
        return response

    def test_scanner_refuses_a_ticket_for_another_day(self):
        ticket = self.make_ticket()
        for days in (2, -2):
            with self.subTest(days=days):
                response = self.scan(ticket, timezone.now() + timedelta(days=days))
                self.assertFalse(response.data['valid'])
                self.assertIn('This ticket is for', response.data['message'])
                self.assertEqual(ticket.boarding_status, 'NOT_BOARDED')
        self.assertTrue(self.scan(ticket, timezone.now()).data['valid'])
        self.assertEqual(ticket.boarding_status, 'BOARDED')

    def test_scan_day_is_the_manila_day(self):
        def at(day, hour, minute=0):
            return timezone.make_aware(datetime(2026, 12, day, hour, minute))

        for now, departure, allowed in [
            (at(17, 5), at(17, 23), True),       # same day in Manila, different day in UTC
            (at(17, 23, 30), at(18, 0, 30), True),   # boarding before midnight
            (at(17, 18), at(18, 6), False),      # tomorrow morning's trip
        ]:
            with self.subTest(now=now, departure=departure), mock.patch('django.utils.timezone.now', return_value=now):
                ticket = self.make_ticket()
                self.assertEqual(self.scan(ticket, departure).data['valid'], allowed)

    def test_scanner_still_boards(self):
        ticket = self.make_ticket()
        Trip.objects.filter(pk=self.trip.pk).update(departure_time=timezone.now() + timedelta(hours=1))
        response = self.client.post('/api/tickets/validate-scan/', {'ticket_number': ticket.ticket_number}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['valid'])
        ticket.refresh_from_db()
        self.assertEqual(ticket.boarding_status, 'BOARDED')


class TicketDeleteRequestTests(TicketTestBase):
    def test_delete_logs_a_request_and_keeps_the_ticket(self):
        ticket = self.make_ticket()
        response = self.client.delete(
            f'/api/tickets/{ticket.ticket_number}/', {'reason': 'Wrong passenger selected'}, format='json'
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Ticket.objects.filter(pk=ticket.pk).exists())
        log = Log.objects.get(action='DELETE', model_name='Ticket')
        self.assertEqual(log.object_id, ticket.ticket_number)
        self.assertIn('Wrong passenger selected', log.details)

    def test_delete_needs_a_reason(self):
        ticket = self.make_ticket()
        response = self.client.delete(f'/api/tickets/{ticket.ticket_number}/', {'reason': '  '}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Log.objects.filter(model_name='Ticket').exists())


class IssueTicketApiTests(TicketTestBase):
    def test_staff_checkout_accepts_null_weight_without_baggage(self):
        response = self.client.post('/api/tickets/', {
            'trip_id': self.trip.id, 'passenger_id': self.passenger.id, 'ticket_number': 'NO-BAG-1',
            'seat_number': '5', 'age_group': 'adult', 'baggage_ticket': False, 'baggage_weight': None,
            'payment_method': 'CASH', 'cash_amount': 480,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data['baggage'])

    def test_staff_checkout_records_weight_when_baggage_is_selected(self):
        response = self.client.post('/api/tickets/', {
            'trip_id': self.trip.id, 'passenger_id': self.passenger.id, 'ticket_number': 'WITH-BAG-1',
            'seat_number': '5', 'age_group': 'adult', 'baggage_ticket': True, 'baggage_weight': '9.50',
            'payment_method': 'CASH', 'cash_amount': 605,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Decimal(response.data['baggage']['weight']), Decimal('9.50'))

    def test_infant_only_cash_sale(self):
        # What checkout posts for an infant: price 0, so cash received can be ₱0.00.
        response = self.client.post('/api/tickets/', {
            'trip_id': self.trip.id, 'passenger_id': self.passenger.id, 'ticket_number': 'INF-1',
            'seat_number': '5', 'age_group': 'infant', 'price': 0, 'discount': 480,
            'baggage_ticket': False, 'payment_method': 'CASH', 'cash_amount': 0,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Decimal(response.data['price']), Decimal('0.00'))
        self.assertEqual(Decimal(response.data['discount']), Decimal('480.00'))


class ListSpeedTests(TicketTestBase):
    """Lists must not run extra queries per row: that is what made the hosted backend slow."""

    def test_ticket_lists_use_one_query_for_the_tickets(self):
        for _ in range(5):
            self.make_ticket()
        with self.assertNumQueries(1):
            response = self.client.get('/api/tickets/')
        self.assertEqual(len(response.data), 5)
        self.assertEqual(response.data[0]['passenger']['name'], 'Juan Dela Cruz')
        with self.assertNumQueries(2):
            self.client.get(f'/api/tickets/by-trip/{self.trip.id}/')

    def test_passenger_list_counts_tickets(self):
        self.make_ticket()
        self.make_ticket()
        Passenger.objects.create(name='No Tickets')
        with self.assertNumQueries(1):
            response = self.client.get('/api/passengers/')
        self.assertEqual(response.data['total_passengers'], 2)
        self.assertEqual([p['ticket_count'] for p in response.data['passengers']], [2, 0])

    def test_seats_left_matches_each_trip(self):
        from website.models import Booking, BookingItem
        from website.services import seats_left

        def trip(group=None):
            return Trip.objects.create(
                ferry_boat=self.boat, origin='A', destination='B', departure_time=self.trip.departure_time,
                arrival_time=self.trip.arrival_time, available_seats=10, created_by=self.user, sailing_group=group)

        group = uuid4()
        first, second, alone = trip(group), trip(group), trip()
        Ticket.objects.create(trip=first, passenger=self.passenger, ticket_number='G-1', seat_number='1',
                              age_group='adult', created_by=self.user)
        now = timezone.now()
        for number, (target, minutes) in enumerate([(second, 10), (alone, 10), (alone, -10)], start=2):
            booking = Booking.objects.create(
                trip=target, contact_email='a@example.com', contact_mobile='09170000000', total_amount=480,
                hold_expires_at=now + timedelta(minutes=minutes), agreed_terms_at=now)
            BookingItem.objects.create(booking=booking, trip=target, passenger_index=1, passenger_name='A',
                                       age_group='adult', seat_number=str(number), price=480, discount=0)
        with self.assertNumQueries(4):
            response = self.client.get('/api/trips/seats-left/')
        self.assertEqual(response.data, {self.trip.id: 40, first.id: 8, second.id: 8, alone.id: 9})
        for t in (first, second, alone):
            self.assertEqual(response.data[t.id], seats_left(t))


class TripDeleteTests(TicketTestBase):
    def delete_trip(self, reason='Wrong date'):
        return self.client.delete(f'/api/trips/{self.trip.id}/', {'reason': reason}, format='json')

    def test_trip_with_tickets_is_not_deleted(self):
        self.make_ticket()
        self.make_ticket(boarding_status='CANCELLED')
        response = self.delete_trip()
        self.assertEqual(response.status_code, 400)
        self.assertIn('has 2 tickets', response.data['detail'])
        self.assertTrue(Trip.objects.filter(pk=self.trip.pk).exists())
        self.assertEqual(Ticket.objects.filter(trip=self.trip).count(), 2)

    def test_trip_with_an_online_booking_is_not_deleted(self):
        from website.models import Booking
        Booking.objects.create(
            trip=self.trip, contact_email='a@example.com', contact_mobile='09170000000', total_amount=480,
            hold_expires_at=timezone.now() + timedelta(minutes=10), agreed_terms_at=timezone.now())
        response = self.delete_trip()
        self.assertEqual(response.status_code, 400)
        self.assertIn('1 online booking', response.data['detail'])
        self.assertTrue(Trip.objects.filter(pk=self.trip.pk).exists())

    def test_empty_trip_is_deleted_and_logged(self):
        response = self.delete_trip('Typed the wrong date')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Trip.objects.filter(pk=self.trip.pk).exists())
        log = Log.objects.get(action='DELETE', model_name='Trip')
        self.assertIn('Reason: Typed the wrong date', log.details)
        self.assertEqual(log.user, self.user)


class TicketDateFilterTests(TicketTestBase):
    def sold_on(self, when):
        ticket = self.make_ticket()
        Ticket.objects.filter(pk=ticket.pk).update(created_at=when)
        return ticket.ticket_number

    def numbers(self, **params):
        response = self.client.get('/api/tickets/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return {t['ticket_number'] for t in response.data}

    def test_filters_by_the_day_sold_in_manila_time(self):
        manila = timezone.get_current_timezone()
        late = self.sold_on(datetime(2026, 12, 28, 23, 30, tzinfo=manila))   # 15:30 UTC, same Manila day
        early = self.sold_on(datetime(2026, 12, 29, 0, 30, tzinfo=manila))   # 16:30 UTC Dec 28, next Manila day
        older = self.sold_on(datetime(2026, 11, 3, 9, 0, tzinfo=manila))

        self.assertEqual(self.numbers(start_date='2026-12-28', end_date='2026-12-28'), {late})
        self.assertEqual(self.numbers(start_date='2026-12-01', end_date='2026-12-31'), {late, early})
        self.assertEqual(self.numbers(start_date='2026-01-01', end_date='2026-12-31'), {late, early, older})
        self.assertEqual(self.numbers(), {late, early, older})

    def test_bad_date_is_refused(self):
        response = self.client.get('/api/tickets/', {'start_date': 'yesterday'})
        self.assertEqual(response.status_code, 400)


class TripTimeTests(TicketTestBase):
    def post_trip(self, departure, arrival):
        return self.client.post('/api/trips/', {
            'ferry_boat': {'slug': self.boat.slug}, 'origin': 'Bokok', 'destination': 'Ormoc',
            'departure_time': departure.isoformat(), 'arrival_time': arrival.isoformat(), 'available_seats': 20,
        }, format='json')

    def test_new_trip_in_the_past_is_refused(self):
        start = timezone.now() - timedelta(hours=1)
        response = self.post_trip(start, start + timedelta(hours=2))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['departure_time'][0]), 'Departure time must be in the future.')

    def test_arrival_before_departure_is_refused(self):
        start = timezone.now() + timedelta(days=1)
        response = self.post_trip(start, start - timedelta(hours=1))
        self.assertEqual(response.status_code, 400)
        self.assertIn('arrival_time', response.data)

    def test_new_trip_in_the_future_is_saved(self):
        start = timezone.now() + timedelta(days=1)
        self.assertEqual(self.post_trip(start, start + timedelta(hours=2)).status_code, 201)

    def schedule(self, trip, departure, arrival):
        return self.client.patch(f'/api/trips/{trip.id}/', {
            'ferry_boat': {'slug': self.boat.slug},
            'departure_time': departure.isoformat(), 'arrival_time': arrival.isoformat(),
        }, format='json')

    def test_moving_a_trip_into_the_past_is_refused(self):
        start = timezone.now() - timedelta(hours=3)
        response = self.schedule(self.trip, start, start + timedelta(hours=2))
        self.assertEqual(response.status_code, 400)
        self.assertIn('departure_time', response.data)

    def test_a_trip_that_already_left_can_still_get_a_new_arrival_time(self):
        left = timezone.now() - timedelta(hours=1)
        Trip.objects.filter(pk=self.trip.pk).update(departure_time=left, arrival_time=left + timedelta(hours=2))
        self.trip.refresh_from_db()
        response = self.schedule(self.trip, self.trip.departure_time, left + timedelta(hours=3))
        self.assertEqual(response.status_code, 200, response.data)


class ActivityLogTests(TicketTestBase):
    def last_log(self):
        return Log.objects.order_by('-id').first()

    def test_adding_and_changing_a_trip_is_logged(self):
        start = timezone.now() + timedelta(days=2)
        response = self.client.post('/api/trips/', {
            'ferry_boat': {'slug': self.boat.slug}, 'origin': 'Bokok', 'destination': 'Ormoc',
            'departure_time': start.isoformat(), 'arrival_time': (start + timedelta(hours=2)).isoformat(),
            'available_seats': 20,
        }, format='json')
        trip_id = response.data['id']
        log = self.last_log()
        self.assertEqual((log.action, log.model_name, log.object_id), ('CREATE', 'Trip', str(trip_id)))
        self.assertIn('Added trip', log.details)

        later = start + timedelta(hours=1)
        self.client.patch(f'/api/trips/{trip_id}/', {
            'ferry_boat': {'slug': self.boat.slug}, 'departure_time': later.isoformat(),
            'arrival_time': (later + timedelta(hours=2)).isoformat(),
        }, format='json')
        log = self.last_log()
        self.assertEqual((log.action, log.model_name), ('UPDATE', 'Trip'))
        self.assertIn('departure', log.details)
        self.assertIn('→', log.details)

    def test_ticket_status_change_is_logged(self):
        ticket = self.make_ticket()
        self.client.patch(f'/api/passengers/{self.passenger.id}/update-ticket-boarding-status/',
                          {'boarding_status': 'CANCELLED', 'ticket_number': ticket.ticket_number}, format='json')
        log = self.last_log()
        self.assertEqual((log.action, log.model_name), ('UPDATE', 'Ticket'))
        self.assertIn('Not boarded → Cancelled', log.details)
        self.assertEqual(log.user, self.user)

    def test_adding_and_editing_a_passenger_is_logged(self):
        response = self.client.post('/api/passengers/', {'name': 'Maria Santos', 'phone': '09170000001'}, format='json')
        log = self.last_log()
        self.assertEqual((log.action, log.model_name, log.details), ('CREATE', 'Passenger', 'Added passenger Maria Santos'))
        self.client.patch(f"/api/passengers/{response.data['id']}/", {'phone': '09170000002'}, format='json')
        log = self.last_log()
        self.assertEqual((log.action, log.details), ('UPDATE', 'Updated passenger Maria Santos (phone)'))

    def test_logout_is_logged(self):
        response = self.client.post('/api/auth/logout/')
        self.assertEqual(response.status_code, 200)
        log = self.last_log()
        self.assertEqual((log.action, log.model_name), ('LOGOUT', 'Account'))
        self.assertIn('staff1 logged out', log.details)
