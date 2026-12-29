from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from api.models import FerryBoat, Trip

class FerryBoatNameSerializer(serializers.ModelSerializer):
    slug = serializers.CharField()

    class Meta:
        model = FerryBoat
        fields = ['slug']

class TripSerializer(serializers.ModelSerializer):
    ferry_boat = FerryBoatNameSerializer()
    created_by = serializers.StringRelatedField(read_only=True)  # Assuming this is set by the authenticated user
    
    class Meta:
        model = Trip
        fields = '__all__'

    def validate(self, data):
        trip = self.instance
        departure = data.get('departure_time', getattr(trip, 'departure_time', None))
        arrival = data.get('arrival_time', getattr(trip, 'arrival_time', None))
        if departure and arrival and arrival <= departure:
            raise ValidationError({'arrival_time': 'Arrival time must be after departure time.'})
        # A new trip, or a new departure time, can't be in the past. Editing other details
        # of a trip that has already left is still allowed.
        moved = trip is None or ('departure_time' in data and data['departure_time'] != trip.departure_time)
        if moved and departure and departure <= timezone.now():
            raise ValidationError({'departure_time': 'Departure time must be in the future.'})
        return data

    def create(self, validated_data):
        ferry_boat_data = validated_data.pop('ferry_boat')
        # Check if the ferry boat exists

        if not ferry_boat_data:
            raise ValidationError({'ferry_boat': 'Need specify the ferry boat of this trip.'})

        try:
            ferry_boat = FerryBoat.objects.get(slug=ferry_boat_data['slug'])
        except FerryBoat.DoesNotExist:
            raise ValidationError({'ferry_boat': 'Ferry boat with this name does not exist.'})
        
        created_by = self.context['request'].user
        trip = Trip.objects.create(ferry_boat=ferry_boat, created_by=created_by, **validated_data)

        return trip
    
    def update(self, instance, validated_data):
        ferry_boat_data = validated_data.pop('ferry_boat', None)

        if not ferry_boat_data:
            raise ValidationError({'ferry_boat': 'Need specify the ferry boat of this trip.'})
        
        try:
            ferry_boat = FerryBoat.objects.get(slug=ferry_boat_data['slug'])
            instance.ferry_boat = ferry_boat
        except FerryBoat.DoesNotExist:
            raise ValidationError({'ferry_boat': 'Ferry boat with this slug does not exist.'})

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()
        return instance