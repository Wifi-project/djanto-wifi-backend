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
