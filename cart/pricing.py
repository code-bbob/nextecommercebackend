"""What things cost, decided on the server. The browser's prices are only claims, checked against these.

Auction: a line asking for the auction price (`isAuctionPrice`) gets the product's live Auction's `charge_price`
at that moment, plus the variant's extra; the price the browser sends for it is ignored. One unit per product per
order can have it. Because the price only ever falls, it is never above what the customer was shown. At checkout
the auction row is locked, so only the first order placed gets it; the order then marks it sold.
"""

from django.db.models import Q
from django.utils import timezone

from shop.models import Auction, Color, Product, Variant

MAX_QUANTITY = 50


class PricingError(ValueError):
    """A line the server won't price: unknown product, bad quantity, out of stock."""


def full_price(product, variant=None):
    return int(product.price + (variant.additional_price if variant else 0))


def live_auction(product, now=None, lock=False):
    """The product's auction that is live at `now`, or None. With lock, its row stays locked until the transaction ends."""
    now = now or timezone.now()
    qs = (Auction.objects.filter(product=product, status=Auction.ACTIVE, starts_at__lte=now)
          .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now)).order_by('starts_at'))
    if lock:
        qs = qs.select_for_update()
    return qs.first()


def price_line(product, variant=None, auction=False, now=None, lock=False):
    """(unit price, Auction or None) for one unit. Asking for the auction gets its price only while it is live."""
    full = full_price(product, variant)
    if auction:
        live = live_auction(product, now, lock)
        if live:
            unit = live.charge_price(now) + (int(variant.additional_price) if variant else 0)
            if unit < full:
                return unit, live
    return full, None


def _quantity(value):
    try:
        q = int(value if value is not None else 1)
    except (TypeError, ValueError):
        raise PricingError('Invalid quantity')
    if not 1 <= q <= MAX_QUANTITY:
        raise PricingError(f'Quantity must be between 1 and {MAX_QUANTITY}')
    return q


def price_items(items, now=None, lock=False):
    """Price checkout lines. Returns a list of dicts ready to become OrderItems:
    {product, color, variant, quantity, price, is_auction, auction}. Raises PricingError for a line that can't be sold.
    With lock (inside a transaction), the auctions priced stay locked so no other order can take them meanwhile."""
    lines = []
    auction_used = set()
    for item in items:
        product = Product.objects.filter(product_id=item.get('product_id')).first()
        if not product:
            raise PricingError(f'Product {item.get("product_id")} not found')
        if product.hidden:
            raise PricingError(f'{product.name} is no longer available')
        if not product.in_stock:
            raise PricingError(f'{product.name} is out of stock')
        color_id = item.get('selected_color_id') or item.get('color')
        variant_id = item.get('selected_variant_id') or item.get('variant_id')
        color = Color.objects.filter(id=color_id, product=product).first() if color_id else None
        variant = Variant.objects.filter(id=variant_id, product=product).first() if variant_id else None
        quantity = _quantity(item.get('quantity'))

        wants_auction = item.get('isAuctionPrice') is True and product.pk not in auction_used
        unit, auction = price_line(product, variant, wants_auction, now, lock)
        base = {'product': product, 'color': color, 'variant': variant}
        if auction:
            auction_used.add(product.pk)
            lines.append({**base, 'quantity': 1, 'price': unit, 'is_auction': True, 'auction': auction})
            if quantity > 1:  # only one unit gets the auction price
                lines.append({**base, 'quantity': quantity - 1, 'price': full_price(product, variant),
                              'is_auction': False, 'auction': None})
        else:
            lines.append({**base, 'quantity': quantity, 'price': unit, 'is_auction': False, 'auction': None})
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


def bundle_savings(counts):
    """Bundle discounts for a cart. `counts` maps product pk -> units bought at full price (auction units don't count).
    Each complete set of an active bundle earns its saving: what the set costs at base prices minus the bundle price,
    so a pricier variant still pays its own difference. Bundles that save most are matched first, and a unit counts
    towards one set only. Returns (total discount, [{bundle, sets, saving}])."""
    from shop.models import Bundle  # here, not at the top: shop imports nothing from cart, keep it that way

    left = {pk: q for pk, q in counts.items() if q > 0}
    if not left:
        return 0, []
    bundles = (Bundle.objects.filter(active=True, items__product__in=list(left)).distinct()
               .prefetch_related('items__product'))
    offers = []
    for b in bundles:
        items = b.lines()
        if items and all(i.product.in_stock for i in items) and b.saving > 0:
            offers.append((b.saving, b, items))
    offers.sort(key=lambda o: (-o[0], o[1].pk))

    total, applied = 0, []
    for saving, b, items in offers:
        sets = min(left.get(i.product_id, 0) // i.quantity for i in items)
        if sets <= 0:
            continue
        for i in items:
            left[i.product_id] -= sets * i.quantity
        total += sets * saving
        applied.append({'bundle': b, 'sets': sets, 'saving': sets * saving})
    return total, applied


def counts_from_lines(lines):
    """Units per product from priced checkout lines, leaving out auction-priced units."""
    counts = {}
    for l in lines:
        if not l['is_auction']:
            counts[l['product'].pk] = counts.get(l['product'].pk, 0) + l['quantity']
    return counts
