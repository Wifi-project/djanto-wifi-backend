import io
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from ninja_simple_jwt.jwt.token_operations import get_access_token_for_user
from PIL import Image

from app.gdms.models import HotspotCustomization, Network, NetworkOwner
from app.users.models import User

MEDIA = tempfile.mkdtemp()
COLORS = {"background_color": "#0C4A6E", "text_color": "#ffffff"}
LIST_URL = "/api/gdms/hotspot/customization/list/"


def logo(fmt="PNG"):
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buffer, format=fmt)
    return SimpleUploadedFile(f"logo.{fmt.lower()}", buffer.getvalue(), content_type="image/png")


def auth(user):
    return {"HTTP_AUTHORIZATION": f"Bearer {get_access_token_for_user(user)[0]}"}


def make_user(email, **extra):
    return User.objects.create_user(
        email=email, password="x", first_name="A", last_name="B", phone_number="6", **extra
    )


@override_settings(MEDIA_ROOT=MEDIA)
class HotspotCustomizationTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        shutil.rmtree(Path(MEDIA, "hotspot"), ignore_errors=True)
        self.owner = make_user("owner@test.com")
        self.network = Network.objects.create(
            name="Zone A", configuration_paid=True,
            subscription_expire_at=timezone.now().date() + timedelta(days=5),
        )
        NetworkOwner.objects.create(network=self.network, user=self.owner)
        self.url = f"/api/gdms/{self.network.slug}/hotspot/customization/"

    def send(self, user=None, **data):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, {**COLORS, **data}, **auth(user or self.owner))

    def test_404_before_any_request_then_latest_one(self):
        self.assertEqual(self.client.get(self.url, **auth(self.owner)).status_code, 404)

        created = self.send(title=" Chez Keita ", image=logo())
        self.assertEqual(created.status_code, 201, created.content)
        body = created.json()
        self.assertEqual((body["title"], body["description"], body["status"]), ("Chez Keita", None, "pending"))
        self.assertEqual(body["background_color"], "#0c4a6e")
        self.assertTrue(body["image_url"].startswith("http://testserver/media/hotspot/"))
        self.assertIn("updated_at", body)
        self.assertEqual(self.client.get(self.url, **auth(self.owner)).json(), body)

    def test_pending_request_is_replaced_and_keeps_then_removes_the_logo(self):
        first = self.send(image=logo()).json()["image_url"]
        self.assertEqual(self.send(title="B").json()["image_url"], first)
        self.assertEqual(len(list(Path(MEDIA, "hotspot").iterdir())), 1)

        self.assertIsNone(self.send(remove_image="true").json()["image_url"])
        self.assertEqual(HotspotCustomization.objects.count(), 1)
        self.assertEqual(list(Path(MEDIA, "hotspot").iterdir()), [])

    def test_processed_request_is_kept_in_history(self):
        self.send()
        HotspotCustomization.objects.update(status="applied")
        self.send(title="B")
        self.assertEqual(HotspotCustomization.objects.count(), 2)
        self.assertEqual(self.client.get(self.url, **auth(self.owner)).json()["title"], "B")

    def test_invalid_fields_return_a_readable_422(self):
        for data in (
            {"background_color": "bleu"}, {"title": "x" * 61}, {"description": "x" * 201},
            {"image": SimpleUploadedFile("logo.png", b"<script>", content_type="image/png")},
            {"image": logo("GIF")},
            {"image": SimpleUploadedFile("logo.png", b"0" * (2 * 1024 * 1024 + 1), content_type="image/png")},
        ):
            with self.subTest(list(data)):
                response = self.send(**data)
                self.assertEqual(response.status_code, 422)
                self.assertIsInstance(response.json()["detail"], str)
        self.assertFalse(HotspotCustomization.objects.exists())

    def test_logo_is_publicly_served_as_webp(self):
        response = self.client.get(self.send(image=logo("JPEG")).json()["image_url"])
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "image/webp"))
        response.close()

    def test_access_rules(self):
        stranger = make_user("x@test.com")
        self.assertEqual(self.send(user=stranger).status_code, 404)
        self.assertEqual(self.client.get(LIST_URL, **auth(self.owner)).status_code, 403)

    def test_admin_list_filters(self):
        self.send()
        admin = make_user("admin@test.com", user_type=User.ADMIN)
        body = self.client.get(LIST_URL, {"search": "zone", "status": "pending"}, **auth(admin)).json()
        self.assertEqual((body["total"], body["totalPage"], body["currentPage"]), (1, 1, 1))
        item = body["result"][0]
        self.assertEqual((item["network_name"], item["requested_by"]), ("Zone A", "A B"))
        self.assertEqual(self.client.get(LIST_URL, {"status": "applied"}, **auth(admin)).json()["total"], 0)
