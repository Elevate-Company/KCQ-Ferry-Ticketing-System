from django.db import transaction
from django.db.models import Count
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework import status

from api.activity import record, status_name
from api.models import Passenger, Ticket, Log
from api.serializers import PassengerSerializer, TicketSerializer

@extend_schema(tags=["Passenger"])
class PassengerViewSet(viewsets.ModelViewSet):
    queryset = Passenger.objects.all()
    serializer_class = PassengerSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        passenger = serializer.save()
        record(self.request, 'CREATE', 'Passenger', passenger.id, f'Added passenger {passenger.name}')

    def perform_update(self, serializer):
        fields = sorted(set(serializer.validated_data))
        passenger = serializer.save()
        record(self.request, 'UPDATE', 'Passenger', passenger.id,
               f"Updated passenger {passenger.name} ({', '.join(fields) or 'no fields'})")

    def list(self, request, *args, **kwargs):
        """Retrieve all passengers with total count."""
        passengers = list(Passenger.objects.annotate(ticket_count=Count('ticket')).order_by('id'))
        total_passengers = len(passengers)

        # Serialize the passengers data
        serializer = PassengerSerializer(passengers, many=True)
        
        # Return the list of passengers and the total count
        return Response({
            'total_passengers': total_passengers,
            'passengers': serializer.data
        }, status=status.HTTP_200_OK)

    def destroy(self, request, pk=None):
        """
        Log delete attempt for passenger instead of actually deleting.
        Only admin can permanently delete passengers.
        """
        try:
            passenger = self.get_object()
            
            # Create log entry for the deletion attempt
            Log.objects.create(
                user=request.user,
                action='DELETE',
                model_name='Passenger',
                object_id=str(passenger.id),
                details=f"Delete attempted for passenger: {passenger.name}",
                ip_address=self.get_client_ip(request)
            )
            
            # Return success message but don't actually delete
            return Response(
                {"detail": "Delete request has been logged. Administrator will review the request."},
                status=status.HTTP_200_OK
            )
        except Exception as e:
            return Response(
                {"detail": f"Failed to process delete request: {str(e)}"},
                status=status.HTTP_400_BAD_REQUEST
            )
            
    def get_client_ip(self, request):
        """Get client IP address from request"""
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0]
        else:
            ip = request.META.get('REMOTE_ADDR')
        return ip
    
    # Update boarding status for a specific ticket
    @action(detail=True, methods=['patch'], url_path='update-ticket-boarding-status')
    def update_ticket_boarding_status(self, request, pk=None):
        passenger = self.get_object()
        boarding_status = request.data.get('boarding_status')
        ticket_number = request.data.get('ticket_number')
        
        if not ticket_number:
            return Response({"detail": "Ticket number is required."}, status=status.HTTP_400_BAD_REQUEST)
            
        if boarding_status not in dict(Ticket.BOARDING_STATUS_CHOICES):
            return Response({"detail": "Invalid boarding status."}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            # Find the specific ticket
            ticket = Ticket.objects.get(ticket_number=ticket_number, passenger=passenger)
            
            # Check rules for status updates
            # Nothing changes once a ticket is BOARDED.
            if ticket.boarding_status == 'BOARDED' and boarding_status != 'BOARDED':
                return Response({"detail": "Cannot change status once BOARDED."}, status=status.HTTP_400_BAD_REQUEST)

            # BOARDED is set only by scanning the ticket (POST /api/tickets/validate-scan/),
            # never by hand from here.
            if boarding_status == 'BOARDED' and ticket.boarding_status != 'BOARDED':
                return Response(
                    {"detail": "Only the ticket scanner can mark a ticket as boarded."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            
            if ticket.boarding_status == 'CANCELLED' and boarding_status != 'CANCELLED':
                # A cancelled ticket gave its seat back. Restore it only if nobody has that seat now.
                from website.services import lock_seat_pools, taken_seats
                with transaction.atomic():
                    trip = lock_seat_pools([ticket.trip_id])[ticket.trip_id]
                    if ticket.seat_number and ticket.seat_number in taken_seats(trip, exclude_ticket_id=ticket.pk):
                        return Response(
                            {"detail": f"Seat {ticket.seat_number} was sold again after this ticket was cancelled, "
                                       "so it can't be restored. Issue a new ticket instead."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    previous = ticket.boarding_status
                    ticket.boarding_status = boarding_status
                    ticket.save(update_fields=['boarding_status', 'updated_at'])
                    self.log_status(request, ticket, previous)
                return Response({"detail": "Boarding status updated successfully for ticket."}, status=status.HTTP_200_OK)

            # Update the ticket's boarding status and save
            previous = ticket.boarding_status
            ticket.boarding_status = boarding_status
            ticket.save(update_fields=['boarding_status', 'updated_at'])
            self.log_status(request, ticket, previous)

            return Response({"detail": "Boarding status updated successfully for ticket."}, status=status.HTTP_200_OK)
        except Ticket.DoesNotExist:
            return Response({"detail": "Ticket not found."}, status=status.HTTP_404_NOT_FOUND)
            
    @staticmethod
    def log_status(request, ticket, previous):
        if previous != ticket.boarding_status:
            record(request, 'UPDATE', 'Ticket', ticket.id,
                   f'Ticket {ticket.ticket_number} ({ticket.passenger.name}): '
                   f'{status_name(previous)} → {status_name(ticket.boarding_status)}')

    # Add an endpoint to get tickets for a passenger
    @action(detail=True, methods=['get'], url_path='tickets')
    def get_tickets(self, request, pk=None):
        """Get all tickets for a specific passenger."""
        passenger = self.get_object()
        tickets = Ticket.objects.filter(passenger=passenger).select_related(
            'trip__ferry_boat', 'trip__created_by', 'passenger', 'created_by', 'baggage',
        ).order_by('id')
        serializer = TicketSerializer(tickets, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
