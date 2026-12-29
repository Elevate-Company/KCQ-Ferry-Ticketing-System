from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework import status

from api.activity import record, when
from api.models import Ticket, Trip
from api.serializers import TripSerializer
from website.models import Booking
from website.services import seat_numbers, seats_left_by_trip, taken_seats

@extend_schema(tags=["Trip"])
class TripViewSet(viewsets.ModelViewSet):
    queryset = Trip.objects.select_related('ferry_boat', 'created_by').order_by('id')
    serializer_class = TripSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        trip = serializer.save()
        record(self.request, 'CREATE', 'Trip', trip.id,
               f'Added trip #{trip.id}, {trip.origin} to {trip.destination}, {when(trip.departure_time)}, '
               f'{trip.available_seats} seats')

    def perform_update(self, serializer):
        before = serializer.instance
        old = {'departure': before.departure_time, 'arrival': before.arrival_time,
               'seats': before.available_seats, 'boat': before.ferry_boat.slug}
        trip = serializer.save()
        new = {'departure': trip.departure_time, 'arrival': trip.arrival_time,
               'seats': trip.available_seats, 'boat': trip.ferry_boat.slug}
        changes = []
        for key in ('departure', 'arrival'):
            if old[key] != new[key]:
                changes.append(f'{key} {when(old[key])} → {when(new[key])}')
        for key in ('seats', 'boat'):
            if old[key] != new[key]:
                changes.append(f'{key} {old[key]} → {new[key]}')
        record(self.request, 'UPDATE', 'Trip', trip.id,
               f'Changed trip #{trip.id}, {trip.origin} to {trip.destination}: '
               + ('; '.join(changes) if changes else 'no changes'))

    def destroy(self, request, *args, **kwargs):
        """Delete a trip only if nothing was sold on it: deleting also erases its tickets and bookings."""
        trip = self.get_object()
        tickets = Ticket.objects.filter(trip=trip).count()
        bookings = Booking.objects.filter(
            Q(trip=trip) | Q(return_trip=trip) | Q(items__trip=trip)
        ).distinct().count()
        if tickets or bookings:
            sold = [f'{n} {word}{"" if n == 1 else "s"}'
                    for n, word in ((tickets, 'ticket'), (bookings, 'online booking')) if n]
            return Response(
                {'detail': f"This trip can't be deleted because it has {' and '.join(sold)}. "
                           "Deleting it would erase them."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = str(request.data.get('reason') or '').strip() or 'No reason given'
        record(request, 'DELETE', 'Trip', trip.id,
               f'Deleted trip #{trip.id}, {trip.origin} to {trip.destination}, {when(trip.departure_time)}. '
               f'Reason: {reason}')
        trip.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'], url_path='seats-left')
    def seats_left(self, request):
        """Free seats on every upcoming trip, as {trip_id: seats}, in one request."""
        # A day of margin, so a trip about to leave is not dropped by a wrong clock on the device.
        trips = Trip.objects.filter(departure_time__gte=timezone.now() - timedelta(days=1))
        return Response(seats_left_by_trip(trips))

    @action(detail=True, methods=['get'], url_path='booked-seats')
    def booked_seats(self, request, pk=None):
        """
        Get the list of booked seats for a specific trip
        """
        try:
            trip = self.get_object()
            taken = taken_seats(trip)
            booked_seats = [seat for seat in seat_numbers(trip) if seat in taken]
            
            return Response({
                'trip_id': trip.id,
                'booked_seats': booked_seats,
                'total_booked': len(booked_seats)
            }, status=status.HTTP_200_OK)
        except Trip.DoesNotExist:
            return Response(
                {'error': 'Trip not found'}, 
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            return Response(
                {'error': f'Failed to fetch booked seats: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
