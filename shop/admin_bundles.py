"""Staff bundles API, for the admin's Bundles screens.

GET    shop/api/admin/bundles/        every bundle, live or not
POST   shop/api/admin/bundles/        create one
GET    shop/api/admin/bundles/<id>/   one, for the editor
PATCH  shop/api/admin/bundles/<id>/   change it (send only what changes; "items" replaces the whole list)
DELETE shop/api/admin/bundles/<id>/   delete it (orders already placed keep their saving)

Body: {name, slug, tagline, description, price, active, position, items: [{product_id, quantity, why}]}
"""
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils.text import slugify
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from cart.admin_api import IsStaff
from .admin_api import Invalid, _int, image_url
from .models import Bundle, BundleItem, Product, ProductImage

MAX_ITEMS = 12


def _qs():
    items = BundleItem.objects.select_related('product').prefetch_related(
        Prefetch('product__images', queryset=ProductImage.objects.order_by('position', 'id'))
    )
    return Bundle.objects.prefetch_related(Prefetch('items', queryset=items))


def detail(request, b):
    items = b.lines()
    return {
        'id': b.id,
        'slug': b.slug,
        'name': b.name,
        'tagline': b.tagline,
        'description': b.description,
        'price': b.price,
        'list_price': b.list_price,
        'saving': b.saving,
        'saving_percent': round(b.saving * 100 / b.list_price) if b.list_price else 0,
        'active': b.active,
        'available': b.available,
        'position': b.position,
        'items': [
            {
                'product_id': i.product.product_id,
                'name': i.product.name,
                'price': i.product.price,
                'in_stock': i.product.in_stock,
                'image': image_url(request, (list(i.product.images.all()) or [None])[0]),
                'quantity': i.quantity,
                'why': i.why,
            }
            for i in items
        ],
    }


def _text(data, key, limit, required=False, label=None):
    value = str(data.get(key) or '').strip()
    if required and not value:
        raise Invalid(f'{label or key.capitalize()} is required')
    if len(value) > limit:
        raise Invalid(f'{label or key.capitalize()} must be {limit} characters or fewer')
    return value


def _apply(bundle, data, creating):
    """Validate and write the fields present in `data` (all of them when creating)."""
    if creating or 'name' in data:
        bundle.name = _text(data, 'name', 120, required=True)
    if creating or 'slug' in data:
        slug = (slugify(data.get('slug') or '') or slugify(bundle.name))[:50].strip('-')
        if not slug:
            raise Invalid('The web address needs at least one letter or number')
        if Bundle.objects.filter(slug=slug).exclude(pk=bundle.pk).exists():
            raise Invalid(f'Another bundle already uses the address /bundles/{slug}')
        bundle.slug = slug
    if creating or 'tagline' in data:
        bundle.tagline = _text(data, 'tagline', 200)
    if creating or 'description' in data:
        bundle.description = str(data.get('description') or '').strip()
    if creating or 'price' in data:
        bundle.price = _int(data.get('price'), 'Bundle price', minimum=1)
    if 'active' in data:
        bundle.active = bool(data['active'])
    if 'position' in data:
        bundle.position = _int(data.get('position'), 'Position', minimum=0)

    rows = None
    if creating or 'items' in data:
        raw = data.get('items')
        if not isinstance(raw, list) or not raw:
            raise Invalid('Add at least one product')
        if len(raw) > MAX_ITEMS:
            raise Invalid(f'A bundle can hold up to {MAX_ITEMS} products')
        ids = [str((r or {}).get('product_id') or '') for r in raw]
        if len(set(ids)) != len(ids):
            raise Invalid('Each product can only be in the bundle once; raise its quantity instead')
        products = Product.objects.in_bulk(ids)
        rows = []
        for r, pid in zip(raw, ids):
            product = products.get(pid)
            if not product:
                raise Invalid(f'Product {pid or "(blank)"} doesn\'t exist')
            rows.append((product, _int(r.get('quantity', 1), f'Quantity of {product.name}', minimum=1),
                         str(r.get('why') or '').strip()[:160]))
        if sum(q for _, q, _ in rows) < 2:
            raise Invalid('A bundle needs at least two items; add another product or raise the quantity')

    # The bundle must cost less than its items do separately
    list_price = (sum(p.price * q for p, q, _ in rows) if rows is not None
                  else sum(i.product.price * i.quantity for i in bundle.items.select_related('product')) if bundle.pk else 0)
    if list_price and bundle.price >= list_price:
        raise Invalid(f'The bundle price must be below Rs {list_price:,}, what the items cost separately')
    return rows


def _save(bundle, data, creating):
    with transaction.atomic():
        rows = _apply(bundle, data, creating)
        bundle.save()
        if rows is not None:
            bundle.items.all().delete()
            BundleItem.objects.bulk_create(
                BundleItem(bundle=bundle, product=p, quantity=q, why=why, position=n) for n, (p, q, why) in enumerate(rows)
            )


class BundleListView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        return Response({'results': [detail(request, b) for b in _qs().order_by('position', '-created_at')]})

    def post(self, request):
        b = Bundle()
        try:
            if 'position' not in request.data:
                last = Bundle.objects.order_by('-position').values_list('position', flat=True).first()
                b.position = (last or 0) + 1
            _save(b, request.data, creating=True)
        except Invalid as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except IntegrityError:
            return Response({'detail': 'Another bundle already uses that address'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(detail(request, _qs().get(pk=b.pk)), status=status.HTTP_201_CREATED)


class BundleDetailView(APIView):
    permission_classes = [IsStaff]

    def get(self, request, pk):
        b = _qs().filter(pk=pk).first()
        if not b:
            return Response({'detail': 'Bundle not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(detail(request, b))

    def patch(self, request, pk):
        b = Bundle.objects.filter(pk=pk).first()
        if not b:
            return Response({'detail': 'Bundle not found'}, status=status.HTTP_404_NOT_FOUND)
        try:
            _save(b, request.data, creating=False)
        except Invalid as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except IntegrityError:
            return Response({'detail': 'Another bundle already uses that address'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(detail(request, _qs().get(pk=b.pk)))

    def delete(self, request, pk):
        deleted, _ = Bundle.objects.filter(pk=pk).delete()
        if not deleted:
            return Response({'detail': 'Bundle not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)
