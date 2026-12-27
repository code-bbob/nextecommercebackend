"""Bundles: products sold together for less.

GET  shop/api/bundles/          the live bundles, cheapest saving last
GET  shop/api/bundles/<slug>/   one bundle with its items
POST shop/api/bundles/quote/    {"items": [cart lines]} -> the bundle saving checkout will give for that cart

Prices and savings are always worked out here from the products' current prices (see cart.pricing.bundle_savings),
so what the page promises is what checkout takes off.
"""
from django.db.models import Prefetch
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import status

from cart.pricing import bundle_savings
from .models import Bundle, BundleItem, Product, ProductImage


def _items_qs():
    return BundleItem.objects.select_related('product', 'product__category').prefetch_related(
        Prefetch('product__images', queryset=ProductImage.objects.select_related('color').order_by('position', 'id')),
        'product__colors',
    )


def bundles_qs():
    return Bundle.objects.filter(active=True).prefetch_related(Prefetch('items', queryset=_items_qs()))


def _product(p):
    images = list(p.images.all())
    # The colours a shopper can pick, each with its own photo, the way the product page offers them
    colors, seen = [], set()
    for im in images:
        if im.color_id and im.color_id not in seen:
            seen.add(im.color_id)
            colors.append({'id': im.color_id, 'name': im.color.name, 'image': im.image.url})
    return {
        'product_id': p.product_id,
        'name': p.name,
        'category': p.category.name if p.category else None,
        'price': p.price,
        'in_stock': p.in_stock,
        'image': images[0].image.url if images else None,
        'colors': colors,
    }


def serialize(b, full=False):
    items = b.lines()
    data = {
        'slug': b.slug,
        'name': b.name,
        'tagline': b.tagline,
        'price': b.price,
        'list_price': b.list_price,
        'saving': b.saving,
        'saving_percent': round(b.saving * 100 / b.list_price) if b.list_price else 0,
        'available': b.available,
        'items': [
            {'quantity': i.quantity, 'why': i.why, 'product': _product(i.product)}
            for i in items
        ],
    }
    if full:
        data['description'] = [p.strip() for p in b.description.split('\n\n') if p.strip()]
    return data


class BundleListView(APIView):
    def get(self, request):
        return Response([serialize(b) for b in bundles_qs()])


class BundleDetailView(APIView):
    def get(self, request, slug):
        b = bundles_qs().filter(slug=slug).first()
        if not b:
            return Response({'detail': 'Bundle not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize(b, full=True))


class BundleQuoteView(APIView):
    """The cart preview's bundle saving. Lenient where checkout is strict: unknown or sold-out lines are skipped,
    since checkout itself will refuse them with a clear message."""
    authentication_classes = []

    def post(self, request):
        items = request.data.get('items') if isinstance(request.data, dict) else None
        if not isinstance(items, list):
            return Response({'detail': 'items must be a list'}, status=status.HTTP_400_BAD_REQUEST)
        wanted = {}
        for it in items[:200]:
            if not isinstance(it, dict) or it.get('isAuctionPrice'):
                continue
            try:
                q = int(it.get('quantity') or 1)
            except (TypeError, ValueError):
                continue
            pid = str(it.get('product_id') or '')
            if pid and 0 < q <= 50:
                wanted[pid] = wanted.get(pid, 0) + q
        in_stock = set(Product.objects.visible().filter(pk__in=list(wanted), in_stock=True).values_list('pk', flat=True))
        total, applied = bundle_savings({pk: q for pk, q in wanted.items() if pk in in_stock})
        return Response({
            'saving': total,
            'bundles': [{'slug': a['bundle'].slug, 'name': a['bundle'].name, 'sets': a['sets'], 'saving': a['saving']}
                        for a in applied],
        })
