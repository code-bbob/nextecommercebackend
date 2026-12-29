"""Product packs: one JSON file holding chosen products, for adding them to another database.

``export_products`` writes a pack and ``append_products`` adds it. Unlike ``import_catalog``, which restores
whole tables by id, a pack carries no numeric ids: brands, categories and series are found by name (and created
when missing), and a product the database already has is left exactly as it is. Photos travel as file names only,
because every database shares the same storage bucket.
"""
from django.core.management.color import no_style
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction

from . import importstate
from .models import Brand, Category, Color, Product, ProductAttribute, ProductImage, Series, SubCategory, Variant

VERSION = 1
Encoder = DjangoJSONEncoder
ADDED_TO = (Brand, Category, SubCategory, Series, Color, Variant, ProductImage, ProductAttribute)


class PackError(ValueError):
    pass


def plain_fields():
    """Product's own columns (no foreign keys), so a column added later is carried too."""
    return [f for f in Product._meta.concrete_fields if not f.is_relation]


def _name(obj):
    return obj.name if obj else None


def dump(products):
    return {'version': VERSION, 'products': [{
        'fields': {f.name: getattr(p, f.name) for f in plain_fields()},
        'category': _name(p.category),
        'sub_category': _name(p.sub_category),
        'brand': _name(p.brand),
        'series': _name(p.series),
        'series_category': _name(p.series.category) if p.series else None,
        'colors': [{'name': c.name, 'hex': c.hex} for c in p.colors.order_by('id')],
        'variants': [{'name': v.name, 'additional_price': v.additional_price} for v in p.variants.order_by('id')],
        'specs': [{'attribute': a.attribute, 'value': a.value} for a in p.attributes.order_by('id')],
        # A colour is given by its place in "colors", as names may repeat
        'images': _images(p),
    } for p in products]}


def _images(p):
    place = {pk: i for i, pk in enumerate(p.colors.order_by('id').values_list('pk', flat=True))}
    return [{'image': i.image.name, 'position': i.position, 'color': place.get(i.color_id)} for i in p.images.all()]


def _find_or_create(model, name, created, **scope):
    if not name:
        return None
    obj = model.objects.filter(name__iexact=name, **scope).order_by('id').first()
    if not obj:
        obj = model.objects.create(name=name, **scope)
        created.append(f'{model._meta.verbose_name} "{name}"')
    return obj


def _fix_sequences():
    """Rows loaded with explicit ids can leave Postgres handing out an id that is already taken."""
    with connection.cursor() as cursor:
        for sql in connection.ops.sequence_reset_sql(no_style(), ADDED_TO):
            cursor.execute(sql)


def append(pack, update_photos=False):
    """Add the pack's new products, all or nothing. Returns (added ids, already there ids, created parents).

    With ``update_photos``, products already there get the pack's photos in place of their own; nothing else changes.
    """
    if not isinstance(pack, dict) or pack.get('version') != VERSION or not isinstance(pack.get('products'), list):
        raise PackError('Not a product pack made by export_products')
    known = {f.name for f in plain_fields()}
    added, skipped, created = [], [], []
    importstate.import_started()  # the pack has the specs already: don't add the category's blank ones as well
    try:
        with transaction.atomic():
            _fix_sequences()
            for item in pack['products']:
                fields = item['fields']
                pid = fields.get('product_id')
                if not pid:
                    raise PackError('A product in the pack has no product_id')
                unknown = set(fields) - known
                if unknown:
                    raise PackError(f'{pid} has fields this database lacks ({", ".join(sorted(unknown))}): update the backend first')
                existing = Product.objects.filter(pk=pid).first()
                if existing:
                    if update_photos and item['images']:
                        _replace_photos(existing, item)
                    skipped.append(pid)
                    continue
                _add(item, created)
                added.append(pid)
    finally:
        importstate.import_finished()
    return added, skipped, created


def _add(item, created):
    category = _find_or_create(Category, item['category'], created)
    brand = _find_or_create(Brand, item['brand'], created)
    if brand and category:
        brand.category.add(category)
    sub = _find_or_create(SubCategory, item['sub_category'], created, category=category) if category else None
    series = None
    if item['series'] and brand:
        series = _find_or_create(Series, item['series'], created, brand=brand,
                                 category=_find_or_create(Category, item['series_category'], created))
    product = Product(**item['fields'], category=category, sub_category=sub, brand=brand, series=series)
    product.save(force_insert=True)
    colors = [Color.objects.create(product=product, **c) for c in item['colors']]
    for v in item['variants']:
        Variant.objects.create(product=product, **v)
    for s in item['specs']:
        ProductAttribute.objects.create(product=product, **s)
    _add_photos(product, item, colors)


def _add_photos(product, item, colors):
    """``colors`` matches the pack's "colors" by place."""
    for i in item['images']:
        ProductImage.objects.create(product=product, image=i['image'], position=i['position'],
                                    color=None if i['color'] is None else colors[i['color']])


def _replace_photos(product, item):
    product.images.all().delete()
    _add_photos(product, item, [product.colors.filter(name__iexact=c['name']).first() for c in item['colors']])
