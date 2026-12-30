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


class PasswordResetThrottled(APIView):
    """Public, and limited so nobody can flood an inbox or guess links."""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_scope = 'password_reset'

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle
        return [ScopedRateThrottle()]


@extend_schema(tags=["Authentication"])
class PasswordResetRequestView(PasswordResetThrottled):
    """Email a reset link to the staff account that uses this email.

    The answer is the same whether or not an account was found, so this can't be
    used to check which emails have accounts.
    """
    SENT = 'If a staff account uses that email, we sent it a link to reset the password. Check your inbox and spam folder.'

    def post(self, request):
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError
        from api.activity import client_ip
        from .models import Account
        from .password_reset import send_reset_email

        email = str(request.data.get('email') or '').strip()
        try:
            validate_email(email)
        except ValidationError:
            return Response({'error': 'Enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)

        from KCQ.background import run_in_background

        ip = client_ip(request)

        def send_and_log(user):
            sent = send_reset_email(user)
            Log.objects.create(
                user=user, action='OTHER', model_name='Account', object_id=str(user.id),
                details=(f'Password reset link sent to {user.email}' if sent
                         else f'Password reset link to {user.email} could not be sent'),
                ip_address=ip,
            )

        # Answer right away; the email goes out after, so a slow email service can't hold up the page.
        for user in Account.objects.filter(email__iexact=email, is_active=True):
            run_in_background(send_and_log, user)
        return Response({'message': self.SENT}, status=status.HTTP_200_OK)


@extend_schema(tags=["Authentication"])
class PasswordResetConfirmView(PasswordResetThrottled):
    """GET checks a reset link; POST sets the new password with it."""
    BAD_LINK = 'This reset link is invalid, already used or expired. Ask for a new one.'

    def get(self, request):
        from .password_reset import user_from_link
        user = user_from_link(request.query_params.get('uid'), request.query_params.get('token'))
        if user is None:
            return Response({'error': self.BAD_LINK}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'username': user.username}, status=status.HTTP_200_OK)

    def post(self, request):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError
        from api.activity import client_ip
        from .password_reset import user_from_link

        user = user_from_link(request.data.get('uid'), request.data.get('token'))
        if user is None:
            return Response({'error': self.BAD_LINK}, status=status.HTTP_400_BAD_REQUEST)

        new_password = str(request.data.get('new_password') or '')
        confirm_password = str(request.data.get('confirm_password') or '')
        if not new_password:
            return Response({'new_password': ['Enter a new password.']}, status=status.HTTP_400_BAD_REQUEST)
        if new_password != confirm_password:
            return Response({'confirm_password': ['Passwords do not match.']}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_password(new_password, user=user)
        except ValidationError as error:
            return Response({'new_password': list(error.messages)}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save(update_fields=['password'])
        # Log out every device that was signed in with the old password.
        Token.objects.filter(user=user).delete()
        Log.objects.create(
            user=user, action='UPDATE', model_name='Account', object_id=str(user.id),
            details=f'{user.username} reset their password with an email link',
            ip_address=client_ip(request),
        )
        return Response({'message': 'Your password was changed. You can log in now.'}, status=status.HTTP_200_OK)


@extend_schema(tags=["Authentication"], request=None)
class LogoutView(APIView):
    """Record that a staff member logged out. The app forgets its saved login itself."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from api.activity import record
        record(request, 'LOGOUT', 'Account', request.user.id, f'Employee {request.user.username} logged out')
        return Response({'message': 'Logged out'}, status=status.HTTP_200_OK)
