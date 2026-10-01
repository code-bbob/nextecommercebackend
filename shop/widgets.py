"""Widgets that make the product catalog survive an export/flush/import cycle.

django-import-export has no image widget: an ``ImageField`` exported through a
plain ``fields.Field`` writes only ``str(FieldFile)`` (i.e. the bare file name)
and, on import, that string is assigned straight to the model field.  The row
looks fine but the bytes never move, so the target database ends up pointing at
files that do not exist.

``ImageFieldWidget`` fixes both halves of the round trip.  On export it writes
something portable (an absolute URL, or a base64 data URI); on import it turns
that back into a ``ContentFile``, which Django uploads to the configured storage
when the row is saved.
"""

import base64
import binascii
import mimetypes
import posixpath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.utils.translation import gettext_lazy as _
from import_export import widgets
from import_export.exceptions import ImportError as ImportExportError

from . import importstate

#: Modes accepted by :class:`ImageFieldWidget`.
IMAGE_MODE_URL = "url"
IMAGE_MODE_BASE64 = "base64"
IMAGE_MODES = (IMAGE_MODE_URL, IMAGE_MODE_BASE64)

_USER_AGENT = "django-import-export/shop-catalog"


def image_export_mode():
    return getattr(settings, "IMPORT_EXPORT_IMAGE_MODE", IMAGE_MODE_URL)


def _is_absolute_url(value):
    return urlparse(value or "").scheme in ("http", "https")


class ImageFieldWidget(widgets.Widget):
    """Export an ``ImageField`` as text and import it back as a real file.

    :param upload_to: The ``upload_to`` value of the model field.  Used to
        rebuild the storage key from an exported URL, so a re-import can reuse
        a file that is already present instead of downloading it again.
    :param mode: ``"url"`` (default) or ``"base64"``.  Falls back to the
        ``IMPORT_EXPORT_IMAGE_MODE`` setting.
    :param allow_download: When False, a bare storage key is accepted but a
        remote URL is rejected.  Useful for air-gapped imports.
    :param max_bytes: Refuse to download anything larger than this.
    """

    def __init__(
        self,
        upload_to=None,
        mode=None,
        allow_download=True,
        max_bytes=None,
        timeout=None,
        **kwargs,
    ):
        self.upload_to = upload_to if isinstance(upload_to, str) else None
        self._mode = mode
        if self._mode is not None and self._mode not in IMAGE_MODES:
            raise ValueError(
                "Unknown image mode %r, expected one of %r"
                % (self._mode, ", ".join(IMAGE_MODES))
            )
        self.allow_download = allow_download
        self.max_bytes = max_bytes or getattr(
            settings, "IMPORT_EXPORT_IMAGE_MAX_BYTES", 25 * 1024 * 1024
        )
        self.timeout = timeout or getattr(
            settings, "IMPORT_EXPORT_IMAGE_TIMEOUT", 30
        )
        super().__init__(**kwargs)

    @property
    def mode(self):
        """Resolved per use, so ``override_settings`` and env vars still apply."""
        return self._mode or image_export_mode()

    # -- export ------------------------------------------------------------

    def render(self, value, obj=None, **kwargs):
        name = self._name_of(value)
        if not name:
            return ""
        if self.mode == IMAGE_MODE_BASE64:
            return self._as_data_uri(value, name)
        url = self._as_url(value, name)
        if not _is_absolute_url(url):
            # Local storage hands out a path such as ``/media/shop/images/a.jpg``,
            # which is meaningless on any other machine. Embed the file instead
            # of writing a reference that cannot be read back.
            return self._as_data_uri(value, name)
        return url

    @staticmethod
    def _name_of(value):
        if value is None:
            return None
        if isinstance(value, str):
            return value or None
        return getattr(value, "name", None) or None

    def _as_url(self, value, name):
        if isinstance(value, str):
            return value
        try:
            url = value.url
        except (ValueError, NotImplementedError, AttributeError):
            # A file that is not committed to storage has no URL yet; the
            # storage key is the best we can do and is still importable.
            return name
        return url or name

    def _as_data_uri(self, value, name):
        if isinstance(value, str):
            return value
        try:
            value.open("rb")
            data = value.read()
        except (ValueError, OSError) as exc:
            raise ImportExportError(
                _("Could not read image %(name)s: %(error)s")
                % {"name": name, "error": exc}
            )
        finally:
            try:
                value.close()
            except Exception:  # pragma: no cover - close is best effort
                pass
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        encoded = base64.b64encode(data).decode("ascii")
        # ``name=`` is not part of RFC 2397, but it is what lets the importer put
        # the file back under its original name instead of a mime-derived one.
        return "data:%s;name=%s;base64,%s" % (content_type, quote(name), encoded)

    # -- import ------------------------------------------------------------

    def clean(self, value, row=None, **kwargs):
        if value is None:
            return None
        if not isinstance(value, str):
            # Already a file-like object (a plain ``Field`` used for patching).
            return value
        value = value.strip()
        if not value:
            return None
        if value.startswith("data:"):
            return self._from_data_uri(value)
        parsed = urlparse(value)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return self._from_url(value, parsed)
        return self._from_storage_key(value)

    def _from_data_uri(self, value):
        try:
            header, _, payload = value.partition(",")
            parts = header.split(";")
            content_type = parts[0][len("data:") :].strip()
            name = None
            is_base64 = False
            for parameter in parts[1:]:
                key, _, parameter_value = parameter.partition("=")
                if key.strip() == "base64":
                    is_base64 = True
                elif key.strip() == "name":
                    name = unquote(parameter_value.strip())
            if not is_base64:
                raise ImportExportError(
                    _("Only base64 image data URIs are supported, got %r") % header
                )
            data = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ImportExportError(_("Malformed base64 image data: %s") % exc)
        if not data:
            raise ImportExportError(_("Embedded image data is empty."))
        name = name or self._name_from_mime(content_type) or "image"
        return ContentFile(data, name=posixpath.basename(name) or "image")

    @staticmethod
    def _name_from_mime(content_type):
        extension = mimetypes.guess_extension(content_type or "")
        return "image%s" % extension if extension else None

    def _from_url(self, url, parsed):
        file_name = posixpath.basename(unquote(parsed.path)) or None
        existing = self._existing_key(file_name)
        if existing:
            # Already in the target storage: keep the key, skip the download.
            return existing
        if not file_name:
            raise ImportExportError(
                _("Cannot derive a file name from image URL %(url)s") % {"url": url}
            )
        if importstate.dry_run():
            # A dry run validates references; it must not fetch or upload bytes.
            return url
        if not self.allow_download:
            raise ImportExportError(
                _("Image %(url)s is not in the target storage and downloads are "
                  "disabled.") % {"url": url}
            )
        return ContentFile(self._download(url), name=file_name)

    def _existing_key(self, file_name):
        """Return the storage key for ``file_name`` if it is already stored.

        The exported value is a URL, which may be absolute (S3), rooted at
        ``MEDIA_URL`` (local storage), or already a storage key.  Rebuilding the
        candidates lets a re-import reuse the stored file instead of
        re-downloading and re-uploading it under a new name.
        """
        if not file_name:
            return None
        relative = self._strip_media_url(file_name)
        if not relative:
            return None

        names = []
        if self.upload_to:
            names.append(posixpath.join(self.upload_to, relative))
        names.extend([relative, file_name])
        # Last resort: the URL may have been rewritten by a proxy or CDN.
        base = posixpath.basename(relative)
        if self.upload_to and base:
            names.append(posixpath.join(self.upload_to, base))
        if base and base != relative:
            names.append(base)

        seen = set()
        for candidate in names:
            candidate = candidate.lstrip("/")
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            try:
                if default_storage.exists(candidate):
                    return candidate
            except (OSError, SuspiciousOperation, NotImplementedError):
                continue
        return None

    @staticmethod
    def _strip_media_url(value):
        """Turn ``/media/shop/images/a.jpg`` into ``shop/images/a.jpg``."""
        media_url = (getattr(settings, "MEDIA_URL", "") or "").strip()
        if not media_url:
            return value.lstrip("/")
        bare = media_url.strip("/")
        for prefix in (media_url, "/" + media_url):
            if value.startswith(prefix):
                return value[len(prefix) :].lstrip("/")
        if bare and (value == bare or value.startswith(bare + "/")):
            return value[len(bare) :].lstrip("/")
        return value.lstrip("/")

    def _from_storage_key(self, value):
        existing = self._existing_key(value)
        if existing:
            return existing
        if importstate.dry_run():
            return value
        raise ImportExportError(
            _(
                "Image %(value)s was not found in the target storage and is not a "
                "downloadable URL. Export the catalog with image URLs (default) or "
                "base64 mode so the file itself travels with the export."
            )
            % {"value": value}
        )

    def _download(self, url):
        request = Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                declared = response.headers.get("Content-Length")
                if declared and int(declared) > self.max_bytes:
                    raise ImportExportError(
                        _("Image %(url)s is %(size)s bytes which exceeds the "
                          "IMPORT_EXPORT_IMAGE_MAX_BYTES limit of %(limit)s.")
                        % {
                            "url": url,
                            "size": declared,
                            "limit": self.max_bytes,
                        }
                    )
                data = response.read(self.max_bytes + 1)
        except ImportExportError:
            raise
        except (HTTPError, URLError, OSError, ValueError) as exc:
            raise ImportExportError(
                _("Could not download image %(url)s: %(error)s")
                % {"url": url, "error": exc}
            )
        if len(data) > self.max_bytes:
            raise ImportExportError(
                _("Image %(url)s exceeds the IMPORT_EXPORT_IMAGE_MAX_BYTES limit "
                  "of %(limit)s bytes.")
                % {"url": url, "limit": self.max_bytes}
            )
        if not data:
            raise ImportExportError(_("Image %(url)s is empty.") % {"url": url})
        return data


class LookupWidget(widgets.ForeignKeyWidget):
    """A ``ForeignKeyWidget`` that explains itself when a lookup fails.

    ``ForeignKeyWidget`` raises a bare ``Model.DoesNotExist``, which surfaces in
    the admin preview as an unhelpful error.  Because catalog lookups are done by
    a human readable key (``name``, ``product_id``), a failure almost always
    means "import the parent table first" or "that name is ambiguous", so say so.
    """

    label = "relation"

    def __init__(self, *args, label=None, **kwargs):
        if label is not None:
            self.label = label
        super().__init__(*args, **kwargs)

    def clean(self, value, row=None, **kwargs):
        try:
            return super().clean(value, row=row, **kwargs)
        except self.model.DoesNotExist:
            raise ImportExportError(
                _("No %(label)s matches %(value)r. Import the parent table before "
                  "this one, or fix the value.")
                % {"label": self.label, "value": value}
            )
        except self.model.MultipleObjectsReturned:
            raise ImportExportError(
                _("%(value)r matches more than one %(label)s, so the reference is "
                  "ambiguous. Make the %(label)s names unique.")
                % {"value": value, "label": self.label}
            )


class ScopedLookupWidget(widgets.Widget):
    """Resolve a related object by name, restricted to a row-level parent.

    ``Color.name`` is only unique within a product, so ``ProductImage.color``
    cannot be a plain ``ForeignKeyWidget``.  The row being imported is available
    to the widget, which lets the lookup be scoped by the sibling column holding
    the product id.
    """

    def __init__(self, model, field="name", scope_column="product_id",
                 scope_model=None, scope_field="product_id", label=None, **kwargs):
        self.model = model
        self.field = field
        self.scope_column = scope_column
        self.scope_model = scope_model or model
        self.scope_field = scope_field
        self.label = label or model._meta.verbose_name
        super().__init__(**kwargs)

    def clean(self, value, row=None, **kwargs):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        value = value.strip() if isinstance(value, str) else value
        scope_value = (row or {}).get(self.scope_column)
        lookup = {self.field: value}
        if scope_value not in (None, ""):
            scope_lookup = "{}__{}".format(
                self.scope_model._meta.model_name, self.scope_field
            )
            lookup[scope_lookup] = scope_value
        try:
            return self.model.objects.get(**lookup)
        except self.model.DoesNotExist:
            raise ImportExportError(
                _("No %(label)s named %(value)r for %(scope_column)s "
                  "%(scope_value)r.")
                % {
                    "label": self.label,
                    "value": value,
                    "scope_column": self.scope_column,
                    "scope_value": scope_value,
                }
            )
        except self.model.MultipleObjectsReturned:
            raise ImportExportError(
                _("%(value)r matches more than one %(label)s for "
                  "%(scope_column)s %(scope_value)r.")
                % {
                    "value": value,
                    "label": self.label,
                    "scope_column": self.scope_column,
                    "scope_value": scope_value,
                }
            )

    def render(self, value, obj=None, **kwargs):
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return str(getattr(value, self.field, value))
