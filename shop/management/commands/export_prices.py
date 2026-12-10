"""Export the catalog as price sheets: the columns a price edit needs, and no others."""

from pathlib import Path

from django.core.management.base import BaseCommand
from tablib import Dataset

from shop.prices import PRICE_TABLES, export_rows, scoped_queryset

from ._catalog import (
    available_formats,
    get_format,
    resolve_category_or_error,
    write_file,
)


class Command(BaseCommand):
    help = (
        "Export product_price and variant_price: a sheet holding only product_id, "
        "name and the price columns, so it can be handed to something that edits "
        "numbers and read back without that being able to reach anything else. "
        "Import it with import_prices."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dir",
            default="price_export",
            help="Directory to write the price sheets into (default: price_export).",
        )
        parser.add_argument(
            "--format",
            default="csv",
            help="File format for the sheets (default: csv).",
        )
        parser.add_argument(
            "--category",
            help=(
                "Only export the rows belonging to this category, by name or id. "
                "Variants are narrowed to the same products, so the two sheets "
                "still line up. Omit it to export every product and variant."
            ),
        )

    def handle(self, *args, **options):
        directory = Path(options["dir"])
        directory.mkdir(parents=True, exist_ok=True)
        export_format = get_format(options["format"])
        category = resolve_category_or_error(options.get("category"))

        for table in PRICE_TABLES:
            rows = export_rows(table, scoped_queryset(table, category))
            path = directory / table.filename(options["format"])
            write_file(path, export_format.export_data(self._dataset(table, rows)))
            self.stdout.write(
                self.style.SUCCESS(
                    "%-22s %6d rows -> %s"
                    % ("%s price" % table.slug, len(rows), path)
                )
            )

        self.stdout.write("")
        if category is not None:
            self.stdout.write(
                "Exported %s only. The sheets do not carry the category, so an "
                "import is limited to the rows in these files either way."
                % category.name
            )
        self.stdout.write(
            "Edit only the price columns. Leave product_id, and the variant name, "
            "exactly as they are; a blank price cell leaves the price alone."
        )
        self.stdout.write("")
        self.stdout.write("Check what would change, then apply it:")
        self.stdout.write(
            "  python manage.py import_prices --dir %s --dry-run" % directory
        )
        self.stdout.write("  python manage.py import_prices --dir %s" % directory)

    @staticmethod
    def _dataset(table, rows):
        dataset = Dataset(headers=list(table.column_names))
        for row in rows:
            dataset.append([row[name] for name in table.column_names])
        return dataset