from django.contrib import admin
from django.utils.html import format_html

from .models import (FAQ, Advisory, Booking, BookingItem, BookingRequest, ContactInfo, LegalPage, LegalSection,
                     Outlet, OutletHours, Port, PromoBanner)


@admin.register(ContactInfo)
class ContactInfoAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'hotline', 'email', 'updated_at')

    def has_add_permission(self, request):
        return not ContactInfo.objects.exists()  # one row only


@admin.register(Port)
class PortAdmin(admin.ModelAdmin):
    list_display = ('name', 'location')
    search_fields = ('name', 'location')


class OutletHoursInline(admin.TabularInline):
    model = OutletHours
    extra = 0
    max_num = 7


@admin.register(Outlet)
class OutletAdmin(admin.ModelAdmin):
    list_display = ('name', 'kind', 'address', 'phone', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    list_filter = ('kind', 'is_active')
    search_fields = ('name', 'address')
    inlines = [OutletHoursInline]


@admin.register(FAQ)
class FAQAdmin(admin.ModelAdmin):
    list_display = ('question', 'category', 'order', 'is_published')
    list_editable = ('order', 'is_published')
    list_filter = ('category', 'is_published')
    search_fields = ('question', 'answer')


@admin.register(Advisory)
class AdvisoryAdmin(admin.ModelAdmin):
    list_display = ('title', 'severity', 'affected_routes', 'posted_at', 'is_active', 'show_banner')
    list_editable = ('is_active', 'show_banner')
    list_filter = ('severity', 'is_active')
    search_fields = ('title', 'summary', 'affected_routes')
    filter_horizontal = ('trips',)
    fieldsets = (
        (None, {'fields': ('title', 'severity', 'affected_routes', 'summary', 'posted_at')}),
        ('Details page', {'fields': ('details', 'what_to_do', 'next_update')}),
        ('Affected trips', {'fields': ('trips',),
                            'description': 'Suspended trips can’t be booked online, and passengers already '
                                           'booked on them are offered a free rebooking or a refund.'}),
        ('Visibility', {'fields': ('is_active', 'show_banner')}),
    )


@admin.register(PromoBanner)
class PromoBannerAdmin(admin.ModelAdmin):
    list_display = ('title', 'preview', 'order', 'is_active', 'starts_at', 'ends_at')
    list_editable = ('order', 'is_active')

    @admin.display(description='Image')
    def preview(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="height:60px;border-radius:6px">', obj.image.url)
        return '—'


class LegalSectionInline(admin.StackedInline):
    model = LegalSection
    extra = 0


@admin.register(LegalPage)
class LegalPageAdmin(admin.ModelAdmin):
    list_display = ('title', 'slug', 'updated_on')
    inlines = [LegalSectionInline]


class BookingItemInline(admin.TabularInline):
    model = BookingItem
    extra = 0
    can_delete = False
    fields = ('leg', 'passenger_name', 'age_group', 'trip', 'seat_number', 'price', 'ticket')
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class BookingRequestInline(admin.TabularInline):
    model = BookingRequest
    extra = 0
    fields = ('kind', 'message', 'status', 'staff_note', 'created_at')
    readonly_fields = ('kind', 'message', 'created_at')

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ('reference', 'status', 'trip', 'return_trip', 'contact_email', 'total_amount',
                    'payment_method', 'created_at', 'paid_at')
    list_filter = ('status', 'payment_method', 'payment_gateway')
    search_fields = ('reference', 'contact_email', 'contact_mobile', 'items__passenger_name')
    date_hierarchy = 'created_at'
    inlines = [BookingItemInline, BookingRequestInline]
    readonly_fields = ('reference', 'trip', 'return_trip', 'contact_email', 'contact_mobile', 'status',
                       'total_amount', 'hold_expires_at', 'agreed_terms_at', 'payment_gateway', 'payment_method',
                       'checkout_session_id', 'checkout_started_at', 'payment_reference', 'paid_at',
                       'created_at', 'updated_at')
    fields = readonly_fields[:4] + ('staff_note',) + readonly_fields[4:]

    def has_add_permission(self, request):
        return False


@admin.register(BookingRequest)
class BookingRequestAdmin(admin.ModelAdmin):
    list_display = ('booking', 'kind', 'status', 'created_at')
    list_filter = ('kind', 'status')
    list_editable = ('status',)
    search_fields = ('booking__reference', 'booking__contact_email')
    readonly_fields = ('booking', 'kind', 'message', 'created_at')

    def has_add_permission(self, request):
        return False
