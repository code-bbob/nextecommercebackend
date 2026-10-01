"""Tracks the state of the import that is currently running.

Kept in its own module so ``shop.models`` and ``shop.widgets`` can read it
without importing ``shop.resources`` (which imports both).

``shop.resources.CatalogResource`` brackets every import with
:func:`import_started` / :func:`import_finished`, and ``shop.models`` uses
:func:`import_in_progress` to stop the ``post_save`` receiver from creating
default product attributes behind the importer's back.

:func:`dry_run_context` is set by ``manage.py import_catalog --dry-run``: a
whole-catalog dry run has to write rows (inside a transaction it later rolls
back) so that each table can see the rows the previous ones created, and
:func:`dry_run` tells widgets to validate references without acting on them.
"""

import threading

_state = threading.local()


def import_started():
    _state.depth = getattr(_state, "depth", 0) + 1


def import_finished():
    _state.depth = max(0, getattr(_state, "depth", 0) - 1)
    if not _state.depth:
        _state.dry_run_flag = False


def import_in_progress():
    return getattr(_state, "depth", 0) > 0


class dry_run_context:
    """Context manager flagging a dry run for the duration of a block."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.previous = None

    def __enter__(self):
        self.previous = getattr(_state, "dry_run_flag", False)
        _state.dry_run_flag = self.enabled
        return self

    def __exit__(self, *exc_info):
        _state.dry_run_flag = self.previous
        return False


def dry_run():
    return getattr(_state, "dry_run_flag", False)


def reset():
    """Clear the flags, e.g. at the start of a management command."""
    _state.depth = 0
    _state.dry_run_flag = False
