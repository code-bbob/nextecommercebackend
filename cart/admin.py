# admin.py (Django example)
from django.contrib import admin
from .models import OrderItem, Order, Delivery, Cart, Coupon, OrderStatusUpdate

class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0  # Number of empty forms to display for adding new items

class DeliveryItemInline(admin.TabularInline):
    model = Delivery
    extra = 0

class StatusUpdateInline(admin.TabularInline):
    """Tracking history. Entries are written when the order's status changes."""
    model = OrderStatusUpdate
    extra = 0
    fields = ['status', 'note', 'location', 'created_at']
    readonly_fields = ['status', 'created_at']
    ordering = ['-created_at']

    def has_add_permission(self, request, obj=None):
        return False

class OrderAdmin(admin.ModelAdmin):
    inlines = [OrderItemInline, DeliveryItemInline, StatusUpdateInline]
    list_display = ['number', 'status', 'created_at', 'updated_at']
    list_filter = ['status']

admin.site.register(Order, OrderAdmin)
admin.site.register(Cart)
admin.site.register(Coupon)
admin.site.register(Delivery)