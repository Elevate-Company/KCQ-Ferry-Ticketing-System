"""
Booking rules for the public website: seat holds, fares, and turning a paid
booking into api.Ticket rows.

Seats on a trip are numbered 1..trip.available_seats (same as the staff app's
Issue Ticket screen). A seat is taken when a ticket on the same sailing uses it,
including cancelled tickets, or when an unpaid online booking is still holding it.
"""
import logging
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from api.models import Log, Passenger, Ticket, Trip
from authentication.models import Account

from .models import Advisory, Booking, BookingItem, new_reference
from .payments import PaymentError

logger = logging.getLogger(__name__)

SYSTEM_USERNAME = 'kcq-website'
AGE_GROUPS = [code for code, _ in Ticket.AGE_GROUP_CHOICES]
# Who can travel without another adult on the booking.
INDEPENDENT_AGE_GROUPS = {'adult', 'student', 'senior'}
METHOD_TO_TICKET = {'gcash': 'GCASH', 'paymaya': 'MAYA', 'card': 'CARD', 'qrph': 'QRPH'}


class BookingError(Exception):
    def __init__(self, message, code='invalid', field=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.field = field


def system_account():
    """The account online tickets and their log entries are recorded under."""
    account, created = Account.objects.get_or_create(
        username=SYSTEM_USERNAME,
        defaults={'first_name': 'KCQ', 'last_name': 'Website', 'is_active': False},
    )
    if created:
        account.set_unusable_password()
        account.save(update_fields=['password'])
    return account


# --- Fares -----------------------------------------------------------------

def fare_for(age_group):
    multiplier = Ticket.FARE_MULTIPLIER.get(age_group, Decimal('1.00'))
    price = (Ticket.BASE_FARE * multiplier).quantize(Decimal('0.01'))
    return price, Ticket.BASE_FARE - price


# --- Seats and trip availability -------------------------------------------

def seat_numbers(trip):
    return [str(n) for n in range(1, (trip.available_seats or 0) + 1)]


def lock_seat_pools(trip_ids):
    """Lock all route records in each affected sailing, in a consistent order."""
    groups = Trip.objects.filter(pk__in=trip_ids, sailing_group__isnull=False).values('sailing_group')
    trips = Trip.objects.select_for_update().filter(Q(pk__in=trip_ids) | Q(sailing_group__in=groups)).order_by('pk')
    return {trip.pk: trip for trip in trips}


def seat_pool_trip_ids(trip):
    if trip.sailing_group:
        return Trip.objects.filter(sailing_group=trip.sailing_group).values('pk')
    return [trip.pk]


def held_items(trip_ids, exclude_booking=None):
    items = BookingItem.objects.filter(
        trip_id__in=trip_ids,
        booking__status=Booking.PENDING_PAYMENT,
        booking__hold_expires_at__gt=timezone.now(),
    )
    if exclude_booking is not None:
        items = items.exclude(booking=exclude_booking)
    return items


def held_seats(trip, exclude_booking=None):
    return set(held_items(seat_pool_trip_ids(trip), exclude_booking).values_list('seat_number', flat=True))


def seat_tickets(trip_ids):
    """Tickets that take a seat. A cancelled ticket gives its seat back."""
    return (
        Ticket.objects.filter(trip_id__in=trip_ids)
        .exclude(seat_number__isnull=True).exclude(seat_number='')
        .exclude(boarding_status='CANCELLED')
    )


def sold_seats(trip, exclude_ticket_id=None):
    tickets = seat_tickets(seat_pool_trip_ids(trip))
    if exclude_ticket_id is not None:
        tickets = tickets.exclude(pk=exclude_ticket_id)
    return set(tickets.values_list('seat_number', flat=True))


def taken_seats(trip, exclude_booking=None, exclude_ticket_id=None):
    return sold_seats(trip, exclude_ticket_id) | held_seats(trip, exclude_booking)


def seats_left(trip):
    return len(set(seat_numbers(trip)) - taken_seats(trip))


def seats_left_by_trip(trips):
    """seats_left() for many trips at once: {trip_id: seats}, in at most 3 queries."""
    trips = list(trips)
    groups = {t.sailing_group for t in trips if t.sailing_group}
    # Trip id -> its seat pool. Routes on the same sailing share one pool.
    pools = {t.pk: t.pk for t in trips if not t.sailing_group}
    if groups:
        pools.update(Trip.objects.filter(sailing_group__in=groups).values_list('pk', 'sailing_group'))
    taken = defaultdict(set)
    if pools:
        for rows in (seat_tickets(pools), held_items(pools)):
            for trip_id, seat in rows.values_list('trip_id', 'seat_number'):
                taken[pools[trip_id]].add(seat)
    return {t.pk: len(set(seat_numbers(t)) - taken[t.sailing_group or t.pk]) for t in trips}


def suspended_trip_ids(trip_ids=None):
    qs = Advisory.objects.filter(is_active=True, severity=Advisory.SUSPENDED)
    ids = Trip.objects.filter(advisories__in=qs)
    if trip_ids is not None:
        ids = ids.filter(id__in=trip_ids)
    return set(ids.values_list('id', flat=True))


def trip_state(trip, left=None, suspended_ids=None, now=None):
    """available | sold_out | closed (too close to departure) | departed | suspended"""
    now = now or timezone.now()
    if suspended_ids is None:
        suspended_ids = suspended_trip_ids([trip.id])
    if trip.id in suspended_ids:
        return 'suspended'
    if trip.departure_time <= now:
        return 'departed'
    if trip.departure_time - now < timedelta(minutes=settings.ONLINE_BOOKING_CUTOFF_MINUTES):
        return 'closed'
    if left is None:
        left = seats_left(trip)
    if left <= 0:
        return 'sold_out'
    return 'available'


# --- Creating a booking (seats held, not paid) -----------------------------

def _clean_passengers(passengers):
    if not isinstance(passengers, list) or not passengers:
        raise BookingError('Add at least one passenger.', field='passengers')
    if len(passengers) > settings.MAX_PASSENGERS_PER_BOOKING:
        raise BookingError(
            f'Book up to {settings.MAX_PASSENGERS_PER_BOOKING} passengers at a time.', field='passengers')
    cleaned = []
    for i, p in enumerate(passengers):
        if not isinstance(p, dict):
            raise BookingError('Each passenger needs a name and type.', field='passengers')
        name = ' '.join(str(p.get('name', '')).split())
        age_group = str(p.get('age_group', '')).lower()
        if not name:
            raise BookingError(f'Enter the full name of passenger {i + 1}.', field=f'passengers.{i}.name')
        if len(name) > 100:
            raise BookingError(f'Passenger {i + 1}’s name is too long.', field=f'passengers.{i}.name')
        if age_group not in AGE_GROUPS:
            raise BookingError(f'Choose a passenger type for passenger {i + 1}.', field=f'passengers.{i}.age_group')
        cleaned.append({
            'name': name,
            'age_group': age_group,
            'seat': str(p['seat']).strip() if p.get('seat') not in (None, '') else None,
            'return_seat': str(p['return_seat']).strip() if p.get('return_seat') not in (None, '') else None,
        })
    if not any(p['age_group'] in INDEPENDENT_AGE_GROUPS for p in cleaned):
        raise BookingError('Children and infants must travel with an adult, student or senior citizen.',
                           field='passengers')
    return cleaned


def _assign_seats(trip, wanted, taken):
    """wanted: requested seat (or None) per passenger, in order. Returns the seats."""
    valid = seat_numbers(trip)
    chosen = []
    for seat in wanted:
        if seat is None:
            continue
        if seat not in valid:
            raise BookingError(f'Seat {seat} doesn’t exist on this boat.', code='seat_invalid', field='seats')
        if seat in taken or seat in chosen:
            raise BookingError(f'Seat {seat} was just taken. Choose another seat.', code='seat_taken', field='seats')
        chosen.append(seat)
    free = [s for s in valid if s not in taken and s not in chosen]
    result = []
    for seat in wanted:
        if seat is None:
            if not free:
                raise BookingError('There aren’t enough seats left on this trip.', code='sold_out')
            seat = free.pop(0)
        result.append(seat)
    return result


def create_booking(*, trip_id, return_trip_id=None, passengers, email, mobile, agree_terms):
    if not agree_terms:
        raise BookingError('Agree to the Terms & conditions, Refund policy and Privacy notice to continue.',
                           field='agree_terms')
    passengers = _clean_passengers(passengers)

    with transaction.atomic():
        ids = [trip_id] + ([return_trip_id] if return_trip_id else [])
        trips = lock_seat_pools(ids)
        trip = trips.get(trip_id)
        if trip is None:
            raise BookingError('That trip no longer exists.', code='trip_missing', field='trip_id')
        return_trip = None
        if return_trip_id:
            return_trip = trips.get(return_trip_id)
            if return_trip is None:
                raise BookingError('That return trip no longer exists.', code='trip_missing', field='return_trip_id')
            if return_trip.origin != trip.destination or return_trip.destination != trip.origin:
                raise BookingError('Choose a return trip on the same route.', field='return_trip_id')
            if return_trip.departure_time <= trip.arrival_time:
                raise BookingError('The return trip must leave after the first trip arrives.', field='return_trip_id')

        legs = [(BookingItem.OUTBOUND, trip, 'seat')]
        if return_trip:
            legs.append((BookingItem.RETURN, return_trip, 'return_seat'))

        suspended = suspended_trip_ids(ids)
        seats_by_leg = {}
        for leg, leg_trip, seat_key in legs:
            taken = taken_seats(leg_trip)
            left = len(set(seat_numbers(leg_trip)) - taken)
            state = trip_state(leg_trip, left=left, suspended_ids=suspended)
            if state != 'available':
                raise BookingError({
                    'sold_out': 'This trip is sold out.',
                    'closed': 'Online booking for this trip has closed. You can still buy a ticket at the port.',
                    'departed': 'This trip has already left.',
                    'suspended': 'This trip is suspended. See the travel advisory.',
                }[state], code=f'trip_{state}')
            if left < len(passengers):
                raise BookingError(f'Only {left} seat{"s" if left != 1 else ""} left on this trip.', code='sold_out')
            seats_by_leg[leg] = _assign_seats(leg_trip, [p[seat_key] for p in passengers], taken)

        for p in passengers:
            p['price'], p['discount'] = fare_for(p['age_group'])
        total = sum((p['price'] for p in passengers), Decimal('0.00')) * len(legs)

        now = timezone.now()
        reference = new_reference()
        while Booking.objects.filter(reference=reference).exists():
            reference = new_reference()
        booking = Booking.objects.create(
            reference=reference,
            trip=trip,
            return_trip=return_trip,
            contact_email=email,
            contact_mobile=mobile,
            total_amount=total,
            hold_expires_at=now + timedelta(minutes=settings.BOOKING_HOLD_MINUTES),
            agreed_terms_at=now,
        )
        for leg, leg_trip, _ in legs:
            for index, (p, seat) in enumerate(zip(passengers, seats_by_leg[leg]), start=1):
                BookingItem.objects.create(
                    booking=booking, trip=leg_trip, leg=leg, passenger_index=index,
                    passenger_name=p['name'], age_group=p['age_group'], seat_number=seat,
                    price=p['price'], discount=p['discount'],
                )
    return booking


def release_hold(booking):
    """Passenger gave up before paying: free the seats now instead of waiting."""
    if booking.status == Booking.PENDING_PAYMENT:
        booking.status = Booking.CANCELLED
        booking.save(update_fields=['status', 'updated_at'])


def mark_expired(booking):
    if booking.status == Booking.PENDING_PAYMENT and not booking.hold_active:
        updated = Booking.objects.filter(pk=booking.pk, status=Booking.PENDING_PAYMENT,
                                         hold_expires_at__lte=timezone.now()).update(
            status=Booking.EXPIRED, updated_at=timezone.now())
        if updated:
            booking.status = Booking.EXPIRED
        else:
            booking.refresh_from_db()


def record_checkout_payment(booking, result, gateway):
    return confirm_booking(booking.pk, payment_reference=result.get('reference', ''),
                           method=result.get('method'), gateway=gateway.name)


def close_checkout(booking, gateway, result=None):
    """Close a live checkout before releasing or replacing it. Caller locks the booking."""
    result = gateway.fetch_status(booking) if result is None else result
    if result['status'] == 'pending':
        try:
            gateway.expire_checkout(booking)
            return True
        except PaymentError:
            # A payment may have completed while we tried to close the session.
            result = gateway.fetch_status(booking)
    if result['status'] == 'paid':
        record_checkout_payment(booking, result, gateway)
    return result['status'] == 'expired'


# --- Confirming a paid booking --------------------------------------------

def confirm_booking(booking_id, *, payment_reference, method=None, gateway=''):
    """
    Turn a paid booking into tickets. Safe to call more than once (payment return
    page, webhook and status polling can all race): only the first call issues tickets.
    Returns the booking.
    """
    from .emails import send_eticket_email

    with transaction.atomic():
        booking = Booking.objects.select_for_update().get(pk=booking_id)
        if booking.status in (Booking.CONFIRMED, Booking.NEEDS_ATTENTION):
            return booking

        method = method or booking.payment_method or 'gcash'
        system = system_account()
        lock_seat_pools(booking.items.values('trip_id'))
        items = list(booking.items.select_related('trip').order_by('leg', 'passenger_index'))

        # Paid after the hold ran out: someone else may have the seats now.
        moved = []
        for item in items:
            taken = taken_seats(item.trip, exclude_booking=booking)
            pool = item.trip.sailing_group or item.trip_id
            taken.update(
                other.seat_number for other in items
                if other.pk != item.pk and (other.trip.sailing_group or other.trip_id) == pool
            )
            if item.seat_number in taken:
                free = [s for s in seat_numbers(item.trip) if s not in taken]
                if not free:
                    booking.status = Booking.NEEDS_ATTENTION
                    booking.payment_reference = payment_reference or ''
                    booking.payment_method = method
                    booking.payment_gateway = gateway or booking.payment_gateway
                    booking.paid_at = timezone.now()
                    booking.staff_note = (f'Paid, but trip {item.trip} had no free seat left for '
                                          f'{item.passenger_name}. Rebook or refund this passenger.')
                    booking.save()
                    logger.error('Booking %s paid but no seat left', booking.reference)
                    return booking
                moved.append((item.passenger_name, item.seat_number, free[0]))
                item.seat_number = free[0]
                item.save(update_fields=['seat_number'])

        passengers = {}
        for number, item in enumerate(items, start=1):
            passenger = passengers.get(item.passenger_index)
            if passenger is None:
                passenger = Passenger.objects.create(
                    name=item.passenger_name, email=booking.contact_email, phone=booking.contact_mobile)
                passengers[item.passenger_index] = passenger
            ticket_number = f'{booking.reference}-{number}'
            if Ticket.objects.filter(ticket_number=ticket_number).exists():
                ticket_number = f'{ticket_number}-{booking.pk}'
            # An IntegrityError here rolls back the whole confirmation; the next call retries.
            ticket = Ticket(
                trip=item.trip,
                passenger=passenger,
                ticket_number=ticket_number,
                seat_number=item.seat_number,
                age_group=item.age_group,
                payment_method=METHOD_TO_TICKET.get(method, 'GCASH'),
                payment_reference=(payment_reference or '')[:50],
                created_by=system,
            )
            ticket.save(force_insert=True, booking=booking)
            item.ticket = ticket
            item.save(update_fields=['ticket'])
            passenger.total_bookings += 1
            passenger.save(update_fields=['total_bookings', 'updated_at'])
            Log.objects.create(
                user=system, action='CREATE', model_name='Ticket', object_id=str(ticket.id),
                details=(f'Online booking {booking.reference}: ticket {ticket.ticket_number} for '
                         f'{passenger.name}, {item.trip.origin} to {item.trip.destination}, seat {ticket.seat_number}'),
            )

        booking.status = Booking.CONFIRMED
        booking.paid_at = timezone.now()
        booking.payment_reference = payment_reference or ''
        booking.payment_method = method
        booking.payment_gateway = gateway or booking.payment_gateway
        if moved:
            booking.staff_note = '; '.join(f'{n}: seat {a} → {b}' for n, a, b in moved)
        booking.save()
        from KCQ.background import run_in_background
        transaction.on_commit(lambda: run_in_background(send_eticket_email, booking.pk))
    return booking
