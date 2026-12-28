from django.db import models, transaction
from django.core.exceptions import ValidationError
from decimal import Decimal
from django.core.files.base import ContentFile
from io import BytesIO
from autoslug import AutoSlugField

from authentication.models import Account

import qrcode


class FerryBoat(models.Model):
    name = models.CharField(max_length=100, unique=True)
    capacity = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    slug = AutoSlugField(populate_from='name')

    def __str__(self):
        return self.name

class Trip(models.Model):
    ferry_boat = models.ForeignKey(FerryBoat, on_delete=models.CASCADE)
    origin = models.CharField(max_length=100)
    destination = models.CharField(max_length=100)
    departure_time = models.DateTimeField()
    arrival_time = models.DateTimeField()
    available_seats = models.PositiveIntegerField()
    # Different routes on the same sailing share numbered seats.
    sailing_group = models.UUIDField(null=True, blank=True, db_index=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(Account, on_delete=models.CASCADE)

    def __str__(self):
        return f"{self.origin} to {self.destination} ({self.departure_time} - {self.arrival_time})"

class Passenger(models.Model):
    name = models.CharField(max_length=100)
    email = models.CharField(max_length=255, null=True, blank=True)
    phone = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    total_bookings = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

class Baggage(models.Model):
    weight = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)
    free_weight_limit = models.DecimalField(max_digits=5, decimal_places=2, default=7.00)
    excess_weight = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)
    excess_fee_per_kg = models.DecimalField(max_digits=10, decimal_places=2, default=50.00)
    total_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        # Calculate excess weight if any
        # Convert all values to Decimal to avoid type issues
        weight = Decimal(str(self.weight))
        free_limit = Decimal(str(self.free_weight_limit))
        fee_per_kg = Decimal(str(self.excess_fee_per_kg))
        
        if weight > free_limit:
            self.excess_weight = weight - free_limit
            self.total_fee = self.excess_weight * fee_per_kg
        else:
            self.excess_weight = Decimal('0.00')
            self.total_fee = Decimal('0.00')
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Baggage: {self.weight}kg (Excess: {self.excess_weight}kg, Fee: PHP{self.total_fee})"

class Ticket(models.Model):
    AGE_GROUP_CHOICES = [
        ('adult', 'Adult'),
        ('child', 'Child'),
        ('student', 'Student'),
        ('senior', 'Senior'),
        ('infant', 'Infant'),
    ]
    
    PAYMENT_METHOD_CHOICES = [
        ('CASH', 'Cash'),
        ('GCASH', 'GCash'),
        ('MAYA', 'Maya'),
        ('CARD', 'Card'),  # online bookings paid by credit/debit card (website app)
        ('QRPH', 'QR Ph'),
    ]

    BOARDING_STATUS_CHOICES = [
        ('NOT_BOARDED', 'Not Boarded'),
        ('BOARDED', 'Boarded'),
        ('CANCELLED', 'Cancelled'),
    ]

    # One base fare for every route. Reports sum the discounted ticket price.
    BASE_FARE = Decimal('480.00')

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE)
    passenger = models.ForeignKey(Passenger, on_delete=models.CASCADE)
    ticket_number = models.CharField(max_length=50, unique=True)
    seat_number = models.CharField(max_length=10, blank=True, null=True)
    age_group = models.CharField(max_length=7, choices=AGE_GROUP_CHOICES)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=BASE_FARE)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    payment_method = models.CharField(max_length=5, choices=PAYMENT_METHOD_CHOICES, default='CASH')
    payment_reference = models.CharField(max_length=50, blank=True, null=True, help_text="Reference number for online payments")
    cash_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    issue_date = models.DateTimeField(auto_now_add=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(Account, on_delete=models.CASCADE)
    baggage_ticket = models.BooleanField(default=False)
    baggage = models.OneToOneField(Baggage, on_delete=models.SET_NULL, null=True, blank=True)
    is_delete = models.BooleanField(default=False)
    boarding_status = models.CharField(
        max_length=15,
        choices=BOARDING_STATUS_CHOICES,
        default='NOT_BOARDED'
    )
    # Commenting out QR code field for now
    # qr_code = models.ImageField(upload_to='tickets/qr_codes/', blank=True, null=True)

    def __str__(self):
        return f"Ticket {self.ticket_number} for {self.passenger.name}"

    FARE_MULTIPLIER = {
        'adult': Decimal('1.00'),
        'student': Decimal('0.80'),  # 20% off
        'senior': Decimal('0.80'),   # 20% off
        'child': Decimal('0.50'),    # 4-10 years, 50% off
        'infant': Decimal('0.00'),   # 1-3 years, free
    }

    def calculate_discount(self):
        """Set price and discount from the age group, so the server decides the fare."""
        multiplier = self.FARE_MULTIPLIER.get(self.age_group, Decimal('1.00'))
        self.price = (self.BASE_FARE * multiplier).quantize(Decimal('0.01'))
        self.discount = self.BASE_FARE - self.price

    # Commenting out QR code generation methods
    # def generate_qr_code(self):
    #     if not self.ticket_number:
    #         return
            
    #     qr = qrcode.QRCode(
    #         version=1,
    #         error_correction=qrcode.constants.ERROR_CORRECT_L,
    #         box_size=10,
    #         border=4,
    #     )
    #     qr.add_data(self.ticket_number)
    #     qr.make(fit=True)

    #     img = qr.make_image(fill='black', back_color='white')
    #     buffer = BytesIO()
    #     img.save(buffer, format='PNG')
    #     buffer.seek(0)

    #     self.qr_code.save(f"{self.ticket_number}_qr.png", ContentFile(buffer.read()), save=False)

    # def get_qr_code_url(self):
    #     if self.qr_code:
    #         return self.qr_code.url
    #     return None

    def save(self, *args, booking=None, **kwargs):
        # Price the ticket only when it is sold. Later saves (boarding status,
        # baggage) must not rewrite what a passenger already paid.
        if self._state.adding:
            self.calculate_discount()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and not {'trip', 'trip_id', 'seat_number'}.intersection(update_fields):
            return super().save(*args, **kwargs)

        if self.trip.sailing_group:
            from website.services import lock_seat_pools, seat_numbers, taken_seats

            with transaction.atomic():
                trip = lock_seat_pools([self.trip_id])[self.trip_id]
                if self.seat_number not in seat_numbers(trip):
                    raise ValidationError({'seat_number': 'Choose a valid seat for this sailing.'})
                if self.seat_number in taken_seats(trip, exclude_booking=booking, exclude_ticket_id=self.pk):
                    raise ValidationError({'seat_number': f'Seat {self.seat_number} has already been taken on this sailing.'})
                return super().save(*args, **kwargs)

        super().save(*args, **kwargs)  # Save without QR code generation

    class Meta:
        # One live ticket per seat. A cancelled ticket keeps its seat number for
        # the record, but the seat can be sold again.
        constraints = [
            models.UniqueConstraint(
                fields=['trip', 'seat_number'],
                condition=~models.Q(boarding_status='CANCELLED'),
                name='unique_live_seat_per_trip',
            ),
        ]

class Log(models.Model):
    ACTION_CHOICES = [
        ('CREATE', 'Create'),
        ('UPDATE', 'Update'),
        ('DELETE', 'Delete'),
        ('LOGIN', 'Login'),
        ('LOGOUT', 'Logout'),
        ('OTHER', 'Other'),
    ]

    user = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='logs')
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    model_name = models.CharField(max_length=50)  # The model that was affected
    object_id = models.CharField(max_length=50, null=True, blank=True)  # ID of the affected object
    details = models.TextField(null=True, blank=True)  # Additional details
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'Activity Log'
        verbose_name_plural = 'Activity Logs'

    def __str__(self):
        return f"{self.user} - {self.action} {self.model_name} at {self.timestamp}"
