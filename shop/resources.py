"""Import/export resources for the shop catalog.

Every resource here is built so that ``export_catalog`` -> ``flush_catalog`` ->
``import_catalog`` restores the catalog exactly:

* rows are matched on ``id`` -- or on the slug primary key, for products -- so a
  re-import updates rows instead of duplicating them, and a file that renames a
  row renames it rather than appending a copy;
* the natural key of a row is recorded as well, and a row that is overwritten
  under a different natural key is reported, so an import whose numbering came
  from another database is visible rather than silent;
* foreign keys are written as human readable values (``name``, ``product_id``)
  rather than opaque auto-increment ids, so the files stay meaningful and
  self-contained.
"""

from import_export import fields, resources
from import_export.widgets import ManyToManyWidget

from .models import (
    Brand,
    Category,
    Color,
    PredefinedAttribute,
    Product,
    ProductAttribute,
    ProductImage,
    Series,
    SubCategory,
    Variant,
)
from . import importstate
from .widgets import ImageFieldWidget, LookupWidget, ScopedLookupWidget

IMAGE_UPLOAD_TO = ProductImage._meta.get_field("image").upload_to


class CatalogResource(resources.ModelResource):
    """Base class that makes a re-import update rows rather than copy them.

    ``id`` is what identifies a row, so renaming a row in the file updates that
    row instead of appending a copy.  The file is therefore authoritative: a row
    whose id is already taken is updated whatever its natural key says, which is
    also what makes ``export_catalog`` -> ``flush_catalog`` -> ``import_catalog``
    a faithful restore.  :meth:`_note_renamed_rows` records the rows that were
    overwritten under a different natural key, so an import from a database that
    numbered its rows differently is visible rather than silent.

    ``natural_key`` is used for a hand written file that has no ``id`` column:
    without one there is nothing to match on, so the natural key stands in and
    rows that were renamed are appended rather than updated.

    ``shop.models.create_default_attributes`` reacts to ``post_save`` on
    ``Product`` and inserts one ``ProductAttribute`` per predefined attribute.
    An export already contains those rows, so letting the receiver run during an
    import would duplicate every one of them.
    """

    #: The fields that name a row.  Never empty for a table with an ``id``.
    natural_key = ()
    _has_id_column = False

    def before_import(self, dataset, **kwargs):
        importstate.import_started()
        self._has_id_column = "id" in (dataset.headers or ())
        self._renamed_rows = []
        self._note_renamed_rows(dataset)
        super().before_import(dataset, **kwargs)

    def after_import(self, dataset, result, **kwargs):
        try:
            super().after_import(dataset, result, **kwargs)
        finally:
            importstate.import_finished()
            if self._has_id_column and self._renamed_rows:
                result.renamed_rows = self._renamed_rows

    def get_import_id_fields(self):
        """Match on ``id`` when the file carries one, else on the natural key."""
        if self._has_id_column:
            return ("id",)
        return self.natural_key

    def _note_renamed_rows(self, dataset):
        """List the incoming rows whose id is held by a differently keyed row.

        This is the one case where an update is ambiguous: id 3 in the file and
        id 3 in the database may be the same row renamed, or two unrelated rows
        that happen to share a number.  The row is updated either way, so the
        ambiguity is reported instead of being guessed at.
        """
        if "id" not in (dataset.headers or ()) or not self.natural_key:
            return
        wanted = {}
        for index, row in enumerate(dataset.dict):
            try:
                wanted[index] = int(row["id"])
            except (TypeError, ValueError):
                continue
        if not wanted:
            return
        existing = {
            instance.pk: instance
            for instance in self._meta.model.objects.filter(
                pk__in=list(wanted.values())
            )
        }
        for index, pk in wanted.items():
            instance = existing.get(pk)
            if instance is None or self._same_row(instance, dataset.dict[index]):
                continue
            self._renamed_rows.append(
                "%s #%s: %s -> %s"
                % (
                    self._meta.model._meta.verbose_name,
                    pk,
                    self._natural_key_text(instance),
                    self._natural_key_text(dataset.dict[index]),
                )
            )

    def _same_row(self, instance, row):
        """Does the stored ``instance`` hold the same natural key as ``row``?"""
        for field_name in self.natural_key:
            field = self.fields[field_name]
            if str(field.export(instance) or "") != str(
                row.get(field.column_name) or ""
            ):
                return False
        return True

    def _natural_key_text(self, source):
        """The natural key of a model instance or of a file row, for messages."""
        if isinstance(source, dict):
            return "/".join(
                "%s=%s" % (name, source.get(self.fields[name].column_name) or "")
                for name in self.natural_key
            )
        return "/".join(
            "%s=%s" % (name, self.fields[name].export(source) or "")
            for name in self.natural_key
        )


def stable_id():
    """An ``id`` column that is both exported and imported.

    Importing it is what lets a renamed row update in place; the rows that get
    overwritten under a different natural key are reported by
    :meth:`CatalogResource._note_renamed_rows`.
    """
    return fields.Field(attribute="id", column_name="id")


def product_field(column_name="product_id"):
    """A reference to :class:`~shop.models.Product` by its slug primary key."""
    return fields.Field(
        column_name=column_name,
        attribute="product",
        widget=LookupWidget(Product, "product_id", label="product_id"),
    )


class CategoryResource(CatalogResource):
    id = stable_id()
    natural_key = ("name",)

    class Meta:
        model = Category
        name = "Category"
        import_id_fields = ("id",)
        fields = ("id", "name")
        export_order = ("id", "name")


class BrandResource(CatalogResource):
    id = stable_id()
    natural_key = ("name",)
    category = fields.Field(
        column_name="category",
        attribute="category",
        widget=ManyToManyWidget(Category, field="name"),
    )

    class Meta:
        model = Brand
        name = "Brand"
        import_id_fields = ("id",)
        fields = ("id", "name", "category")
        export_order = ("id", "name", "category")


class SubCategoryResource(CatalogResource):
    id = stable_id()
    # Sub category names repeat across categories, so the category is part of
    # the key.
    natural_key = ("category", "name")
    category = fields.Field(
        column_name="category",
        attribute="category",
        widget=LookupWidget(Category, "name", label="category"),
    )

    class Meta:
        model = SubCategory
        name = "Sub Category"
        import_id_fields = ("id",)
        fields = ("id", "name", "category")
        export_order = ("id", "category", "name")


class SeriesResource(CatalogResource):
    id = stable_id()
    # Series names repeat across brands, so the brand is part of the key.
    natural_key = ("brand", "name")
    brand = fields.Field(
        column_name="brand",
        attribute="brand",
        widget=LookupWidget(Brand, "name", label="brand"),
    )
    category = fields.Field(
        column_name="category",
        attribute="category",
        widget=LookupWidget(Category, "name", label="category"),
    )

    class Meta:
        model = Series
        name = "Series"
        import_id_fields = ("id",)
        fields = ("id", "name", "brand", "category")
        export_order = ("id", "brand", "name", "category")


class PredefinedAttributeResource(CatalogResource):
    id = stable_id()
    natural_key = ("category", "key")
    category = fields.Field(
        column_name="category",
        attribute="category",
        widget=LookupWidget(Category, "name", label="category"),
    )

    class Meta:
        model = PredefinedAttribute
        name = "Predefined Attribute"
        import_id_fields = ("id",)
        fields = ("id", "key", "default_value", "category")
        export_order = ("id", "category", "key", "default_value")


class ProductResource(CatalogResource):
    # ``product_id`` is ``editable=False`` and normally generated in
    # ``Product.save()``; declaring it keeps the slug stable across an import.
    # The slug is the primary key, so it is its own natural key and needs no
    # id collision check.
    natural_key = ("product_id",)
    product_id = fields.Field(
        column_name="product_id",
        attribute="product_id",
    )
    category = fields.Field(
        column_name="category",
        attribute="category",
        widget=LookupWidget(Category, "name", label="category"),
    )
    sub_category = fields.Field(
        column_name="sub_category",
        attribute="sub_category",
        widget=ScopedLookupWidget(
            SubCategory,
            field="name",
            scope_column="category",
            scope_model=Category,
            scope_field="name",
            label="sub category",
        ),
    )
    brand = fields.Field(
        column_name="brand",
        attribute="brand",
        widget=LookupWidget(Brand, "name", label="brand"),
    )
    series = fields.Field(
        column_name="series",
        attribute="series",
        widget=ScopedLookupWidget(
            Series,
            field="name",
            scope_column="brand",
            scope_model=Brand,
            scope_field="name",
            label="series",
        ),
    )

    class Meta:
        model = Product
        name = "Product"
        import_id_fields = ("product_id",)
        fields = (
            "product_id",
            "name",
            "seo_friendly_name",
            "category",
            "sub_category",
            "brand",
            "series",
            "price",
            "old_price",
            "before_deal_price",
            "base_price",
            "emi",
            "deal",
            "description",
            "meta_description",
            "meta_keywords",
            "published_date",
            "is_available",
            "in_stock",
            "trending",
            "best_seller",
            "featured",
            "auction",
            "auction_start_time",
        )
        export_order = fields
        # ``id`` is the slug itself, so ordering starts at product_id.


class ColorResource(CatalogResource):
    id = stable_id()
    # Colour names are only unique within a product.
    natural_key = ("product", "name")
    product = product_field()

    class Meta:
        model = Color
        name = "Color"
        import_id_fields = ("id",)
        fields = ("id", "product", "name", "hex")
        export_order = ("id", "product", "name", "hex")


class VariantResource(CatalogResource):
    id = stable_id()
    natural_key = ("product", "name")
    product = product_field()

    class Meta:
        model = Variant
        name = "Variant"
        import_id_fields = ("id",)
        fields = ("id", "product", "name", "additional_price")
        export_order = ("id", "product", "name", "additional_price")


class ProductImageResource(CatalogResource):
    # An image row has no key of its own, so the product and colour it belongs
    # to are what say whether an incoming id is this row or a different one.
    natural_key = ("product", "color")
    product = product_field()
    image = fields.Field(
        column_name="image",
        attribute="image",
        widget=ImageFieldWidget(upload_to=IMAGE_UPLOAD_TO),
    )
    color = fields.Field(
        column_name="color",
        attribute="color",
        widget=ScopedLookupWidget(
            Color,
            field="name",
            scope_column="product_id",
            scope_model=Product,
            scope_field="product_id",
            label="color",
        ),
    )

    class Meta:
        model = ProductImage
        name = "Product Image"
        # An image row is only identifiable by its own id.
        import_id_fields = ("id",)
        fields = ("id", "product", "color", "image")
        export_order = ("id", "product", "color", "image")


class ProductAttributeResource(CatalogResource):
    id = stable_id()
    natural_key = ("product", "attribute")
    product = product_field()
    # ``attribute`` is a free-text key, not a relation to PredefinedAttribute,
    # so it is written and read verbatim.
    attribute = fields.Field(column_name="attribute", attribute="attribute")
    value = fields.Field(column_name="value", attribute="value")

    class Meta:
        model = ProductAttribute
        name = "Product Attribute"
        import_id_fields = ("id",)
        fields = ("id", "product", "attribute", "value")
        export_order = ("id", "product", "attribute", "value")
