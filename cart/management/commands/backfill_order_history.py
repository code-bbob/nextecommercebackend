"""Give orders without a tracking history their first entries, and fix legacy lower-case statuses.

Safe to run any number of times: orders that already have history are left alone. Run it after
loading orders from a fixture (loaddata bypasses Order.save(), so no history is written), or on a
server whose migrations were generated there rather than taken from this repository.

    python manage.py backfill_order_history
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from cart.models import Order, OrderStatusUpdate


class Command(BaseCommand):
    help = "Create tracking history for orders that have none."

    @transaction.atomic
    def handle(self, *args, **options):
        fixed = 0
        updates = []
        orders = Order.objects.filter(status_updates__isnull=True)
        for order in orders.iterator():
            # The old admin dropdown saved 'pending' and 'cancelled' in lower case
            status = Order.normalize_status(order.status) or Order.PENDING
            if status != order.status:
                Order.objects.filter(pk=order.pk).update(status=status)
                fixed += 1
            updates.append(OrderStatusUpdate(order_id=order.pk, status=Order.PLACED, created_at=order.created_at))
            if status not in (Order.PENDING, Order.PLACED):
                at = max(order.updated_at or order.created_at, order.created_at)
                updates.append(OrderStatusUpdate(order_id=order.pk, status=status, created_at=at))
        OrderStatusUpdate.objects.bulk_create(updates, batch_size=1000)
        orders_done = len({u.order_id for u in updates})
        self.stdout.write(self.style.SUCCESS(
            f"Backfilled history for {orders_done} order(s); normalised {fixed} legacy status value(s)."
        ))
