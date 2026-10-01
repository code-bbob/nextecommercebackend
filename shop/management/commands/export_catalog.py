"""Export the whole catalog as one file per table, in dependency order."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from shop.catalog import CATALOG, resolve_category, scoped_queryset

from ._catalog import available_formats, get_format


class Command(BaseCommand):
    help = (
        "Export every catalog table to --dir as <table>.<format>. The files are "
        "written in dependency order so that flush_catalog + import_catalog can "
        "restore them.  --category narrows every table to one category."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dir",
            default="catalog_export",
            help="Directory to write the export files into (default: catalog_export).",
        )
        parser.add_argument(
            "--format",
            default="csv",
            help="File format: %s (default: csv)." % ", ".join(available_formats()),
        )
        parser.add_argument(
            "--category",
            help=(
                "Only export rows belonging to this category, by name or id.  Child "
                "tables (product_image, variant, ...) are scoped to the same "
                "products, and the parent tables carry the rows those rows refer to. "
                "Omit it to export the whole catalog."
            ),
        )

    def handle(self, *args, **options):
        export_format = get_format(options["format"])
        directory = Path(options["dir"])
        directory.mkdir(parents=True, exist_ok=True)
        category = self._resolve_category(options["category"])

        for entry in CATALOG:
            queryset = scoped_queryset(entry, category)
            dataset = (
                entry.resource_class().export(queryset)
                if queryset is not None
                else entry.resource_class().export()
            )
            data = export_format.export_data(dataset)
            path = directory / entry.filename(options["format"])
            self._write(path, data)
            self.stdout.write(
                self.style.SUCCESS(
                    "%-22s %6d rows -> %s" % (entry.slug, len(dataset), path)
                )
            )

        self.stdout.write("")
        if category is None:
            self.stdout.write("Exported %d tables to %s." % (len(CATALOG), directory))
            self.stdout.write("Restore with:")
            self.stdout.write(
                "  python manage.py flush_catalog --yes && "
                "python manage.py import_catalog --dir %s" % directory
            )
            return

        self.stdout.write("Exported %s only, to %s." % (category.name, directory))
        self.stdout.write(
            "Import on top of the existing catalog. Rows are matched on id, and "
            "--category keeps the other categories out:"
        )
        self.stdout.write(
            "  python manage.py import_catalog --dir %s --category %s"
            % (directory, category.name)
        )

    @staticmethod
    def _resolve_category(name):
        if not name:
            return None
        from shop.models import Category

        category = resolve_category(name)
        if category is None:
            raise CommandError(
                "No category matches %r. Existing categories: %s"
                % (
                    name,
                    ", ".join(
                        Category.objects.order_by("name").values_list("name", flat=True)
                    ),
                )
            )
        return category

    @staticmethod
    def _write(path, data):
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8")
