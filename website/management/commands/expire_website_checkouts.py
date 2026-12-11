from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from website.models import Booking
from website.payments import PaymentError, get_gateway
from website.services import close_checkout, mark_expired


class Command(BaseCommand):
    help = 'Close abandoned PayMongo checkouts whose seat holds have expired.'

    def handle(self, *args, **options):
        gateway = get_gateway()
        if gateway.name != 'paymongo':
            raise CommandError('Configure the PayMongo gateway before running this command.')
        expired = Booking.objects.filter(
            status__in=[Booking.PENDING_PAYMENT, Booking.EXPIRED, Booking.CANCELLED],
            hold_expires_at__lte=timezone.now(), payment_gateway='paymongo',
        ).exclude(checkout_session_id='')
        for booking_id in list(expired.values_list('id', flat=True)):
            try:
                with transaction.atomic():
                    booking = expired.select_for_update().filter(pk=booking_id).first()
                    if booking is None:
                        continue
                    if close_checkout(booking, gateway):
                        booking.checkout_session_id = ''
                        booking.save(update_fields=['checkout_session_id', 'updated_at'])
                        mark_expired(booking)
            except PaymentError as error:
                self.stderr.write(f'Could not close checkout for booking {booking_id}: {error}')
