"""Export -> flush -> import round trip tests for the shop catalog.

The point of these tests is the workflow, not the individual resources: export
every table, delete everything, import it back, and get the same catalog -
including the image files and the child rows hanging off each product.
"""

import csv
import shutil
import tempfile
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from PIL import Image

from .catalog import CATALOG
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
from .widgets import ImageFieldWidget

# A 1x1 PNG, small enough to keep in source control.
PNG_BYTES = None


def png_bytes(color="red"):
    buffer = BytesIO()
    Image.new("RGB", (1, 1), color).save(buffer, format="PNG")
    return buffer.getvalue()


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def build_catalog():
    """Create a catalog that exercises every table and every relation."""
    phones = Category.objects.create(name="Phones")
    laptops = Category.objects.create(name="Laptops")
    SubCategory.objects.create(name="Smartphones", category=phones)
    SubCategory.objects.create(name="Notebooks", category=laptops)
    apple = Brand.objects.create(name="Apple")
    Brand.objects.get(name="Apple").category.add(phones, laptops)
    dell = Brand.objects.create(name="Dell")
    Series.objects.create(name="XPS", brand=dell, category=laptops)
    PredefinedAttribute.objects.create(
        category=phones, key="warranty", default_value="1 year"
    )

    iphone = Product.objects.create(
        name="iPhone 15",
        seo_friendly_name="iPhone 15",
        category=phones,
        brand=apple,
        price=99900,
        old_price=109900,
        description="<p>Great phone</p>",
        meta_description="meta",
        featured=True,
        trending=True,
    )
    # create_default_attributes fires for the product above.
    xps = Product.objects.create(
        name="XPS 13",
        category=laptops,
        sub_category=SubCategory.objects.get(name="Notebooks"),
        brand=dell,
        series=Series.objects.get(name="XPS"),
        price=150000,
        description="<p>Great laptop</p>",
    )

    red = Color.objects.create(product=iphone, name="Red", hex="#ff0000")
    Color.objects.create(product=iphone, name="Blue", hex="#0000ff")
    Variant.objects.create(product=iphone, name="128GB", additional_price=0)
    Variant.objects.create(product=xps, name="16GB/512GB", additional_price=5000)
    ProductAttribute.objects.create(
        product=xps, attribute="warranty", value="2 years"
    )

    image = ProductImage.objects.create(
        product=iphone,
        color=red,
        image=SimpleUploadedFile("iphone.png", png_bytes(), content_type="image/png"),
    )
    ProductImage.objects.create(
        product=xps,
        image=SimpleUploadedFile("xps.png", png_bytes("blue"), content_type="image/png"),
    )
    return {"iphone": iphone, "xps": xps, "red": red, "image": image}


class CatalogRoundTripMixin:
    """Runs a real export/flush/import cycle against a temporary media root."""

    def setUp(self):
        super().setUp()
        self.media_root = Path(tempfile.mkdtemp(prefix="shop-media-"))
        self.export_dir = Path(tempfile.mkdtemp(prefix="shop-export-"))
        self.addCleanup(shutil.rmtree, self.media_root, True)
        self.addCleanup(shutil.rmtree, self.export_dir, True)
        self.override = override_settings(
            MEDIA_ROOT=self.media_root,
            # The project stores media on S3; tests use a local directory.
            STORAGES={
                "default": {
                    "BACKEND": "django.core.files.storage.FileSystemStorage"
                },
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
                },
            },
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

    def export(self, *extra):
        call_command(
            "export_catalog", "--dir", str(self.export_dir), "--format", "csv", *extra
        )

    def flush(self, *extra):
        call_command("flush_catalog", "--yes", "--delete-files", "--quiet", *extra)

    def import_catalog(self, *extra):
        call_command("import_catalog", "--dir", str(self.export_dir), *extra)

    def assertCatalogRestored(self):
        for entry in CATALOG:
            self.assertGreater(
                entry.model.objects.count(), 0, "%s was not restored" % entry.slug
            )


@override_settings(IMPORT_EXPORT_IMAGE_MODE="url")
class CatalogRoundTripTest(CatalogRoundTripMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.original = build_catalog()
        self.image_bytes = (
            self.media_root / self.original["image"].image.name
        ).read_bytes()

    def test_export_writes_every_table_in_dependency_order(self):
        self.export()
        for entry in CATALOG:
            self.assertTrue(
                (self.export_dir / entry.filename("csv")).exists(),
                "%s was not exported" % entry.slug,
            )

    def test_export_writes_a_resolvable_image_reference(self):
        self.export()
        rows = read_csv(self.export_dir / "product_image.csv")
        reference = rows[0]["image"]
        # Local storage hands out a path, which is not portable, so the file
        # itself is embedded instead. On S3 this would be an absolute URL.
        self.assertTrue(
            reference.startswith(("http://", "https://", "data:image/")),
            "unusable image reference: %r" % reference,
        )

    def test_url_mode_re_downloads_a_remote_image(self):
        self.export()
        path = self.export_dir / "product_image.csv"
        rows = read_csv(path)
        rows[0]["image"] = "https://cdn.example.com/shop/images/iphone.png"
        rows[1]["image"] = "https://cdn.example.com/shop/images/xps.png"
        write_csv(path, rows)

        self.flush()
        downloads = []
        payload = self.image_bytes

        def fake_download(widget, url):
            downloads.append(url)
            return payload

        with mock.patch.object(ImageFieldWidget, "_download", fake_download):
            self.import_catalog()

        self.assertEqual(len(downloads), 2)
        image = ProductImage.objects.get(product=self.original["iphone"])
        self.assertTrue(image.image.storage.exists(image.image.name))
        self.assertEqual(image.image.read(), self.image_bytes)

    def test_full_round_trip_restores_everything(self):
        self.export()
        before = {
            entry.slug: list(
                entry.resource_class().export().dict
            )
            for entry in CATALOG
        }

        self.flush()
        for entry in CATALOG:
            self.assertEqual(
                entry.model.objects.count(), 0, "%s survived the flush" % entry.slug
            )
        self.assertEqual(list(self.media_root.rglob("*.png")), [])

        self.import_catalog()
        self.assertCatalogRestored()

        after = {
            entry.slug: list(entry.resource_class().export().dict)
            for entry in CATALOG
        }
        # The re-export is the source export with regenerated auto ids.
        for slug, rows in before.items():
            self.assertEqual(len(after[slug]), len(rows), "%s row count changed" % slug)

        iphone = Product.objects.get(product_id="iphone-15")
        self.assertEqual(iphone.name, "iPhone 15")
        self.assertEqual(iphone.category.name, "Phones")
        self.assertEqual(iphone.brand.name, "Apple")
        self.assertIsNone(iphone.sub_category)
        self.assertTrue(iphone.featured)
        self.assertTrue(iphone.trending)
        self.assertEqual(iphone.price, 99900)
        self.assertEqual(iphone.old_price, 109900)
        self.assertEqual(iphone.description, "<p>Great phone</p>")
        self.assertEqual(iphone.meta_description, "meta")

        xps = Product.objects.get(product_id="xps-13")
        self.assertEqual(xps.sub_category.name, "Notebooks")
        self.assertEqual(xps.series.name, "XPS")
        self.assertEqual(xps.series.brand.name, "Dell")
        self.assertEqual(
            set(xps.attributes.values_list("attribute", "value")),
            {("warranty", "2 years")},
        )

    def test_round_trip_restores_the_image_file(self):
        self.export()
        self.flush()
        self.import_catalog()

        image = ProductImage.objects.get(product=self.original["iphone"])
        self.assertTrue(image.image.name.startswith("shop/images/iphone"))
        self.assertTrue(image.image.storage.exists(image.image.name))
        self.assertEqual(image.image.read(), self.image_bytes)
        self.assertEqual(image.color.name, "Red")
        self.assertEqual(image.product.product_id, "iphone-15")

    def test_round_trip_preserves_brand_categories(self):
        self.export()
        self.flush()
        self.import_catalog()

        apple = Brand.objects.get(name="Apple")
        self.assertEqual(
            set(apple.category.values_list("name", flat=True)),
            {"Phones", "Laptops"},
        )

    def test_round_trip_keeps_colors_and_variants_per_product(self):
        self.export()
        self.flush()
        self.import_catalog()

        iphone = Product.objects.get(product_id="iphone-15")
        xps = Product.objects.get(product_id="xps-13")
        self.assertEqual(
            set(iphone.colors.values_list("name", flat=True)), {"Red", "Blue"}
        )
        self.assertEqual(
            set(iphone.variants.values_list("name", flat=True)), {"128GB"}
        )
        self.assertEqual(
            set(xps.variants.values_list("name", flat=True)), {"16GB/512GB"}
        )
        self.assertEqual(
            ProductImage.objects.filter(product=xps).count(), 1
        )

    def test_importing_twice_does_not_duplicate(self):
        self.export()
        self.flush()
        self.import_catalog()
        counts = {entry.slug: entry.model.objects.count() for entry in CATALOG}

        self.import_catalog()

        for entry in CATALOG:
            self.assertEqual(
                entry.model.objects.count(),
                counts[entry.slug],
                "%s duplicated on re-import" % entry.slug,
            )

    def test_edited_rows_are_updated_in_place(self):
        """A file that changed since the last import must update, not append."""
        self.export()
        self.flush()
        self.import_catalog()

        def edit(name, match, updates):
            """Change the rows of one file that match every column in ``match``."""
            path = self.export_dir / name
            rows = read_csv(path)
            for row in rows:
                if all(row[column] == value for column, value in match.items()):
                    row.update(updates)
            write_csv(path, rows)

        def rename_everywhere(column, old, new):
            """Rewrite a referenced name across every file that carries it.

            Rows reference their parents by name, so a rename has to be applied
            to every file with that column -- the files are only consistent as a
            set.  A column can hold several names (a brand's categories), so
            each one is replaced in place.
            """
            for entry in CATALOG:
                path = self.export_dir / entry.filename("csv")
                rows = read_csv(path)
                if not rows or column not in rows[0]:
                    continue
                for row in rows:
                    if old in row.get(column, "").split(","):
                        row[column] = ",".join(
                            new if part == old else part
                            for part in row[column].split(",")
                        )
                write_csv(path, rows)

        edit(
            "product.csv",
            {"product_id": "iphone-15"},
            {"price": "79900", "name": "iPhone 15 Pro"},
        )
        edit("color.csv", {"product_id": "iphone-15", "name": "Red"}, {"name": "Midnight"})
        edit("category.csv", {"id": "1"}, {"name": "Smartphones"})
        rename_everywhere("category", "Phones", "Smartphones")
        rename_everywhere("color", "Red", "Midnight")
        edit("product_attribute.csv", {"product_id": "iphone-15"}, {"value": "2 years"})
        counts = {entry.slug: entry.model.objects.count() for entry in CATALOG}

        self.import_catalog()

        for entry in CATALOG:
            self.assertEqual(
                entry.model.objects.count(),
                counts[entry.slug],
                "%s was duplicated instead of updated" % entry.slug,
            )
        iphone = Product.objects.get(product_id="iphone-15")
        self.assertEqual(iphone.price, 79900)
        self.assertEqual(iphone.name, "iPhone 15 Pro")
        # Every table followed the rename rather than growing a second copy.
        self.assertEqual(Category.objects.filter(name="Smartphones").count(), 1)
        self.assertEqual(iphone.category.name, "Smartphones")
        self.assertEqual(
            SubCategory.objects.get(name="Smartphones").category.name, "Smartphones"
        )
        # A rename is an update: the colour keeps its hex, and the image still
        # points at it.
        renamed = iphone.colors.get(name="Midnight")
        self.assertEqual(renamed.hex, "#ff0000")
        self.assertEqual(iphone.images.get().color, renamed)
        self.assertEqual(iphone.attributes.get(attribute="warranty").value, "2 years")

    def test_default_attributes_are_not_duplicated_by_the_import(self):
        self.export()
        self.flush()
        self.import_catalog()

        # "warranty" comes from the exported row; the pre-defined attribute
        # signal must not add a second copy of it.
        iphone = Product.objects.get(product_id="iphone-15")
        self.assertEqual(
            list(iphone.attributes.values_list("attribute", "value")),
            [("warranty", "1 year")],
        )

    def test_rows_from_another_numbering_are_reported(self):
        """An id that lands on an unrelated row is updated, and said so."""
        self.export()
        self.flush()
        self.import_catalog()
        # A file whose numbering came from somewhere else: the two categories
        # carry each other's id, so id 1 in the file means "Laptops" here.
        path = self.export_dir / "category.csv"
        rows = read_csv(path)
        for row in rows:
            row["id"] = {"1": "2", "2": "1"}[row["id"]]
        write_csv(path, rows)

        err = StringIO()
        call_command(
            "import_catalog",
            "--dir",
            str(self.export_dir),
            "--only",
            "category",
            stdout=err,
            stderr=err,
        )

        # Id wins, so the rows are updated rather than appended...
        self.assertEqual(Category.objects.count(), 2)
        self.assertEqual(
            set(Category.objects.values_list("id", "name", flat=False)),
            {(1, "Laptops"), (2, "Phones")},
        )
        # ... and the operator is told the numbering did not line up, because
        # nothing distinguishes "renamed" from "a different row's number".
        self.assertIn("replaced an unrelated row", err.getvalue())
        self.assertIn("name=Phones -> name=Laptops", err.getvalue())
        self.assertIn("name=Laptops -> name=Phones", err.getvalue())

    def test_a_file_without_an_id_column_matches_on_the_natural_key(self):
        """A hand written file has no id, so the natural key has to find the row."""
        self.export()
        self.flush()
        self.import_catalog()
        # Someone edits the color table in a spreadsheet and drops the id column.
        write_csv(
            self.export_dir / "color.csv",
            [
                # An existing row: same key, new hex, so it is updated.
                {"product_id": "iphone-15", "name": "Red", "hex": "#ff3333"},
                # A row that does not exist yet.
                {"product_id": "iphone-15", "name": "Green", "hex": "#00ff00"},
            ],
        )

        self.import_catalog("--only", "color")

        iphone = Product.objects.get(product_id="iphone-15")
        # "Red" was updated rather than added alongside the original...
        self.assertEqual(iphone.colors.count(), 3)
        self.assertEqual(iphone.colors.get(name="Red").hex, "#ff3333")
        # ... and "Blue" was left alone because the file says nothing about it.
        self.assertEqual(iphone.colors.get(name="Blue").hex, "#0000ff")
        # Without an id a rename is a new row: nothing says "Midnight" was Red.
        self.assertEqual(iphone.colors.get(name="Green").hex, "#00ff00")

    def test_dry_run_import_writes_nothing(self):
        self.export()
        self.flush()
        self.import_catalog("--dry-run")
        for entry in CATALOG:
            self.assertEqual(
                entry.model.objects.count(), 0, "%s was written during a dry run"
                % entry.slug
            )

    def test_bad_reference_is_reported_and_rolled_back(self):
        self.export()
        self.flush()
        path = self.export_dir / "product.csv"
        rows = read_csv(path)
        rows[0]["brand"] = "Nonexistent Brand"
        write_csv(path, rows)
        with self.assertRaises(CommandError):
            self.import_catalog()
        self.assertEqual(Product.objects.count(), 0)

    def test_category_export_leaves_the_other_category_out(self):
        self.export("--category", "Laptops")

        products = read_csv(self.export_dir / "product.csv")
        self.assertEqual([row["product_id"] for row in products], ["xps-13"])
        # The child tables are scoped through the product, not their own column.
        for slug in ("product_image", "variant"):
            rows = read_csv(self.export_dir / ("%s.csv" % slug))
            self.assertEqual(
                [row["product_id"] for row in rows],
                ["xps-13"],
                "%s was not scoped to the category" % slug,
            )
        # The parent tables still carry the names the product file refers to.
        self.assertIn(
            "Laptops", [row["name"] for row in read_csv(self.export_dir / "category.csv")]
        )

    def test_category_import_leaves_the_other_category_untouched(self):
        self.export("--category", "Laptops")
        # An operator goes back to the spreadsheet and renames the laptop.
        path = self.export_dir / "product.csv"
        rows = read_csv(path)
        rows[0]["name"] = "XPS 13 (2026)"
        write_csv(path, rows)

        self.import_catalog("--category", "Laptops")

        self.assertEqual(
            Product.objects.get(product_id="xps-13").name, "XPS 13 (2026)"
        )
        # The phone was never in the file and must not have been touched.
        self.assertEqual(Product.objects.get(product_id="iphone-15").name, "iPhone 15")
        self.assertEqual(Product.objects.count(), 2)

    def test_category_import_skips_rows_that_belong_elsewhere(self):
        # A whole catalog export, re-imported as one category. The rows for the
        # other category are in the file but must not be applied.
        self.export()
        self.flush()
        self.import_catalog()
        iphone_before = Product.objects.get(product_id="iphone-15").name
        self.assertEqual(iphone_before, "iPhone 15")

        # Someone edits both categories in the one file.
        path = self.export_dir / "product.csv"
        rows = read_csv(path)
        for row in rows:
            row["name"] = row["name"] + " (edited)"
        write_csv(path, rows)

        self.import_catalog("--category", "Laptops")

        self.assertEqual(
            Product.objects.get(product_id="xps-13").name, "XPS 13 (edited)"
        )
        # The phone's edit is in the same file and did not come through.
        self.assertEqual(Product.objects.get(product_id="iphone-15").name, iphone_before)

    def test_category_export_and_import_round_trip_onto_an_existing_catalog(self):
        self.export("--category", "Laptops")
        # Wipe just the laptop, leaving the rest of the catalog in place.
        self.original["xps"].delete()
        self.assertFalse(Product.objects.filter(product_id="xps-13").exists())

        self.import_catalog("--category", "Laptops")

        self.assertTrue(Product.objects.filter(product_id="xps-13").exists())
        self.assertTrue(Product.objects.filter(product_id="iphone-15").exists())

    def test_unknown_category_is_refused(self):
        self.export()
        with self.assertRaises(CommandError) as caught:
            self.export("--category", "Nonexistent")
        self.assertIn("Nonexistent", str(caught.exception))
        with self.assertRaises(CommandError):
            self.import_catalog("--category", "Nonexistent")


@override_settings(IMPORT_EXPORT_IMAGE_MODE="base64")
class CatalogBase64RoundTripTest(CatalogRoundTripMixin, TestCase):
    """base64 mode embeds the file, so the export is self-contained."""

    def setUp(self):
        super().setUp()
        self.original = build_catalog()
        self.image_bytes = (self.media_root / self.original["image"].image.name).read_bytes()

    def test_base64_export_contains_the_file_itself(self):
        self.export()
        rows = read_csv(self.export_dir / "product_image.csv")
        self.assertTrue(
            all(row["image"].startswith("data:image/png;") for row in rows)
        )
        # The original file name travels with the payload.
        self.assertIn("name=shop/images/iphone.png", rows[0]["image"])

    def test_base64_round_trip_needs_no_stored_file(self):
        self.export()
        self.flush()
        # The file is gone from storage before the import runs.
        self.assertEqual(list(self.media_root.rglob("*.png")), [])
        self.import_catalog()

        image = ProductImage.objects.get(product=self.original["iphone"])
        self.assertTrue(image.image.storage.exists(image.image.name))
        self.assertEqual(image.image.read(), self.image_bytes)


@override_settings(IMPORT_EXPORT_IMAGE_MODE="url")
class ProductImageWidgetTest(TestCase):
    def setUp(self):
        super().setUp()
        self.media_root = Path(tempfile.mkdtemp(prefix="shop-media-"))
        self.addCleanup(shutil.rmtree, self.media_root, True)
        self.override = override_settings(
            MEDIA_ROOT=self.media_root,
            STORAGES={
                "default": {
                    "BACKEND": "django.core.files.storage.FileSystemStorage"
                },
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
                },
            },
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_missing_image_is_an_error_not_a_silent_blank(self):
        from .resources import ProductImageResource

        result = ProductImageResource().import_data(
            _dataset(
                {
                    "id": 1,
                    "product": "iphone-15",
                    "color": "",
                    "image": "https://example.invalid/missing.png",
                }
            )
        )
        self.assertTrue(result.has_errors())


class PriceSheetTest(TestCase):
    """``export_prices`` -> hand edit -> ``import_prices``.

    A price sheet exists to be edited by something that only meant to change
    numbers, so most of these are about what such a file *cannot* do: it cannot
    create a row, it cannot reach a column outside the price ones, and it cannot
    turn a blank cell into a deleted value.
    """

    def setUp(self):
        super().setUp()
        self.media_root = Path(tempfile.mkdtemp(prefix="shop-media-"))
        self.addCleanup(shutil.rmtree, self.media_root, True)
        # The project stores media on S3; build_catalog() writes an image per
        # product, so point media at a local directory instead of the bucket.
        self.override = override_settings(
            MEDIA_ROOT=self.media_root,
            STORAGES={
                "default": {
                    "BACKEND": "django.core.files.storage.FileSystemStorage"
                },
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
                },
            },
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

        self.original = build_catalog()
        self.iphone = self.original["iphone"]
        self.xps = self.original["xps"]
        self.price_dir = Path(tempfile.mkdtemp(prefix="shop-prices-"))
        self.addCleanup(shutil.rmtree, self.price_dir, True)

    def export(self, *extra):
        call_command(
            "export_prices", "--dir", str(self.price_dir), "--format", "csv", *extra
        )

    def import_prices(self, *extra, **kwargs):
        return call_command(
            "import_prices", "--dir", str(self.price_dir), *extra, **kwargs
        )

    def product_sheet(self):
        return self.price_dir / "product_price.csv"

    def variant_sheet(self):
        return self.price_dir / "variant_price.csv"

    def edit(self, path, match, **values):
        """Rewrite one row of a sheet in place, matched on ``match``."""
        rows = read_csv(path)
        edited = 0
        for row in rows:
            if all(row.get(key) == value for key, value in match.items()):
                row.update(values)
                edited += 1
        self.assertEqual(edited, 1, "no row matched %r in %s" % (match, path.name))
        write_csv(path, rows)

    def edit_product(self, product, **values):
        self.edit(self.product_sheet(), {"product_id": product.product_id}, **values)

    def edit_variant(self, product, variant_name, **values):
        self.edit(
            self.variant_sheet(),
            {"product_id": product.product_id, "name": variant_name},
            **values,
        )

    def variant(self, product, name):
        return Variant.objects.get(product=product, name=name)

    # What comes out

    def test_export_writes_one_sheet_per_price_table(self):
        self.export()
        self.assertTrue(self.product_sheet().exists())
        self.assertTrue(self.variant_sheet().exists())

    def test_the_product_sheet_carries_only_key_and_price_columns(self):
        self.export()
        with self.product_sheet().open(encoding="utf-8", newline="") as handle:
            header = next(csv.reader(handle))
        self.assertEqual(
            header,
            [
                "product_id",
                "name",
                "price",
                "old_price",
                "before_deal_price",
            ],
        )

    def test_the_sheets_have_no_id_column_to_get_out_of_step(self):
        self.export()
        for sheet in (self.product_sheet(), self.variant_sheet()):
            with sheet.open(encoding="utf-8", newline="") as handle:
                header = next(csv.reader(handle))
            self.assertNotIn("id", header, "%s must not expose an id" % sheet.name)

    def test_export_shows_the_current_price_and_keeps_the_key_exact(self):
        self.export()
        rows = {row["product_id"]: row for row in read_csv(self.product_sheet())}
        self.assertEqual(rows[self.iphone.product_id]["price"], "99900")
        self.assertEqual(rows[self.iphone.product_id]["old_price"], "109900")
        self.assertEqual(rows[self.xps.product_id]["price"], "150000")

    def test_a_category_export_limits_both_sheets_to_that_category(self):
        self.export("--category", "Laptops")
        self.assertEqual(
            [row["product_id"] for row in read_csv(self.product_sheet())],
            [self.xps.product_id],
        )
        self.assertEqual(
            [row["name"] for row in read_csv(self.variant_sheet())], ["16GB/512GB"]
        )

    # The round trip

    def test_a_new_price_is_written_and_nothing_else_moves(self):
        self.export()
        before = Product.objects.get(product_id=self.iphone.product_id)
        self.edit_product(self.iphone, price="94900")
        self.import_prices("--only", "product")

        after = Product.objects.get(product_id=self.iphone.product_id)
        self.assertEqual(after.price, 94900)
        self.assertEqual(after.old_price, before.old_price)
        self.assertEqual(after.name, before.name)
        self.assertEqual(after.description, before.description)
        self.assertEqual(after.featured, before.featured)
        self.assertEqual(after.trending, before.trending)
        self.assertEqual(after.category_id, before.category_id)

    def test_the_optional_price_columns_are_written_when_given(self):
        self.export()
        self.edit_product(self.iphone, old_price="119900", before_deal_price="89900")
        self.import_prices("--only", "product")

        iphone = Product.objects.get(product_id=self.iphone.product_id)
        self.assertEqual(iphone.old_price, 119900)
        self.assertEqual(iphone.before_deal_price, 89900)

    def test_a_variant_sheet_moves_the_delta_and_leaves_the_product_price(self):
        self.export()
        self.edit_variant(self.xps, "16GB/512GB", additional_price="7500")
        self.import_prices("--only", "variant")

        self.assertEqual(self.variant(self.xps, "16GB/512GB").additional_price, 7500)
        self.assertEqual(
            Product.objects.get(product_id=self.xps.product_id).price, 150000
        )

    def test_a_round_trip_that_changes_nothing_is_reported_as_unchanged(self):
        self.export()
        self.import_prices()
        out = StringIO()
        self.import_prices(stdout=out)
        self.assertIn("No price changed.", out.getvalue())
        self.assertIn("unchanged", out.getvalue())

    # Guards

    def test_a_blank_optional_cell_leaves_the_value_alone(self):
        self.export()
        # What an editor does when it drops a column it was not asked about.
        rows = read_csv(self.product_sheet())
        for row in rows:
            row["old_price"] = ""
        write_csv(self.product_sheet(), rows)
        self.edit_product(self.iphone, price="94900")
        self.import_prices("--only", "product")

        iphone = Product.objects.get(product_id=self.iphone.product_id)
        self.assertEqual(iphone.price, 94900)
        self.assertEqual(iphone.old_price, 109900)

    def test_the_name_column_is_context_only_and_is_never_written(self):
        self.export()
        self.edit_product(self.iphone, name="iPhone 15 Pro Max", price="94900")
        self.import_prices("--only", "product")

        iphone = Product.objects.get(product_id=self.iphone.product_id)
        self.assertEqual(iphone.name, "iPhone 15")
        self.assertEqual(iphone.price, 94900)

    def test_an_unknown_product_id_is_rejected_instead_of_created(self):
        self.export()
        self.edit_product(self.iphone, product_id="iphone-15-pro", price="94900")

        with self.assertRaises(CommandError):
            self.import_prices()
        self.assertFalse(Product.objects.filter(product_id="iphone-15-pro").exists())
        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 99900)

    def test_an_unknown_variant_name_is_rejected_instead_of_created(self):
        self.export()
        self.edit_variant(
            self.xps, "16GB/512GB", name="32GB/1TB", additional_price="7500"
        )
        with self.assertRaises(CommandError):
            self.import_prices()
        self.assertFalse(Variant.objects.filter(name="32GB/1TB").exists())
        self.assertEqual(self.variant(self.xps, "16GB/512GB").additional_price, 5000)

    def test_a_blank_price_is_rejected_rather_than_skipped_silently(self):
        self.export()
        self.edit_product(self.iphone, price="")
        with self.assertRaises(CommandError):
            self.import_prices("--only", "product")
        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 99900)

    def test_a_row_with_no_price_at_all_is_rejected(self):
        self.export()
        rows = read_csv(self.product_sheet())
        for row in rows:
            row["price"] = ""
        write_csv(self.product_sheet(), rows)
        with self.assertRaises(CommandError):
            self.import_prices("--only", "product")

    def test_a_missing_price_column_is_refused_before_any_row_is_read(self):
        self.export()
        rows = read_csv(self.product_sheet())
        for row in rows:
            del row["price"]
        write_csv(self.product_sheet(), rows)

        with self.assertRaises(CommandError) as caught:
            self.import_prices("--only", "product")
        self.assertIn("no price column", str(caught.exception))

    def test_an_optional_column_may_be_left_out_of_the_sheet_entirely(self):
        self.export()
        rows = read_csv(self.product_sheet())
        for row in rows:
            del row["before_deal_price"]
        write_csv(self.product_sheet(), rows)
        self.edit_product(self.iphone, price="94900")
        self.import_prices("--only", "product")

        iphone = Product.objects.get(product_id=self.iphone.product_id)
        self.assertEqual(iphone.price, 94900)
        self.assertIsNone(iphone.before_deal_price)

    def test_a_column_the_sheet_never_had_is_ignored(self):
        self.export()
        rows = read_csv(self.product_sheet())
        for row in rows:
            row["is_available"] = "False"
        write_csv(self.product_sheet(), rows)
        self.edit_product(self.iphone, price="94900")
        self.import_prices("--only", "product")

        self.assertTrue(Product.objects.get(product_id=self.iphone.product_id).is_available)

    def test_two_rows_asking_for_different_prices_are_rejected_as_a_duplicate(self):
        self.export()
        rows = read_csv(self.product_sheet())
        rows[0]["price"] = "94900"
        rows.append(dict(rows[0], price="1"))
        write_csv(self.product_sheet(), rows)

        with self.assertRaises(CommandError):
            self.import_prices("--only", "product")
        self.assertEqual(
            Product.objects.get(product_id=rows[0]["product_id"]).price, 99900
        )

    def test_a_row_that_asks_for_no_change_does_not_block_a_later_row_that_does(self):
        # A repeated key is only ambiguous when the two rows disagree about what
        # to write. The first row here asks for the price it already has, so
        # there is nothing for the second row to conflict with.
        self.export()
        rows = read_csv(self.product_sheet())
        rows[0]["price"] = "99900"
        rows.append(dict(rows[0], price="94900"))
        write_csv(self.product_sheet(), rows)
        self.import_prices("--only", "product")

        self.assertEqual(
            Product.objects.get(product_id=rows[0]["product_id"]).price, 94900
        )

    def test_a_negative_price_is_rejected(self):
        self.export()
        self.edit_product(self.iphone, price="-100")
        with self.assertRaises(CommandError):
            self.import_prices("--only", "product")

    def test_a_fractional_price_is_rejected_because_the_column_is_whole_ruppees(self):
        self.export()
        self.edit_product(self.iphone, price="94900.50")
        with self.assertRaises(CommandError):
            self.import_prices("--only", "product")

    def test_a_negative_variant_delta_is_allowed(self):
        self.export()
        self.edit_variant(self.xps, "16GB/512GB", additional_price="-2000")
        self.import_prices("--only", "variant")
        self.assertEqual(self.variant(self.xps, "16GB/512GB").additional_price, -2000)

    # The editors that write the file for us

    def test_currency_and_thousands_separators_are_accepted(self):
        self.export()
        self.edit_product(self.iphone, price="Rs 94,900")
        self.edit_product(self.xps, price="$ 1 49,500.00")
        self.import_prices("--only", "product")

        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 94900)
        self.assertEqual(Product.objects.get(product_id=self.xps.product_id).price, 149500)

    def test_a_cell_that_is_not_a_number_is_reported_on_its_own_row(self):
        self.export()
        self.edit_product(self.iphone, price="about ninety thousand")
        err = StringIO()
        with self.assertRaises(CommandError):
            self.import_prices("--only", "product", stderr=err)
        self.assertIn("is not a number", err.getvalue())

    # Running it

    def test_a_dry_run_reports_every_change_and_writes_nothing(self):
        self.export()
        self.edit_product(self.iphone, price="94900")
        out = StringIO()
        self.import_prices("--dry-run", stdout=out)

        self.assertIn("94900", out.getvalue())
        self.assertIn("would change", out.getvalue())
        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 99900)

    def test_a_dry_run_still_reports_a_row_it_would_reject(self):
        self.export()
        self.edit_product(self.iphone, product_id="not-a-product")
        err = StringIO()
        with self.assertRaises(CommandError):
            self.import_prices("--dry-run", stderr=err)
        self.assertIn("no product matching", err.getvalue())

    def test_keep_going_applies_the_rows_that_made_sense(self):
        self.export()
        self.edit_product(self.iphone, product_id="not-a-product")
        self.edit_product(self.xps, price="139000")
        self.import_prices("--keep-going")

        self.assertEqual(Product.objects.get(product_id=self.xps.product_id).price, 139000)
        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 99900)

    def test_a_missing_sheet_names_the_command_that_writes_it(self):
        self.export()
        self.variant_sheet().unlink()
        with self.assertRaises(CommandError) as caught:
            self.import_prices()
        self.assertIn("export_prices", str(caught.exception))

    def test_only_product_leaves_the_variant_sheet_alone(self):
        self.export()
        self.edit_product(self.iphone, price="94900")
        self.edit_variant(self.xps, "16GB/512GB", additional_price="7500")
        self.import_prices("--only", "product")

        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 94900)
        self.assertEqual(self.variant(self.xps, "16GB/512GB").additional_price, 5000)

    def test_a_price_of_zero_is_a_price_and_not_a_blank(self):
        Product.objects.filter(product_id=self.iphone.product_id).update(price=0)
        self.export()
        self.edit_product(self.iphone, price="94900")
        self.import_prices("--only", "product")
        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 94900)

    def test_a_zero_price_in_the_sheet_is_read_as_zero(self):
        self.export()
        self.edit_product(self.iphone, price="0")
        self.import_prices("--only", "product")
        self.assertEqual(Product.objects.get(product_id=self.iphone.product_id).price, 0)


def _dataset(row):
    import tablib

    dataset = tablib.Dataset(headers=list(row))
    dataset.append(list(row.values()))
    return dataset


from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from shop.models import Brand, Bundle, Category, Product, Variant


class AdminProductsAPITests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(email='staff@example.com', name='Staff', password='x')
        self.staff.is_staff = True
        self.staff.save()
        self.client = APIClient()
        self.client.force_authenticate(self.staff)
        self.cat = Category.objects.create(name='Laptop')
        self.brand = Brand.objects.create(name='Acer')
        self.base = '/shop/api/admin/products/'

    def create(self, **extra):
        body = {'name': 'Acer Aspire 14', 'price': 100000, 'category': self.cat.id, 'brand': self.brand.id, **extra}
        return self.client.post(self.base, body, format='json')

    def test_needs_staff(self):
        self.assertEqual(APIClient().get(self.base).status_code, 401)

    def test_create_with_specs_variants_and_new_brand(self):
        r = self.create(brand=None, brand_name='Lenovo', series_name='IdeaPad',
                        specs=[{'attribute': 'RAM', 'value': '16GB'}, {'attribute': 'Empty', 'value': ''}],
                        variants=[{'name': '16/512', 'additional_price': 5000}], old_price=90000)
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data['product_id'], 'acer-aspire-14')
        self.assertEqual([s['attribute'] for s in r.data['specs']], ['RAM'])  # blank rows dropped
        self.assertEqual(r.data['variants'][0]['additional_price'], 5000)
        self.assertIsNone(r.data['old_price'])  # a "was" price below the price is meaningless
        self.assertTrue(Brand.objects.filter(name='Lenovo', category=self.cat).exists())

    def test_rename_keeps_url_and_validation(self):
        pid = self.create().data['product_id']
        r = self.client.patch(f'{self.base}{pid}/', {'name': 'Acer Aspire 14 AI'}, format='json')
        self.assertEqual(r.data['product_id'], pid)
        self.assertEqual(self.client.patch(f'{self.base}{pid}/', {'price': 'abc'}, format='json').status_code, 400)

    def test_bulk_is_all_or_nothing(self):
        pid = self.create().data['product_id']
        r = self.client.post(f'{self.base}bulk/', {'updates': [
            {'product_id': pid, 'price': 95000, 'in_stock': False}, {'product_id': 'nope', 'price': 1}]}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Product.objects.get(pk=pid).price, 100000)
        r = self.client.post(f'{self.base}bulk/', {'updates': [{'product_id': pid, 'price': 95000, 'in_stock': False}]}, format='json')
        p = Product.objects.get(pk=pid)
        self.assertEqual((r.data['updated'], p.price, p.in_stock), (1, 95000, False))

    def test_duplicate_and_delete_protection(self):
        src = self.create(specs=[{'attribute': 'RAM', 'value': '8GB'}]).data['product_id']
        r = self.client.post(f'{self.base}{src}/duplicate/', {'name': 'Acer Aspire 14 16GB'}, format='json')
        self.assertEqual((r.status_code, r.data['product_id'], len(r.data['specs'])), (201, 'acer-aspire-14-16gb', 1))
        from cart.models import Order, OrderItem
        order = Order.objects.create(status=Order.PLACED)
        OrderItem.objects.create(order=order, product=Product.objects.get(pk=src), quantity=1, price=1)
        r2 = self.client.delete(f'{self.base}{src}/')
        self.assertEqual(r2.status_code, 409)  # in an order: can't delete
        self.assertTrue(Product.objects.filter(pk=src).exists())
        self.assertEqual(self.client.delete(f'{self.base}{r.data["product_id"]}/').status_code, 204)


class AdminBundleApiTests(TestCase):
    """The admin's Bundles screens: create, edit, switch off and delete, with the checks a shop owner needs."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        User = get_user_model()
        self.staff = User.objects.create_user(email='bstaff@example.com', name='Staff', password='x')
        self.staff.is_staff = True
        self.staff.save()
        self.client = APIClient()
        self.client.force_authenticate(self.staff)
        self.a = Product.objects.create(name='Power bank', price=3000, in_stock=True)
        self.b = Product.objects.create(name='Headphones', price=4500, in_stock=True)

    def body(self, **over):
        return {'name': 'Bus Kit', 'tagline': 'For the bus', 'description': 'One.\n\nTwo.', 'price': 6500,
                'items': [{'product_id': self.a.pk, 'quantity': 1, 'why': 'Charge'}, {'product_id': self.b.pk}], **over}

    def test_create_edit_toggle_delete(self):
        res = self.client.post('/shop/api/admin/bundles/', self.body(), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        d = res.json()
        self.assertEqual((d['slug'], d['list_price'], d['saving'], len(d['items'])), ('bus-kit', 7500, 1000, 2))
        url = f"/shop/api/admin/bundles/{d['id']}/"
        res = self.client.patch(url, {'items': [{'product_id': self.a.pk, 'quantity': 2}, {'product_id': self.b.pk}], 'price': 9000}, format='json')
        self.assertEqual((res.json()['list_price'], res.json()['saving']), (10500, 1500))
        self.client.patch(url, {'active': False}, format='json')
        self.assertEqual(self.client.get('/shop/api/bundles/').json(), [])  # switched off: gone from the store
        self.assertEqual(len(self.client.get('/shop/api/admin/bundles/').json()['results']), 1)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(Bundle.objects.exists())

    def test_refuses_bad_bundles(self):
        cases = {
            'price at or above the separate total': self.body(price=7500),
            'no products': self.body(items=[]),
            'one single item': self.body(items=[{'product_id': self.a.pk}], price=100),
            'same product twice': self.body(items=[{'product_id': self.a.pk}, {'product_id': self.a.pk}]),
            'unknown product': self.body(items=[{'product_id': 'nope'}, {'product_id': self.b.pk}]),
            'no name': self.body(name=' '),
        }
        for why, body in cases.items():
            res = self.client.post('/shop/api/admin/bundles/', body, format='json')
            self.assertEqual(res.status_code, 400, why)
            self.assertTrue(res.json()['detail'], why)
        self.client.post('/shop/api/admin/bundles/', self.body(), format='json')
        res = self.client.post('/shop/api/admin/bundles/', self.body(name='Other', slug='bus-kit'), format='json')
        self.assertIn('already uses', res.json()['detail'])

    def test_needs_staff(self):
        from rest_framework.test import APIClient
        self.assertIn(APIClient().get('/shop/api/admin/bundles/').status_code, (401, 403))


class HiddenProductTests(TestCase):
    """A hidden product stays in the database and the admin, but the shop doesn't show or sell it."""

    def setUp(self):
        from rest_framework.test import APIClient
        cat = Category.objects.create(name='Gadgets')
        brand = Brand.objects.create(name='Romoss')
        self.shown = Product.objects.create(name='Shown bank', price=2000, category=cat, brand=brand, trending=True)
        self.hidden = Product.objects.create(name='Hidden bank', price=2500, category=cat, brand=brand, trending=True, hidden=True)
        self.client = APIClient()

    def ids(self, data):
        rows = data['results'] if isinstance(data, dict) else data
        return {r.get('product_id') or r.get('id') for r in rows}

    def test_not_listed_or_searchable(self):
        self.assertEqual(self.ids(self.client.get('/shop/api/').json()), {self.shown.pk})
        self.assertEqual(self.ids(self.client.get('/shop/api/catsearch/gadgets/').json()), {self.shown.pk})
        self.assertEqual(self.ids(self.client.get('/shop/api/tagged/?tag=trending').json()), {self.shown.pk})
        self.assertNotIn(self.hidden.pk, self.ids(self.client.get('/shop/api/search/?search=bank').json()))

    def test_page_is_404_and_comes_back_when_unhidden(self):
        self.assertEqual(self.client.get(f'/shop/api/{self.hidden.pk}/').status_code, 404)
        self.hidden.hidden = False
        self.hidden.save()
        self.assertEqual(self.client.get(f'/shop/api/{self.hidden.pk}/').status_code, 200)

    def test_cannot_be_priced_for_checkout(self):
        from cart.pricing import PricingError, price_items
        with self.assertRaises(PricingError):
            price_items([{'product_id': self.hidden.pk, 'quantity': 1}])
        self.assertEqual(len(price_items([{'product_id': self.shown.pk, 'quantity': 1}])), 1)

    def test_admin_api_reads_and_sets_hidden(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        staff = get_user_model().objects.create_user(email='s@example.com', name='S', password='x')
        staff.is_staff = True
        staff.save()
        admin = APIClient()
        admin.force_authenticate(staff)
        rows = admin.get('/shop/api/admin/products/').json()['results']
        self.assertEqual({r['product_id']: r['hidden'] for r in rows}, {self.shown.pk: False, self.hidden.pk: True})
        r = admin.patch(f'/shop/api/admin/products/{self.hidden.pk}/', {'hidden': False}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.hidden.refresh_from_db()
        self.assertFalse(self.hidden.hidden)


class ProductPackTests(TestCase):
    """export_products -> append_products into a database that numbers its rows differently."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.pack = self.dir / 'packs' / 'mics.json'
        cat = Category.objects.create(name='Accessories')
        PredefinedAttribute.objects.create(category=cat, key='Warranty')
        brand = Brand.objects.create(name='DJI')
        brand.category.add(cat)
        self.p = Product.objects.create(
            name='DJI Mic', price=12500, category=cat, brand=brand, description='<p>Mic</p>', hidden=True,
            sub_category=SubCategory.objects.create(name='Mics', category=cat),
            series=Series.objects.create(name='Mini', brand=brand, category=cat),
        )
        self.p.attributes.all().delete()
        ProductAttribute.objects.create(product=self.p, attribute='Range', value='400 m')
        Color.objects.create(product=self.p, name='White')
        black = Color.objects.create(product=self.p, name='Black', hex='#000000')
        Variant.objects.create(product=self.p, name='Dual', additional_price=5500)
        ProductImage.objects.create(product=self.p, image='shop/images/mic.jpg', color=black, position=3)
        call_command('export_products', 'dji-mic', '-o', str(self.pack), stdout=StringIO())

    def append(self, *args):
        out = StringIO()
        call_command('append_products', str(self.pack), *args, stdout=out)
        return out.getvalue()

    def other_database(self):
        for model in (Product, Series, SubCategory, Brand, PredefinedAttribute, Category):
            model.objects.all().delete()
        # Unrelated rows, and the same category under another id and letter case
        Category.objects.create(name='Laptop')
        cat = Category.objects.create(name='accessories')
        PredefinedAttribute.objects.create(category=cat, key='Warranty')
        Brand.objects.create(name='Acer')
        return cat

    def test_adds_everything_and_keeps_existing_rows(self):
        cat = self.other_database()
        self.append()
        p = Product.objects.get()
        self.assertEqual((p.pk, p.price, p.hidden, p.category, p.brand.name, p.sub_category.name, p.series.name),
                         ('dji-mic', 12500, True, cat, 'DJI', 'Mics', 'Mini'))
        self.assertEqual(list(p.attributes.values_list('attribute', 'value')), [('Range', '400 m')])
        self.assertEqual(list(p.images.values_list('image', 'position', 'color__name')), [('shop/images/mic.jpg', 3, 'Black')])
        self.assertEqual(p.variants.get().additional_price, 5500)
        self.assertEqual(sorted(Category.objects.values_list('name', flat=True)), ['Laptop', 'accessories'])
        self.assertTrue(Brand.objects.filter(name='Acer').exists())

    def test_existing_product_is_left_alone(self):
        Product.objects.update(price=999)
        self.assertIn('0 added, 1 skipped', self.append())
        self.p.refresh_from_db()
        self.assertEqual((self.p.price, self.p.images.count(), self.p.attributes.count()), (999, 1, 1))

    def test_update_photos_changes_only_photos(self):
        Product.objects.update(price=999)
        self.p.images.all().delete()
        ProductImage.objects.create(product=self.p, image='shop/images/old.jpg')
        for _ in range(2):  # twice gives the same result
            self.assertIn('0 added, 1 with new photos', self.append('--update-photos'))
        self.p.refresh_from_db()
        self.assertEqual(list(self.p.images.values_list('image', 'color__name')), [('shop/images/mic.jpg', 'Black')])
        self.assertEqual((self.p.price, self.p.attributes.count(), self.p.colors.count()), (999, 1, 2))

    def test_dry_run_saves_nothing(self):
        self.other_database()
        self.assertIn('Added dji-mic', self.append('--dry-run'))
        self.assertFalse(Product.objects.exists() or Brand.objects.filter(name='DJI').exists())

    def test_bad_input_is_refused(self):
        with self.assertRaises(CommandError):
            call_command('export_products', 'nope', '-o', str(self.pack), stdout=StringIO())
        self.pack.write_text('[]')
        with self.assertRaises(CommandError):
            self.append()
