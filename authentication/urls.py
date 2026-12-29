from django.contrib import admin 
from django.urls import path, include

from .views import (
    ObtainAuthTokenView, EmployeeLoginView, AdminLoginView, LogoutView,
    PasswordResetRequestView, PasswordResetConfirmView,
)

urlpatterns = [
    path('get-token/', ObtainAuthTokenView.as_view(), name='api_get_token'),
    path('login/', EmployeeLoginView.as_view(), name='login'),
    path('admin/login/', AdminLoginView.as_view(), name='login_admin'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('password-reset/', PasswordResetRequestView.as_view(), name='password_reset'),
    path('password-reset/confirm/', PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
]
