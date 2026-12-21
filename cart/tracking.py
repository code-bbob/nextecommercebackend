"""Customer-facing order tracking.

GET  api/tracking/mine/              the signed-in customer's orders
POST api/tracking/lookup/            {order_number, phone} -> {id}; the short number on the receipt plus the phone
GET  api/tracking/<uuid>/            status, progress, history, items and totals for one order
POST api/tracking/<uuid>/cancel/     {phone, reason}; only while the store has not confirmed the order

The full order id is a random UUID and works like a private link: whoever has it can see the order's progress.
Personal details are masked for them unless they are the signed-in owner or staff. Looking an order up by its
short number, or cancelling it, also needs the phone number given at checkout.
"""
import datetime
import re
from zoneinfo import ZoneInfo

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from . import notify
from .delivery import zone_for
from .models import Order

# The progress bar a customer sees. Each status maps to how far along that bar the order is.
STEPS = [
    ('placed', 'Order placed'),
    ('confirmed', 'Confirmed'),
    ('dispatched', 'Dispatched'),
    ('out_for_delivery', 'Out for delivery'),
    ('delivered', 'Delivered'),
]
STEP_OF_STATUS = {
    Order.PENDING: 0,
    Order.PLACED: 0,
    Order.CONFIRMED: 1,
    Order.DISPATCHED: 2,
    Order.OUT_FOR_DELIVERY: 3,
    Order.DELIVERED: 4,
    Order.CLEARED: 4,
}
DELIVERED_STATUSES = (Order.DELIVERED, Order.CLEARED)
STOPPED_STATUSES = (Order.CANCELLED, Order.RETURNED)

# What the customer reads for each status
HEADLINES = {
    Order.PENDING: ('Order received', "We've received your order and will confirm it shortly."),
    Order.PLACED: ('Order placed', "We've received your order. We'll call you to confirm it before it ships."),
    Order.CONFIRMED: ('Confirmed', "Your order is confirmed and being packed."),
    Order.DISPATCHED: ('On its way', "Your order has left our store and is heading to you."),
    Order.OUT_FOR_DELIVERY: ('Out for delivery', "Our rider has your order. Keep your phone close."),
    Order.DELIVERED: ('Delivered', "Your order has been delivered. Enjoy it."),
    Order.CLEARED: ('Delivered', "Your order has been delivered. Enjoy it."),
    Order.CANCELLED: ('Cancelled', "This order was cancelled. Nothing will be delivered or charged."),
    Order.RETURNED: ('Returned', "This order was returned to us."),
}
HISTORY_LABELS = {
    Order.PENDING: 'Order received',
    Order.PLACED: 'Order placed',
    Order.CONFIRMED: 'Order confirmed',
    Order.DISPATCHED: 'Dispatched from store',
    Order.OUT_FOR_DELIVERY: 'Out for delivery',
    Order.DELIVERED: 'Delivered',
    Order.CLEARED: 'Delivered',
    Order.CANCELLED: 'Cancelled',
    Order.RETURNED: 'Returned',
}

# Standard delivery is 1 to 2 business days; Saturday is the weekly holiday
DELIVERY_DAYS = (1, 2)
HOLIDAY_WEEKDAY = 5  # Saturday
# Delivery days are counted on the store's calendar, whatever the server's TIME_ZONE
STORE_TZ = ZoneInfo('Asia/Kathmandu')


class TrackingLookupThrottle(AnonRateThrottle):
    """Order number + phone guessing is cheap; keep it slow."""
    scope = 'tracking_lookup'
    rate = '10/min'


def digits(value):
    return re.sub(r'\D', '', str(value or ''))


def same_phone(a, b):
    """Compare two Nepali phone numbers, ignoring spaces, dashes and a +977 prefix."""
    a, b = digits(a)[-10:], digits(b)[-10:]
    return len(a) >= 7 and a == b


def mask_phone(phone):
    p = digits(phone)
    if len(p) < 6:
        return None
    return f"{p[:2]}{'•' * (len(p) - 4)}{p[-2:]}"


def add_business_days(day, n):
    while n > 0:
        day += datetime.timedelta(days=1)
        if day.weekday() != HOLIDAY_WEEKDAY:
            n -= 1
    return day


def can_see_private(request, order):
    user = request.user
    if not user or not user.is_authenticated:
        return False
    return user.is_superuser or user.is_staff or (order.user_id is not None and order.user_id == user.pk)


def item_image(item, request):
    product = item.product
    image = None
    if item.color_id:
        image = product.images.filter(color_id=item.color_id).first()
    image = image or product.images.first()
    if not image or not image.image:
        return None
    url = image.image.url
    return request.build_absolute_uri(url) if url.startswith('/') else url


def serialize_items(order, request):
    items = order.order_items.select_related('product', 'color', 'variant')
    return [
        {
            'product_id': item.product.product_id,
            'name': item.product.name,
            'image': item_image(item, request),
            'color': item.color.name if item.color else None,
            'variant': item.variant.name if item.variant else None,
            'quantity': item.quantity,
            'price': item.price,
            'total': item.price * item.quantity,
        }
        for item in items
    ]


def serialize_tracking(order, request):
    history = list(order.status_updates.all())
    public_history = public_entries(history)
    current = order.status
    headline, message = HEADLINES.get(current, (current, ''))
    stopped = current in STOPPED_STATUSES
    delivered = current in DELIVERED_STATUSES

    # When each step was reached: the first time the order entered a status on that step
    reached_at = {}
    for update in history:
        step = STEP_OF_STATUS.get(update.status)
        if step is not None and step not in reached_at:
            reached_at[step] = update.created_at
    reached_at.setdefault(0, order.created_at)

    if stopped:
        # Show how far it got before it stopped
        before = [STEP_OF_STATUS[u.status] for u in history if u.status in STEP_OF_STATUS]
        current_step = max(before, default=0)
    else:
        current_step = STEP_OF_STATUS.get(current, 0)

    steps = [
        {
            'key': key,
            'label': label,
            'done': i < current_step or (i == current_step and (delivered or stopped)),
            'current': i == current_step and not stopped,
            'at': reached_at.get(i) if i <= current_step else None,
        }
        for i, (key, label) in enumerate(STEPS)
    ]

    estimate = None
    # Only the valley has a promised window; courier times elsewhere vary, so no date is shown
    order_delivery = getattr(order, 'delivery', None)
    days = zone_for(order_delivery.city, order_delivery.municipality)['eta_days'] if order_delivery else DELIVERY_DAYS
    if not stopped and not delivered and days:
        placed_day = timezone.localdate(order.created_at, STORE_TZ)
        latest = add_business_days(placed_day, days[1])
        estimate = {
            'from': add_business_days(placed_day, days[0]).isoformat(),
            'to': latest.isoformat(),
            # Past the promised window: the page says so rather than showing a date already gone
            'late': latest < timezone.localdate(timezone=STORE_TZ),
        }

    delivery = getattr(order, 'delivery', None)
    private = can_see_private(request, order)
    delivery_data = None
    payment = None
    if delivery:
        area = ', '.join(p for p in [delivery.municipality, delivery.city] if p)
        delivery_data = {
            'name': ' '.join(p for p in [delivery.first_name, delivery.last_name] if p) if private
                    else (delivery.first_name or None),
            'phone': delivery.phone_number if private else mask_phone(delivery.phone_number),
            'email': delivery.email if private else None,
            'address': ', '.join(p for p in [delivery.shipping_address, delivery.tol, area] if p) if private else (area or None),
            'method': (delivery.shipping_method or 'standard').capitalize(),
        }
        payment = {
            'method': delivery.payment_method or 'COD',
            'status': delivery.payment_status or 'Pending',
            'subtotal': delivery.subtotal or 0,
            'shipping': delivery.shipping_cost or 0,
            'discount': delivery.discount or 0,
            'bundle_discount': delivery.bundle_discount or 0,
            'total': delivery.payment_amount or 0,
        }

    delivered_at = None
    if delivered:
        delivered_at = next((u.created_at for u in reversed(history) if u.status in DELIVERED_STATUSES), order.updated_at)

    return {
        'id': str(order.id),
        'number': order.number,
        'status': current,
        'headline': headline,
        'message': message,
        'state': 'stopped' if stopped else 'delivered' if delivered else 'active',
        'placed_at': order.created_at,
        'updated_at': public_history[-1]['at'] if public_history else order.updated_at,
        'delivered_at': delivered_at,
        'estimate': estimate,
        'steps': steps,
        'history': list(reversed(public_history)),
        'items': serialize_items(order, request),
        'delivery': delivery_data,
        'payment': payment,
        'can_cancel': current in Order.CUSTOMER_CANCELLABLE,
        'is_owner': private,
    }


def public_entries(history):
    """The customer's view of the history, oldest first: staff-only notes removed, and an entry that
    only adds a note (the status didn't change) labelled as an update rather than repeating the step."""
    out = []
    previous = None
    for u in history:
        if u.visible_to_customer:
            is_change = u.status != previous
            out.append({
                'status': u.status,
                'label': HISTORY_LABELS.get(u.status, u.status) if is_change else 'Update',
                'note': u.note or None,
                'location': u.location or None,
                'at': u.created_at,
            })
        previous = u.status
    return out


def get_order(order_id):
    return (
        Order.objects.select_related('delivery')
        .prefetch_related('status_updates')
        .filter(id=order_id)
        .first()
    )


class TrackingDetailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, order_id):
        order = get_order(order_id)
        if not order:
            return Response({'detail': "We couldn't find that order."}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_tracking(order, request))


class TrackingLookupView(APIView):
    """Find an order from the short number on the receipt and the phone it was placed with."""
    permission_classes = [AllowAny]
    throttle_classes = [TrackingLookupThrottle]

    def post(self, request):
        raw = str(request.data.get('order_number') or '').strip().lower().lstrip('#')
        ref = re.sub(r'[^0-9a-f]', '', raw)
        phone = request.data.get('phone')
        not_found = Response(
            {'detail': "We couldn't find an order with that number and phone. Check both and try again."},
            status=status.HTTP_404_NOT_FOUND,
        )
        if len(ref) < 8 or len(ref) > 32 or not digits(phone):
            return not_found

        if len(ref) == 32:
            candidates = Order.objects.filter(id=ref)
        else:
            candidates = Order.objects.filter(id__startswith=ref)
        candidates = candidates.select_related('delivery')[:20]

        for order in candidates:
            delivery = getattr(order, 'delivery', None)
            if delivery and same_phone(delivery.phone_number, phone):
                return Response({'id': str(order.id), 'number': order.number})
        return not_found


class TrackingCancelView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [TrackingLookupThrottle]

    def post(self, request, order_id):
        order = get_order(order_id)
        if not order:
            return Response({'detail': "We couldn't find that order."}, status=status.HTTP_404_NOT_FOUND)

        delivery = getattr(order, 'delivery', None)
        if not can_see_private(request, order):
            if not delivery or not same_phone(delivery.phone_number, request.data.get('phone')):
                return Response(
                    {'detail': "That phone number doesn't match this order.", 'field': 'phone'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        if order.status not in Order.CUSTOMER_CANCELLABLE:
            return Response(
                {'detail': "This order has already been confirmed, so it can't be cancelled online. Call us and we'll help."},
                status=status.HTTP_409_CONFLICT,
            )

        reason = str(request.data.get('reason') or '').strip()[:200]
        order.status = Order.CANCELLED
        order.status_note = f"Cancelled by customer{': ' + reason if reason else ''}"
        order.save()
        notify.order_cancelled(order, reason)
        return Response(serialize_tracking(get_order(order.id), request))


class MyOrdersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        orders = (
            Order.objects.filter(user=request.user)
            .exclude(status=Order.PENDING, delivery__isnull=True)
            .select_related('delivery')
            .prefetch_related('order_items__product__images')
            .order_by('-created_at')[:50]
        )
        out = []
        for order in orders:
            items = list(order.order_items.all())
            first = items[0] if items else None
            image = None
            if first:
                images = list(first.product.images.all())
                match = next((i for i in images if first.color_id and i.color_id == first.color_id), None)
                pick = match or (images[0] if images else None)
                if pick and pick.image:
                    url = pick.image.url
                    image = request.build_absolute_uri(url) if url.startswith('/') else url
            delivery = getattr(order, 'delivery', None)
            out.append({
                'id': str(order.id),
                'number': order.number,
                'status': order.status,
                'headline': HEADLINES.get(order.status, (order.status, ''))[0],
                'state': 'stopped' if order.status in STOPPED_STATUSES
                         else 'delivered' if order.status in DELIVERED_STATUSES else 'active',
                'placed_at': order.created_at,
                'total': delivery.payment_amount if delivery else sum(i.price * i.quantity for i in items),
                'item_count': sum(i.quantity for i in items),
                'first_item': {'name': first.product.name, 'image': image} if first else None,
            })
        return Response(out)
