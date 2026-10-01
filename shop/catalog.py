"""The catalog, in dependency order.

Import order matters: every resource may only reference rows that already exist,
so the catalog is declared parents-first.  ``flush_catalog`` walks the same list
in reverse.  Keeping the order in one place is what makes
``export_catalog`` -> ``flush_catalog`` -> ``import_catalog`` reliable.
"""

from dataclasses import dataclass
from typing import Type

from import_export import resources

from .resources import (
    BrandResource,
    CategoryResource,
    ColorResource,
    PredefinedAttributeResource,
    ProductAttributeResource,
    ProductImageResource,
    ProductResource,
    SeriesResource,
    SubCategoryResource,
    VariantResource,
)


@dataclass(frozen=True)
class CatalogEntry:
    """One table of the catalog."""

    slug: str
    resource_class: Type[resources.ModelResource]

    @property
    def model(self):
        return self.resource_class._meta.model

    @property
    def verbose_name(self):
        return self.resource_class._meta.model._meta.verbose_name

    @property
    def display_name(self):
        return self.resource_class.get_display_name()

    def filename(self, extension="csv"):
        return "%s.%s" % (self.slug, extension)

    def path(self, directory, extension="csv"):
        return directory / self.filename(extension)


#: Parents first, children last.  Never reorder without checking the FKs.
CATALOG = (
    CatalogEntry("category", CategoryResource),
    CatalogEntry("brand", BrandResource),
    CatalogEntry("sub_category", SubCategoryResource),
    CatalogEntry("series", SeriesResource),
    CatalogEntry("predefined_attribute", PredefinedAttributeResource),
    CatalogEntry("product", ProductResource),
    CatalogEntry("color", ColorResource),
    CatalogEntry("product_image", ProductImageResource),
    CatalogEntry("product_attribute", ProductAttributeResource),
    CatalogEntry("variant", VariantResource),
)

CATALOG_BY_SLUG = {entry.slug: entry for entry in CATALOG}

#: How each table reaches the catalog's category, for ``--category`` and the
#: admin's category filter.  A child table has no category of its own, so it
#: walks back through its product.  Tables that are not split by category are
#: absent, which means "export all of it" rather than "export none".
CATEGORY_PATHS = {
    "category": None,
    "brand": "category",
    "sub_category": "category",
    "series": "category",
    "predefined_attribute": "category",
    "product": "category",
    "color": "product__category",
    "product_image": "product__category",
    "product_attribute": "product__category",
    "variant": "product__category",
}


def resolve_category(name):
    """The :class:`~shop.models.Category` called ``name``, or ``None``.

    An id is accepted too, so the value can come from a URL or a shell without
    having to know which it is.  ``None`` means no category was asked for, which
    is different from a name that matched nothing.
    """
    from .models import Category

    if not name:
        return None
    lookup = {"pk": name} if str(name).isdigit() else {"name__iexact": name}
    return Category.objects.filter(**lookup).first()


def filter_dataset_by_category(entry, dataset, category):
    """Drop the rows of ``dataset`` that do not belong to ``category``.

    Returns ``(dataset, dropped_count)``.  Import merges by id, so an unscoped
    import of a category export would update every product named in the file --
    which is exactly the rows the operator meant, but only if the file really was
    that category's.  Narrowing here is the counterpart of
    :func:`scoped_queryset` on the export side: what goes out for one category
    comes back in for that same category and nothing else.

    The parent tables (``category``, ``brand``) are left whole.  A product file
    refers to its category and brand by name, so those rows have to be present
    for the file to import at all, and they are references rather than data.
    """
    from tablib import Dataset

    if category is None:
        return dataset, 0
    path = CATEGORY_PATHS.get(entry.slug, "")
    if not path:
        return dataset, 0

    resource = entry.resource_class()
    headers = list(dataset.headers or ())
    # Read the column names off the resource rather than assuming: ``product``
    # is exported as ``product_id`` (the product's slug), and getting this wrong
    # would silently fall through to "do not narrow it".
    product_column = _column_of(resource, "product")
    category_column = _column_of(resource, "category")

    if product_column in headers and category_column is None:
        keep = _rows_for_products(dataset, category, product_column)
    elif category_column in headers:
        keep = _rows_for_category(dataset, category, category_column)
    else:
        # The table cannot say which category a row is in, so it is not narrowed.
        return dataset, 0

    rows = dataset.dict
    kept = Dataset()
    kept.headers = list(headers)
    for index in keep:
        kept.append([rows[index].get(header) for header in headers])
    return kept, len(rows) - len(keep)


def _column_of(resource, field_name):
    """The CSV column a resource field is exported under, or ``None``."""
    field = resource.fields.get(field_name)
    return getattr(field, "column_name", None)


def _rows_for_category(dataset, category, parent):
    """The row indexes of ``dataset`` whose category is ``category``.

    ``parent`` is the column holding the reference that decides the category:
    the product's slug for the child tables, the category name for the tables
    that have one of their own.
    """
    keep = []
    for index, row in enumerate(dataset.dict):
        value = str(row.get(parent) or "").strip()
        # ``Brand.category`` is a many-to-many, so one row can list several
        # categories ("Phones,Laptops").  Such a row is kept whole rather than
        # rewritten, because re-importing it puts back exactly the set it was
        # exported with; narrowing it to one name would quietly drop the brand
        # from the category it also belongs to.
        values = {part.strip().casefold() for part in value.split(",") if part.strip()}
        if values & {str(category.name).casefold()} or str(category.pk) in values:
            keep.append(index)
    return keep


def _rows_for_products(dataset, category, product_column):
    """The row indexes whose product belongs to ``category``.

    A product the file is introducing does not exist yet, so it counts as
    belonging: dropping it would silently lose a new row from the operator's own
    export.
    """
    from .models import Product

    slugs = {str(row.get(product_column) or "").strip() for row in dataset.dict}
    slugs.discard("")
    existing = set(
        Product.objects.filter(product_id__in=slugs).values_list(
            "product_id", flat=True
        )
    )
    in_category = set(
        Product.objects.filter(product_id__in=slugs)
        .filter(category=category)
        .values_list("product_id", flat=True)
    )
    # Not yet in the database means "new", which the product table imports
    # earlier in the same run and which we cannot place yet.
    wanted = in_category | (slugs - existing)
    return [
        index
        for index, row in enumerate(dataset.dict)
        if str(row.get(product_column) or "").strip() in wanted
    ]


def scoped_queryset(entry, category):
    """The rows of ``entry`` that belong to ``category``, or ``None`` for all.

    ``None`` means "do not narrow it": the table carries no category, or no
    category was asked for.  ``Brand`` is a many-to-many so it can sit in several
    categories at once, and is narrowed with ``distinct``.

    This is deliberately the same lookup as ``CategoryScopedAdmin`` in
    ``shop.admin`` so that an export from the admin and one from the command line
    select the same rows.
    """
    if category is None:
        return None
    path = CATEGORY_PATHS.get(entry.slug, "")
    if not path:
        return None
    return entry.model.objects.filter(**{path: category}).distinct()


#: Models that reference :class:`~shop.models.Product` from outside the catalog
#: (orders, reviews, EMI applications).  Deleting every product cascades into
#: them, so a flush has to warn before it does that.
def dependents_of_product():
    from .models import Product

    return sorted(
        related.related_model._meta.verbose_name
        for related in Product._meta.related_objects
        if related.related_model not in {entry.model for entry in CATALOG}
    )
