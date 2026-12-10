"""Export the whole catalog as one file per table, in dependency order."""

from pathlib import Path

from django.core.management.base import BaseCommand

from shop.catalog import CATALOG, scoped_queryset

from ._catalog import (
    available_formats,
    get_format,
    resolve_category_or_error,
    write_file,
)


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
        category = resolve_category_or_error(options["category"])

        for entry in CATALOG:
            queryset = scoped_queryset(entry, category)
            dataset = (
                entry.resource_class().export(queryset)
                if queryset is not None
                else entry.resource_class().export()
            )
            data = export_format.export_data(dataset)
            path = directory / entry.filename(options["format"])
            write_file(path, data)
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
