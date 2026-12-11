"""
Public passenger website.

Content (contact details, ports, outlets, FAQs, advisories, promo banners, legal
pages) is edited in Django admin. Online bookings hold seats while the passenger
pays; once paid they become ordinary api.Ticket rows, so the staff app's scanner,
ticket lists and reports see them like counter sales.
"""
import secrets

from django.db import models
from django.utils import timezone

from api.models import Ticket, Trip

REF_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'  # no 0/O, 1/I/L


def new_reference():
    return 'KCQ-' + ''.join(secrets.choice(REF_ALPHABET) for _ in range(6))


def new_access_key():
    return secrets.token_urlsafe(24)


# --- Content ---------------------------------------------------------------

class ContactInfo(models.Model):
    """One row: the Contact Us page, footer and e-ticket emails read it."""
    hotline = models.CharField(max_length=50, blank=True)
    mobile = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    weekday_hours = models.CharField(max_length=100, blank=True, help_text='e.g. Mon–Sat · 7:00 AM – 7:00 PM')
    holiday_hours = models.CharField(max_length=100, blank=True, help_text='e.g. Sundays and holidays · 8:00 AM – 5:00 PM')
    messenger_url = models.URLField(blank=True, help_text='m.me link for Facebook Messenger')
    messenger_note = models.CharField(max_length=100, blank=True, help_text='e.g. Usually replies within an hour')
    facebook_url = models.URLField(blank=True)
    office_name = models.CharField(max_length=100, blank=True, default='Main office')
    office_address = models.CharField(max_length=255, blank=True)
    office_hours = models.CharField(max_length=100, blank=True)
    office_map_url = models.URLField(blank=True, help_text='Leave empty to search the address on Google Maps')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Contact details'
        verbose_name_plural = 'Contact details'

    def __str__(self):
        return 'Contact details'


class Port(models.Model):
    """
    Optional details for a port. Ports themselves come from the trips staff create,
    so `name` must match the trip's origin/destination exactly (case is ignored).
    """
    name = models.CharField(max_length=100, unique=True)
    location = models.CharField(max_length=150, blank=True, help_text='Shown under the port name, e.g. "Ormoc City, Leyte"')

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Outlet(models.Model):
    PORT_TERMINAL = 'PORT_TERMINAL'
    TICKET_OUTLET = 'TICKET_OUTLET'
    KIND_CHOICES = [(PORT_TERMINAL, 'Port terminal'), (TICKET_OUTLET, 'Ticket outlet')]

    name = models.CharField(max_length=150)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=TICKET_OUTLET)
    address = models.CharField(max_length=255)
    phone = models.CharField(max_length=50, blank=True)
    map_url = models.URLField(blank=True, help_text='Leave empty to search the address on Google Maps')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return self.name


class OutletHours(models.Model):
    DAY_CHOICES = [(0, 'Monday'), (1, 'Tuesday'), (2, 'Wednesday'), (3, 'Thursday'),
                   (4, 'Friday'), (5, 'Saturday'), (6, 'Sunday')]

    outlet = models.ForeignKey(Outlet, on_delete=models.CASCADE, related_name='hours')
    day = models.PositiveSmallIntegerField(choices=DAY_CHOICES)
    opens = models.TimeField(null=True, blank=True)
    closes = models.TimeField(null=True, blank=True)
    closed = models.BooleanField(default=False)

    class Meta:
        ordering = ['day']
        unique_together = ('outlet', 'day')
        verbose_name_plural = 'Outlet hours'

    def __str__(self):
        return f'{self.get_day_display()}'


class FAQ(models.Model):
    CATEGORY_CHOICES = [
        ('booking', 'Booking & payment'),
        ('fares', 'Fares & discounts'),
        ('baggage', 'Baggage'),
        ('boarding', 'Boarding & IDs'),
        ('weather', 'Weather & cancellations'),
        ('safety', 'Safety onboard'),
    ]

    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    question = models.CharField(max_length=255)
    answer = models.TextField()
    order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=True)

    class Meta:
        ordering = ['category', 'order', 'id']
        verbose_name = 'FAQ'
        verbose_name_plural = 'FAQs'

    def __str__(self):
        return self.question


class Advisory(models.Model):
    SUSPENDED = 'SUSPENDED'
    DELAYED = 'DELAYED'
    INFO = 'INFO'
    SEVERITY_CHOICES = [(SUSPENDED, 'Suspended'), (DELAYED, 'Delayed'), (INFO, 'Info')]

    title = models.CharField(max_length=150)
    severity = models.CharField(max_length=10, choices=SEVERITY_CHOICES, default=INFO)
    affected_routes = models.CharField(max_length=150, blank=True, help_text='e.g. "Ormoc ⇄ Camotes" or "All routes"')
    summary = models.TextField(help_text='One or two sentences, shown in the list and the site-wide strip')
    details = models.TextField(blank=True)
    what_to_do = models.TextField(blank=True, help_text='One instruction per line')
    next_update = models.CharField(max_length=150, blank=True)
    trips = models.ManyToManyField(
        Trip, blank=True, related_name='advisories',
        help_text='Trips this affects. Suspended trips cannot be booked online, and '
                  'passengers booked on them are offered a free rebooking or a refund.',
    )
    is_active = models.BooleanField(default=True)
    show_banner = models.BooleanField(default=False, help_text='Show the strip under the header on every page')
    posted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-posted_at']
        verbose_name_plural = 'Advisories'

    def __str__(self):
        return self.title


class PromoBanner(models.Model):
    title = models.CharField(max_length=150, help_text='Used as the image description for screen readers')
    image = models.ImageField(upload_to='promos/', help_text='Portrait 4:5, at least 800×1000 px')
    link_url = models.CharField(max_length=255, blank=True, help_text='Optional. A full URL or a site path like /faqs')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['order', '-id']

    def __str__(self):
        return self.title


class LegalPage(models.Model):
    SLUG_CHOICES = [('terms', 'Terms & conditions'), ('refund', 'Refund policy'), ('privacy', 'Privacy notice')]

    slug = models.CharField(max_length=20, choices=SLUG_CHOICES, unique=True)
    title = models.CharField(max_length=100)
    intro = models.TextField(blank=True)
    updated_on = models.DateField(default=timezone.localdate)

    class Meta:
        ordering = ['slug']

    def __str__(self):
        return self.title


class LegalSection(models.Model):
    page = models.ForeignKey(LegalPage, on_delete=models.CASCADE, related_name='sections')
    heading = models.CharField(max_length=150)
    body = models.TextField(help_text='Separate paragraphs with a blank line')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.heading


# --- Online bookings -------------------------------------------------------

class Booking(models.Model):
    PENDING_PAYMENT = 'PENDING_PAYMENT'
    CONFIRMED = 'CONFIRMED'
    EXPIRED = 'EXPIRED'
    CANCELLED = 'CANCELLED'
    NEEDS_ATTENTION = 'NEEDS_ATTENTION'
    STATUS_CHOICES = [
        (PENDING_PAYMENT, 'Pending payment'),
        (CONFIRMED, 'Confirmed'),
        (EXPIRED, 'Hold expired'),
        (CANCELLED, 'Cancelled'),
        (NEEDS_ATTENTION, 'Paid - needs staff attention'),
    ]
    METHOD_CHOICES = [('gcash', 'GCash'), ('paymaya', 'Maya'), ('card', 'Credit/debit card'), ('qrph', 'QR Ph')]

    reference = models.CharField(max_length=12, unique=True, default=new_reference)
    access_key = models.CharField(max_length=64, default=new_access_key, editable=False)
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name='online_bookings')
    return_trip = models.ForeignKey(Trip, on_delete=models.CASCADE, null=True, blank=True,
                                    related_name='online_return_bookings')
    contact_email = models.EmailField()
    contact_mobile = models.CharField(max_length=20)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PENDING_PAYMENT)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    hold_expires_at = models.DateTimeField()
    agreed_terms_at = models.DateTimeField()

    payment_gateway = models.CharField(max_length=20, blank=True)
    payment_method = models.CharField(max_length=10, choices=METHOD_CHOICES, blank=True)
    checkout_session_id = models.CharField(max_length=100, blank=True, db_index=True)
    checkout_started_at = models.DateTimeField(null=True, blank=True)
    payment_reference = models.CharField(max_length=100, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    staff_note = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.reference

    @property
    def hold_active(self):
        return self.status == self.PENDING_PAYMENT and self.hold_expires_at > timezone.now()

    @property
    def public_status(self):
        """Status as passengers see it (an unpaid hold that ran out reads as expired)."""
        if self.status == self.PENDING_PAYMENT and not self.hold_active:
            return self.EXPIRED
        return self.status


class BookingItem(models.Model):
    """One passenger on one trip. Becomes one Ticket once the booking is paid."""
    OUTBOUND = 'OUT'
    RETURN = 'RET'
    LEG_CHOICES = [(OUTBOUND, 'Outbound'), (RETURN, 'Return')]

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='items')
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name='online_booking_items')
    leg = models.CharField(max_length=3, choices=LEG_CHOICES, default=OUTBOUND)
    passenger_index = models.PositiveSmallIntegerField(help_text='Same number = same person on both legs')
    passenger_name = models.CharField(max_length=100)
    age_group = models.CharField(max_length=7, choices=Ticket.AGE_GROUP_CHOICES)
    seat_number = models.CharField(max_length=10)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    discount = models.DecimalField(max_digits=10, decimal_places=2)
    ticket = models.OneToOneField(Ticket, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='online_booking_item')

    class Meta:
        ordering = ['leg', 'passenger_index']

    def __str__(self):
        return f'{self.passenger_name} · seat {self.seat_number}'


class BookingRequest(models.Model):
    """A passenger asking for a free rebooking or a refund (e.g. after a weather suspension)."""
    REBOOK = 'REBOOK'
    REFUND = 'REFUND'
    KIND_CHOICES = [(REBOOK, 'Free rebooking'), (REFUND, 'Refund')]
    OPEN = 'OPEN'
    DONE = 'DONE'
    STATUS_CHOICES = [(OPEN, 'Open'), (DONE, 'Done')]

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='requests')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    message = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=OPEN)
    staff_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Rebooking / refund request'

    def __str__(self):
        return f'{self.get_kind_display()} · {self.booking.reference}'
