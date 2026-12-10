"""Price sheets: the narrow path for a machine edited price file.

``export_catalog`` / ``import_catalog`` move the whole catalog, which is what a
backup or a migration wants.  A price sheet is a different job.  Something edits
a handful of numbers and hands the file back, and that file should be able to do
as little as possible.  So this module carries its own column list rather than
reusing :class:`~shop.resources.ProductResource`, and it does not go through
django-import-export at all -- only its file readers are borrowed, so xlsx and
friends still work.

Three rules make a machine edited sheet safe to import:

* **A row names a row that must already exist.**  An unknown key is an error on
  that row, never an insert.  A hallucinated or re-slugged ``product_id``
  therefore cannot create a product, which is the one failure that would leave
  you with a catalog full of empty rows and orphaned variants.
* **A blank cell means "leave this alone".**  Not "write an empty value".  A
  column the editor dropped, a cell it emptied by accident, an optional field it
  did not carry -- none of them may blank out data that is already correct.
* **Only price fields are ever written.**  Nothing else on a product is reachable
  from a price sheet, so there is no path from a price edit to a lost
  description or a flipped ``is_available``.

``price`` and ``additional_price`` are the exception to the blank rule: they are
required, because a price sheet that quietly drops rows is worse than one that
refuses them.
"""

import re
from dataclasses import dataclass, field

from .catalog import CATEGORY_PATHS
from .models import Product, Variant

#: What a column is for.  Only :data:`SET` columns are ever written.
KEY = "key"
LABEL = "label"
SET = "set"

#: ``109,900``, ``Rs 109900`` and ``1 09 900`` are all the same number.  An
#: editor writes them, and a price file is the wrong place to be fussy about it.
_CURRENCY = re.compile(r"(?:rs\.?|npr|₹|\$)", re.IGNORECASE)
_SEPARATORS = str.maketrans({",": None, "\u00a0": None, "\u202f": None, " ": None})


def parse_number(raw):
    """The number ``raw`` holds.

    ``None`` for a blank cell, which the caller reads as "leave this alone".
    :raises ValueError: for a cell holding something that is not a number, so a
        typo is reported against its own row instead of being written as zero.
    """
    if raw is None:
        return None
    text = _CURRENCY.sub("", str(raw)).translate(_SEPARATORS).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        raise ValueError("%r is not a number" % str(raw).strip())


def format_number(column, value):
    """``value`` as it should appear in a price sheet."""
    if value is None:
        return ""
    number = float(value)
    if number.is_integer():
        return int(number)
    return number


@dataclass(frozen=True)
class Column:
    name: str
    role: str = SET
    kind: type = float
    required: bool = False
    minimum: float = None


@dataclass(frozen=True)
class PriceTable:
    """One price sheet: its columns, how a row is identified, and how to read it."""

    slug: str
    model: object
    columns: tuple
    key_of: object
    base_queryset: object
    order_by: tuple

    @property
    def key_columns(self):
        return tuple(c.name for c in self.columns if c.role == KEY)

    @property
    def set_columns(self):
        return tuple(c for c in self.columns if c.role == SET)

    @property
    def set_columns_by_name(self):
        return {c.name: c for c in self.set_columns}

    @property
    def column_names(self):
        return tuple(c.name for c in self.columns)

    def filename(self, extension="csv"):
        return "%s_price.%s" % (self.slug, extension)


PRODUCT_PRICE = PriceTable(
    slug="product",
    model=Product,
    columns=(
        # ``product_id`` is the slug primary key: it says which product the row
        # is about, and is matched but never written.  ``name`` is here for
        # whoever edits the file and is not written either -- retyping a name
        # must not be how a price sheet renames a product.
        Column("product_id", KEY),
        Column("name", LABEL),
        Column("price", SET, kind=int, required=True, minimum=0),
        Column("old_price", SET),
        Column("before_deal_price", SET),
        Column("base_price", SET),
    ),
    key_of=lambda product: (product.product_id,),
    base_queryset=lambda: Product.objects.all(),
    order_by=("product_id",),
)

VARIANT_PRICE = PriceTable(
    slug="variant",
    model=Variant,
    columns=(
        # A variant is identified by its product plus its own name, which is the
        # natural key the catalog already uses.  There is deliberately no ``id``
        # column: an ``id`` an editor touched would move a price onto a
        # neighbouring variant, whereas a wrong name here is simply a row that
        # matches nothing.
        Column("product_id", KEY),
        Column("name", KEY),
        # A variant is a delta on top of the product price (cart.views computes
        # price + additional_price), so a negative one is meaningful here.
        Column("additional_price", SET, required=True),
    ),
    key_of=lambda variant: (variant.product_id, variant.name),
    base_queryset=lambda: Variant.objects.select_related("product").all(),
    order_by=("product_id", "name"),
)

PRICE_TABLES = (PRODUCT_PRICE, VARIANT_PRICE)
PRICE_TABLES_BY_SLUG = {table.slug: table for table in PRICE_TABLES}


def scoped_queryset(table, category):
    """The rows of ``table`` that belong to ``category``, or all of them.

    Reuses :data:`~shop.catalog.CATEGORY_PATHS` -- the same lookup
    ``export_catalog`` and the admin use -- so a price sheet exported for a
    category holds exactly the rows a catalog export would.
    """
    queryset = table.base_queryset()
    if category is None:
        return queryset
    path = CATEGORY_PATHS.get(table.slug, "")
    if not path:
        return queryset
    return queryset.filter(**{path: category}).distinct()


def export_cell(column, instance):
    """One cell of ``instance``, as it should appear in the sheet."""
    value = getattr(instance, column.name)
    if column.role == SET:
        # A price of 0 is a price, so this must not go through a truthiness test.
        return format_number(column, value)
    return "" if value is None else value


def export_rows(table, queryset):
    """The price sheet for ``queryset``, as a list of dicts keyed by column name."""
    return [
        {column.name: export_cell(column, instance) for column in table.columns}
        for instance in queryset.order_by(*table.order_by)
    ]


def build_index(table, queryset=None):
    """``{key tuple: instance}`` for every row a sheet is allowed to name."""
    queryset = table.base_queryset() if queryset is None else queryset
    return {
        table.key_of(instance): instance
        for instance in queryset.order_by(*table.order_by)
    }


@dataclass
class Problem:
    """A row that will not be imported, and the reason."""

    line: int
    message: str


@dataclass
class Change:
    """A row that writes something, with what it would write."""

    line: int
    instance: object
    label: str
    values: dict = field(default_factory=dict)
    before: dict = field(default_factory=dict)

    def describe(self, columns_by_name):
        """``field old -> new`` pairs, for the report."""
        parts = []
        for name in self.values:
            column = columns_by_name[name]
            new = format_number(column, self.values[name])
            old = self.before.get(name, "")
            parts.append("%s %s -> %s" % (name, old if old != "" else "(empty)", new))
        return ", ".join(parts)


@dataclass
class Plan:
    """What an import would do, decided before anything is written."""

    table: PriceTable
    changes: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    unchanged: int = 0

    @property
    def total_rows(self):
        return len(self.changes) + len(self.problems) + self.unchanged

    @property
    def ok(self):
        return not self.problems


def plan(table, rows, index=None):
    """Decide what ``rows`` would write.  Reads the database, writes nothing.

    Every problem is collected rather than raised, so one run reports every
    broken row instead of stopping at the first.
    """
    index = build_index(table) if index is None else index
    set_columns = table.set_columns
    result = Plan(table=table)
    written = {}

    for offset, row in enumerate(rows):
        # +2 because the header is line 1; this is a line number to hand back to
        # whoever has the file open.
        line = offset + 2
        key = tuple(str(row.get(name) or "").strip() for name in table.key_columns)

        if not all(key):
            blank = [n for n, part in zip(table.key_columns, key) if not part]
            result.problems.append(
                Problem(line, "no %s given" % " or ".join(blank))
            )
            continue

        label = "/".join(key)
        if key in written:
            result.problems.append(
                Problem(
                    line,
                    "duplicate row for %s, already given on line %d"
                    % (label, written[key]),
                )
            )
            continue

        instance = index.get(key)
        if instance is None:
            result.problems.append(
                Problem(
                    line,
                    "no %s matching %s"
                    % (table.model._meta.verbose_name, label),
                )
            )
            continue

        values = {}
        before = {}
        problem = None
        for column in set_columns:
            try:
                value = parse_number(row.get(column.name))
            except ValueError as error:
                problem = Problem(line, "%s: %s" % (column.name, error))
                break
            if value is None:
                if column.required:
                    problem = Problem(line, "%s: no %s given" % (column.name, column.name))
                    break
                # Blank and optional: leave this one alone, keep reading the row.
                continue
            if column.kind is int and not value.is_integer():
                problem = Problem(
                    line,
                    "%s: %r is not a whole number"
                    % (column.name, str(row.get(column.name)).strip()),
                )
                break
            if column.minimum is not None and value < column.minimum:
                problem = Problem(
                    line,
                    "%s: %s is below the minimum of %s"
                    % (
                        column.name,
                        format_number(column, value),
                        format_number(column, column.minimum),
                    ),
                )
                break
            value = int(value) if column.kind is int else value
            current = getattr(instance, column.name)
            if current == value:
                continue
            values[column.name] = value
            before[column.name] = format_number(column, current)

        if problem is not None:
            result.problems.append(problem)
            continue

        if not values:
            result.unchanged += 1
            continue

        written[key] = line
        result.changes.append(
            Change(
                line=line,
                instance=instance,
                label=label,
                values=values,
                before=before,
            )
        )

    return result


def apply(plans):
    """Write the changes a list of plans produced.

    Goes through ``bulk_update``, which is one ``UPDATE`` per field and runs on
    ``queryset.update()``.  ``Product.save()`` therefore does not run, so the
    slug primary key cannot be regenerated, and no ``post_save`` receiver fires.
    """
    for result in plans:
        if not result.changes:
            continue
        names = sorted({name for c in result.changes for name in c.values})
        for change in result.changes:
            for name, value in change.values.items():
                setattr(change.instance, name, value)
        result.table.model.objects.bulk_update(
            [change.instance for change in result.changes], names
        )