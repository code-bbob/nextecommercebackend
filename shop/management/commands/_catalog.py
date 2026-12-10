"""Shared plumbing for the catalog commands."""

from import_export.formats import base_formats

#: ``name -> format``.  Availability depends on the optional libraries that are
#: installed (xlsx needs openpyxl, xls needs xlrd, ods needs odfpy).
FORMATS = {
    "csv": base_formats.CSV,
    "tsv": base_formats.TSV,
    "json": base_formats.JSON,
    "yaml": base_formats.YAML,
    "html": base_formats.HTML,
    "xlsx": base_formats.XLSX,
    "xls": base_formats.XLS,
    "ods": base_formats.ODS,
}


def available_formats():
    return sorted(
        name
        for name, format_class in FORMATS.items()
        if format_class.is_available() and format_class().can_import()
    )


def get_format(name):
    try:
        format_class = FORMATS[name]
    except KeyError:
        raise ValueError(
            "Unknown format %r, pick one of: %s"
            % (name, ", ".join(available_formats()))
        )
    if not format_class.is_available():
        raise ValueError(
            "Format %r is not available: install the library it needs "
            "(xlsx -> openpyxl, xls -> xlrd, ods -> odfpy)." % name
        )
    return format_class()


def locate_files(directory, extension):
    """Return ``{slug: path}`` for every catalog file present in ``directory``."""
    found = {}
    for path in sorted(directory.glob("*.%s" % extension)):
        found[path.stem] = path
    return found


def write_file(path, data):
    """Write what a format produced to ``path``; xlsx hands back bytes."""
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")


def resolve_category_or_error(name):
    """The category called ``name``, or a CommandError listing the real ones."""
    if not name:
        return None

    from django.core.management.base import CommandError

    from shop.catalog import resolve_category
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
