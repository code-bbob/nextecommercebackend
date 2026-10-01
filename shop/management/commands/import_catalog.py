"""Restore a catalog export, table by table, in dependency order."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shop.catalog import CATALOG, filter_dataset_by_category, resolve_category
from shop import importstate

from ._catalog import get_format

MAX_REPORTED_ERRORS = 10


class Command(BaseCommand):
    help = (
        "Import a directory written by export_catalog. Tables are imported parents "
        "first, in a single transaction, so either the whole catalog is restored or "
        "nothing is."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dir",
            default="catalog_export",
            help="Directory holding the export files (default: catalog_export).",
        )
        parser.add_argument(
            "--format",
            default="csv",
            help="File format of the export files (default: csv).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report without writing anything.",
        )
        parser.add_argument(
            "--only",
            action="append",
            default=[],
            metavar="TABLE",
            help="Only import the named table (repeatable). Its parents must "
            "already exist.",
        )
        parser.add_argument(
            "--keep-going",
            action="store_true",
            help="Keep the rows that imported cleanly instead of rolling the whole "
            "catalog back when any row fails.",
        )
        parser.add_argument(
            "--category",
            help=(
                "Only import rows belonging to this category, by name or id.  Rows "
                "for other categories are skipped and counted, so importing one "
                "category's export leaves the rest of the catalog alone.  Omit it "
                "to import every row in the files."
            ),
        )

    def handle(self, *args, **options):
        directory = Path(options["dir"])
        if not directory.is_dir():
            raise CommandError("%s is not a directory." % directory)
        import_format = get_format(options["format"])
        entries = self._select(options["only"])
        dry_run = options["dry_run"]
        importstate.reset()
        category = resolve_category(options.get("category"))
        if options.get("category") and category is None:
            raise CommandError(
                "No category matches %r." % options["category"]
            )

        with importstate.dry_run_context(dry_run), transaction.atomic():
            self._import_all(
                entries,
                directory,
                options["format"],
                import_format,
                options["keep_going"],
                dry_run,
                category,
            )
            if dry_run:
                # Undo everything that was just written.
                transaction.set_rollback(True)

    def _select(self, only):
        if not only:
            return list(CATALOG)
        known = {entry.slug for entry in CATALOG}
        unknown = [slug for slug in only if slug not in known]
        if unknown:
            raise CommandError(
                "Unknown table(s) %s. Available: %s"
                % (", ".join(unknown), ", ".join(sorted(known)))
            )
        wanted = set(only)
        # Keep dependency order even when a subset is requested.
        return [entry for entry in CATALOG if entry.slug in wanted]

    def _import_all(self, entries, directory, extension, import_format, keep_going,
                    dry_run, category=None):
        totals = {"new": 0, "update": 0, "error": 0, "invalid": 0, "delete": 0,
                  "skip": 0}
        broken = []

        for entry in entries:
            path = directory / entry.filename(extension)
            if not path.exists():
                raise CommandError(
                    "Missing %s. Run export_catalog into %s first." % (path, directory)
                )
            result = self._import_entry(entry, path, import_format, category)
            for key in totals:
                totals[key] += result.totals.get(key, 0)
            if result.has_errors() or result.has_validation_errors():
                broken.append(entry)
            self._report(entry, result, dry_run)
            self._report_replaced_rows(entry, result)

        self.stdout.write("")
        verb = "would import" if dry_run else "imported"
        self.stdout.write(
            "%s %d row(s): %d new, %d updated, %d error(s), %d invalid"
            % (
                verb,
                sum(totals[key] for key in ("new", "update", "delete", "skip")),
                totals["new"],
                totals["update"],
                totals["error"],
                totals["invalid"],
            )
        )

        if not broken:
            return
        names = ", ".join(entry.slug for entry in broken)
        if not keep_going:
            raise CommandError(
                "%s had errors and --keep-going was not given, so the whole import "
                "was rolled back. Fix the files and run again, or pass --keep-going "
                "to keep the rows that worked." % names
            )
        self.stderr.write(
            self.style.ERROR(
                "%s completed with errors; everything else was kept." % names
            )
        )

    def _import_entry(self, entry, path, import_format, category=None):
        with path.open(encoding="utf-8") as handle:
            dataset = import_format.create_dataset(handle.read())
        dataset, dropped = filter_dataset_by_category(entry, dataset, category)
        if dropped:
            self.stdout.write(
                self.style.WARNING(
                    "%-22s skipped %d row(s) outside %s"
                    % (entry.slug, dropped, category.name)
                )
            )
        # ``dry_run`` is applied by rolling the outer transaction back, so that
        # every table can see the rows the previous tables created. Per-table
        # dry runs would fail on every foreign key.
        return entry.resource_class().import_data(
            dataset,
            dry_run=False,
            raise_errors=False,
            use_transactions=False,
        )

    def _report(self, entry, result, dry_run):
        totals = result.totals
        bad = totals["error"] + totals["invalid"]
        line = "%-22s %6d row(s): %d new, %d updated, %d error" % (
            entry.slug,
            result.total_rows,
            totals["new"],
            totals["update"],
            bad,
        )
        style = self.style.WARNING if bad else self.style.SUCCESS
        if dry_run:
            line += "  [dry run]"
        self.stdout.write(style(line))

        for error in result.base_errors:
            self.stderr.write("  %s: %s" % (entry.slug, error.error))
        shown = 0
        for row_number, errors in result.row_errors():
            for error in errors:
                if shown >= MAX_REPORTED_ERRORS:
                    self._truncate(entry)
                    return
                self.stderr.write(
                    "  %s row %s: %s" % (entry.slug, row_number, error.error)
                )
                shown += 1
        for invalid in result.invalid_rows:
            if shown >= MAX_REPORTED_ERRORS:
                self._truncate(entry)
                return
            self.stderr.write(
                "  %s row %s: %s" % (entry.slug, invalid.number, invalid.error)
            )
            shown += 1

    def _truncate(self, entry):
        self.stderr.write(
            "  ... more %s errors suppressed; re-run with --only %s to see them "
            "individually." % (entry.slug, entry.slug)
        )

    def _report_replaced_rows(self, entry, result):
        """Say when a row was updated under a different natural key.

        Rows are matched on ``id``, so an update is unambiguous in the common
        case.  It is not when the numbering came from a different database: id 3
        in the file and id 3 in the database may be two unrelated rows.  The row
        is updated either way, and this is where that shows up.
        """
        for line in getattr(result, "renamed_rows", ()):
            self.stderr.write(
                self.style.WARNING("  %s replaced an unrelated row -- %s" % (entry.slug, line))
            )
