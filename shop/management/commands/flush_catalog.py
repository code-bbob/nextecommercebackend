"""Delete every catalog row (and optionally its files) in dependency order."""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.text import capfirst

from shop.catalog import CATALOG, dependents_of_product


class Command(BaseCommand):
    help = (
        "Delete all catalog rows so import_catalog can restore them from an export. "
        "Rows are removed children-first; the files behind ProductImage rows are only "
        "removed when --delete-files is given."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--delete-files",
            action="store_true",
            help="Also delete the stored image files. Off by default because this "
            "touches object storage, which the export only references by URL.",
        )
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Do not ask for confirmation.",
        )
        parser.add_argument(
            "--quiet",
            action="store_true",
            help="Do not print the per-table summary.",
        )

    def handle(self, *args, **options):
        if not options["quiet"]:
            self._report()
        if not options["yes"]:
            answer = input("Delete all catalog data? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                self.stdout.write("Aborted.")
                return

        file_names = self._collect_image_names()

        with transaction.atomic():
            for entry in reversed(CATALOG):
                deleted, _ = entry.model.objects.all().delete()

        if options["delete_files"]:
            self._delete_files(file_names)
        elif file_names:
            self.stdout.write(
                self.style.WARNING(
                    "Kept %d image file(s); pass --delete-files to remove them."
                    % len(file_names)
                )
            )

        if not options["quiet"]:
            for entry in reversed(CATALOG):
                self.stdout.write("  deleted %s" % entry.verbose_name)
            self.stdout.write(self.style.SUCCESS("Catalog flushed."))

    def _report(self):
        dependents = dependents_of_product()
        self.stdout.write("This deletes:")
        for entry in reversed(CATALOG):
            self.stdout.write(
                "  %-24s %6d row(s)"
                % (capfirst(entry.verbose_name), entry.model.objects.count())
            )
        if dependents:
            self.stdout.write("")
            self.stdout.write(
                self.style.WARNING(
                    "Deleting every product also cascades into: %s. Export or back "
                    "up that data first." % ", ".join(dependents)
                )
            )
        self.stdout.write("")

    @staticmethod
    def _collect_image_names():
        from shop.models import ProductImage

        return [
            name
            for name in ProductImage.objects.values_list("image", flat=True)
            if name
        ]

    def _delete_files(self, file_names):
        from django.core.files.storage import default_storage

        deleted = 0
        for name in file_names:
            try:
                if default_storage.exists(name):
                    default_storage.delete(name)
                    deleted += 1
            except OSError as exc:
                self.stderr.write(
                    self.style.WARNING("Could not delete %s: %s" % (name, exc))
                )
        self.stdout.write("Deleted %d file(s) from storage." % deleted)
