from datetime import timedelta

from django.utils import timezone
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework import status

from api.models import Trip
from api.serializers import TripSerializer
from website.services import seat_numbers, seats_left_by_trip, taken_seats

@extend_schema(tags=["Trip"])
class TripViewSet(viewsets.ModelViewSet):
    queryset = Trip.objects.select_related('ferry_boat', 'created_by').order_by('id')
    serializer_class = TripSerializer
    permission_classes = [IsAuthenticated]
    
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
