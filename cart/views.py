from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from .models import Order, OrderItem, Cart, Coupon, Delivery
from .serializers import OrderSerializer, OrderItemSerializer, DeliverySerializer, CartSerializer
from rest_framework.permissions import IsAuthenticated, AllowAny, IsAdminUser
import random
from rest_framework import generics
from .utils import Util
from shop.models import Auction, Product, Variant, Color
import datetime
from django.core.mail import EmailMultiAlternatives
from django.utils.html import strip_tags
from .tasks import send_order_email  # Import the Celery task
from django.utils import timezone
from django.db import transaction
import uuid

from . import notify
from .delivery import zone_for
from .pricing import (PricingError, bundle_savings, counts_from_lines, coupon_discount, full_price, price_items,
                      price_line)


class OrderAPIView(APIView):
    permission_classes=[AllowAny]

    def get_permissions(self):
        # Creating orders here skips server-side pricing; customers order through CheckoutAPIView
        if self.request.method == 'POST':
            return [IsAdminUser()]
        return super().get_permissions()

    def get(self, request, *args, **kwargs):
        if request.user and request.user.is_superuser:
            orders = Order.objects.all()
            status = request.GET.get('status')
            if status:
                orders = orders.filter(status=status)
        else:
            orders = []
        serializer = OrderSerializer(orders, many=True)
        return Response(serializer.data)
    
    def post(self, request):
        data = request.data.copy()
        user = request.user if request.user and request.user.is_authenticated else None
        if user:
            data["user"] = user.pk
        
        # Check if items are provided directly (for guest checkout or alternative flow)
        items = data.get('items', [])
        carts = data.get('carts', [])
        
        if not items and not carts:
            return Response({'detail': 'Either items or carts must be provided'}, status=status.HTTP_400_BAD_REQUEST)
        
        serializer = OrderSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class CheckoutAPIView(APIView):
    """Handle checkout with delivery info and order creation in a single request"""
    permission_classes = [AllowAny]

    def post(self, request):
        """Create order and delivery info from checkout form"""
        data = request.data
        
        # Get cart items from request
        cart_items_data = data.get('items', [])
        coupon_code = data.get('coupon_code', None)
        
        if not cart_items_data:
            return Response({'detail': 'Cart is empty'}, status=status.HTTP_400_BAD_REQUEST)
        
        # Validate coupon if provided
        coupon_used = None
        if coupon_code:
            try:
                coupon = Coupon.objects.get(code=coupon_code)
                
                # Check if coupon is active
                if not coupon.active:
                    return Response(
                        {'detail': 'Coupon is not active', 'coupon_error': 'This coupon is no longer valid'},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                
                # Check if coupon is valid using the is_valid method
                if not coupon.is_valid():
                    # Determine the reason for invalidity
                    if coupon.expiry_date and coupon.expiry_date < timezone.now().date():
                        error_msg = 'Coupon has expired'
                    elif coupon.used_count >= coupon.usage_limit:
                        error_msg = 'Coupon usage limit has been reached'
                    else:
                        error_msg = 'Coupon is not valid'
                    
                    return Response(
                        {'detail': error_msg, 'coupon_error': error_msg},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                
                coupon_used = coupon_code
                
            except Coupon.DoesNotExist:
                return Response(
                    {'detail': 'Coupon not found', 'coupon_error': 'This coupon code does not exist'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        # Get user if authenticated
        user = request.user if request.user and request.user.is_authenticated else None

        try:
            with transaction.atomic():
                # Prices, delivery and discount are worked out here; the browser's figures are only checked against
                # them. Auctions priced here stay locked until this order is saved, so two orders can't both win one
                try:
                    lines = price_items(cart_items_data, lock=True)
                except PricingError as e:
                    return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
                zone = zone_for(data.get('city'), data.get('municipality'))
                subtotal = sum(l['price'] * l['quantity'] for l in lines)
                coupon = Coupon.objects.filter(code=coupon_used).first() if coupon_used else None
                discount = coupon_discount(coupon, subtotal, zone['cost'])
                bundle_discount, _ = bundle_savings(counts_from_lines(lines))
                total = max(0, subtotal + zone['cost'] - discount - bundle_discount)

                # An auction asked for but no longer live (sold to someone else, or ended) is never swapped for the
                # full price silently. Nor is anything charged above what the customer was shown: either way, send
                # back the current prices so they can review them
                lost = _lost_auctions(cart_items_data, lines)
                try:
                    shown_total = float(data.get('payment_amount'))
                except (TypeError, ValueError):
                    shown_total = None
                if lost or (shown_total is not None and total > shown_total + 1):
                    detail = 'Some prices have changed since you added these items. Please review your total and place the order again.'
                    if lost:
                        detail = (f"The auction for {', '.join(lost)} is over: someone else bought it, or it ended. "
                                  "It's at the regular price in your cart now. Please review your total and place the order again.")
                    return Response({
                        'detail': detail,
                        'price_changed': True,
                        'auction_lost': lost,
                        'total': total,
                        'items': [
                            {
                                'product_id': l['product'].product_id,
                                'selected_color_id': l['color'].id if l['color'] else None,
                                'selected_variant_id': l['variant'].id if l['variant'] else None,
                                'quantity': l['quantity'],
                                'price': l['price'],
                                'isAuctionPrice': l['is_auction'],
                            }
                            for l in lines
                        ],
                    }, status=status.HTTP_409_CONFLICT)

                order = Order.objects.create(user=user, status='Placed')
                for l in lines:
                    OrderItem.objects.create(
                        order=order, product=l['product'], color=l['color'], variant=l['variant'],
                        quantity=l['quantity'], price=l['price'], auction=l['auction'],
                    )

                # Create delivery info
                delivery_data = {
                    'order': order.id,
                    'phone_number': data.get('phone_number'),
                    'first_name': data.get('first_name'),
                    'last_name': data.get('last_name'),
                    'email': data.get('email', ''),
                    'shipping_address': data.get('shipping_address'),
                    'city': data.get('city'),
                    'municipality': data.get('municipality'),
                    'payment_method': 'COD',
                    'shipping_method': data.get('shipping_method'),
                    'shipping_cost': zone['cost'],
                    'subtotal': subtotal,
                    'discount': discount,
                    'bundle_discount': bundle_discount,
                    'payment_amount': total,
                    'payment_status': 'Pending',
                    'coupon_code': coupon_used,
                }

                delivery_serializer = DeliverySerializer(data=delivery_data)
                if not delivery_serializer.is_valid():
                    order.delete()
                    return Response(delivery_serializer.errors, status=status.HTTP_400_BAD_REQUEST)
                
                delivery = delivery_serializer.save(order=order)

                # The auction units in this order are sold: no later order can have them
                now = timezone.now()
                for l in lines:
                    if l['auction']:
                        Auction.objects.filter(pk=l['auction'].pk).update(
                            status=Auction.SOLD, sold_at=now, sold_price=l['price'], buyer=user)
                
                # Apply coupon (increment usage count) if valid
                if coupon_used:
                    try:
                        coupon = Coupon.objects.get(code=coupon_used)
                        coupon.apply_coupon(user)
                    except Coupon.DoesNotExist:
                        pass
                
                # Clear user's cart if authenticated
                if user:
                    Cart.objects.filter(user=user).delete()

                notify.order_placed(order)  # Telegram alert to staff, sent once saved
                
            # Return order info with delivery (outside transaction to ensure consistency)
            order_serializer = OrderSerializer(order)
            return Response(order_serializer.data, status=status.HTTP_201_CREATED)
            
        except Exception as e:
            # Ensure order is deleted if something goes wrong
            if 'order' in locals():
                order.delete()
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

def _lost_auctions(items, lines):
    """Names of products whose auction price was asked for but which no line got: the auction is no longer live."""
    won = {l['product'].product_id for l in lines if l['is_auction']}
    asked = {str(i.get('product_id')) for i in items if isinstance(i, dict) and i.get('isAuctionPrice') is True}
    names = {l['product'].product_id: l['product'].name for l in lines}
    return sorted(names[pid] for pid in asked - won if pid in names)


class DeliveryView(APIView):
    # Legacy: writes delivery amounts as sent. The storefront uses CheckoutAPIView, so only staff may call this
    permission_classes = [IsAdminUser]

    def post(self, request):
        user = request.user if request.user and request.user.is_authenticated else None
        data = request.data
        order = Order.objects.filter(id=data["order"]).first()
        
        if not order:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)

        serializer = DeliverySerializer(data=data)
        
        if serializer.is_valid(raise_exception=True):
            delivery_instance = serializer.save(order=order)
            order.status = "Placed"
            order.save()

            order_item_data = OrderItemSerializer(order.order_items.all(), many=True).data

            # Build HTML rows for each item
            item_rows = ""
            total_items_price = 0
            for item in order_item_data:
                product_name = item.get("product_name", "N/A")
                product_id = item.get("product_id", "N/A")
                quantity = item.get("quantity", 0)
                price = item.get("price", 0)
                total_price = item.get("total_price", 0)
                total_items_price += total_price
                
                item_rows += f"""
                <tr>
                    <td>{product_name}</td>
                    <td>{product_id}</td>
                    <td>{quantity}</td>
                    <td>Rs. {price}</td>
                    <td>Rs. {total_price}</td>
                </tr>
                """
            
            # Extract relevant fields from serializer.data
            first_name = serializer.data.get('first_name', 'N/A')
            last_name = serializer.data.get('last_name', 'N/A')
            phone_number = serializer.data.get('phone_number', 'N/A')
            shipping_address = serializer.data.get('shipping_address', 'N/A')
            city = serializer.data.get('city', 'N/A')
            payment_amount = serializer.data.get('payment_amount', 0)
            shipping_cost = serializer.data.get('shipping_cost', 0)
            subtotal = serializer.data.get('subtotal', 0)
            discount = serializer.data.get('discount', 0)
            
            # Build a more readable HTML output
            html_content = f"""
            <!DOCTYPE html>
            <html>
            <head>
              <meta charset="utf-8">
              <title>New Order Notification</title>
              <style>
                body {{
                  font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif;
                  background-color: #f7f7f7;
                  padding: 20px;
                  color: #333;
                }}
                .container {{
                  max-width: 600px;
                  margin: 0 auto;
                  background-color: #ffffff;
                  border-radius: 8px;
                  overflow: hidden;
                  box-shadow: 0 2px 4px rgba(0,0,0,0.1);
                }}
                .header {{
                  background-color: #4CAF50;
                  color: #ffffff;
                  padding: 20px;
                  text-align: center;
                }}
                .content {{
                  padding: 20px;
                  line-height: 1.6;
                }}
                .footer {{
                  background-color: #f0f0f0;
                  color: #777;
                  text-align: center;
                  padding: 10px;
                  font-size: 12px;
                }}
                table {{
                  width: 100%;
                  border-collapse: collapse;
                  margin-top: 10px;
                }}
                table td {{
                  padding: 8px;
                  border: 1px solid #ddd;
                }}
                table th {{
                  background-color: #f9f9f9;
                  text-align: left;
                  padding: 8px;
                  border: 1px solid #ddd;
                }}
              </style>
            </head>
            <body>
              <div class="container">
                <div class="header">
                  <h1>New Order Placed</h1>
                </div>
                <div class="content">
                  <p>Hello,</p>
                  <p>A new order has been placed: <strong>{order}</strong>.</p>
                  <p><strong>Order Items:</strong></p>
                  <table>
                    <tr>
                      <th>Product Name</th>
                      <th>Product ID</th>
                      <th>Quantity</th>
                      <th>Unit Price</th>
                      <th>Total Price</th>
                    </tr>
                  {item_rows}
                  </table>
                  <p><strong>Items Subtotal: Rs {total_items_price}</strong></p>
                  <p>Please deliver the order to the following address:</p>
                   <table>
                    <tr>
                      <th>Name</th>
                      <td>{first_name} {last_name}</td>
                    </tr>
                    <tr>
                      <th>Phone Number</th>
                      <td>{phone_number}</td>
                    </tr>
                    <tr>
                      <th>Address</th>
                      <td>{shipping_address},{city}</td>
                    </tr>
                    <tr>
                      <th>Subtotal</th>
                      <td>{subtotal}</td>
                    </tr>
                    <tr>
                      <th>Discount</th>
                      <td>{discount}</td>
                    </tr>
                    <tr>
                      <th>Shipping Cost</th>
                      <td>{shipping_cost}</td>
                    </tr>
                    <tr>
                      <th>Total Amount</th>
                      <td>{payment_amount}</td>
                    </tr>
                  </table>
                  <p>After delivery, please update the order status accordingly.</p>
                  <p>Thank you!</p>
                </div>
                <div class="footer">
                  &copy; {datetime.datetime.now().year} Your Company Name. All rights reserved.
                </div>
              </div>
            </body>
            </html>
            """

            # Generate a plain text version by stripping HTML tags
            text_content = strip_tags(html_content)
            
            subject = "New Order Placed"
            from_email = "your_email@example.com"
            to_email = "bbobbasnet@gmail.com"
            # Send the email asynchronously using Celery
            # send_order_email.delay(subject, text_content, html_content, from_email, [to_email])

            return Response('OKAY ',status=status.HTTP_200_OK)
        else:
            return Response({'error': 'Invalid data'}, status=status.HTTP_400_BAD_REQUEST)


def _add_line(user, product, color, variant, quantity, price, auction):
    """Add units to a user's cart. With a live auction, one unit goes on its own line at the auction price and the
    rest join the full-price line, the way checkout will charge them."""
    if auction:
        line, created = Cart.objects.get_or_create(user=user, product=product, color=color, variant=variant,
                                                   is_auction=True, defaults={'quantity': 1, 'price': price})
        if created:
            quantity -= 1
        else:
            line.price = price
            line.save(update_fields=['price'])
        if quantity < 1:
            return line
        price = full_price(product, variant)
    line, created = Cart.objects.get_or_create(user=user, product=product, color=color, variant=variant,
                                               is_auction=False, defaults={'quantity': quantity, 'price': price})
    if not created:
        line.quantity += quantity
        line.price = price
        line.save(update_fields=['quantity', 'price'])
    return line


class CartView(APIView):
    """Manage the shopping cart"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Retrieve all cart items for the authenticated user"""
        cart_items = list(Cart.objects.filter(user=request.user).select_related('product', 'variant'))
        # Keep prices current: a price change, a lower auction price, or an auction that's over shows up before checkout
        for item in cart_items:
            price, auction = price_line(item.product, item.variant, item.is_auction)
            if item.is_auction and not auction:
                # The auction is over: the unit is at full price now, so it joins any full-price line of the product
                same = Cart.objects.filter(user=request.user, product=item.product, color=item.color,
                                           variant=item.variant, is_auction=False).first()
                if same:
                    same.quantity += item.quantity
                    same.save(update_fields=['quantity'])
                    item.delete()
                    continue
                item.is_auction = False
                item.price = price
                item.save(update_fields=['price', 'is_auction'])
            elif price != item.price:
                item.price = price
                item.save(update_fields=['price'])
        cart_items = list(Cart.objects.filter(user=request.user).select_related('product', 'variant'))
        serializer = CartSerializer(cart_items, many=True, context={'request': request})
        return Response(serializer.data)

    def post(self, request):
        """Add a product to the cart"""
        data = request.data  # Extract request data
        product_id = data.get('product_id')  # Get product ID from request
        color_id = data.get('selected_color_id') or data.get('color')
        variant_id = data.get('selected_variant_id') or data.get('variant_id')

        # Ensure product ID is provided
        if not product_id:
            return Response({"error": "Product ID is required"}, status=status.HTTP_400_BAD_REQUEST)

        # Try to fetch the Product instance
        try:
            product = Product.objects.visible().get(product_id=product_id)
        except Product.DoesNotExist:
            return Response({"error": "Product not found"}, status=status.HTTP_404_NOT_FOUND)

        # Check if product is in stock
        if not product.in_stock:
            return Response({"error": "Product is out of stock"}, status=status.HTTP_400_BAD_REQUEST)

        selected_color = None
        if color_id:
            try:
                selected_color = Color.objects.get(id=color_id, product=product)
            except Color.DoesNotExist:
                return Response({"error": "Selected color is invalid for this product"}, status=status.HTTP_400_BAD_REQUEST)

        selected_variant = None
        if variant_id:
            try:
                selected_variant = Variant.objects.get(id=variant_id, product=product)
            except Variant.DoesNotExist:
                return Response({"error": "Selected variant is invalid for this product"}, status=status.HTTP_400_BAD_REQUEST)

        # Get quantity (default is 1)
        quantity = int(data.get('quantity', 1))
        price, auction = price_line(product, selected_variant, data.get('isAuctionPrice') is True)
        cart_item = _add_line(request.user, product, selected_color, selected_variant, quantity, price, auction)

        return Response({
            "message": "Added to cart",
            "item": CartSerializer(cart_item).data
        }, status=status.HTTP_201_CREATED)

    def patch(self, request):
        """Update a cart item's quantity"""
        data = request.data
        cart_item_id = data.get('cart_item_id')
        product_id = data.get('product_id')
        color_id = data.get('selected_color_id') or data.get('color')
        variant_id = data.get('selected_variant_id') or data.get('variant_id')
        if not cart_item_id and not product_id:
            return Response({"error": "cart_item_id or product_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        if cart_item_id:
            try:
                cart_item = Cart.objects.get(id=cart_item_id, user=request.user)
            except Cart.DoesNotExist:
                return Response({"error": "Item not found in cart"}, status=status.HTTP_404_NOT_FOUND)
        else:
            try:
                product = Product.objects.get(product_id=product_id)
            except Product.DoesNotExist:
                return Response({"error": "Product not found"}, status=status.HTTP_404_NOT_FOUND)

            filters = {'user': request.user, 'product': product, 'is_auction': data.get('isAuctionPrice') is True}
            if color_id is not None:
                filters['color_id'] = color_id
            if variant_id is not None:
                filters['variant_id'] = variant_id

            cart_item = Cart.objects.filter(**filters).first()
            if cart_item is None:
                return Response({"error": "Item not found in cart"}, status=status.HTTP_404_NOT_FOUND)

        # Get and validate the new quantity
        quantity = data.get('quantity')
        if quantity is None:
            return Response({"error": "Quantity is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            quantity = int(quantity)
            if quantity < 1:
                return Response({"error": "Quantity must be at least 1"}, status=status.HTTP_400_BAD_REQUEST)
        except ValueError:
            return Response({"error": "Invalid quantity"}, status=status.HTTP_400_BAD_REQUEST)

        if cart_item.is_auction and quantity > 1:
            return Response({"error": "Only one unit can have the auction price"}, status=status.HTTP_400_BAD_REQUEST)
        cart_item.quantity = quantity
        cart_item.save()

        return Response({
            "message": "Cart item updated",
            "item": CartSerializer(cart_item).data
        }, status=status.HTTP_200_OK)

    def delete(self, request):
        """Remove a product from the cart"""
        data = request.data  # Extract request data
        cart_item_id = data.get('cart_item_id')
        product_id = data.get('product_id')  # Use product_id consistently
        color_id = data.get('selected_color_id') or data.get('color')
        variant_id = data.get('selected_variant_id') or data.get('variant_id')

        # Ensure product ID is provided
        if not cart_item_id and not product_id:
            return Response({"error": "cart_item_id or product_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        if cart_item_id:
            try:
                cart_item = Cart.objects.get(id=cart_item_id, user=request.user)
                cart_item.delete()
                return Response({"message": "Item removed from cart"}, status=status.HTTP_200_OK)
            except Cart.DoesNotExist:
                return Response({"error": "Item not found in cart"}, status=status.HTTP_404_NOT_FOUND)

        try:
            product = Product.objects.get(product_id=product_id)
        except Product.DoesNotExist:
            return Response({"error": "Product not found"}, status=status.HTTP_404_NOT_FOUND)

        filters = {'user': request.user, 'product': product, 'is_auction': data.get('isAuctionPrice') is True}
        if color_id is not None:
            filters['color_id'] = color_id
        if variant_id is not None:
            filters['variant_id'] = variant_id

        cart_item = Cart.objects.filter(**filters).first()
        if cart_item is None:
            return Response({"error": "Item not found in cart"}, status=status.HTTP_404_NOT_FOUND)
        cart_item.delete()
        return Response({"message": "Item removed from cart"}, status=status.HTTP_200_OK)

class MergeCartView(APIView):
    """
    Merge the unauthenticated cart (sent from the client) with the user's cart.
    Expected payload:
    {
      "items": [
        {"product_id": "550e8400-e29b-41d4-a716-446655440000", "quantity": 2},
        {"product_id": "660e8400-e29b-41d4-a716-446655440000", "quantity": 1},
        ...
      ]
    }
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        items = request.data.get("items", [])
        if not items:
            return Response({"message": "No items provided for merging."},
                            status=status.HTTP_400_BAD_REQUEST)

        merged_cart_items = []

        for item_data in items:
            product_id = item_data.get("product_id")
            quantity = item_data.get("quantity", 1)
            color_id = item_data.get('selected_color_id') or item_data.get('color')
            variant_id = item_data.get('selected_variant_id') or item_data.get('variant_id')
            if not product_id:
                continue  # Skip items without a product_id

            try:
                # Assuming your Product model uses product_id as its UUID primary key
                product = Product.objects.visible().get(product_id=product_id)
            except Product.DoesNotExist:
                continue  # Skip invalid products

            selected_color = None
            if color_id:
                selected_color = Color.objects.filter(id=color_id, product=product).first()

            selected_variant = None
            if variant_id:
                selected_variant = Variant.objects.filter(id=variant_id, product=product).first()

            try:
                quantity = int(quantity)
            except (TypeError, ValueError):
                continue
            price, auction = price_line(product, selected_variant, item_data.get('isAuctionPrice') is True)
            cart_item = _add_line(request.user, product, selected_color, selected_variant, quantity, price, auction)

            merged_cart_items.append(cart_item)

        # Serialize and return the merged cart items
        serializer = CartSerializer(merged_cart_items, many=True, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)


class CouponView(APIView):
    permission_classes = [AllowAny]

    def get(self,request):
        code = request.GET.get('code')
        if code:
            coupon = Coupon.objects.filter(code=code).first()
            if coupon:
                if coupon.is_valid():
                  return Response({'status':'Success','amount':coupon.amount,'percentage':coupon.percentage})
                else:
                    return Response({'status':'Failed','message':'Coupon has already been used.'})
            else:
                return Response({'status':'Failed','message':'Coupon is not valid.'},status=status.HTTP_400_BAD_REQUEST)



class OrderDetailAPIView(APIView):
    """An order in full, for staff. Customers use the tracking endpoints instead."""
    permission_classes = [IsAuthenticated]

    def get_order(self, request, order_id):
        order = Order.objects.filter(id=order_id).first() if _is_uuid(order_id) else None
        if order is None:
            return None, Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        is_staff = request.user.is_superuser or request.user.is_staff
        if not is_staff and order.user_id != request.user.pk:
            return None, Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        return order, None

    def get(self, request, order_id):
        order, error = self.get_order(request, order_id)
        if error:
            return error
        return Response(OrderSerializer(order).data)

    def patch(self, request, order_id):
        """Update order status (staff only). Accepts an optional `note` shown to the customer in tracking."""
        if not (request.user.is_superuser or request.user.is_staff):
            return Response({'detail': 'Only staff can change an order.'}, status=status.HTTP_403_FORBIDDEN)
        order, error = self.get_order(request, order_id)
        if error:
            return error

        if 'status' in request.data:
            new_status = Order.normalize_status(request.data['status'])
            if not new_status:
                return Response({'detail': f"Unknown status '{request.data['status']}'"}, status=status.HTTP_400_BAD_REQUEST)
            order.status = new_status
            order.status_note = str(request.data.get('note') or '').strip()
        order.save()
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


def _is_uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False
