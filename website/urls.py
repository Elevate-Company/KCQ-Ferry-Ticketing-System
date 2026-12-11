from django.urls import path

from . import views

# Mounted at /api/public/
urlpatterns = [
    path('site/', views.SiteView.as_view()),
    path('trips/', views.TripSearchView.as_view()),
    path('trips/<int:pk>/', views.TripDetailView.as_view()),
    path('trips/<int:pk>/seats/', views.TripSeatsView.as_view()),
    path('bookings/', views.BookingCreateView.as_view()),
    path('bookings/lookup/', views.BookingLookupView.as_view()),
    path('bookings/<str:reference>/', views.BookingDetailView.as_view()),
    path('bookings/<str:reference>/pay/', views.BookingPayView.as_view()),
    path('bookings/<str:reference>/cancel/', views.BookingCancelView.as_view()),
    path('bookings/<str:reference>/requests/', views.BookingRequestView.as_view()),
    path('bookings/<str:reference>/test-pay/', views.BookingTestPayView.as_view()),
    path('payments/paymongo/webhook/', views.paymongo_webhook),
    path('outlets/', views.OutletListView.as_view()),
    path('faqs/', views.FAQListView.as_view()),
    path('advisories/', views.AdvisoryListView.as_view()),
    path('advisories/<int:pk>/', views.AdvisoryDetailView.as_view()),
    path('pages/<slug:slug>/', views.LegalPageView.as_view()),
]
