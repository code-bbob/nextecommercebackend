from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from .models import Order, OrderItem, Cart, Coupon, Delivery
from .serializers import OrderSerializer, OrderItemSerializer, DeliverySerializer, CartSerializer
from rest_framework.permissions import IsAuthenticated, AllowAny
import random
from rest_framework import generics
from .utils import Util
from shop.models import Product, Variant, Color
import datetime
from django.core.mail import EmailMultiAlternatives
from django.utils.html import strip_tags
from .tasks import send_order_email  # Import the Celery task
from django.utils import timezone
from django.db import transaction


class OrderAPIView(APIView):
    permission_classes=[AllowAny]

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
            # Use atomic transaction to ensure data consistency
            with transaction.atomic():
                # First pass: Validate prices and auction status for all items
                for item in cart_items_data:
                    try:
                        product = Product.objects.select_for_update().get(product_id=item.get('product_id'))
                        frontend_price = int(item.get('price', 0))
                        variant_id = item.get('selected_variant_id') or item.get('variant_id')
                        selected_variant = None
                        if variant_id:
                            selected_variant = Variant.objects.filter(id=variant_id, product=product).first()
                            if not selected_variant:
                                return Response(
                                    {
                                        'detail': 'Invalid variant selected',
                                        'error': f'Variant {variant_id} is invalid for {product.name}',
                                        'product_id': item.get('product_id')
                                    },
                                    status=status.HTTP_400_BAD_REQUEST
                                )

                        listed_price = int(product.price + (selected_variant.additional_price if selected_variant else 0))

                        # Backward compatibility: if variant id is missing, infer variant from frontend price
                        if not selected_variant and frontend_price != listed_price:
                            inferred_variant = Variant.objects.filter(
                                product=product,
                                additional_price=(frontend_price - product.price)
                            ).first()
                            if inferred_variant:
                                selected_variant = inferred_variant
                                listed_price = int(product.price + selected_variant.additional_price)

                        is_auction_price = bool(item.get('isAuctionPrice', False))
                        
                        # Check if price matches
                        if frontend_price != listed_price and not is_auction_price:
                            # Price mismatch detected
                            if product.auction:
                                # If auction is true, set it to false
                                product.auction = False
                                product.save()
                            else:
                                # If auction is false, cancel the entire checkout
                                return Response(
                                    {
                                        'detail': 'Price mismatch detected',
                                        'error': f'Product {product.name} price mismatch. Expected {listed_price}, got {frontend_price}',
                                        'product_id': item.get('product_id'),
                                        'expected_price': listed_price,
                                        'received_price': frontend_price
                                    },
                                    status=status.HTTP_400_BAD_REQUEST
                                )
                    except Product.DoesNotExist:
                        return Response(
                            {'detail': f'Product {item.get("product_id")} not found'},
                            status=status.HTTP_400_BAD_REQUEST
                        )
                
                # Create order
                order = Order.objects.create(user=user, status='Placed')
                
                # Create order items from cart items
                for item in cart_items_data:
                    try:
                        product = Product.objects.get(product_id=item.get('product_id'))
                        
                        # Check if product is in stock
                        if not product.in_stock:
                            order.delete()
                            return Response(
                                {'detail': f'Product {product.name} is out of stock'},
                                status=status.HTTP_400_BAD_REQUEST
                            )
                        
                        OrderItem.objects.create(
                            order=order,
                            product=product,
                            quantity=item.get('quantity', 1),
                            price=item.get('price', product.price)  # Store price to allow auction + full price items
                        )
                    except Product.DoesNotExist:
                        order.delete()
                        return Response({'detail': f'Product {item.get("product_id")} not found'}, status=status.HTTP_400_BAD_REQUEST)
                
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
                    'payment_method': data.get('payment_method', 'COD'),
                    'shipping_method': data.get('shipping_method'),
                    'shipping_cost': data.get('shipping_cost', 0),
                    'subtotal': data.get('subtotal', 0),
                    'discount': data.get('discount', 0),
                    'payment_amount': data.get('payment_amount', 0),
                    'payment_status': 'Pending',
                    'coupon_code': coupon_used,
                }
                
                delivery_serializer = DeliverySerializer(data=delivery_data)
                if not delivery_serializer.is_valid():
                    order.delete()
                    return Response(delivery_serializer.errors, status=status.HTTP_400_BAD_REQUEST)
                
                delivery = delivery_serializer.save(order=order)
                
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
                
            # Return order info with delivery (outside transaction to ensure consistency)
            order_serializer = OrderSerializer(order)
            return Response(order_serializer.data, status=status.HTTP_201_CREATED)
            
        except Exception as e:
            # Ensure order is deleted if something goes wrong
            if 'order' in locals():
                order.delete()
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

class DeliveryView(APIView):
    permission_classes = [AllowAny]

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


class CartView(APIView):
    """Manage the shopping cart"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Retrieve all cart items for the authenticated user"""
        cart_items = Cart.objects.filter(user=request.user)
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
            product = Product.objects.get(product_id=product_id)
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
        is_auction_price = bool(data.get('isAuctionPrice', False))
        frontend_price = int(data.get('price', 0))
        computed_price = int(product.price + (selected_variant.additional_price if selected_variant else 0))
        price = frontend_price if is_auction_price else computed_price

        # Check if the product is already in the cart
        cart_item, created = Cart.objects.get_or_create(
            user=request.user,
            product=product,
            color=selected_color,
            variant=selected_variant,
            defaults={'quantity': quantity,'price':price}
        )

        # If item exists, update quantity
        if not created:
            cart_item.quantity += quantity
            cart_item.price = price
            cart_item.save()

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

            filters = {'user': request.user, 'product': product}
            if color_id is not None:
                filters['color_id'] = color_id
            if variant_id is not None:
                filters['variant_id'] = variant_id

            try:
                cart_item = Cart.objects.get(**filters)
            except Cart.DoesNotExist:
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

        filters = {'user': request.user, 'product': product}
        if color_id is not None:
            filters['color_id'] = color_id
        if variant_id is not None:
            filters['variant_id'] = variant_id

        try:
            cart_item = Cart.objects.get(**filters)
            cart_item.delete()
            return Response({"message": "Item removed from cart"}, status=status.HTTP_200_OK)
        except Cart.DoesNotExist:
            return Response({"error": "Item not found in cart"}, status=status.HTTP_404_NOT_FOUND)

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
            is_auction_price = bool(item_data.get('isAuctionPrice', False))
            
            if not product_id:
                continue  # Skip items without a product_id

            try:
                # Assuming your Product model uses product_id as its UUID primary key
                product = Product.objects.get(product_id=product_id)
            except Product.DoesNotExist:
                continue  # Skip invalid products

            selected_color = None
            if color_id:
                selected_color = Color.objects.filter(id=color_id, product=product).first()

            selected_variant = None
            if variant_id:
                selected_variant = Variant.objects.filter(id=variant_id, product=product).first()

            computed_price = int(product.price + (selected_variant.additional_price if selected_variant else 0))
            price = int(item_data.get("price", computed_price)) if is_auction_price else computed_price

            # Try to get an existing cart item for this product and user
            cart_item, created = Cart.objects.get_or_create(
                user=request.user,
                product=product,
                color=selected_color,
                variant=selected_variant,
                defaults={"quantity": quantity,"price":price}
            )
            if not created:
                # If the item exists, update its quantity by adding the new quantity
                cart_item.quantity += quantity
                cart_item.price = price
                cart_item.save()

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
    """Get a specific order by ID"""
    permission_classes = [AllowAny]

    def get(self, request, order_id):
        try:
            order = Order.objects.get(id=order_id)
            serializer = OrderSerializer(order)
            return Response(serializer.data)
        except Order.DoesNotExist:
            return Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
    
    def patch(self, request, order_id):
        """Update order status"""
        try:
            order = Order.objects.get(id=order_id)
            data = request.data
            
            # Update status if provided
            if 'status' in data:
                order.status = data['status']
            
            order.save()
            serializer = OrderSerializer(order)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Order.DoesNotExist:
            return Response({'detail': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

