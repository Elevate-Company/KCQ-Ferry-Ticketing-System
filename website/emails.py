"""E-ticket email sent to the booking's contact once payment is confirmed."""
import logging
from io import BytesIO

import qrcode
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone

from .models import Booking, ContactInfo

logger = logging.getLogger(__name__)


def _qr_png(text):
    img = qrcode.make(text, box_size=8, border=2)
    buf = BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _when(dt):
    local = timezone.localtime(dt)
    return local.strftime('%a, %b %d, %Y · %I:%M %p').replace(' 0', ' ')


def send_eticket_email(booking_id):
    try:
        booking = Booking.objects.get(pk=booking_id)
        items = list(booking.items.select_related('trip', 'ticket').order_by('leg', 'passenger_index'))
        tickets = [{
            'number': item.ticket.ticket_number,
            'name': item.passenger_name,
            'type': item.get_age_group_display(),
            'seat': item.ticket.seat_number,
            'route': f'{item.trip.origin} → {item.trip.destination}',
            'when': _when(item.trip.departure_time),
        } for item in items if item.ticket]
        context = {
            'booking': booking,
            'tickets': tickets,
            'total': f'₱{booking.total_amount:,.2f}',
            'find_url': f'{settings.WEBSITE_URL}/find-booking',
            'contact': ContactInfo.objects.first(),
        }
        message = EmailMultiAlternatives(
            subject=f'Your KCQ Express e-tickets · {booking.reference}',
            body=render_to_string('website/email/eticket.txt', context),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[booking.contact_email],
        )
        message.attach_alternative(render_to_string('website/email/eticket.html', context), 'text/html')
        for t in tickets:
            message.attach(f'{t["number"]}.png', _qr_png(t['number']), 'image/png')
        message.send()
    except Exception:
        # Never undo a paid booking because an email failed; the passenger can
        # still open the e-tickets from Find my booking.
        logger.exception('Could not send e-ticket email for booking %s', booking_id)
