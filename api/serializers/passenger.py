from rest_framework import serializers
from api.models import Passenger

class PassengerSerializer(serializers.ModelSerializer):
    ticket_count = serializers.IntegerField(read_only=True)  # only in the passenger list

    class Meta:
        model = Passenger
        fields = ['id', 'name', 'email', 'phone', 'total_bookings', 'ticket_count', 'created_at', 'updated_at']