"""What things cost, decided on the server. The browser's prices are only claims, checked against these.

Auction: from `auction_start_time` the price falls by AUCTION_DECAY_PER_HOUR an hour from the product's price, never
below `base_price` (the same rule the auction page shows). One unit per product per order can have the auction price.
Because the price only ever falls, a price the customer locked in earlier is never below the current one, so a
claimed auction price is accepted when it lies between the current auction price and the full price.
"""
import math

from django.utils import timezone

from shop.models import Color, Product, Variant

AUCTION_DECAY_PER_HOUR = 50
MAX_QUANTITY = 50


class PricingError(ValueError):
    """A line the server won't price: unknown product, bad quantity, out of stock."""


def full_price(product, variant=None):
    return int(product.price + (variant.additional_price if variant else 0))


def auction_price(product, now=None):
    """The lowest price the auction allows right now, or None when the product isn't in an auction that has begun."""
    if not product.auction or not product.auction_start_time:
        return None
    now = now or timezone.now()
    hours = (now - product.auction_start_time).total_seconds() / 3600
    if hours < 0:
        return None
    price = product.price - math.floor(hours * AUCTION_DECAY_PER_HOUR)
    if product.base_price and price < product.base_price:
        price = product.base_price
    return int(math.floor(price))


def price_line(product, variant=None, claimed=None, now=None):
    """(unit price, is_auction) for one unit. A claimed price below full is honoured only within the auction's range."""
    full = full_price(product, variant)
    floor = auction_price(product, now)
    if floor is not None and claimed is not None:
        try:
            claimed = int(float(claimed))
        except (TypeError, ValueError):
            claimed = None
        extra = int(variant.additional_price) if variant else 0
        if claimed is not None and floor + extra <= claimed < full:
            return claimed, True
    return full, False


def _quantity(value):
    try:
        q = int(value if value is not None else 1)
    except (TypeError, ValueError):
        raise PricingError('Invalid quantity')
    if not 1 <= q <= MAX_QUANTITY:
        raise PricingError(f'Quantity must be between 1 and {MAX_QUANTITY}')
    return q


def price_items(items, now=None):
    """Price checkout lines. Returns a list of dicts ready to become OrderItems:
    {product, color, variant, quantity, price, is_auction}. Raises PricingError for a line that can't be sold."""
    lines = []
    auction_used = set()
    for item in items:
        product = Product.objects.filter(product_id=item.get('product_id')).first()
        if not product:
            raise PricingError(f'Product {item.get("product_id")} not found')
        if not product.in_stock:
            raise PricingError(f'{product.name} is out of stock')
        color_id = item.get('selected_color_id') or item.get('color')
        variant_id = item.get('selected_variant_id') or item.get('variant_id')
        color = Color.objects.filter(id=color_id, product=product).first() if color_id else None
        variant = Variant.objects.filter(id=variant_id, product=product).first() if variant_id else None
        quantity = _quantity(item.get('quantity'))

        unit, is_auction = price_line(product, variant, item.get('price'), now)
        if is_auction and product.pk in auction_used:
            unit, is_auction = full_price(product, variant), False
        base = {'product': product, 'color': color, 'variant': variant}
        if is_auction:
            auction_used.add(product.pk)
            lines.append({**base, 'quantity': 1, 'price': unit, 'is_auction': True})
            if quantity > 1:  # only one unit gets the auction price
                lines.append({**base, 'quantity': quantity - 1, 'price': full_price(product, variant), 'is_auction': False})
        else:
            lines.append({**base, 'quantity': quantity, 'price': unit, 'is_auction': False})
    return lines


def coupon_discount(coupon, subtotal, shipping):
    """The discount a coupon gives: its fixed amount, or its percentage of subtotal plus delivery (as the checkout shows)."""
    if not coupon:
        return 0
    if coupon.amount:
        discount = coupon.amount
    elif coupon.percentage:
        discount = (subtotal + shipping) * coupon.percentage / 100
    else:
        discount = 0
    return max(0, min(discount, subtotal + shipping))
