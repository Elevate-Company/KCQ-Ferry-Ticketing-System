from datetime import timedelta

from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.formats import date_format
from rest_framework import viewsets, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError
from rest_framework.decorators import action

from api.models import Ticket, Trip, Passenger, Log
from api.serializers import TicketSerializer

def can_board_now(trip):
    """True on the day of the trip. The 3 hours cover trips that leave around midnight."""
    now = timezone.now()
    return (timezone.localdate(trip.departure_time) == timezone.localdate(now)
            or abs(trip.departure_time - now) <= timedelta(hours=3))


@extend_schema(tags=["Ticket"])
class TicketViewSet(viewsets.ModelViewSet):
    # Load everything TicketSerializer shows in one query, not several per ticket.
    queryset = Ticket.objects.select_related(
        'trip__ferry_boat', 'trip__created_by', 'passenger', 'created_by', 'baggage',
    ).order_by('id')
    serializer_class = TicketSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'ticket_number'

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action != 'list':
            return queryset
        # Reports: ?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD keeps tickets sold on those days (Manila time).
        for param, lookup in (('start_date', 'created_at__date__gte'), ('end_date', 'created_at__date__lte')):
            value = self.request.query_params.get(param)
            if not value:
                continue
            day = parse_date(value) if len(value) == 10 else None
            if day is None:
                raise ValidationError({param: 'Use a date like 2026-12-28.'})
            queryset = queryset.filter(**{lookup: day})
        return queryset
    
    # Add a new action to get tickets by passenger ID
    @action(detail=False, methods=['get'], url_path='by-passenger/(?P<passenger_id>[^/.]+)')
    def by_passenger(self, request, passenger_id=None):
        """
        Get all tickets associated with a specific passenger
        """
        try:
            # Verify the passenger exists
            try:
                passenger = Passenger.objects.get(id=passenger_id)
            except Passenger.DoesNotExist:
                return Response(
                    {'error': f'Passenger with id {passenger_id} does not exist'}, 
                    status=status.HTTP_404_NOT_FOUND
                )
                
            # Get all tickets for this passenger
            tickets = self.get_queryset().filter(passenger=passenger)
            serializer = self.get_serializer(tickets, many=True)
            
            return Response(serializer.data, status=status.HTTP_200_OK)
            
        except Exception as e:
            return Response(
                {'error': f'An error occurred retrieving tickets: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    # Add a new action to get tickets by trip ID
    @action(detail=False, methods=['get'], url_path='by-trip/(?P<trip_id>[^/.]+)')
    def by_trip(self, request, trip_id=None):
        """
        Get all tickets associated with a specific trip
        """
        try:
            # Verify the trip exists
            try:
                trip = Trip.objects.get(id=trip_id)
            except Trip.DoesNotExist:
                return Response(
                    {'error': f'Trip with id {trip_id} does not exist'}, 
                    status=status.HTTP_404_NOT_FOUND
                )
                
            # Get all tickets for this trip
            tickets = self.get_queryset().filter(trip=trip)
            serializer = self.get_serializer(tickets, many=True)
            
            return Response(serializer.data, status=status.HTTP_200_OK)
            
        except Exception as e:
            return Response(
                {'error': f'An error occurred retrieving tickets: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    # Add a new action for validating tickets when scanned
    @action(detail=False, methods=['post'], url_path='validate-scan')
    def validate_scan(self, request):
        ticket_number = request.data.get('ticket_number')
        
        if not ticket_number:
            return Response(
                {'error': 'Ticket number is required'}, 
                status=status.HTTP_400_BAD_REQUEST
            )
            
        try:
            # Find the ticket
            ticket = self.get_queryset().get(ticket_number=ticket_number)
            
            # Check if the ticket has already been used (passenger already boarded)
            if ticket.boarding_status == 'BOARDED':
                return Response({
                    'valid': False,
                    'message': 'Ticket has already been used',
                    'ticket': self.get_serializer(ticket).data
                }, status=status.HTTP_200_OK)
            
            # Check if the ticket is cancelled
            if ticket.boarding_status == 'CANCELLED':
                return Response({
                    'valid': False,
                    'message': 'Ticket has been cancelled',
                    'ticket': self.get_serializer(ticket).data
                }, status=status.HTTP_200_OK)
                
            # Leave a ticket for another day unused, so it still works on the right day
            if not can_board_now(ticket.trip):
                departure = date_format(timezone.localtime(ticket.trip.departure_time), 'M j, Y, g:i A')
                return Response({
                    'valid': False,
                    'message': f'This ticket is for {departure}. It can only be used on the day of the trip.',
                    'ticket': self.get_serializer(ticket).data
                }, status=status.HTTP_200_OK)

            # Update ticket boarding status to BOARDED
            ticket.boarding_status = 'BOARDED'
            ticket.save()
            
            # Log the boarding action
            Log.objects.create(
                user=request.user,
                action='BOARD',
                model_name='Ticket',
                object_id=str(ticket.id),
                details=f"Passenger {ticket.passenger.name} boarded with ticket {ticket_number}",
                ip_address=self.get_client_ip(request)
            )
            
            # Return ticket details
            return Response({
                'valid': True,
                'message': 'Ticket validated successfully',
                'ticket': self.get_serializer(ticket).data
            }, status=status.HTTP_200_OK)
            
        except Ticket.DoesNotExist:
            return Response({
                'valid': False,
                'message': 'Invalid ticket number',
            }, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({
                'valid': False,
                'message': f'Error validating ticket: {str(e)}',
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def create(self, request, *args, **kwargs):
        try:
            # Check for both trip and trip_id in request data
            trip_id = request.data.get('trip_id') or request.data.get('trip')
            passenger_id = request.data.get('passenger_id') or request.data.get('passenger')
            
            if not trip_id:
                return Response(
                    {'error': 'trip_id field is required'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            if not passenger_id:
                return Response(
                    {'error': 'passenger_id field is required'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Convert to integers if they're strings
            trip_id = int(trip_id)
            passenger_id = int(passenger_id)

            # Verify the trip and passenger exist
            try:
                trip = Trip.objects.get(id=trip_id)
                passenger = Passenger.objects.get(id=passenger_id)
            except Trip.DoesNotExist:
                return Response(
                    {'error': f'Trip with id {trip_id} does not exist'}, 
                    status=status.HTTP_404_NOT_FOUND
                )
            except Passenger.DoesNotExist:
                return Response(
                    {'error': f'Passenger with id {passenger_id} does not exist'}, 
                    status=status.HTTP_404_NOT_FOUND
                )

            # Create serializer with request context
            data = request.data.copy()
            if 'trip_id' in data and 'trip' not in data:
                data['trip'] = data['trip_id']
            if 'passenger_id' in data and 'passenger' not in data:
                data['passenger'] = data['passenger_id']

            serializer = self.get_serializer(data=data, context={'request': request})
            serializer.is_valid(raise_exception=True)
            
            # Add the authenticated user as creator
            ticket = serializer.save(created_by=request.user)
            
            # Log the ticket creation
            Log.objects.create(
                user=request.user,
                action='CREATE',
                model_name='Ticket',
                object_id=str(ticket.id),
                details=f"Ticket {ticket.ticket_number} created for {passenger.name}, trip {trip.origin} to {trip.destination}",
                ip_address=self.get_client_ip(request)
            )
            
            # Return the created ticket data
            return Response(
                serializer.data,
                status=status.HTTP_201_CREATED
            )
            
        except ValidationError as e:
            return Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )
        except DjangoValidationError as e:
            return Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {'error': f'An unexpected error occurred: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
            
    def destroy(self, request, *args, **kwargs):
        """
        Log a delete request instead of deleting: a ticket is a sales record.
        Same as passengers - only an administrator deletes, from Django admin.
        """
        ticket = self.get_object()
        reason = str(request.data.get('reason', '')).strip()
        if not reason:
            return Response(
                {"detail": "Give a reason for deleting this ticket."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        Log.objects.create(
            user=request.user,
            action='DELETE',
            model_name='Ticket',
            object_id=str(ticket.ticket_number),
            details=(
                f"Delete requested for ticket {ticket.ticket_number} "
                f"({ticket.passenger.name}, seat {ticket.seat_number}, {ticket.boarding_status}). "
                f"Reason: {reason[:500]}"
            ),
            ip_address=self.get_client_ip(request),
        )
        return Response(
            {"detail": "Delete request has been logged. Administrator will review the request."},
            status=status.HTTP_200_OK,
        )

    def get_client_ip(self, request):
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0]
        else:
            ip = request.META.get('REMOTE_ADDR')
        return ip