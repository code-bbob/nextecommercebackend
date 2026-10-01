import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Category
from .resources import ProductResource
from .tests import build_catalog


@override_settings(
    IMPORT_EXPORT_IMAGE_MODE="url",
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
)
class ScratchTest(TestCase):
    def setUp(self):
        media_root = Path(tempfile.mkdtemp(prefix="shop-scratch-"))
        self.addCleanup(shutil.rmtree, media_root, True)
        settings.MEDIA_ROOT = media_root
        user = get_user_model().objects.create_superuser(
            "scratch", "scratch@example.com", "password"
        )
        self.client.force_login(user)

    def test_export_respects_changelist_filter(self):
        build_catalog()
        category = Category.objects.get(name="Laptops")
        response = self.client.post(
            "%s?category__id__exact=%d"
            % (reverse("admin:shop_product_export"), category.id),
            {
                "productresource_name": "on",
                "productresource_product_id": "on",
                "productresource_category": "on",
                "format": "0",
            },
        )
        print("STATUS", response.status_code)
        print("BODY>>>")
        print(response.content.decode())
        print("<<<END")