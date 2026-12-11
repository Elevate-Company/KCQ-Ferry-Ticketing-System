from django.db.models import Count
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated

from .models import Booking


class BookingNotificationSerializer(serializers.ModelSerializer):
    origin = serializers.CharField(source='trip.origin', read_only=True)
    destination = serializers.CharField(source='trip.destination', read_only=True)
    ticket_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Booking
        fields = ('reference', 'paid_at', 'origin', 'destination', 'ticket_count')
        read_only_fields = fields


@method_decorator(never_cache, name='dispatch')
class BookingNotificationList(ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = BookingNotificationSerializer
    pagination_class = None

    def get_queryset(self):
        return (
            Booking.objects.filter(status=Booking.CONFIRMED, paid_at__isnull=False)
            .select_related('trip')
            .annotate(ticket_count=Count('items__ticket'))
            .filter(ticket_count__gt=0)
            .order_by('-paid_at', '-pk')[:30]
        )
