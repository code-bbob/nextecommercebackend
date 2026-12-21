"""Staff API behind the admin orders dashboard.

GET   api/admin/orders/                    paginated list: ?stage= &q= &range= &sort= &page= &page_size=
GET   api/admin/orders/summary/            counts per stage, today/week figures, 14-day series
POST  api/admin/orders/bulk/               {ids, status, note, notify}: move many orders at once
GET   api/admin/orders/<uuid>/             one order in full, with its history
PATCH api/admin/orders/<uuid>/             {status, note, notify}: move one order
POST  api/admin/orders/<uuid>/updates/     {note, notify}: add a note without changing the status

Every status change and note lands in OrderStatusUpdate, which the customer's tracking page reads
(notes sent with notify=false stay internal).
"""
import datetime
import re

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Order, OrderStatusUpdate
from .tracking import STORE_TZ, digits

# The pipeline the dashboard is organised around: each stage is one queue of work
STAGES = [
    ('new', 'New', [Order.PLACED, Order.PENDING]),
    ('confirmed', 'To dispatch', [Order.CONFIRMED]),
    ('dispatched', 'Dispatched', [Order.DISPATCHED]),
    ('out_for_delivery', 'Out for delivery', [Order.OUT_FOR_DELIVERY]),
    ('delivered', 'Delivered', [Order.DELIVERED, Order.CLEARED]),
    ('closed', 'Cancelled & returned', [Order.CANCELLED, Order.RETURNED]),
]
STAGE_OF_STATUS = {s: key for key, _, statuses in STAGES for s in statuses}
STATUSES_OF_STAGE = {key: statuses for key, _, statuses in STAGES}

# The one obvious next move for each status
NEXT_ACTION = {
    Order.PENDING: (Order.CONFIRMED, 'Confirm order'),
    Order.PLACED: (Order.CONFIRMED, 'Confirm order'),
    Order.CONFIRMED: (Order.DISPATCHED, 'Mark dispatched'),
    Order.DISPATCHED: (Order.OUT_FOR_DELIVERY, 'Out for delivery'),
    Order.OUT_FOR_DELIVERY: (Order.DELIVERED, 'Mark delivered'),
}

PAGE_SIZES = (10, 25, 50, 100)


class IsStaff(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (u.is_staff or u.is_superuser))


def live_orders():
    """Every real order. A 'Pending' order without delivery details is an abandoned checkout from the old flow."""
    return Order.objects.exclude(status=Order.PENDING, delivery__isnull=True)


def store_day_start(days_ago=0):
    today = timezone.localdate(timezone=STORE_TZ) - datetime.timedelta(days=days_ago)
    return datetime.datetime.combine(today, datetime.time.min, tzinfo=STORE_TZ)


def image_url(image, request):
    if not image or not image.image:
        return None
    url = image.image.url
    return request.build_absolute_uri(url) if url.startswith('/') else url


def item_image(item, request):
    images = list(item.product.images.all())  # prefetched
    match = next((i for i in images if item.color_id and i.color_id == item.color_id), None)
    return image_url(match or (images[0] if images else None), request)


def customer_of(order):
    d = getattr(order, 'delivery', None)
    if not d:
        return {'name': getattr(order.user, 'name', None) or 'Guest', 'phone': None, 'email': getattr(order.user, 'email', None),
                'city': None, 'address': None}
    return {
        'name': ' '.join(p for p in [d.first_name, d.last_name] if p) or 'Guest',
        'phone': d.phone_number or None,
        'email': d.email or None,
        'city': ', '.join(p for p in [d.municipality, d.city] if p) or None,
        'address': ', '.join(p for p in [d.shipping_address, d.tol] if p) or None,
    }


def payment_of(order):
    d = getattr(order, 'delivery', None)
    if not d:
        total = sum(i.price * i.quantity for i in order.order_items.all())
        return {'method': None, 'status': None, 'subtotal': total, 'shipping': 0, 'discount': 0, 'bundle_discount': 0, 'total': total, 'coupon': None}
    return {
        'method': d.payment_method or 'COD',
        'status': d.payment_status or 'Pending',
        'subtotal': d.subtotal or 0,
        'shipping': d.shipping_cost or 0,
        'discount': d.discount or 0,
        'bundle_discount': d.bundle_discount or 0,
        'total': d.payment_amount or 0,
        'coupon': d.coupon_code or None,
    }


def next_action_of(order):
    nxt = NEXT_ACTION.get(order.status)
    return {'status': nxt[0], 'label': nxt[1]} if nxt else None


def serialize_row(order, request):
    items = list(order.order_items.all())
    return {
        'id': str(order.id),
        'number': order.number,
        'status': order.status,
        'stage': STAGE_OF_STATUS.get(order.status, 'new'),
        'created_at': order.created_at,
        'updated_at': order.updated_at,
        'customer': customer_of(order),
        'payment': payment_of(order),
        'item_count': sum(i.quantity for i in items),
        'items': [
            {'name': i.product.name, 'image': item_image(i, request), 'quantity': i.quantity}
            for i in items[:3]
        ],
        'next_action': next_action_of(order),
        'is_guest': order.user_id is None,
    }


def serialize_detail(order, request):
    row = serialize_row(order, request)
    items = order.order_items.all()
    row['items'] = [
        {
            'product_id': i.product.product_id,
            'name': i.product.name,
            'image': item_image(i, request),
            'color': i.color.name if i.color else None,
            'variant': i.variant.name if i.variant else None,
            'quantity': i.quantity,
            'price': i.price,
            'total': i.price * i.quantity,
        }
        for i in items
    ]
    d = getattr(order, 'delivery', None)
    row['shipping_method'] = (d.shipping_method or 'standard').capitalize() if d else None
    row['account'] = {'name': order.user.name, 'email': order.user.email} if order.user_id else None
    row['history'] = [
        {
            'id': u.id,
            'status': u.status,
            'note': u.note or None,
            'visible_to_customer': u.visible_to_customer,
            'by': (u.changed_by.name or u.changed_by.email) if u.changed_by_id else None,
            'at': u.created_at,
        }
        for u in reversed(list(order.status_updates.all()))
    ]
    row['statuses'] = [code for code, _ in Order.STATUS_CHOICES]
    return row


def detail_queryset():
    return (
        Order.objects.select_related('delivery', 'user')
        .prefetch_related('order_items__product__images', 'order_items__color', 'order_items__variant',
                          'status_updates__changed_by')
    )


def apply_status(order, new_status, note, user, notify=True):
    """Move an order to a new status, recording who did it. Returns False if nothing changed."""
    note = (note or '').strip()[:255]
    if new_status == order.status:
        if note:
            OrderStatusUpdate.objects.create(order=order, status=order.status, note=note, changed_by=user,
                                             visible_to_customer=notify)
            return True
        return False
    order.status = new_status
    order.status_note = note if notify else ''
    order.status_changed_by = user
    order.save()
    if note and not notify:
        # The customer sees the move but not the reason
        OrderStatusUpdate.objects.create(order=order, status=new_status, note=note, changed_by=user,
                                         visible_to_customer=False)
    # Cash is collected at the door: a delivered COD order is paid
    d = getattr(order, 'delivery', None)
    if new_status in (Order.DELIVERED, Order.CLEARED) and d and re.search(r'cod|cash', d.payment_method or 'cod', re.I) \
            and (d.payment_status or 'Pending') == 'Pending':
        d.payment_status = 'Completed'
        d.save(update_fields=['payment_status'])
    return True


def truthy(value, default=True):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).lower() not in ('0', 'false', 'no', 'off')


class AdminOrderListView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        qs = live_orders()
        p = request.query_params

        stage = p.get('stage') or 'all'
        if stage in STATUSES_OF_STAGE:
            qs = qs.filter(status__in=STATUSES_OF_STAGE[stage])

        rng = p.get('range') or 'all'
        if rng == 'today':
            qs = qs.filter(created_at__gte=store_day_start(0))
        elif rng in ('7d', '30d'):
            qs = qs.filter(created_at__gte=store_day_start(int(rng[:-1]) - 1))

        q = (p.get('q') or '').strip()
        if q:
            cond = (
                Q(delivery__first_name__icontains=q) | Q(delivery__last_name__icontains=q)
                | Q(delivery__email__icontains=q) | Q(delivery__city__icontains=q)
                | Q(delivery__municipality__icontains=q) | Q(user__email__icontains=q)
            )
            parts = q.split()
            if len(parts) == 2:
                cond |= Q(delivery__first_name__icontains=parts[0], delivery__last_name__icontains=parts[1])
            ref = q.lstrip('#').lower()
            if re.fullmatch(r'[0-9a-f-]{4,36}', ref):
                cond |= Q(id__startswith=ref.replace('-', ''))
            phone = digits(q)
            if len(phone) >= 4:
                cond |= Q(delivery__phone_number__contains=phone[-10:])
            qs = qs.filter(cond)

        sort = p.get('sort') or 'newest'
        order_by = {'newest': ['-created_at'], 'oldest': ['created_at'], 'total': ['-delivery__payment_amount', '-created_at'],
                    'updated': ['-updated_at']}.get(sort, ['-created_at'])
        qs = qs.order_by(*order_by)

        try:
            page_size = int(p.get('page_size') or 25)
        except ValueError:
            page_size = 25
        page_size = page_size if page_size in PAGE_SIZES else 25
        total = qs.count()
        pages = max(1, -(-total // page_size))
        try:
            page = min(max(1, int(p.get('page') or 1)), pages)
        except ValueError:
            page = 1
        start = (page - 1) * page_size
        rows = (
            qs.select_related('delivery', 'user')
            .prefetch_related('order_items__product__images')[start:start + page_size]
        )
        return Response({
            'results': [serialize_row(o, request) for o in rows],
            'count': total,
            'page': page,
            'pages': pages,
            'page_size': page_size,
        })


class AdminOrderSummaryView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        orders = live_orders()
        by_status = {r['status']: r['n'] for r in orders.order_by().values('status').annotate(n=Count('id'))}
        counts = {key: sum(by_status.get(s, 0) for s in statuses) for key, _, statuses in STAGES}
        counts['all'] = sum(by_status.values())

        sold = orders.exclude(status__in=[Order.CANCELLED, Order.RETURNED])

        def figures(since):
            agg = sold.filter(created_at__gte=since).aggregate(n=Count('id'), revenue=Sum('delivery__payment_amount'))
            return {'orders': agg['n'] or 0, 'revenue': agg['revenue'] or 0}

        delivered_today = (
            OrderStatusUpdate.objects.filter(status__in=[Order.DELIVERED, Order.CLEARED], created_at__gte=store_day_start(0))
            .values('order').distinct().count()
        )

        # Last 14 days, by the store's calendar
        days = 14
        first = store_day_start(days - 1)
        series = {(first + datetime.timedelta(days=i)).date(): {'orders': 0, 'revenue': 0} for i in range(days)}
        for created, amount in sold.filter(created_at__gte=first).values_list('created_at', 'delivery__payment_amount'):
            day = timezone.localtime(created, STORE_TZ).date()
            if day in series:
                series[day]['orders'] += 1
                series[day]['revenue'] += amount or 0

        oldest_new = orders.filter(status__in=STATUSES_OF_STAGE['new']).order_by('created_at').values_list('created_at', flat=True).first()
        latest = orders.order_by('-created_at').values_list('created_at', flat=True).first()

        return Response({
            'stages': [{'key': key, 'label': label, 'count': counts[key]} for key, label, _ in STAGES],
            'counts': counts,
            'today': figures(store_day_start(0)),
            'week': figures(store_day_start(6)),
            'delivered_today': delivered_today,
            'oldest_new_at': oldest_new,
            'latest_created_at': latest,
            'series': [{'date': d.isoformat(), **v} for d, v in series.items()],
        })


class AdminOrderDetailView(APIView):
    permission_classes = [IsStaff]

    def get(self, request, order_id):
        order = detail_queryset().filter(id=order_id).first()
        if not order:
            return Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_detail(order, request))

    def patch(self, request, order_id):
        order = Order.objects.select_related('delivery').filter(id=order_id).first()
        if not order:
            return Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        new_status = Order.normalize_status(request.data.get('status'))
        if not new_status:
            return Response({'detail': f"Unknown status '{request.data.get('status')}'"}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            apply_status(order, new_status, request.data.get('note'), request.user, truthy(request.data.get('notify')))
        return Response(serialize_detail(detail_queryset().get(id=order.id), request))


class AdminOrderNoteView(APIView):
    permission_classes = [IsStaff]

    def post(self, request, order_id):
        order = Order.objects.filter(id=order_id).first()
        if not order:
            return Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        note = str(request.data.get('note') or '').strip()
        if not note:
            return Response({'detail': 'Write a note first.'}, status=status.HTTP_400_BAD_REQUEST)
        OrderStatusUpdate.objects.create(order=order, status=order.status, note=note[:255], changed_by=request.user,
                                         visible_to_customer=truthy(request.data.get('notify')))
        return Response(serialize_detail(detail_queryset().get(id=order.id), request), status=status.HTTP_201_CREATED)


class AdminOrderBulkView(APIView):
    permission_classes = [IsStaff]

    def post(self, request):
        ids = request.data.get('ids') or []
        new_status = Order.normalize_status(request.data.get('status'))
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'Select at least one order.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(ids) > 200:
            return Response({'detail': 'Move at most 200 orders at a time.'}, status=status.HTTP_400_BAD_REQUEST)
        if not new_status:
            return Response({'detail': f"Unknown status '{request.data.get('status')}'"}, status=status.HTTP_400_BAD_REQUEST)
        notify = truthy(request.data.get('notify'))
        changed = 0
        try:
            orders = list(Order.objects.select_related('delivery').filter(id__in=ids))
        except Exception:
            return Response({'detail': 'Invalid order ids.'}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            for order in orders:
                if order.status != new_status and apply_status(order, new_status, request.data.get('note'), request.user, notify):
                    changed += 1
        return Response({'updated': changed, 'skipped': len(ids) - changed, 'status': new_status})


def pct_change(now, before):
    if not before:
        return None if not now else 100.0
    return round((now - before) / before * 100, 1)


class AdminDashboardView(APIView):
    """Figures for the admin home: month-to-date stats against the same days last month, a daily
    sparkline for each, revenue by month (this year and last), best sellers, top areas and customers."""
    permission_classes = [IsStaff]

    def get(self, request):
        from django.db.models import F
        from django.db.models.functions import Lower, Trim, TruncDate, TruncMonth
        from .models import OrderItem

        sold = live_orders().exclude(status__in=[Order.CANCELLED, Order.RETURNED])
        today = timezone.localdate(timezone=STORE_TZ)
        at = lambda d: datetime.datetime.combine(d, datetime.time.min, tzinfo=STORE_TZ)

        # Month to date, against the same stretch of last month
        month_start = today.replace(day=1)
        prev_month_start = (month_start - datetime.timedelta(days=1)).replace(day=1)
        prev_end_day = min(today.day, (month_start - datetime.timedelta(days=1)).day)
        prev_month_end = prev_month_start + datetime.timedelta(days=prev_end_day)
        tomorrow = today + datetime.timedelta(days=1)

        def period(start, end):
            qs = sold.filter(created_at__gte=at(start), created_at__lt=at(end))
            agg = qs.aggregate(orders=Count('id'), revenue=Sum('delivery__payment_amount'))
            customers = qs.exclude(delivery__phone_number__isnull=True).values('delivery__phone_number').distinct().count()
            return {'orders': agg['orders'] or 0, 'revenue': agg['revenue'] or 0, 'customers': customers}

        now_p, prev_p = period(month_start, tomorrow), period(prev_month_start, prev_month_end)

        # Daily values for the last 30 days (sparklines)
        first_day = today - datetime.timedelta(days=29)
        daily = {first_day + datetime.timedelta(days=i): {'orders': 0, 'revenue': 0, 'customers': set()} for i in range(30)}
        rows = (sold.filter(created_at__gte=at(first_day))
                .annotate(day=TruncDate('created_at', tzinfo=STORE_TZ))
                .values_list('day', 'delivery__payment_amount', 'delivery__phone_number'))
        for day, amount, phone in rows:
            if day in daily:
                daily[day]['orders'] += 1
                daily[day]['revenue'] += amount or 0
                if phone:
                    daily[day]['customers'].add(phone)
        spark = {k: [v[k] if k != 'customers' else len(v[k]) for v in daily.values()] for k in ('orders', 'revenue', 'customers')}

        stats = [
            {'key': key, 'value': now_p[key], 'previous': prev_p[key], 'change': pct_change(now_p[key], prev_p[key]), 'spark': spark[key]}
            for key in ('revenue', 'orders', 'customers')
        ]

        # Revenue by month: this year and last
        year = today.year
        months = {(y, m): {'revenue': 0, 'orders': 0} for y in (year - 1, year) for m in range(1, 13)}
        by_month = (sold.filter(created_at__gte=at(datetime.date(year - 1, 1, 1)))
                    .annotate(month=TruncMonth('created_at', tzinfo=STORE_TZ))
                    .values('month').annotate(revenue=Sum('delivery__payment_amount'), orders=Count('id')))
        for r in by_month:
            m = r['month']
            key = (m.year, m.month)
            if key in months:
                months[key] = {'revenue': r['revenue'] or 0, 'orders': r['orders']}
        earnings = [
            {'month': m, 'this_year': months[(year, m)]['revenue'], 'last_year': months[(year - 1, m)]['revenue'],
             'orders': months[(year, m)]['orders'], 'future': m > today.month}
            for m in range(1, 13)
        ]

        # Best sellers by units
        top = (OrderItem.objects.filter(order__in=sold)
               .values('product').annotate(units=Sum('quantity'), revenue=Sum(F('price') * F('quantity')))
               .order_by('-units', '-revenue')[:5])
        from shop.models import Product
        products = {p.product_id: p for p in Product.objects.filter(product_id__in=[t['product'] for t in top])
                    .select_related('category').prefetch_related('images')}
        best = []
        for t in top:
            p = products.get(t['product'])
            if not p:
                continue
            imgs = list(p.images.all())
            best.append({'product_id': p.product_id, 'name': p.name, 'category': p.category.name if p.category else None,
                         'in_stock': p.in_stock, 'image': image_url(imgs[0] if imgs else None, request),
                         'units': t['units'], 'revenue': t['revenue'] or 0})

        # Areas: last 30 days against the 30 before
        def areas(start, end):
            return {r['area']: r for r in sold.filter(created_at__gte=at(start), created_at__lt=at(end))
                    .exclude(delivery__city__isnull=True).exclude(delivery__city='')
                    .annotate(area=Lower(Trim('delivery__city'))).values('area')
                    .annotate(revenue=Sum('delivery__payment_amount'), orders=Count('id'))}
        cur = areas(today - datetime.timedelta(days=29), tomorrow)
        prev = areas(today - datetime.timedelta(days=59), today - datetime.timedelta(days=29))
        top_areas = sorted(cur.values(), key=lambda r: -(r['revenue'] or 0))[:5]
        area_rows = [{'name': r['area'].title(), 'orders': r['orders'], 'revenue': r['revenue'] or 0,
                      'change': pct_change(r['revenue'] or 0, (prev.get(r['area']) or {}).get('revenue') or 0)}
                     for r in top_areas]
        area_total = sum((r['revenue'] or 0) for r in cur.values())

        # Customers, by the phone they order with (guests have no account)
        cust = (sold.exclude(delivery__phone_number__isnull=True).values('delivery__phone_number')
                .annotate(orders=Count('id'), spent=Sum('delivery__payment_amount'))
                .order_by('-spent')[:5])
        names = dict(latest_names(cust))
        customers = [{'phone': c['delivery__phone_number'], 'name': names.get(c['delivery__phone_number']) or 'Customer',
                      'orders': c['orders'], 'spent': c['spent'] or 0} for c in cust]

        return Response({
            'stats': stats,
            'earnings': {'year': year, 'months': earnings},
            'best_sellers': best,
            'areas': {'total': area_total, 'rows': area_rows},
            'customers': customers,
        })


def latest_names(cust):
    """The latest name each top customer gave at checkout."""
    from .models import Delivery
    phones = [c['delivery__phone_number'] for c in cust]
    seen = {}
    for phone, first, last in (Delivery.objects.filter(phone_number__in=phones)
                               .order_by('-order__created_at').values_list('phone_number', 'first_name', 'last_name')):
        if phone not in seen:
            seen[phone] = ' '.join(p for p in [first, last] if p).strip().title() or None
    return seen.items()
