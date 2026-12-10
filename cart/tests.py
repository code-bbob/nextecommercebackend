from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from shop.models import Product
from .models import Delivery, Order, OrderItem, OrderStatusUpdate


class TrackingTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.product = Product.objects.create(name="Test Laptop 14", price=100000)
        self.order = Order.objects.create(status=Order.PLACED)
        OrderItem.objects.create(order=self.order, product=self.product, quantity=2, price=100000)
        Delivery.objects.create(
            order=self.order, phone_number="9812345678", first_name="Sita", last_name="Rai",
            shipping_address="House 12", municipality="Lalitpur", city="Kathmandu",
            shipping_method="standard", payment_amount=200100, shipping_cost=100, subtotal=200000,
        )
        User = get_user_model()
        self.staff = User.objects.create_superuser(email="admin@example.com", name="Admin", password="x")
        self.owner = User.objects.create_user(email="owner@example.com", name="Owner", password="x")

    def url(self, suffix=""):
        return f"/cart/api/tracking/{self.order.id}/{suffix}"

    def test_status_changes_are_recorded(self):
        self.assertEqual(list(self.order.status_updates.values_list("status", flat=True)), ["Placed"])
        order = Order.objects.get(pk=self.order.pk)
        order.status = Order.CONFIRMED
        order.status_note = "Called customer"
        order.save()
        order.save()  # saving again without a change adds nothing
        updates = list(order.status_updates.all())
        self.assertEqual([u.status for u in updates], ["Placed", "Confirmed"])
        self.assertEqual(updates[1].note, "Called customer")

    def test_tracking_masks_details_for_anonymous_viewers(self):
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["number"], self.order.number)
        self.assertEqual(data["state"], "active")
        self.assertTrue(data["can_cancel"])
        self.assertEqual(data["delivery"]["name"], "Sita")
        self.assertEqual(data["delivery"]["phone"], "98••••••78")
        self.assertEqual(data["delivery"]["address"], "Lalitpur, Kathmandu")
        self.assertEqual(data["items"][0]["total"], 200000)
        self.assertEqual([s["current"] for s in data["steps"]], [True, False, False, False, False])
        self.assertIsNotNone(data["estimate"])

    def test_owner_sees_full_details(self):
        self.order.user = self.owner
        self.order.save()
        self.client.force_authenticate(self.owner)
        data = self.client.get(self.url()).json()
        self.assertEqual(data["delivery"]["phone"], "9812345678")
        self.assertIn("House 12", data["delivery"]["address"])

    def test_progress_for_delivered_and_cancelled(self):
        for status in [Order.CONFIRMED, Order.DISPATCHED, Order.DELIVERED]:
            self.order.status = status
            self.order.save()
        data = self.client.get(self.url()).json()
        self.assertEqual(data["state"], "delivered")
        self.assertTrue(all(s["done"] for s in data["steps"]))
        self.assertIsNone(data["estimate"])
        self.assertEqual(data["history"][0]["label"], "Delivered")

        other = Order.objects.create(status=Order.PLACED)
        other.status = Order.CONFIRMED
        other.save()
        other.status = Order.CANCELLED
        other.save()
        data = self.client.get(f"/cart/api/tracking/{other.id}/").json()
        self.assertEqual(data["state"], "stopped")
        self.assertEqual([s["done"] for s in data["steps"]], [True, True, False, False, False])
        self.assertFalse(any(s["current"] for s in data["steps"]))

    def test_unknown_order_is_404(self):
        res = self.client.get("/cart/api/tracking/00000000-0000-0000-0000-000000000000/")
        self.assertEqual(res.status_code, 404)

    def test_lookup_by_short_number_and_phone(self):
        res = self.client.post("/cart/api/tracking/lookup/", {"order_number": f"#{self.order.number}", "phone": "+977 981-234-5678"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["id"], str(self.order.id))

        res = self.client.post("/cart/api/tracking/lookup/", {"order_number": self.order.number, "phone": "9800000000"}, format="json")
        self.assertEqual(res.status_code, 404)
        res = self.client.post("/cart/api/tracking/lookup/", {"order_number": "abc", "phone": "9812345678"}, format="json")
        self.assertEqual(res.status_code, 404)

    def test_cancel_needs_matching_phone_and_an_unconfirmed_order(self):
        res = self.client.post(self.url("cancel/"), {"phone": "9800000000"}, format="json")
        self.assertEqual(res.status_code, 403)

        res = self.client.post(self.url("cancel/"), {"phone": "9812345678", "reason": "Ordered twice"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "Cancelled")
        self.assertEqual(self.order.status_updates.last().note, "Cancelled by customer: Ordered twice")

        res = self.client.post(self.url("cancel/"), {"phone": "9812345678"}, format="json")
        self.assertEqual(res.status_code, 409)

    def test_my_orders(self):
        self.order.user = self.owner
        self.order.save()
        self.assertEqual(self.client.get("/cart/api/tracking/mine/").status_code, 401)
        self.client.force_authenticate(self.owner)
        data = self.client.get("/cart/api/tracking/mine/").json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["item_count"], 2)
        self.assertEqual(data[0]["total"], 200100)

    def test_only_staff_can_change_status(self):
        url = f"/cart/api/{self.order.id}/"
        self.assertEqual(self.client.patch(url, {"status": "Cancelled"}, format="json").status_code, 401)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.patch(url, {"status": "Cancelled"}, format="json").status_code, 403)

        self.client.force_authenticate(self.staff)
        res = self.client.patch(url, {"status": "out for delivery", "note": "Rider: Ram"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "Out for delivery")
        self.assertEqual(res.json()["status_updates"][-1]["note"], "Rider: Ram")
        self.assertEqual(self.client.patch(url, {"status": "Lost"}, format="json").status_code, 400)

    def test_backfill_migration_normalizes_legacy_status(self):
        # The migration's own logic, applied to an order saved by the old admin dropdown
        from importlib import import_module
        from django.apps import apps
        migration = import_module("cart.migrations.0011_order_status_history")
        legacy = Order.objects.create(status=Order.PLACED)
        Order.objects.filter(pk=legacy.pk).update(status="cancelled")
        OrderStatusUpdate.objects.filter(order=legacy).delete()
        OrderStatusUpdate.objects.exclude(order=legacy).delete()
        Order.objects.exclude(pk=legacy.pk).delete()
        migration.backfill_history(apps, None)
        legacy.refresh_from_db()
        self.assertEqual(legacy.status, "Cancelled")
        self.assertEqual(list(legacy.status_updates.values_list("status", flat=True)), ["Placed", "Cancelled"])


class AdminOrdersApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        User = get_user_model()
        self.staff = User.objects.create_superuser(email="staff@example.com", name="Ram", password="x")
        self.customer = User.objects.create_user(email="c@example.com", name="C", password="x")
        self.product = Product.objects.create(name="Phone X", price=30000)
        self.orders = []
        for i, (first, phone) in enumerate([("Sita", "9812345678"), ("Hari", "9801112222"), ("Gita", "9844455566")]):
            o = Order.objects.create(status=Order.PLACED)
            OrderItem.objects.create(order=o, product=self.product, quantity=i + 1, price=30000)
            Delivery.objects.create(order=o, phone_number=phone, first_name=first, last_name="Shrestha", shipping_address="Road",
                                    city="Kathmandu", payment_method="COD", payment_status="Pending",
                                    payment_amount=30000 * (i + 1) + 100)
            self.orders.append(o)
        Order.objects.create(status=Order.PENDING)  # abandoned checkout: never shown

    def test_staff_only(self):
        self.assertEqual(self.client.get("/cart/api/admin/orders/").status_code, 401)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get("/cart/api/admin/orders/").status_code, 403)
        self.assertEqual(self.client.get("/cart/api/admin/orders/summary/").status_code, 403)

    def test_list_filters_and_search(self):
        self.client.force_authenticate(self.staff)
        data = self.client.get("/cart/api/admin/orders/?stage=new").json()
        self.assertEqual(data["count"], 3)
        row = data["results"][0]
        self.assertEqual(row["next_action"], {"status": "Confirmed", "label": "Confirm order"})
        self.assertEqual(row["customer"]["name"], "Gita Shrestha")
        for q, expected in [("hari", 1), ("980111", 1), (self.orders[0].number.lower(), 1), ("Sita Shrestha", 1), ("nobody", 0)]:
            self.assertEqual(self.client.get("/cart/api/admin/orders/", {"q": q}).json()["count"], expected, q)
        page = self.client.get("/cart/api/admin/orders/?page_size=10&page=9").json()
        self.assertEqual(page["page"], 1)

    def test_move_note_and_bulk_reflect_in_tracking(self):
        self.client.force_authenticate(self.staff)
        o = self.orders[0]
        res = self.client.patch(f"/cart/api/admin/orders/{o.id}/", {"status": "Confirmed", "note": "Called, all good"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["history"][0]["by"], "Ram")
        self.client.post(f"/cart/api/admin/orders/{o.id}/updates/", {"note": "Customer wants evening delivery", "notify": False}, format="json")
        self.client.post(f"/cart/api/admin/orders/{o.id}/updates/", {"note": "Packed and sealed"}, format="json")

        res = self.client.post("/cart/api/admin/orders/bulk/", {"ids": [str(x.id) for x in self.orders], "status": "Dispatched"}, format="json")
        self.assertEqual(res.json()["updated"], 3)

        self.client.force_authenticate(None)
        tracking = self.client.get(f"/cart/api/tracking/{o.id}/").json()
        notes = [(h["label"], h["note"]) for h in tracking["history"]]
        self.assertEqual(notes, [("Dispatched from store", None), ("Update", "Packed and sealed"),
                                 ("Order confirmed", "Called, all good"), ("Order placed", None)])
        self.assertEqual(tracking["steps"][2]["current"], True)

    def test_delivered_cod_is_marked_paid_and_summary(self):
        self.client.force_authenticate(self.staff)
        o = self.orders[1]
        self.client.patch(f"/cart/api/admin/orders/{o.id}/", {"status": "Delivered"}, format="json")
        o.delivery.refresh_from_db()
        self.assertEqual(o.delivery.payment_status, "Completed")
        s = self.client.get("/cart/api/admin/orders/summary/").json()
        self.assertEqual(s["counts"]["new"], 2)
        self.assertEqual(s["counts"]["delivered"], 1)
        self.assertEqual(s["counts"]["all"], 3)
        self.assertEqual(s["delivered_today"], 1)
        self.assertEqual(s["today"]["orders"], 3)
        self.assertEqual(len(s["series"]), 14)
        self.assertEqual(s["series"][-1]["orders"], 3)


class AdminDashboardTests(TestCase):
    def test_dashboard_figures(self):
        client = APIClient()
        User = get_user_model()
        staff = User.objects.create_superuser(email="s@example.com", name="S", password="x")
        p = Product.objects.create(name="Earbuds", price=5000)
        for phone, city, qty in [("9811111111", "Kathmandu ", 2), ("9811111111", "kathmandu", 1), ("9822222222", "Pokhara", 1)]:
            o = Order.objects.create(status=Order.PLACED)
            OrderItem.objects.create(order=o, product=p, quantity=qty, price=5000)
            Delivery.objects.create(order=o, phone_number=phone, first_name="Asha", city=city, payment_amount=5000 * qty)
        cancelled = Order.objects.create(status=Order.CANCELLED)
        Delivery.objects.create(order=cancelled, phone_number="9833333333", city="Butwal", payment_amount=99999)

        self.assertEqual(client.get("/cart/api/admin/dashboard/").status_code, 401)
        client.force_authenticate(staff)
        d = client.get("/cart/api/admin/dashboard/").json()
        stats = {s["key"]: s for s in d["stats"]}
        self.assertEqual(stats["revenue"]["value"], 20000)
        self.assertEqual(stats["orders"]["value"], 3)
        self.assertEqual(stats["customers"]["value"], 2)
        self.assertEqual(len(stats["revenue"]["spark"]), 30)
        self.assertEqual(sum(stats["orders"]["spark"]), 3)
        self.assertEqual(len(d["earnings"]["months"]), 12)
        self.assertEqual(sum(m["this_year"] for m in d["earnings"]["months"]), 20000)
        self.assertEqual(d["best_sellers"][0]["units"], 4)
        self.assertEqual(d["areas"]["rows"][0], {"name": "Kathmandu", "orders": 2, "revenue": 15000, "change": 100.0})
        self.assertEqual(d["customers"][0]["orders"], 2)
        self.assertEqual(d["customers"][0]["name"], "Asha")


class BackfillCommandTests(TestCase):
    def test_backfill_is_idempotent(self):
        from django.core.management import call_command
        o = Order.objects.create(status=Order.PLACED)
        Order.objects.filter(pk=o.pk).update(status="cancelled")
        OrderStatusUpdate.objects.all().delete()
        call_command("backfill_order_history", stdout=open("/dev/null", "w"))
        call_command("backfill_order_history", stdout=open("/dev/null", "w"))
        o.refresh_from_db()
        self.assertEqual(o.status, "Cancelled")
        self.assertEqual(list(o.status_updates.values_list("status", flat=True)), ["Placed", "Cancelled"])


class DeliveryZoneTests(TestCase):
    def test_zones(self):
        from cart.delivery import zone_for
        self.assertEqual(zone_for("Kathmandu")["cost"], 100)
        self.assertEqual(zone_for("  LALITPUR ")["cost"], 100)
        self.assertEqual(zone_for("Bharatpur", "Narayangarh")["cost"], 170)
        self.assertEqual(zone_for("Pokhara-8, Lakeside")["cost"], 170)
        self.assertEqual(zone_for("Dharan")["cost"], 200)
        self.assertEqual(zone_for("")["cost"], 200)
        self.assertEqual(zone_for(None)["cost"], 200)

    def _checkout(self, city, shown_total=None):
        product = Product.objects.create(name="Phone", price=50000, in_stock=True)
        return APIClient().post("/cart/api/checkout/", {
            "items": [{"product_id": product.product_id, "quantity": 1, "price": 50000}],
            "phone_number": "9812345678", "first_name": "Hari", "last_name": "KC",
            "shipping_address": "Ward 4", "city": city, "payment_method": "COD",
            "shipping_method": "standard", "subtotal": 50000, "discount": 0,
            "shipping_cost": 0, "payment_amount": shown_total if shown_total is not None else 999999,
        }, format="json")

    def test_server_sets_delivery_charge_and_total(self):
        res = self._checkout("Itahari", shown_total=50000)  # claims free delivery
        self.assertEqual(res.status_code, 409, res.content)
        self.assertEqual(res.json()["total"], 50200)
        res = self._checkout("Itahari", shown_total=50200)
        self.assertEqual(res.status_code, 201, res.content)
        d = Delivery.objects.get(order_id=res.json()["id"])
        self.assertEqual((d.shipping_cost, d.payment_amount), (200, 50200))

    def test_estimate_only_inside_valley(self):
        res = self._checkout("Butwal")
        self.assertIsNone(self.client.get(f"/cart/api/tracking/{res.json()['id']}/").json()["estimate"])
        res = self._checkout("Bhaktapur")
        self.assertIsNotNone(self.client.get(f"/cart/api/tracking/{res.json()['id']}/").json()["estimate"])


class PricingTests(TestCase):
    def setUp(self):
        from django.utils import timezone
        import datetime
        self.now = timezone.now()
        self.phone = Product.objects.create(name="Phone", price=50000, in_stock=True)
        # Auction started 10 hours ago: price now 50000 - 500 = 49500, never below 49000
        self.auction = Product.objects.create(name="Auction phone", price=50000, in_stock=True, auction=True,
                                              auction_start_time=self.now - datetime.timedelta(hours=10), base_price=49000)

    def order(self, items, shown, coupon=None):
        return APIClient().post("/cart/api/checkout/", {
            "items": items, "phone_number": "9812345678", "first_name": "A", "last_name": "B",
            "shipping_address": "x", "city": "Kathmandu", "shipping_method": "standard",
            "payment_amount": shown, **({"coupon_code": coupon} if coupon else {}),
        }, format="json")

    def test_tampered_price_is_refused(self):
        res = self.order([{"product_id": self.phone.product_id, "quantity": 1, "price": 1}], shown=101)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()["items"][0]["price"], 50000)
        self.assertEqual(Order.objects.count(), 0)

    def test_valid_auction_price_is_honoured_once(self):
        res = self.order([{"product_id": self.auction.product_id, "quantity": 2, "price": 49600, "isAuctionPrice": True}],
                         shown=49600 + 50000 + 100)
        self.assertEqual(res.status_code, 201, res.content)
        items = sorted(OrderItem.objects.filter(order_id=res.json()["id"]).values_list("price", "quantity"))
        self.assertEqual(items, [(49600, 1), (50000, 1)])

    def test_auction_price_below_the_current_price_is_refused(self):
        res = self.order([{"product_id": self.auction.product_id, "quantity": 1, "price": 49000, "isAuctionPrice": True}],
                         shown=49100)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()["items"][0]["price"], 50000)

    def test_auction_rule(self):
        from cart.pricing import auction_price
        import datetime
        self.assertEqual(auction_price(self.auction, self.now), 49500)
        self.assertEqual(auction_price(self.auction, self.now + datetime.timedelta(days=5)), 49000)  # floor
        self.assertIsNone(auction_price(self.phone, self.now))

    def test_bad_quantity(self):
        for q in (0, -3, 1000, "x"):
            res = self.order([{"product_id": self.phone.product_id, "quantity": q, "price": 50000}], shown=10**9)
            self.assertEqual(res.status_code, 400, q)

    def test_coupon_discount_is_computed_by_the_server(self):
        from cart.models import Coupon
        Coupon.objects.create(code="TEN", percentage=10, usage_limit=5)
        res = self.order([{"product_id": self.phone.product_id, "quantity": 1, "price": 50000}], shown=45090, coupon="TEN")
        self.assertEqual(res.status_code, 201, res.content)
        d = Delivery.objects.get(order_id=res.json()["id"])
        self.assertEqual((d.discount, d.payment_amount), (5010, 45090))

    def test_legacy_order_endpoints_need_staff(self):
        c = APIClient()
        self.assertIn(c.post("/cart/api/order/", {"items": [1]}, format="json").status_code, (401, 403))
        self.assertIn(c.post("/cart/api/delivery/", {"order": "x"}, format="json").status_code, (401, 403))


from unittest import mock


@mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:SECRET", "TELEGRAM_CHAT_ID": "-100555, 42"})
class TelegramAlertTests(TestCase):
    def _checkout(self, first_name="Hari"):
        product = Product.objects.create(name="Acer Aspire 14", price=194997, in_stock=True)
        return APIClient().post("/cart/api/checkout/", {
            "items": [{"product_id": product.product_id, "quantity": 1, "price": 194997}],
            "phone_number": "9812345678", "first_name": first_name, "last_name": "KC",
            "shipping_address": "Lakeside", "city": "Pokhara", "payment_method": "COD",
            "shipping_method": "standard", "payment_amount": 195167,
        }, format="json")

    def test_new_order_alert_after_save(self):
        from cart import notify
        with mock.patch.object(notify.threading, "Thread") as thread:
            with self.captureOnCommitCallbacks(execute=True):
                res = self._checkout(first_name="<b>Hari</b>")
        self.assertEqual(res.status_code, 201, res.content)
        text, button = thread.call_args.kwargs["args"]
        number = Order.objects.get(id=res.json()["id"]).number
        self.assertIn(f"New order #{number}", text)
        self.assertIn("Rs 1,95,167", text)
        self.assertIn("9812345678", text)
        self.assertIn("&lt;b&gt;Hari&lt;/b&gt;", text)  # customer text is escaped
        self.assertIn("Pokhara, Butwal and Narayanghat", text)
        self.assertTrue(button[1].endswith(f"/admin/orders?order={res.json()['id']}"))

    def test_customer_cancel_alert(self):
        from cart import notify
        oid = self._checkout().json()["id"]
        with mock.patch.object(notify.threading, "Thread") as thread:
            with self.captureOnCommitCallbacks(execute=True):
                res = APIClient().post(f"/cart/api/tracking/{oid}/cancel/", {"phone": "9812345678", "reason": "Ordered twice"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        text, _ = thread.call_args.kwargs["args"]
        self.assertIn("cancelled by the customer", text)
        self.assertIn("Ordered twice", text)

    @mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
    def test_nothing_when_not_set_up(self):
        from cart import notify
        with mock.patch.object(notify.threading, "Thread") as thread:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self._checkout().status_code, 201)
        thread.assert_not_called()

    def test_send_reports_errors_without_leaking_token(self):
        import requests
        from cart import notify
        with mock.patch.object(notify.requests, "post", side_effect=requests.ConnectionError("https://api.telegram.org/bot123:SECRET/x")):
            errors = notify.send("hi")
        self.assertEqual(len(errors), 2)  # both chats
        self.assertFalse(any("SECRET" in e for e in errors))

    def test_money_format(self):
        from cart.notify import rs
        self.assertEqual([rs(999), rs(1000), rs(195167), rs(12345678)], ["Rs 999", "Rs 1,000", "Rs 1,95,167", "Rs 1,23,45,678"])
