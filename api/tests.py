from datetime import timedelta
from decimal import Decimal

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

    def test_boarded_is_locked(self):
        ticket = self.make_ticket(boarding_status='BOARDED')
        response = self.patch_status(ticket, 'CANCELLED')
        self.assertEqual(response.status_code, 400)

    def test_scanner_still_boards(self):
        ticket = self.make_ticket()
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
