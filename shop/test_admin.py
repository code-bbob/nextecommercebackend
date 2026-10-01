"""The admin export/import screens must keep working for every catalog model."""

import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib import admin as django_admin
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .admin import CATEGORY_PARAM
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
from .resources import ProductImageResource, ProductResource, VariantResource
from .widgets import ImageFieldWidget
from .tests import build_catalog, png_bytes

User = get_user_model()

CATALOG_CHANGELISTS = (
    "shop_product_changelist",
    "shop_productimage_changelist",
    "shop_productattribute_changelist",
    "shop_color_changelist",
    "shop_variant_changelist",
    "shop_brand_changelist",
    "shop_category_changelist",
    "shop_subcategory_changelist",
    "shop_series_changelist",
    "shop_predefinedattribute_changelist",
)

CATALOG_MODELS = (
    Product,
    ProductImage,
    ProductAttribute,
    Color,
    Variant,
    Brand,
    Category,
    SubCategory,
    Series,
    PredefinedAttribute,
)


@override_settings(
    IMPORT_EXPORT_IMAGE_MODE="url",
    # The real import_export storage is S3 (see STORAGES in settings); a local
    # filesystem keeps the tests from needing a bucket, and MediaStorage reads
    # back what it wrote either way.
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
)
class AdminCatalogTestCase(TestCase):
    def setUp(self):
        super().setUp()
        media_root = Path(tempfile.mkdtemp(prefix="shop-admin-media-"))
        self.addCleanup(shutil.rmtree, media_root, True)
        settings.MEDIA_ROOT = media_root
        self.admin_user = User.objects.create_superuser(
            "importer", "importer@example.com", "password"
        )
        self.client.force_login(self.admin_user)

    def export_fields(self, resource_class):
        """The payload the export form expects for a SelectableFieldsExportForm."""
        prefix = resource_class.__name__.lower()
        return {
            "%s_%s" % (prefix, name): "on"
            for name in resource_class().get_export_order()
        }


class AdminExportTest(AdminCatalogTestCase):
    def test_every_catalog_changelist_offers_export_and_import(self):
        for url_name in CATALOG_CHANGELISTS:
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse("admin:%s" % url_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Import")
                self.assertContains(response, "Export")

    def test_every_catalog_model_can_export_a_file(self):
        build_catalog()
        for model in CATALOG_MODELS:
            with self.subTest(model=model.__name__):
                model_admin = django_admin.site._registry[model]
                resource_class = model_admin.resource_classes[0]
                response = self.client.post(
                    reverse(
                        "admin:%s_%s_export"
                        % (model._meta.app_label, model._meta.model_name)
                    ),
                    dict(self.export_fields(resource_class), format="0"),
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(
                    response["Content-Type"].startswith("text/csv"), response
                )
                self.assertTrue(response.content.strip())
                self.assertIn("attachment;", response["Content-Disposition"])

    def test_product_changelist_export_contains_the_product_id(self):
        build_catalog()
        response = self.client.post(
            reverse("admin:shop_product_export"),
            dict(self.export_fields(ProductResource), format="0"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("product_id", response.content.decode())
        self.assertIn("iphone-15", response.content.decode())
        self.assertIn("iPhone 15", response.content.decode())


class AdminCategoryExportTest(AdminCatalogTestCase):
    """The ``?category=`` parameter that scopes every export to one category."""

    def export(self, url_name, resource_class, category=None, **extra):
        url = reverse("admin:%s" % url_name)
        if category is not None:
            url += "?%s=%s" % (CATEGORY_PARAM, category)
        response = self.client.post(
            url,
            dict(self.export_fields(resource_class), format="0", **extra),
        )
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_product_export_is_narrowed_to_one_category(self):
        build_catalog()
        body = self.export(
            "shop_product_export",
            ProductResource,
            category=Category.objects.get(name="Laptops").pk,
        )
        self.assertIn("xps-13", body)
        self.assertNotIn("iphone-15", body)

    def test_category_can_be_named_instead_of_given_an_id(self):
        build_catalog()
        by_name = self.export(
            "shop_product_export", ProductResource, category="laptops"
        )
        by_id = self.export(
            "shop_product_export",
            ProductResource,
            category=Category.objects.get(name="Laptops").pk,
        )
        self.assertEqual(by_name, by_id)
        self.assertIn("xps-13", by_name)

    def test_no_category_parameter_exports_everything(self):
        build_catalog()
        body = self.export("shop_product_export", ProductResource)
        self.assertIn("xps-13", body)
        self.assertIn("iphone-15", body)

    def test_child_tables_are_scoped_through_their_product(self):
        build_catalog()
        category = Category.objects.get(name="Laptops")
        for url_name, resource_class in (
            ("shop_variant_export", VariantResource),
            ("shop_productimage_export", ProductImageResource),
        ):
            with self.subTest(url_name=url_name):
                body = self.export(url_name, resource_class, category=category.pk)
                self.assertIn("xps-13", body)
                self.assertNotIn("iphone-15", body)

    def test_child_changelists_offer_a_category_filter(self):
        build_catalog()
        for url_name in (
            "shop_variant_changelist",
            "shop_productimage_changelist",
            "shop_productattribute_changelist",
        ):
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse("admin:%s" % url_name))
                self.assertContains(response, "Laptops")

    def test_filtering_the_changelist_carries_into_the_export_link(self):
        build_catalog()
        category = Category.objects.get(name="Laptops")
        # The export link django-import-export builds keeps the changelist query
        # string, so a category picked in the sidebar scopes the export.
        response = self.client.get(
            "%s?%s=%d"
            % (reverse("admin:shop_variant_changelist"), CATEGORY_PARAM, category.pk)
        )
        self.assertEqual(
            list(response.context["cl"].result_list), [Variant.objects.get(name="16GB/512GB")]
        )


class AdminImportTest(AdminCatalogTestCase):
    def preview_import(self, app_model, payload, name="import.csv"):
        """Upload a file and return the admin's dry run preview response."""
        return self.client.post(
            reverse("admin:%s_import" % app_model),
            {"import_file": uploaded_csv(payload, name), "format": "0"},
        )

    def post_import(self, app_model, payload, name="import.csv"):
        """Walk the admin's two step import: preview, then confirm."""
        preview = self.preview_import(app_model, payload, name)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["confirm_form"].errors, {})
        return self.client.post(
            reverse("admin:%s_process_import" % app_model),
            {
                "import_file_name": preview.context["confirm_form"].initial[
                    "import_file_name"
                ],
                "original_file_name": name,
                "format": "0",
            },
            follow=True,
        )

    def test_import_preview_accepts_a_product_file(self):
        build_catalog()
        payload = ProductResource().export().export("csv")

        response = self.preview_import("shop_product", payload, "product.csv")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Below is a preview of data to be imported")
        self.assertContains(response, "Confirm import")
        self.assertEqual(response.context["result"].has_errors(), False)
        # A preview must not have written anything.
        self.assertEqual(Product.objects.count(), 2)

    def test_import_confirm_applies_the_file(self):
        build_catalog()
        payload = ProductResource().export().export("csv")
        before = Product.objects.get(product_id="iphone-15").price

        response = self.post_import("shop_product", payload, "product.csv")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Product.objects.count(), 2)
        self.assertEqual(Product.objects.get(product_id="iphone-15").price, before)

    def test_import_updates_rather_than_duplicates(self):
        build_catalog()
        payload = (
            ProductResource().export()
            .export("csv")
            .replace(",99900,", ",89900,")
        )

        self.post_import("shop_product", payload, "product.csv")

        self.assertEqual(Product.objects.count(), 2)
        self.assertEqual(Product.objects.get(product_id="iphone-15").price, 89900)

    def test_import_of_the_image_table_re_downloads_the_file(self):
        original = build_catalog()
        ProductImage.objects.all().delete()
        payload = (
            "id,product_id,color,image\n"
            "1,iphone-15,Red,https://cdn.example.com/shop/images/iphone.png\n"
        )

        with mock.patch.object(
            ImageFieldWidget, "_download", lambda widget, url: png_bytes()
        ):
            self.post_import("shop_productimage", payload, "product_image.csv")

        image = ProductImage.objects.get()
        self.assertEqual(image.product, original["iphone"])
        self.assertEqual(image.color.name, "Red")
        self.assertTrue(image.image.storage.exists(image.image.name))
        self.assertEqual(image.image.read(), png_bytes())

    def test_import_reports_an_unresolvable_reference(self):
        build_catalog()
        payload = (
            "id,product_id,color,image\n"
            "1,no-such-product,,https://cdn.example.com/shop/images/iphone.png\n"
        )
        with mock.patch.object(
            ImageFieldWidget, "_download", lambda widget, url: png_bytes()
        ):
            response = self.preview_import(
                "shop_productimage", payload, "product_image.csv"
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "no-such-product")
        self.assertContains(response, "No product_id matches")
        # The row is rejected, so the catalog is untouched.
        self.assertEqual(ProductImage.objects.count(), 2)


def uploaded_csv(payload, name="import.csv"):
    return SimpleUploadedFile(name, payload.encode("utf-8"), content_type="text/csv")
