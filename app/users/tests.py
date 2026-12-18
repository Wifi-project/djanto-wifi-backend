import json
from unittest.mock import patch

from django.test import TestCase

from app.users.models import User

URL = "/api/users/register/"


@patch("app.users.services.send_mail_registration")
class RegisterTests(TestCase):
    def payload(self, **extra):
        return {
            "first_name": "Awa", "last_name": "Camara", "email": "awa@test.com",
            "phone_number": "620000000", "password": "Secret123", **extra,
        }

    def post(self, data):
        return self.client.post(URL, data=json.dumps(data), content_type="application/json")

    def test_creates_inactive_network_owner_even_if_user_type_sent(self, mail):
        response = self.post(self.payload(user_type=User.ADMIN))

        self.assertEqual(response.status_code, 201, response.content)
        user = User.objects.get(email="awa@test.com")
        self.assertEqual(user.user_type, User.OWNERMICROTIK)
        self.assertFalse(user.is_active or user.is_superuser or user.is_staff)
        self.assertTrue(user.check_password("Secret123"))
        mail.assert_called_once()
        self.assertNotIn("Secret123", str(mail.call_args))

    def test_rejects_duplicate_email_weak_password_and_mismatch(self, mail):
        self.post(self.payload())
        self.assertEqual(self.post(self.payload(email="AWA@test.com")).status_code, 409)
        self.assertEqual(self.post(self.payload(email="b@test.com", password="faible")).status_code, 400)
        self.assertEqual(
            self.post(self.payload(email="c@test.com", password_confirm="Autre123")).status_code, 400
        )
        self.assertEqual(User.objects.count(), 1)


class EmailLinkTokenTests(TestCase):
    """Liens d'activation et de réinitialisation : un usage, un seul type, une seule fois."""

    def setUp(self):
        from app.users import tokens
        self.tokens = tokens
        self.user = User.objects.create_user(
            email="lien@test.com", password="Ancien@2026", first_name="A", last_name="B",
            phone_number="620000000", is_active=False,
        )

    def code(self, func, *args):
        from ninja.errors import HttpError
        with self.assertRaises(HttpError) as ctx:
            func(*args)
        return ctx.exception.status_code

    def test_activation_and_reset_tokens_are_not_interchangeable(self):
        t = self.tokens
        self.assertEqual(self.code(t.read_token, t.make_token(self.user, t.ACTIVATION), t.RESET), 400)
        self.assertEqual(self.code(t.read_token, t.make_token(self.user, t.RESET), t.ACTIVATION), 400)

    def test_activation_link_works_once(self):
        from app.users.services import user_activation_service
        token = self.tokens.make_token(self.user, self.tokens.ACTIVATION)
        user_activation_service(token)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertEqual(self.code(user_activation_service, token), 400)

    def test_reset_link_works_once(self):
        from app.users.services import set_new_password
        token = self.tokens.make_token(self.user, self.tokens.RESET)
        set_new_password(token, "Nouveau@2026", "Nouveau@2026")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Nouveau@2026"))
        self.assertEqual(self.code(set_new_password, token, "Autre@2026x", "Autre@2026x"), 400)
        self.assertTrue(self.user.check_password("Nouveau@2026"))

    def test_tampered_or_old_style_token_is_rejected(self):
        from django.core.signing import TimestampSigner
        t = self.tokens
        self.assertEqual(self.code(t.read_token, TimestampSigner().sign(self.user.email), t.RESET), 400)
        self.assertEqual(self.code(t.read_token, t.make_token(self.user, t.RESET) + "x", t.RESET), 400)

    def test_users_are_not_superuser_by_default(self):
        u = User.objects.create(email="brut@test.com", first_name="A", last_name="B", phone_number="1")
        self.assertFalse(u.is_superuser)
        self.assertFalse(u.is_staff)
