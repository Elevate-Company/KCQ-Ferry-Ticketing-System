"""
Public API for the passenger website, mounted at /api/public/. No login: every
view here sets authentication_classes = [] and AllowAny. A booking is only
readable with its access key (X-Booking-Key header), which the site gets when the
booking is made or found with Find my booking.
"""
import json
import logging
import re
from datetime import date as date_cls, datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import Ticket, Trip

from . import services
from .models import (FAQ, Advisory, Booking, BookingRequest, ContactInfo, LegalPage, Outlet, Port,
                     PromoBanner)
from .payments import PaymentError, PayMongoGateway, get_gateway

logger = logging.getLogger(__name__)

TYPE_INFO = [  # order shown on the site
    ('adult', 'Adult', 'Regular fare'),
    ('child', 'Child', '4–10 years · 50% off'),
    ('infant', 'Infant', '1–3 years · free'),
    ('senior', 'Senior citizen', '20% off · ID at boarding'),
    ('student', 'Student', '20% off · ID at boarding'),
]
TYPE_LABEL = {code: label for code, label, _ in TYPE_INFO}
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def checkout_methods(gateway):
    codes = settings.PAYMONGO_PAYMENT_METHODS if gateway.name == 'paymongo' else ('gcash', 'paymaya', 'card')
    return [(code, label) for code, label in Booking.METHOD_CHOICES if code in codes]


class PublicView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = 'public'

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle
        return [ScopedRateThrottle()]


def error(message, code='invalid', field=None, http=status.HTTP_400_BAD_REQUEST):
    body = {'detail': message, 'code': code}
    if field:
        body['field'] = field
    return Response(body, status=http)


def money(value):
    return f'{value:.2f}'


def duration_minutes(trip):
    return max(0, int((trip.arrival_time - trip.departure_time).total_seconds() // 60))


def trip_data(trip, left=None, state=None, suspended_ids=None, advisory=None):
    data = {
        'id': trip.id,
        'origin': trip.origin,
        'destination': trip.destination,
        'departure_time': trip.departure_time.isoformat(),
        'arrival_time': trip.arrival_time.isoformat(),
        'duration_minutes': duration_minutes(trip),
        'boat': trip.ferry_boat.name if trip.ferry_boat_id else '',
        'fare_from': money(Ticket.BASE_FARE),
    }
    if left is not None:
        data['seats_total'] = trip.available_seats
        data['seats_left'] = left
        data['state'] = state or services.trip_state(trip, left=left, suspended_ids=suspended_ids)
    if advisory is not None:
        data['advisory'] = {'id': advisory.id, 'title': advisory.title, 'severity': advisory.severity}
    return data


def advisory_data(a, with_trips=False):
    data = {
        'id': a.id,
        'title': a.title,
        'severity': a.severity,
        'severity_label': a.get_severity_display(),
        'affected_routes': a.affected_routes,
        'summary': a.summary,
        'details': a.details,
        'what_to_do': [line.strip() for line in a.what_to_do.splitlines() if line.strip()],
        'next_update': a.next_update,
        'posted_at': a.posted_at.isoformat(),
    }
    if with_trips:
        data['trips'] = [trip_data(t) for t in a.trips.select_related('ferry_boat').order_by('departure_time')]
    return data


def active_advisories():
    return Advisory.objects.filter(is_active=True)


# --- Site-wide data --------------------------------------------------------

class SiteView(PublicView):
    def get(self, request):
        now = timezone.now()
        contact = ContactInfo.objects.first()
        upcoming = Trip.objects.filter(departure_time__gt=now)
        locations = {p.name.lower(): p.location for p in Port.objects.all()}
        names = {}
        for origin, destination in Trip.objects.values_list('origin', 'destination').distinct():
            for n in (origin, destination):
                if n and n.strip():
                    names.setdefault(n.strip().lower(), n.strip())
        ports = sorted(({'name': n, 'location': locations.get(k, '')} for k, n in names.items()),
                       key=lambda p: p['name'].lower())
        routes = [
            {'origin': r['origin'], 'destination': r['destination'], 'trips_upcoming': r['n']}
            for r in upcoming.values('origin', 'destination').annotate(n=Count('id')).order_by('-n')[:6]
        ]
        # Every origin → destination with at least one upcoming trip, named as in `ports`.
        pairs = set()
        for origin, destination in upcoming.values_list('origin', 'destination').distinct():
            o, d = (names.get((n or '').strip().lower()) for n in (origin, destination))
            if o and d and o != d:
                pairs.add((o, d))
        connections = [{'origin': o, 'destination': d}
                       for o, d in sorted(pairs, key=lambda pair: (pair[0].lower(), pair[1].lower()))]
        banner = active_advisories().filter(show_banner=True).first()
        promos = PromoBanner.objects.filter(is_active=True).filter(
            Q(starts_at__isnull=True) | Q(starts_at__lte=now)).filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
        gateway = get_gateway()
        return Response({
            'contact': contact_data(contact),
            'ports': ports,
            'routes': routes,
            'connections': connections,
            'fares': {
                'base': money(Ticket.BASE_FARE),
                'types': [
                    {'code': code, 'label': label, 'note': note,
                     'price': money(services.fare_for(code)[0]), 'discount': money(services.fare_for(code)[1])}
                    for code, label, note in TYPE_INFO
                ],
            },
            'baggage': {'free_kg': 7, 'excess_per_kg': '50.00'},
            'banner': advisory_data(banner) if banner else None,
            'promos': [{
                'id': p.id, 'title': p.title, 'link_url': p.link_url,
                'image': request.build_absolute_uri(p.image.url) if p.image else None,
            } for p in promos],
            'booking': {
                'hold_minutes': settings.BOOKING_HOLD_MINUTES,
                'cutoff_minutes': settings.ONLINE_BOOKING_CUTOFF_MINUTES,
                'max_passengers': settings.MAX_PASSENGERS_PER_BOOKING,
                'gateway': gateway.name,
                'paymongo_test_mode': gateway.name == 'paymongo' and settings.PAYMONGO_SECRET_KEY.startswith('sk_test_'),
                'methods': [{'code': c, 'label': l} for c, l in checkout_methods(gateway)],
            },
        })


def contact_data(c):
    if c is None:
        return None
    return {
        'hotline': c.hotline, 'mobile': c.mobile, 'email': c.email,
        'weekday_hours': c.weekday_hours, 'holiday_hours': c.holiday_hours,
        'messenger_url': c.messenger_url, 'messenger_note': c.messenger_note, 'facebook_url': c.facebook_url,
        'office_name': c.office_name, 'office_address': c.office_address, 'office_hours': c.office_hours,
        'office_map_url': c.office_map_url,
    }


# --- Trips -----------------------------------------------------------------

def parse_date(value):
    try:
        return date_cls.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


class TripSearchView(PublicView):
    def get(self, request):
        origin = (request.query_params.get('origin') or '').strip()
        destination = (request.query_params.get('destination') or '').strip()
        day = parse_date(request.query_params.get('date'))
        if not origin or not destination:
            return error('Choose where you’re leaving from and going to.', field='origin')
        if day is None:
            return error('Choose a travel date.', field='date')

        now = timezone.now()
        route = Trip.objects.filter(origin__iexact=origin, destination__iexact=destination)
        trips = list(route.filter(departure_time__date=day).select_related('ferry_boat').order_by('departure_time'))
        ids = [t.id for t in trips]
        suspended = services.suspended_trip_ids(ids)
        advisory_by_trip = {}
        for a in active_advisories().filter(trips__id__in=ids).exclude(severity=Advisory.INFO).distinct():
            for tid in a.trips.filter(id__in=ids).values_list('id', flat=True):
                advisory_by_trip.setdefault(tid, a)
        left = services.seats_left_by_trip(trips)
        results = [trip_data(t, left=left[t.id], suspended_ids=suspended,
                             advisory=advisory_by_trip.get(t.id))
                   for t in trips]

        # Date strip: three days either side. "bookable" counts trips that can still be booked.
        start = day - timedelta(days=3)
        window = list(route.filter(departure_time__date__gte=start,
                                   departure_time__date__lte=day + timedelta(days=3)).select_related('ferry_boat'))
        window_left = services.seats_left_by_trip(window)
        window_suspended = services.suspended_trip_ids([t.id for t in window])
        dates = []
        for i in range(7):
            d = start + timedelta(days=i)
            on_day = [t for t in window if timezone.localtime(t.departure_time).date() == d]
            bookable = sum(1 for t in on_day if services.trip_state(
                t, left=window_left[t.id], suspended_ids=window_suspended, now=now) == 'available')
            dates.append({'date': d.isoformat(), 'trips': len(on_day), 'bookable': bookable})

        next_available = None
        if not any(r['state'] == 'available' for r in results):
            later = route.filter(departure_time__date__gt=day, departure_time__gt=now,
                                 departure_time__date__lte=day + timedelta(days=60)).order_by('departure_time')
            later = list(later[:200])
            later_left = services.seats_left_by_trip(later)
            later_suspended = services.suspended_trip_ids([t.id for t in later])
            for t in later:
                if services.trip_state(t, left=later_left[t.id], suspended_ids=later_suspended, now=now) == 'available':
                    next_available = timezone.localtime(t.departure_time).date().isoformat()
                    break

        return Response({'origin': origin, 'destination': destination, 'date': day.isoformat(),
                         'trips': results, 'dates': dates, 'next_available': next_available})


class TripDetailView(PublicView):
    def get(self, request, pk):
        trip = get_object_or_404(Trip.objects.select_related('ferry_boat'), pk=pk)
        advisory = active_advisories().filter(trips=trip).exclude(severity=Advisory.INFO).first()
        return Response(trip_data(trip, left=services.seats_left(trip), advisory=advisory))


class TripSeatsView(PublicView):
    def get(self, request, pk):
        trip = get_object_or_404(Trip, pk=pk)
        taken = services.taken_seats(trip)
        seats = services.seat_numbers(trip)
        return Response({'trip_id': trip.id, 'seats': seats, 'taken': [s for s in seats if s in taken]})


# --- Bookings --------------------------------------------------------------

def booking_data(booking):
    items = list(booking.items.select_related('trip__ferry_boat', 'ticket').order_by('leg', 'passenger_index'))
    trips = [('OUT', booking.trip)] + ([('RET', booking.return_trip)] if booking.return_trip else [])
    passengers = {}
    for item in items:
        p = passengers.setdefault(item.passenger_index, {
            'index': item.passenger_index, 'name': item.passenger_name, 'age_group': item.age_group,
            'type_label': TYPE_LABEL.get(item.age_group, item.age_group),
            'price': money(item.price), 'discount': money(item.discount), 'seats': {},
        })
        p['seats'][item.leg] = item.seat_number
    tickets = [{
        'ticket_number': item.ticket.ticket_number,
        'leg': item.leg,
        'passenger_name': item.passenger_name,
        'age_group': item.age_group,
        'type_label': TYPE_LABEL.get(item.age_group, item.age_group),
        'seat_number': item.ticket.seat_number,
        'boarding_status': item.ticket.boarding_status,
        'trip': trip_data(item.trip),
    } for item in items if item.ticket_id]

    trip_ids = [t.id for _, t in trips]
    suspension = active_advisories().filter(severity=Advisory.SUSPENDED, trips__id__in=trip_ids).first()
    public_status = booking.public_status
    seconds_left = max(0, int((booking.hold_expires_at - timezone.now()).total_seconds())) \
        if public_status == Booking.PENDING_PAYMENT else 0
    return {
        'reference': booking.reference,
        'status': public_status,
        'used': bool(tickets) and all(t['boarding_status'] == 'BOARDED' for t in tickets),
        'cancelled_tickets': sum(1 for t in tickets if t['boarding_status'] == 'CANCELLED'),
        'hold_expires_at': booking.hold_expires_at.isoformat(),
        'seconds_left': seconds_left,
        'can_pay': public_status == Booking.PENDING_PAYMENT,
        'created_at': booking.created_at.isoformat(),
        'paid_at': booking.paid_at.isoformat() if booking.paid_at else None,
        'payment_method': booking.payment_method,
        'total_amount': money(booking.total_amount),
        'contact': {'email': booking.contact_email, 'mobile': booking.contact_mobile},
        'trips': [dict(trip_data(t), leg=leg) for leg, t in trips],
        'passengers': list(passengers.values()),
        'tickets': tickets,
        'suspension': ({'advisory_id': suspension.id, 'title': suspension.title, 'summary': suspension.summary}
                       if suspension and public_status == Booking.CONFIRMED else None),
        'requests': [{'kind': r.kind, 'status': r.status, 'created_at': r.created_at.isoformat()}
                     for r in booking.requests.all()],
    }


def normalize_mobile(value):
    digits = re.sub(r'\D', '', str(value or ''))
    if digits.startswith('63'):
        digits = '0' + digits[2:]
    elif digits.startswith('9') and len(digits) == 10:
        digits = '0' + digits
    return digits


class BookingAccessMixin:
    def get_booking(self, request, reference, *, lock=False):
        books = Booking.objects.select_for_update() if lock else Booking.objects.all()
        booking = books.filter(reference__iexact=reference).first()
        key = request.headers.get('X-Booking-Key', '')
        if booking is None or not key or not constant_time_compare(key, booking.access_key):
            return None
        return booking


PAYMENTS_OFF = 'Online booking isn’t available right now. You can buy tickets at our ports and ticket outlets.'


class BookingCreateView(PublicView):
    throttle_scope = 'booking'

    def post(self, request):
        if get_gateway().name == 'none':
            return error(PAYMENTS_OFF, 'payments_off', http=status.HTTP_503_SERVICE_UNAVAILABLE)
        data = request.data
        if not isinstance(data, dict):
            return error('Enter your booking details.')
        contact = data.get('contact') or {}
        if not isinstance(contact, dict):
            return error('Enter your contact details.', field='contact')
        email = str(contact.get('email', '')).strip()
        mobile = normalize_mobile(contact.get('mobile'))
        if not EMAIL_RE.match(email):
            return error('Enter a valid email address. Your e-tickets are sent there.', field='contact.email')
        if not re.fullmatch(r'09\d{9}', mobile):
            return error('Enter a valid mobile number, like 0917 123 4567.', field='contact.mobile')
        try:
            trip_id = int(data.get('trip_id'))
            return_trip_id = int(data['return_trip_id']) if data.get('return_trip_id') else None
        except (TypeError, ValueError):
            return error('Choose a trip.', field='trip_id')
        try:
            booking = services.create_booking(
                trip_id=trip_id, return_trip_id=return_trip_id, passengers=data.get('passengers'),
                email=email, mobile=mobile, agree_terms=data.get('agree_terms') is True,
            )
        except services.BookingError as e:
            http = status.HTTP_409_CONFLICT if e.code in ('seat_taken', 'sold_out') or e.code.startswith('trip_') \
                else status.HTTP_400_BAD_REQUEST
            return error(e.message, e.code, e.field, http)
        return Response({'booking': booking_data(booking), 'access_key': booking.access_key},
                        status=status.HTTP_201_CREATED)


class BookingDetailView(BookingAccessMixin, PublicView):
    def get(self, request, reference):
        booking = self.get_booking(request, reference)
        if booking is None:
            return error('Booking not found.', 'not_found', http=status.HTTP_404_NOT_FOUND)
        if booking.status in (Booking.PENDING_PAYMENT, Booking.EXPIRED) and booking.checkout_session_id:
            refresh_payment(booking)
            booking.refresh_from_db()
        services.mark_expired(booking)
        return Response(booking_data(booking))


def refresh_payment(booking):
    """Ask the gateway whether this booking's checkout was paid; confirm it if so."""
    gateway = get_gateway()
    if booking.payment_gateway and booking.payment_gateway != gateway.name:
        return
    try:
        result = gateway.fetch_status(booking)
    except PaymentError:
        logger.exception('Could not check payment for %s', booking.reference)
        return
    if result.get('status') == 'paid':
        services.record_checkout_payment(booking, result, gateway)


PAYMENT_PROCESSING = 'A previous payment could still be processing. Check your booking before trying again.'


class BookingPayView(BookingAccessMixin, PublicView):
    throttle_scope = 'booking'

    @transaction.atomic
    def post(self, request, reference):
        booking = self.get_booking(request, reference, lock=True)
        if booking is None:
            return error('Booking not found.', 'not_found', http=status.HTTP_404_NOT_FOUND)
        method = str(request.data.get('method', '')).lower()
        if booking.status in (Booking.CONFIRMED, Booking.NEEDS_ATTENTION):
            return error('This booking is already paid.', 'already_paid', http=status.HTTP_409_CONFLICT)
        if not booking.hold_active:
            services.mark_expired(booking)
            return error('Your seat hold ran out. Search again to book.', 'hold_expired',
                         http=status.HTTP_409_CONFLICT)

        gateway = get_gateway()
        if gateway.name == 'none':
            return error(PAYMENTS_OFF, 'payments_off', http=status.HTTP_503_SERVICE_UNAVAILABLE)
        if method not in dict(checkout_methods(gateway)):
            return error('Choose an available payment method.', field='method')
        if booking.checkout_session_id and booking.payment_gateway == 'paymongo' and gateway.name != 'paymongo':
            return error(PAYMENT_PROCESSING, 'payment_processing', http=status.HTTP_409_CONFLICT)
        trip_ids = [booking.trip_id, booking.return_trip_id]
        if services.suspended_trip_ids(trip_id for trip_id in trip_ids if trip_id):
            return error('A trip in this booking has been suspended.', 'trip_suspended', http=status.HTTP_409_CONFLICT)
        base = settings.WEBSITE_URL
        try:
            if booking.checkout_session_id and booking.payment_gateway == 'paymongo':
                previous = gateway.fetch_status(booking)
                if previous['status'] == 'pending' and booking.payment_method == method and previous.get('checkout_url'):
                    return Response({'checkout_url': previous['checkout_url'], 'booking': booking_data(booking)})
                if not services.close_checkout(booking, gateway, previous):
                    return error(PAYMENT_PROCESSING, 'payment_processing', http=status.HTTP_409_CONFLICT)
            session = gateway.create_checkout(
                booking, method,
                success_url=f'{base}/booking/{booking.reference}?payment=done',
                cancel_url=f'{base}/booking/{booking.reference}/pay?payment=cancelled',
            )
        except PaymentError:
            logger.exception('Checkout failed for %s', booking.reference)
            return error('We couldn’t start the payment. Try again in a moment.', 'gateway_error',
                         http=status.HTTP_502_BAD_GATEWAY)

        now = timezone.now()
        if booking.checkout_started_at is None:
            # Give a full window to finish paying, once.
            booking.hold_expires_at = max(booking.hold_expires_at,
                                          now + timedelta(minutes=settings.BOOKING_HOLD_MINUTES))
            booking.checkout_started_at = now
        booking.payment_gateway = gateway.name
        booking.payment_method = method
        booking.checkout_session_id = session['id']
        booking.save()
        return Response({'checkout_url': session['checkout_url'], 'booking': booking_data(booking)})


class BookingCancelView(BookingAccessMixin, PublicView):
    @transaction.atomic
    def post(self, request, reference):
        booking = self.get_booking(request, reference, lock=True)
        if booking is None:
            return error('Booking not found.', 'not_found', http=status.HTTP_404_NOT_FOUND)
        if booking.status == Booking.PENDING_PAYMENT and booking.payment_gateway == 'paymongo' and booking.checkout_session_id:
            gateway = get_gateway()
            try:
                closed = gateway.name == 'paymongo' and services.close_checkout(booking, gateway)
            except PaymentError:
                logger.exception('Could not close checkout for %s', booking.reference)
                closed = False
            if not closed:
                booking.refresh_from_db()
                if booking.status in (Booking.CONFIRMED, Booking.NEEDS_ATTENTION):
                    return Response(booking_data(booking))
                return error(PAYMENT_PROCESSING, 'payment_processing', http=status.HTTP_409_CONFLICT)
            booking.checkout_session_id = ''
            booking.save(update_fields=['checkout_session_id', 'updated_at'])
        services.release_hold(booking)
        return Response(booking_data(booking))


class BookingTestPayView(BookingAccessMixin, PublicView):
    """The fake checkout page's Pay / Fail buttons. Test gateway + DEBUG only."""

    def post(self, request, reference):
        if get_gateway().name != 'test' or not settings.DEBUG:
            return error('Not available.', 'not_found', http=status.HTTP_404_NOT_FOUND)
        booking = self.get_booking(request, reference)
        if booking is None:
            return error('Booking not found.', 'not_found', http=status.HTTP_404_NOT_FOUND)
        if booking.payment_gateway != 'test' or not booking.checkout_session_id:
            return error('Start test checkout from the payment page.', 'checkout_missing',
                         http=status.HTTP_409_CONFLICT)
        if request.data.get('result') == 'paid':
            if booking.public_status == Booking.CANCELLED:
                return error('This booking was cancelled.', 'cancelled', http=status.HTTP_409_CONFLICT)
            booking = services.confirm_booking(booking.pk, payment_reference=f'TEST-{booking.reference}',
                                               method=booking.payment_method or 'gcash', gateway='test')
        return Response(booking_data(booking))


class BookingRequestView(BookingAccessMixin, PublicView):
    throttle_scope = 'booking'

    def post(self, request, reference):
        booking = self.get_booking(request, reference)
        if booking is None:
            return error('Booking not found.', 'not_found', http=status.HTTP_404_NOT_FOUND)
        kind = str(request.data.get('kind', '')).upper()
        if kind not in (BookingRequest.REBOOK, BookingRequest.REFUND):
            return error('Choose a free rebooking or a refund.', field='kind')
        if booking.status != Booking.CONFIRMED:
            return error('Only paid bookings can be rebooked or refunded.', 'not_paid', http=status.HTTP_409_CONFLICT)
        if booking.requests.filter(kind=kind, status=BookingRequest.OPEN).exists():
            return Response(booking_data(booking))
        BookingRequest.objects.create(booking=booking, kind=kind, message=str(request.data.get('message', ''))[:1000])
        return Response(booking_data(booking), status=status.HTTP_201_CREATED)


class BookingLookupView(PublicView):
    throttle_scope = 'lookup'

    def post(self, request):
        reference = str(request.data.get('reference', '')).strip().upper()
        contact = str(request.data.get('contact', '')).strip()
        if not reference:
            return error('Enter your booking reference or ticket number.', field='reference')
        if not contact:
            return error('Enter the email or mobile number you booked with.', field='contact')
        booking_ref = 'KCQ-' + reference if not reference.startswith('KCQ-') and len(reference) == 6 else reference
        booking = Booking.objects.filter(reference__iexact=booking_ref).first()
        if booking is None:
            booking = Booking.objects.filter(items__ticket__ticket_number__iexact=reference).first()
        matches = False
        if booking is not None:
            if '@' in contact:
                matches = booking.contact_email.lower() == contact.lower()
            else:
                matches = normalize_mobile(contact) == booking.contact_mobile
        if not matches:
            return error('We couldn’t find a booking with that reference and email or mobile number.',
                         'not_found', http=status.HTTP_404_NOT_FOUND)
        if booking.status in (Booking.PENDING_PAYMENT, Booking.EXPIRED) and booking.checkout_session_id:
            refresh_payment(booking)
            booking.refresh_from_db()
        return Response({'booking': booking_data(booking), 'access_key': booking.access_key})


@csrf_exempt
@require_POST
def paymongo_webhook(request):
    raw = request.body
    try:
        event = json.loads(raw.decode())
        attrs = event['data']['attributes']
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest('bad payload')
    if not PayMongoGateway.verify_signature(raw, request.headers.get('Paymongo-Signature', ''),
                                            bool(attrs.get('livemode'))):
        return HttpResponse('invalid signature', status=401)
    if attrs.get('type') == 'checkout_session.payment.paid':
        session = attrs.get('data') or {}
        session_id = session.get('id')
        if not session_id:
            return HttpResponseBadRequest('missing checkout session')
        booking = Booking.objects.filter(checkout_session_id=session_id, payment_gateway='paymongo').first()
        if booking is None:
            ref = (session.get('attributes') or {}).get('reference_number')
            if ref and Booking.objects.filter(reference=ref).exists():
                return HttpResponse('checkout session not available', status=503)
        elif booking.status not in (Booking.CONFIRMED, Booking.NEEDS_ATTENTION):
            gateway = get_gateway()
            if gateway.name != 'paymongo':
                return HttpResponse('payment gateway unavailable', status=503)
            try:
                result = gateway.fetch_status(booking)
            except PaymentError:
                logger.exception('Could not verify webhook payment for %s', booking.reference)
                return HttpResponse('payment verification unavailable', status=503)
            if result.get('status') != 'paid':
                return HttpResponse('payment not confirmed yet', status=503)
            services.record_checkout_payment(booking, result, gateway)
    return HttpResponse('ok')


# --- Content ---------------------------------------------------------------

DAY_SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
DAY_FULL = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


def fmt_time(t):
    return datetime.combine(date_cls.today(), t).strftime('%I:%M %p').lstrip('0')


class OutletListView(PublicView):
    def get(self, request):
        out = []
        for o in Outlet.objects.filter(is_active=True).prefetch_related('hours'):
            by_day = {h.day: h for h in o.hours.all()}
            hours = []
            for d in range(7):
                h = by_day.get(d)
                if h is None:
                    text = None
                elif h.closed or not (h.opens and h.closes):
                    text = 'Closed'
                else:
                    text = f'{fmt_time(h.opens)} – {fmt_time(h.closes)}'
                hours.append({'day': d, 'label': DAY_SHORT[d], 'full': DAY_FULL[d], 'text': text})
            out.append({
                'id': o.id, 'name': o.name, 'kind': o.kind, 'kind_label': o.get_kind_display(),
                'address': o.address, 'phone': o.phone, 'map_url': o.map_url,
                'hours': hours if by_day else [],
            })
        return Response(out)


class FAQListView(PublicView):
    def get(self, request):
        by_cat = {code: [] for code, _ in FAQ.CATEGORY_CHOICES}
        for f in FAQ.objects.filter(is_published=True):
            by_cat[f.category].append({'id': f.id, 'question': f.question, 'answer': f.answer})
        return Response({'categories': [
            {'code': code, 'label': label, 'items': by_cat[code]} for code, label in FAQ.CATEGORY_CHOICES
        ]})


class AdvisoryListView(PublicView):
    def get(self, request):
        return Response([advisory_data(a) for a in active_advisories()])


class AdvisoryDetailView(PublicView):
    def get(self, request, pk):
        return Response(advisory_data(get_object_or_404(active_advisories(), pk=pk), with_trips=True))


class LegalPageView(PublicView):
    def get(self, request, slug):
        page = get_object_or_404(LegalPage, slug=slug)
        return Response({
            'slug': page.slug, 'title': page.title, 'intro': page.intro,
            'updated_on': page.updated_on.isoformat(),
            'sections': [{
                'id': s.id, 'heading': s.heading,
                'paragraphs': [p.strip() for p in re.split(r'\n\s*\n', s.body) if p.strip()],
            } for s in page.sections.all()],
        })
