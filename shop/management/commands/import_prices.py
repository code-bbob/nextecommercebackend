"""Import a price sheet: write only the price columns, and only onto rows that exist.

The counterpart to ``export_prices``.  See :mod:`shop.prices` for the rules that
make a machine edited sheet safe here: a row must name a row that already
exists, a blank cell changes nothing, and no field outside the price columns is
reachable.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shop import importstate
from shop.prices import PRICE_TABLES, apply, plan

from ._catalog import get_format

MAX_REPORTED_ERRORS = 10


class Command(BaseCommand):
    help = (
        "Import a price sheet written by export_prices. Rows are matched on "
        "product_id (plus the variant name for a variant row) and must already "
        "exist: a row that matches nothing is reported, never created. Only the "
        "price columns are written, and a blank cell leaves that price alone."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dir",
            default="price_export",
            help="Directory holding the price sheets (default: price_export).",
        )
        parser.add_argument(
            "--format",
            default="csv",
            help="File format of the price sheets (default: csv).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report every price that would change without writing anything.",
        )
        parser.add_argument(
            "--only",
            action="append",
            default=[],
            metavar="TABLE",
            choices=sorted(table.slug for table in PRICE_TABLES),
            help=(
                "Only import the named sheet: %s. Defaults to both."
                % ", ".join(sorted(table.slug for table in PRICE_TABLES))
            ),
        )
        parser.add_argument(
            "--keep-going",
            action="store_true",
            help="Apply the rows that made sense instead of refusing the whole "
            "sheet when any row is rejected.",
        )

    def handle(self, *args, **options):
        directory = Path(options["dir"])
        if not directory.is_dir():
            raise CommandError("%s is not a directory." % directory)
        import_format = get_format(options["format"])
        tables = self._select(options["only"])
        dry_run = options["dry_run"]
        importstate.reset()

        plans = []
        for table in tables:
            path = directory / table.filename(options["format"])
            if not path.exists():
                raise CommandError(
                    "Missing %s. Run export_prices into %s first." % (path, directory)
                )
            plans.append(self._plan(table, path, import_format))

        self._report(plans, dry_run)

        rejected = [result.table.slug for result in plans if not result.ok]
        if rejected and not options["keep_going"]:
            raise CommandError(
                "%s had rows that were rejected and --keep-going was not given, so "
                "no price was changed. Fix the file and run again, or pass "
                "--keep-going to apply the rows that were fine."
                % ", ".join(rejected)
            )

        with importstate.dry_run_context(dry_run), transaction.atomic():
            apply(plans)
            if dry_run:
                # Undo what apply() just wrote, so a dry run reports the same
                # thing a real run would and leaves the catalog alone.
                transaction.set_rollback(True)

    @staticmethod
    def _select(only):
        if not only:
            return list(PRICE_TABLES)
        wanted = set(only)
        # Products first: a variant row is reported against a product that is
        # there, and the sheets are read in that order in the report too.
        return [table for table in PRICE_TABLES if table.slug in wanted]

    def _plan(self, table, path, import_format):
        with path.open(encoding="utf-8") as handle:
            try:
                dataset = import_format.create_dataset(handle.read())
            except Exception as error:
                raise CommandError("Could not read %s: %s" % (path, error))
        self._check_headers(table, path, dataset.headers)
        return plan(table, dataset.dict)

    @staticmethod
    def _check_headers(table, path, headers):
        """Refuse a sheet that cannot carry a row's key or its required price.

        Optional columns may be missing -- that is the same as leaving them
        blank.  A missing ``price`` would otherwise be reported once per row,
        which buries the one thing that is actually wrong with the file.
        """
        present = set(headers or ())
        required = set(table.key_columns)
        required |= {c.name for c in table.set_columns if c.required}
        missing = sorted(required - present)
        if missing:
            raise CommandError(
                "%s has no %s column. A price sheet needs %s; the optional "
                "columns (%s) may be left out."
                % (
                    path.name,
                    ", ".join(missing),
                    ", ".join(sorted(required)),
                    ", ".join(
                        name
                        for name in table.column_names
                        if name not in required
                    )
                    or "none",
                )
            )

    def _report(self, plans, dry_run):
        for result in plans:
            slug = "%s price" % result.table.slug
            line = "%-22s %6d row(s): %d to change, %d unchanged, %d rejected" % (
                slug,
                result.total_rows,
                len(result.changes),
                result.unchanged,
                len(result.problems),
            )
            if dry_run:
                line += "  [dry run]"
            self.stdout.write(
                self.style.WARNING(line) if result.problems else self.style.SUCCESS(line)
            )

            columns_by_name = result.table.set_columns_by_name
            for change in result.changes:
                self.stdout.write(
                    "  line %-4d %s: %s"
                    % (change.line, change.label, change.describe(columns_by_name))
                )

            shown = 0
            for problem in result.problems:
                if shown >= MAX_REPORTED_ERRORS:
                    self.stderr.write(
                        "  ... %d more rejected row(s) in %s not shown."
                        % (len(result.problems) - shown, slug)
                    )
                    break
                self.stderr.write("  line %-4d %s" % (problem.line, problem.message))
                shown += 1

        self.stdout.write("")
        changes = sum(len(result.changes) for result in plans)
        if dry_run:
            self.stdout.write(
                "%d price(s) would change. Nothing was written." % changes
            )
        elif changes:
            self.stdout.write("%d price(s) changed." % changes)
        else:
            self.stdout.write("No price changed.")