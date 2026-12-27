from django.contrib import admin
from django.utils.html import format_html
from import_export.admin import ImportExportModelAdmin

from .models import (
    Auction,
    Brand,
    Bundle,
    BundleItem,
    Category,
    Color,
    Comment,
    PredefinedAttribute,
    Product,
    ProductAttribute,
    ProductImage,
    Rating,
    Repliess,
    Series,
    SubCategory,
    Variant,
)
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
# Register your models here.

# NOTE: use ``resource_classes`` (plural). ``resource_class`` is deprecated in
# django-import-export 4.x and every model below must point at its own resource.


#: Query parameter carrying the category.  Deliberately not ``category``: Django
#: treats an unrecognised GET key as a model lookup, so on a table that has a
#: ``category`` field a hand typed ``?category=laptops`` blows up as an invalid
#: id.  ``catalog_category`` cannot be read as a field.
CATEGORY_PARAM = "catalog_category"


def _category_filter(request):
    """The category named on the request, or ``None``.

    Accepts a primary key or a name, so both the sidebar link and a hand typed
    URL work.  The key is also accepted here because on a table with a real
    ``category`` field that is what the changelist's own filter emits, and
    django-import-export carries it into the export URL.
    """
    for key in (CATEGORY_PARAM, "category__id__exact", "category__id", "category"):
        value = (request.GET.get(key) or "").strip()
        if not value:
            continue
        lookup = {"pk": value} if value.isdigit() else {"name__iexact": value}
        category = Category.objects.filter(**lookup).first()
        if category is not None:
            return category
    return None


class CategoryScopedAdmin(ImportExportModelAdmin):
    """Export one category at a time.

    The category comes from the ``?category=`` query parameter, which the
    changelist's own filter links already produce, so filtering by category in
    the sidebar and pressing Export needs no extra work here.

    :attr:`category_path` is how this table reaches the category.  For a child
    table such as ``Variant`` that is a walk back through the product, so
    exporting one category's variants needs the join rather than a field of its
    own.  ``None`` means the table is not split by category and the parameter is
    ignored.
    """

    #: Walk from this table to ``Category``.  ``None`` disables the scoping.
    category_path = None

    @classmethod
    def category_filter(cls):
        """A :class:`CategoryFilter` bound to this table's category path.

        Built once per admin rather than per request: ``list_filter`` accepts
        classes, and every request needs the same one.
        """
        cached = cls.__dict__.get("_category_filter_class")
        if cached is None:
            cached = type(
                "%sCategoryFilter" % cls.__name__,
                (CategoryFilter,),
                {"category_path": cls.category_path},
            )
            cls._category_filter_class = cached
        return cached

    def get_list_filter(self, request):
        """Replace the category filter with one that reads :data:`CATEGORY_PARAM`.

        A table whose category is a field of its own already has a working
        filter, but it emits ``category__id__exact=<pk>``, and so does every
        other admin filter django-import-export carries into the export URL.
        One parameter name for the whole catalog keeps the export link and the
        sidebar filter in step, and the value is read as a category rather than
        as a lookup on the model.
        """
        list_filter = [
            entry
            for entry in (super().get_list_filter(request) or ())
            if not (isinstance(entry, str) and entry == "category")
        ]
        if self.category_path:
            list_filter.append(self.category_filter())
        return tuple(list_filter)


class ColorInline(admin.TabularInline):
    model = Color
    extra = 0


class VariantInline(admin.TabularInline):
    model = Variant
    extra = 0


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 0


class RatingInLine(admin.TabularInline):
    model = Rating
    extra = 0


class AttributeInline(admin.TabularInline):
    model = ProductAttribute
    extra = 0


class CategoryFilter(admin.SimpleListFilter):
    """Category sidebar filter for a table that only reaches it through a join.

    Emits ``category=<pk>``, the same parameter
    :class:`CategoryScopedAdmin` reads, so filtering the sidebar scopes the
    export link that follows it.
    """

    title = "category"
    parameter_name = CATEGORY_PARAM
    #: Set on the per-table subclass built by :meth:`CategoryScopedAdmin.
    #: `category_filter`.  ``SimpleListFilter`` does not keep the ``model_admin``
    #: it is handed, so the path cannot be looked up from it at query time.
    category_path = ""

    def lookups(self, request, model_admin):
        return [(c.pk, c.name) for c in Category.objects.order_by("name")]

    def queryset(self, request, queryset):
        category = _category_filter(request)
        if category is None or not self.category_path:
            return queryset
        return queryset.filter(**{self.category_path: category}).distinct()


class ColorAdmin(CategoryScopedAdmin):
    model = Color
    resource_classes = [ColorResource]
    category_path = "product__category"
    list_display = ("name", "product", "hex")
    list_filter = ("product",)
    search_fields = ("name", "product__name", "product__product_id")


class VariantAdmin(CategoryScopedAdmin):
    model = Variant
    resource_classes = [VariantResource]
    category_path = "product__category"
    list_display = ("name", "product", "additional_price")
    list_filter = ("product",)
    search_fields = ("name", "product__name", "product__product_id")


class ProductImageAdmin(CategoryScopedAdmin):
    model = ProductImage
    resource_classes = [ProductImageResource]
    category_path = "product__category"
    list_display = ("__str__", "product", "color", "image_preview")
    list_filter = ("color",)
    search_fields = ("product__name", "product__product_id", "color__name")

    @admin.display(description="Preview")
    def image_preview(self, obj):
        if not obj.image:
            return "-"
        return format_html('<img src="{}" style="max-height:60px" />', obj.image.url)


class ProductAttributeAdmin(CategoryScopedAdmin):
    model = ProductAttribute
    resource_classes = [ProductAttributeResource]
    category_path = "product__category"
    list_display = ("product", "attribute", "value")
    list_filter = ("attribute",)
    search_fields = ("attribute", "value", "product__name", "product__product_id")


class BrandAdmin(ImportExportModelAdmin):
    model = Brand
    resource_classes = [BrandResource]
    list_display = ("name",)
    search_fields = ("name",)


class SeriesAdmin(CategoryScopedAdmin):
    model = Series
    resource_classes = [SeriesResource]
    category_path = "category"
    list_display = ("name", "brand", "category")
    list_filter = ("brand", "category")
    search_fields = ("name", "brand__name")


class CategoryAdmin(ImportExportModelAdmin):
    model = Category
    resource_classes = [CategoryResource]
    list_display = ("name",)
    search_fields = ("name",)


class SubCategoryAdmin(CategoryScopedAdmin):
    model = SubCategory
    resource_classes = [SubCategoryResource]
    category_path = "category"
    list_display = ("name", "category")
    list_filter = ("category",)
    search_fields = ("name", "category__name")


class PredefinedAttributeAdmin(CategoryScopedAdmin):
    model = PredefinedAttribute
    resource_classes = [PredefinedAttributeResource]
    category_path = "category"
    list_display = ("key", "category", "default_value")
    list_filter = ("category",)
    search_fields = ("key", "default_value")


class ProductsAdmin(CategoryScopedAdmin):
    model = Product
    resource_classes = [ProductResource]
    category_path = "category"
    inlines = [
        AttributeInline,
        ColorInline,
        VariantInline,
        ProductImageInline,
        RatingInLine,
    ]
    list_display = (
        "name",
        "product_id",
        "brand",
        "category",
        "sub_category",
        "price",
        "in_stock",
        "is_available",
        "hidden",
    )
    list_filter = (
        "category",
        "sub_category",
        "brand",
        "series",
        "in_stock",
        "is_available",
        "hidden",
        "deal",
        "featured",
        "trending",
    )
    search_fields = ("name", "product_id", "seo_friendly_name")


admin.site.register(Product, ProductsAdmin)


@admin.register(Auction)
class AuctionAdmin(admin.ModelAdmin):
    """Set up a falling-price auction: the price falls `drop_amount` every `drop_hours` from the start price to the
    floor. The first order placed while it is live buys it, and it is marked sold by itself."""
    list_display = ("product", "state_label", "start_price", "floor_price", "drop_rate", "price_now",
                    "starts_at", "ends_at", "sold_price", "sold_at")
    list_filter = ("status",)
    search_fields = ("product__name", "product__product_id")
    autocomplete_fields = ("product",)
    readonly_fields = ("sold_at", "sold_price", "buyer", "created_at", "price_now")
    fieldsets = (
        (None, {"fields": ("product", "status")}),
        ("Price", {"fields": ("start_price", "floor_price", "drop_amount", "drop_hours", "price_now")}),
        ("When", {"fields": ("starts_at", "ends_at")}),
        ("Sale", {"fields": ("sold_at", "sold_price", "buyer", "created_at")}),
    )
    actions = ("cancel",)

    @admin.display(description="State")
    def state_label(self, obj):
        return obj.state().capitalize()

    @admin.display(description="Drop")
    def drop_rate(self, obj):
        return f"Rs {obj.drop_amount} / {obj.drop_hours.normalize()} h"

    @admin.display(description="Price now")
    def price_now(self, obj):
        if not obj.pk:
            return "-"
        return f"Rs {obj.exact_price():,}" if obj.state() == "live" else "-"

    @admin.action(description="Cancel the selected auctions that haven't sold")
    def cancel(self, request, queryset):
        n = queryset.filter(status=Auction.ACTIVE).update(status=Auction.CANCELLED)
        self.message_user(request, f"Cancelled {n} auction(s).")
admin.site.register(Comment)
admin.site.register(Repliess)
admin.site.register(Brand, BrandAdmin)
admin.site.register(Color, ColorAdmin)
admin.site.register(Variant, VariantAdmin)
admin.site.register(ProductImage, ProductImageAdmin)
admin.site.register(Series, SeriesAdmin)
admin.site.register(Category, CategoryAdmin)
admin.site.register(SubCategory, SubCategoryAdmin)
admin.site.register(PredefinedAttribute, PredefinedAttributeAdmin)
admin.site.register(ProductAttribute, ProductAttributeAdmin)
admin.site.register(Rating)


class BundleItemInline(admin.TabularInline):
    model = BundleItem
    extra = 1
    autocomplete_fields = ['product']
    fields = ['product', 'quantity', 'why', 'position']


@admin.register(Bundle)
class BundleAdmin(admin.ModelAdmin):
    list_display = ['name', 'price', 'list_price_display', 'saving_display', 'active', 'position']
    list_editable = ['active', 'position']
    prepopulated_fields = {'slug': ('name',)}
    inlines = [BundleItemInline]

    @admin.display(description='Bought separately')
    def list_price_display(self, obj):
        return f'Rs {obj.list_price:,}'

    @admin.display(description='Customer saves')
    def saving_display(self, obj):
        return f'Rs {obj.saving:,}'
