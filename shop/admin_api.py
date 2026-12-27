"""Staff products API: the catalogue grid, the product editor, photos, and bulk price changes.

Every view needs a staff login. Product URLs (product_id) never change after creation, so renaming a
product keeps its address, and its search ranking.
"""
from django.db import transaction
from django.db.models import Count, Q
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from cart.admin_api import IsStaff
from .models import Brand, Category, Color, PredefinedAttribute, Product, ProductAttribute, ProductImage, Series, SubCategory, Variant

PAGE_SIZE = 50
FLAGS = ('in_stock', 'deal', 'featured', 'best_seller', 'trending', 'hidden')
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class Invalid(ValueError):
    pass


def image_url(request, img):
    if not img or not img.image:
        return None
    url = img.image.url
    return request.build_absolute_uri(url) if url.startswith('/') else url


def _int(value, field, minimum=0, allow_none=False):
    if value in (None, ''):
        if allow_none:
            return None
        raise Invalid(f'{field} is required')
    try:
        n = int(round(float(str(value).replace(',', ''))))
    except (TypeError, ValueError):
        raise Invalid(f'{field} must be a number')
    if n < minimum:
        raise Invalid(f'{field} can\'t be below {minimum}')
    return n


def row(request, p):
    first = p.images.all()[0] if p.images.all() else None
    return {
        'product_id': p.product_id,
        'name': p.name,
        'image': image_url(request, first),
        'category': p.category.name if p.category else None,
        'brand': p.brand.name if p.brand else None,
        'price': p.price,
        'old_price': int(p.old_price) if p.old_price else None,
        **{f: getattr(p, f) for f in FLAGS},
        'image_count': p.image_total,
        'spec_count': p.spec_total,
        'has_description': bool((p.description or '').strip()),
    }


def detail(request, p):
    return {
        'product_id': p.product_id,
        'url': f'/product/{p.product_id}',
        'name': p.name,
        'category': p.category_id,
        'sub_category': p.sub_category_id,
        'brand': p.brand_id,
        'brand_name': p.brand.name if p.brand else '',
        'series': p.series_id,
        'series_name': p.series.name if p.series else '',
        'price': p.price,
        'old_price': int(p.old_price) if p.old_price else None,
        **{f: getattr(p, f) for f in FLAGS},
        'description': p.description or '',
        'meta_description': p.meta_description or '',
        'images': [{'id': i.id, 'url': image_url(request, i), 'color': i.color_id} for i in p.images.all()],
        'colors': [{'id': c.id, 'name': c.name, 'hex': c.hex or ''} for c in p.colors.order_by('id')],
        'variants': [{'id': v.id, 'name': v.name, 'additional_price': int(v.additional_price or 0)} for v in p.variants.order_by('id')],
        'specs': [{'attribute': a.attribute or '', 'value': a.value or ''} for a in p.attributes.order_by('id')],
        'order_count': p.order_items.values('order').distinct().count(),
    }


def _lookup(model, pk, field):
    if pk in (None, ''):
        return None
    obj = model.objects.filter(pk=pk).first()
    if not obj:
        raise Invalid(f'Unknown {field}')
    return obj


@transaction.atomic
def apply(product, data, creating=False):
    """Write the editor's fields onto a product. Lists (specs, colours, variants) are replaced when present."""
    if 'name' in data or creating:
        name = (data.get('name') or '').strip()
        if not name:
            raise Invalid('Name is required')
        product.name = name[:300]
    if 'price' in data or creating:
        product.price = _int(data.get('price'), 'Price')
    if 'old_price' in data:
        old = _int(data.get('old_price'), 'Was price', allow_none=True)
        product.old_price = old if old and old > product.price else None
    for f in FLAGS:
        if f in data:
            setattr(product, f, bool(data[f]))
    for f in ('description', 'meta_description'):
        if f in data:
            setattr(product, f, data.get(f) or '')

    # Organisation: new brands and series can be typed straight in
    if 'category' in data or creating:
        product.category = _lookup(Category, data.get('category'), 'category')
        if not product.category:
            raise Invalid('Category is required')
    if 'sub_category' in data:
        sub = _lookup(SubCategory, data.get('sub_category'), 'subcategory')
        product.sub_category = sub if sub and sub.category_id == product.category_id else None
    if (data.get('brand_name') or '').strip():
        brand = Brand.objects.filter(name__iexact=data['brand_name'].strip()).first() or Brand.objects.create(name=data['brand_name'].strip()[:50])
        product.brand = brand
    elif 'brand' in data or creating:
        product.brand = _lookup(Brand, data.get('brand'), 'brand')
        if not product.brand:
            raise Invalid('Brand is required')
    if product.brand and product.category:
        product.brand.category.add(product.category)
    if (data.get('series_name') or '').strip():
        product.series, _ = Series.objects.get_or_create(
            name__iexact=data['series_name'].strip(), brand=product.brand, category=product.category,
            defaults={'name': data['series_name'].strip()[:50]},
        )
    elif 'series' in data:
        series = _lookup(Series, data.get('series'), 'series')
        product.series = series if series and series.brand_id == product.brand_id else None

    product.save()

    if 'specs' in data:
        rows = [
            ProductAttribute(product=product, attribute=str(s.get('attribute') or '').strip()[:50], value=str(s.get('value') or '').strip())
            for s in data['specs'] or []
            if str(s.get('attribute') or '').strip() and str(s.get('value') or '').strip()
        ]
        product.attributes.all().delete()
        ProductAttribute.objects.bulk_create(rows)

    if 'colors' in data:
        keep = []
        for c in data['colors'] or []:
            name = (c.get('name') or '').strip()
            if not name:
                continue
            hex_ = (c.get('hex') or '').strip()[:7] or None
            color = product.colors.filter(pk=c.get('id')).first() if c.get('id') else None
            if color:
                color.name, color.hex = name[:50], hex_
                color.save()
            else:
                color = Color.objects.create(product=product, name=name[:50], hex=hex_)
            keep.append(color.pk)
        gone = product.colors.exclude(pk__in=keep)
        ProductImage.objects.filter(color__in=gone).update(color=None)  # keep the photos, just untag them
        gone.delete()

    if 'variants' in data:
        keep = []
        for v in data['variants'] or []:
            name = (v.get('name') or '').strip()
            if not name:
                continue
            extra = _int(v.get('additional_price') or 0, 'Variant price difference', minimum=-10**9)
            variant = product.variants.filter(pk=v.get('id')).first() if v.get('id') else None
            if variant:
                variant.name, variant.additional_price = name[:100], extra
                variant.save()
            else:
                variant = Variant.objects.create(product=product, name=name[:100], additional_price=extra)
            keep.append(variant.pk)
        product.variants.exclude(pk__in=keep).delete()  # orders keep their line; the variant link is cleared

    return product


def annotated(qs):
    return qs.select_related('category', 'brand').prefetch_related('images').annotate(
        image_total=Count('images', distinct=True), spec_total=Count('attributes', distinct=True)
    )


class ProductListView(APIView):
    """GET: the catalogue, filtered. POST: create a product (JSON), returns the editor's view of it."""
    permission_classes = [IsStaff]

    def get(self, request):
        qs = Product.objects.all()
        q = (request.GET.get('q') or '').strip()
        if q:
            for word in q.split():
                qs = qs.filter(Q(name__icontains=word) | Q(product_id__icontains=word) | Q(brand__name__icontains=word))
        if request.GET.get('category'):
            qs = qs.filter(category_id=request.GET['category'])
        if request.GET.get('brand'):
            qs = qs.filter(brand_id=request.GET['brand'])
        stock = request.GET.get('stock')
        if stock in ('in', 'out'):
            qs = qs.filter(in_stock=stock == 'in')
        qs = annotated(qs)
        if request.GET.get('incomplete') == '1':
            qs = qs.filter(Q(image_total=0) | Q(spec_total=0) | Q(description='') | Q(description__isnull=True))
        sort = {'name': 'name', 'price': 'price', '-price': '-price', 'newest': '-published_date'}.get(request.GET.get('sort'), 'name')
        qs = qs.order_by(sort, 'name')

        total = qs.count()
        try:
            page = max(1, int(request.GET.get('page', 1)))
        except ValueError:
            page = 1
        rows = [row(request, p) for p in qs[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]]
        return Response({'results': rows, 'count': total, 'page': page, 'pages': max(1, -(-total // PAGE_SIZE))})

    def post(self, request):
        try:
            product = apply(Product(), request.data, creating=True)
        except Invalid as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(detail(request, product), status=status.HTTP_201_CREATED)


class ProductDetailView(APIView):
    permission_classes = [IsStaff]

    def get_object(self, pk):
        return Product.objects.prefetch_related('images', 'colors', 'variants', 'attributes').filter(pk=pk).first()

    def get(self, request, pk):
        p = self.get_object(pk)
        return Response(detail(request, p)) if p else Response(status=status.HTTP_404_NOT_FOUND)

    def patch(self, request, pk):
        p = self.get_object(pk)
        if not p:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            apply(p, request.data)
        except Invalid as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(detail(request, self.get_object(pk)))

    def delete(self, request, pk):
        p = self.get_object(pk)
        if not p:
            return Response(status=status.HTTP_404_NOT_FOUND)
        orders = p.order_items.values('order').distinct().count()
        if orders:
            # Deleting would also delete it from those orders' history
            return Response(
                {'detail': f'This product is in {orders} order(s), so it can\'t be deleted. Mark it out of stock instead.'},
                status=status.HTTP_409_CONFLICT,
            )
        p.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProductDuplicateView(APIView):
    """A copy to start the next model from: same organisation, specs, colours, variants and photos, new URL."""
    permission_classes = [IsStaff]

    @transaction.atomic
    def post(self, request, pk):
        src = Product.objects.filter(pk=pk).first()
        if not src:
            return Response(status=status.HTTP_404_NOT_FOUND)
        # The web address comes from the name and never changes, so the copy gets its real name now
        name = (request.data.get('name') or '').strip()[:300] or f'{src.name} (copy)'
        copy = Product.objects.create(
            name=name, category=src.category, sub_category=src.sub_category, brand=src.brand,
            series=src.series, price=src.price, old_price=src.old_price, description=src.description,
            meta_description=src.meta_description, in_stock=False,
        )
        ProductAttribute.objects.bulk_create(
            [ProductAttribute(product=copy, attribute=a.attribute, value=a.value) for a in src.attributes.order_by('id')]
        )
        colors = {c.pk: Color.objects.create(product=copy, name=c.name, hex=c.hex) for c in src.colors.order_by('id')}
        for v in src.variants.order_by('id'):
            Variant.objects.create(product=copy, name=v.name, additional_price=v.additional_price)
        for img in src.images.all():  # same files, new rows
            ProductImage.objects.create(product=copy, image=img.image.name, color=colors.get(img.color_id), position=img.position)
        return Response(detail(request, copy), status=status.HTTP_201_CREATED)


class ProductImagesView(APIView):
    """POST (multipart): add photos (field "images", one or many; optional "color"). PUT: set order and colour tags."""
    permission_classes = [IsStaff]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk):
        p = Product.objects.filter(pk=pk).first()
        if not p:
            return Response(status=status.HTTP_404_NOT_FOUND)
        files = request.FILES.getlist('images')
        if not files:
            return Response({'detail': 'No photos received'}, status=status.HTTP_400_BAD_REQUEST)
        for f in files:
            if not (f.content_type or '').startswith('image/'):
                return Response({'detail': f'{f.name} isn\'t an image'}, status=status.HTTP_400_BAD_REQUEST)
            if f.size > MAX_IMAGE_BYTES:
                return Response({'detail': f'{f.name} is over 8 MB'}, status=status.HTTP_400_BAD_REQUEST)
        color = p.colors.filter(pk=request.data.get('color')).first() if request.data.get('color') else None
        start = (p.images.order_by('-position').values_list('position', flat=True).first() or 0) + 1
        for i, f in enumerate(files):
            ProductImage.objects.create(product=p, image=f, color=color, position=start + i)
        return Response(detail(request, p), status=status.HTTP_201_CREATED)

    @transaction.atomic
    def put(self, request, pk):
        p = Product.objects.filter(pk=pk).first()
        if not p:
            return Response(status=status.HTTP_404_NOT_FOUND)
        colors = set(p.colors.values_list('pk', flat=True))
        for i, item in enumerate(request.data.get('images') or []):
            color = item.get('color')
            p.images.filter(pk=item.get('id')).update(position=i, color_id=color if color in colors else None)
        return Response(detail(request, p))


class ProductImageDeleteView(APIView):
    permission_classes = [IsStaff]

    def delete(self, request, pk, image_id):
        deleted, _ = ProductImage.objects.filter(product_id=pk, pk=image_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT if deleted else status.HTTP_404_NOT_FOUND)


class ProductBulkView(APIView):
    """The grid's Save: {"updates": [{"product_id", "price"?, "old_price"?, "in_stock"?, ...}]}, all or nothing."""
    permission_classes = [IsStaff]

    @transaction.atomic
    def post(self, request):
        updates = request.data.get('updates') or []
        products = {p.pk: p for p in Product.objects.filter(pk__in=[u.get('product_id') for u in updates])}
        changed = 0
        try:
            for u in updates:
                p = products.get(u.get('product_id'))
                if not p:
                    raise Invalid(f'Unknown product {u.get("product_id")}')
                fields = {k: u[k] for k in ('price', 'old_price', *FLAGS) if k in u}
                apply(p, fields)
                changed += 1
        except Invalid as e:
            transaction.set_rollback(True)
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'updated': changed})


class ProductOptionsView(APIView):
    """Everything the editor's pickers need, with each category's spec template."""
    permission_classes = [IsStaff]

    def get(self, request):
        templates = {}
        for a in PredefinedAttribute.objects.order_by('id'):
            templates.setdefault(a.category_id, []).append(a.key)
        # Categories without a template borrow the most common spec names already used in them
        common = {}
        for cat_id, attr, n in (
            ProductAttribute.objects.values_list('product__category_id', 'attribute')
            .annotate(n=Count('id')).order_by('-n')
        ):
            if attr:
                common.setdefault(cat_id, []).append(attr)
        subs = {}
        for s in SubCategory.objects.order_by('name'):
            subs.setdefault(s.category_id, []).append({'id': s.id, 'name': s.name})
        return Response({
            'categories': [
                {'id': c.id, 'name': c.name, 'specs': templates.get(c.id) or common.get(c.id, [])[:20], 'subcategories': subs.get(c.id, [])}
                for c in Category.objects.order_by('name')
            ],
            'brands': [
                {'id': b.id, 'name': b.name, 'categories': [c.id for c in b.category.all()]}
                for b in Brand.objects.prefetch_related('category').order_by('name')
            ],
            'series': [
                {'id': s.id, 'name': s.name, 'brand': s.brand_id, 'category': s.category_id}
                for s in Series.objects.order_by('name')
            ],
        })
