from django.db import models
from django.conf import settings
import uuid
from django.utils import timezone
class Order(models.Model):
    PENDING = 'Pending'
    PLACED = 'Placed'
    CONFIRMED = 'Confirmed'
    DISPATCHED = 'Dispatched'
    OUT_FOR_DELIVERY = 'Out for delivery'
    DELIVERED = 'Delivered'
    CLEARED = 'Cleared'  # delivered and paid; kept for orders closed before "Delivered" existed
    CANCELLED = 'Cancelled'
    RETURNED = 'Returned'

    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (PLACED, 'Placed'),
        (CONFIRMED, 'Confirmed'),
        (DISPATCHED, 'Dispatched'),
        (OUT_FOR_DELIVERY, 'Out for delivery'),
        (DELIVERED, 'Delivered'),
        (CLEARED, 'Cleared'),
        (CANCELLED, 'Cancelled'),
        (RETURNED, 'Returned'),
    ]
    # A customer may cancel on their own only before the store has confirmed the order
    CUSTOMER_CANCELLABLE = (PENDING, PLACED)

    id = models.UUIDField(primary_key=True,default=uuid.uuid4)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='orders', on_delete=models.CASCADE, null=True, blank=True)
    status = models.CharField(max_length=20,choices=STATUS_CHOICES,default=PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    carts = models.ManyToManyField('Cart', related_name='order', blank=True)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if 'status' in field_names:
            instance._saved_status = instance.status
        return instance

    @classmethod
    def normalize_status(cls, value):
        """Match a status case-insensitively against the choices ('cancelled' -> 'Cancelled'); None if unknown."""
        wanted = str(value or '').strip().lower()
        return next((code for code, _ in cls.STATUS_CHOICES if code.lower() == wanted), None)

    def save(self, *args, **kwargs):
        # Every status change is written to the order's history, so tracking can show when each step happened.
        # Set `order.status_note` (and `order.status_changed_by`) before saving to attach them to the change.
        adding = self._state.adding
        # An order loaded without its status (deferred) can't tell whether it changed: record nothing
        changed = adding or (hasattr(self, '_saved_status') and self._saved_status != self.status)
        if changed and not adding:
            self.updated_at = timezone.now()
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = {*update_fields, 'updated_at'}
        super().save(*args, **kwargs)
        if changed:
            OrderStatusUpdate.objects.create(
                order=self,
                status=self.status,
                note=(getattr(self, 'status_note', '') or '')[:255],
                changed_by=getattr(self, 'status_changed_by', None),
                created_at=self.created_at if adding else self.updated_at,
            )
            self._saved_status = self.status
            self.status_note = ''
            self.status_changed_by = None

    @property
    def number(self):
        """The short order number shown to customers."""
        return str(self.id).replace('-', '')[:8].upper()

    def order_items_str(self):
        items_list= '\n'.join([str(order_item) for order_item in self.order_items.all()])
        return f"\n{items_list}"
    def __str__(self):
        user_info = self.user if self.user else "Guest"
        return f"{self.order_items_str()} by {user_info}"


class OrderStatusUpdate(models.Model):
    """One entry in an order's tracking history."""
    order = models.ForeignKey(Order, related_name='status_updates', on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=Order.STATUS_CHOICES)
    note = models.CharField(max_length=255, blank=True, default='')
    location = models.CharField(max_length=100, blank=True, default='')
    # Staff-only notes stay off the customer's tracking page
    visible_to_customer = models.BooleanField(default=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='order_updates', on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f"{self.order.number}: {self.status}"

class OrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, related_name='order_items', on_delete=models.CASCADE)
    product = models.ForeignKey('shop.Product', related_name='order_items', on_delete=models.CASCADE)
    color = models.ForeignKey('shop.Color', related_name='order_items', on_delete=models.SET_NULL, null=True, blank=True)
    variant = models.ForeignKey('shop.Variant', related_name='order_items', on_delete=models.SET_NULL, null=True, blank=True)
    quantity = models.PositiveIntegerField(default=1)  # Default to 1, but can be adjusted
    price = models.PositiveIntegerField(default=0)  # Store price at time of order (auction vs full price)
    # The auction this unit was bought from, which the order marked sold
    auction = models.ForeignKey('shop.Auction', related_name='order_items', on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return f"{self.quantity} x {self.product}"

    class Meta:
        # Allow same product multiple times if at different prices (auction scenario)
        # This lets auction price and full price items coexist in same order
        unique_together = ['order', 'product', 'price']

class Delivery(models.Model):
    order=models.OneToOneField(Order, related_name='delivery', on_delete=models.CASCADE)#yo rel name xai uta fields ma use hunxa serializers ko
    phone_number = models.CharField(max_length=10)
    first_name = models.CharField(max_length=100,null=True,blank=True)
    last_name = models.CharField(max_length=100,null=True,blank=True)
    email = models.EmailField(null=True,blank=True)
    shipping_address = models.CharField(max_length=100)
    tol = models.CharField(max_length=100,null=True,blank=True)
    municipality = models.CharField(max_length=100,null=True,blank=True)
    city = models.CharField(max_length=100,null=True,blank=True)
    payment_method = models.CharField(max_length=100,null=True,blank=True)
    shipping_method = models.CharField(max_length=100,null=True,blank=True)
    shipping_cost = models.FloatField(default=0)
    subtotal = models.FloatField(default=0,null=True,blank=True)
    discount = models.FloatField(default=0,null=True,blank=True)
    bundle_discount = models.FloatField(default=0)  # bundle savings, kept apart from the coupon's `discount`
    payment_amount = models.FloatField(default=0)
    payment_status = models.CharField(max_length=10,null=True,blank=True)
    coupon_code = models.CharField(max_length=100,null=True,blank=True)

    def __str__(self):
        user_info = self.order.user if self.order.user else "Guest"
        return f"Delivery for {user_info}"
    
class Cart(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='cart', on_delete=models.CASCADE)
    product = models.ForeignKey('shop.Product', related_name='cart', on_delete=models.CASCADE)
    color = models.ForeignKey('shop.Color', related_name='cart', on_delete=models.CASCADE, null=True, blank=True)
    variant = models.ForeignKey('shop.Variant', related_name='cart', on_delete=models.CASCADE, null=True, blank=True)
    quantity = models.PositiveIntegerField(default=1)  # Default to 1, but can be adjusted
    price = models.PositiveIntegerField(default=0)
    # One unit at the live auction's price, kept apart from full-price units of the same product
    is_auction = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.quantity} x {self.product}"

    class Meta:
        unique_together = ['user', 'product', 'color', 'variant', 'is_auction']


class Coupon(models.Model):
    code = models.CharField(max_length=10)
    amount = models.FloatField(default=0,null=True,blank=True)
    percentage = models.IntegerField(default=0,null=True,blank=True)
    active = models.BooleanField(default=True)
    expiry_date = models.DateField(null=True,blank=True)
    usage_limit = models.PositiveIntegerField(default=1)
    used_count = models.PositiveIntegerField(default=0)
    def __str__(self):
        return f"{self.code}"
    
    def is_valid(self):
        # Ensure the coupon is not expired
        if self.expiry_date and self.expiry_date < timezone.now().date():
            return False
        
        # Ensure the coupon hasn't been used up
        if self.used_count >= self.usage_limit:
            return False

        # If user-specific, ensure it belongs to the user
        # if self.user_specific and user:
        #     if not self.applies_to_user(user):
        #         return False
        
        return True

    def applies_to_user(self, user):
        # Logic to check if the coupon applies to a user (e.g., check user ID)
        return True  # You can customize this as needed

    def apply_coupon(self, user):
        if self.is_valid():
            self.used_count += 1
            self.save()
            return True
        return False


class Payment(models.Model):
    PAYMENT_STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('succeeded', 'Succeeded'),
        ('failed', 'Failed'),
        ('cancelled', 'Cancelled'),
    ]
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(Order, related_name='payment', on_delete=models.CASCADE, null=True, blank=True)
    delivery = models.OneToOneField(Delivery, related_name='payment', on_delete=models.CASCADE, null=True, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='payments', on_delete=models.SET_NULL, null=True, blank=True)
    
    # Stripe information
    stripe_payment_intent_id = models.CharField(max_length=255, unique=True, db_index=True)
    stripe_client_secret = models.CharField(max_length=255, blank=True)
    stripe_charge_id = models.CharField(max_length=255, blank=True, unique=True, null=True)
    
    # Payment details
    amount = models.IntegerField(help_text="Amount in cents")  # Store in cents for Stripe
    currency = models.CharField(max_length=3, default='usd')
    status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default='pending')
    
    # Customer information
    email = models.EmailField()
    
    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['stripe_payment_intent_id']),
            models.Index(fields=['status']),
            models.Index(fields=['user', '-created_at']),
        ]
    
    def __str__(self):
        return f"Payment {self.stripe_payment_intent_id} - {self.status}"
