from rest_framework import generics, permissions
from rest_framework.authtoken.views import ObtainAuthToken
from drf_spectacular.utils import extend_schema

from django.shortcuts import render
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.authtoken.models import Token
from django.contrib.auth import authenticate
from drf_spectacular.utils import extend_schema
from rest_framework.authtoken.views import ObtainAuthToken
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from .serializers import EmployeeLoginSerializer, AdminLoginSerializer
from api.models import Log

@extend_schema(tags=["Authentication"])
class EmployeeLoginView(APIView):
    serializer_class = EmployeeLoginSerializer
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = self.serializer_class(data=request.data)
        if not serializer.is_valid():
            return Response({
                'error': 'Enter your username and password.'
            }, status=status.HTTP_400_BAD_REQUEST)

        user = authenticate(request, **serializer.validated_data)
        if user is None:
            return Response({
                'error': 'Invalid username or password.'
            }, status=status.HTTP_401_UNAUTHORIZED)

        token, _ = Token.objects.get_or_create(user=user)
        Log.objects.create(
            user=user,
            action='LOGIN',
            model_name='Account',
            object_id=str(user.id),
            details=f"Employee {user.username} logged in",
            ip_address=self.get_client_ip(request)
        )

        return Response({
            'message': 'Login successful',
            'token': token.key,
            'first_name': user.first_name,
            'last_name': user.last_name,
            'username': user.username,
            'employee_number': user.employee_number,
        }, status=status.HTTP_200_OK)

    def get_client_ip(self, request):
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0]
        else:
            ip = request.META.get('REMOTE_ADDR')
        return ip

@extend_schema(tags=["Authentication"])
class AdminLoginView(APIView):
    serializer_class = AdminLoginSerializer
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        username = request.data.get('username')
        password = request.data.get('password')

        user = authenticate(username=username, password=password)

        if not user:
            return Response({
                'error': 'Invalid login credentials'
            }, status=status.HTTP_401_UNAUTHORIZED)

        if not user.is_staff:
            return Response(
                {'error': 'Access denied: Unauthorized login'}, 
                status=status.HTTP_401_UNAUTHORIZED
            )

        if user:
            token, created = Token.objects.get_or_create(user=user)
            
            # Log the login activity
            Log.objects.create(
                user=user,
                action='LOGIN',
                model_name='Account',
                object_id=str(user.id),
                details=f"Admin {user.username} logged in",
                ip_address=self.get_client_ip(request)
            )

            return Response({
                'message': 'Login successful',
                'token': token.key
            }, status=status.HTTP_200_OK)
        else:
            return Response({
                'error': 'Invalid credentials'
            }, status=status.HTTP_401_UNAUTHORIZED)
    
    def get_client_ip(self, request):
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0]
        else:
            ip = request.META.get('REMOTE_ADDR')
        return ip

# Original ObtainAuthToken view - for backwards compatibility
@extend_schema(tags=["Authentication"])
class ObtainAuthTokenView(ObtainAuthToken):
    pass


@extend_schema(tags=["Authentication"], request=None)
class LogoutView(APIView):
    """Record that a staff member logged out. The app forgets its saved login itself."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from api.activity import record
        record(request, 'LOGOUT', 'Account', request.user.id, f'Employee {request.user.username} logged out')
        return Response({'message': 'Logged out'}, status=status.HTTP_200_OK)
