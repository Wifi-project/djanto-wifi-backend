from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.test import TestCase
from ninja.errors import HttpError
from pydantic import ValidationError

from app.clients.models import Client, GroupClient
from app.clients.schemas import VoucherIn
from app.clients.services import ClientService
from app.gdms.models import Network, Profil


class CreateVoucherTests(TestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=1)
        self.profil = Profil.objects.create(
            name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h",
            session_timeout_dict={"d": 0, "h": 1, "m": 0},
        )
        self.gwn = patch(
            "app.clients.services.gdms_service.create_vouchers",
            new=AsyncMock(return_value={"status": True, "data": None}),
        ).start()
        self.addCleanup(patch.stopall)

    async def test_vouchers_are_validated_and_linked_to_their_group(self):
        result = await ClientService.create_voucher_service(self.network, self.profil.slug, 10)

        self.assertEqual(result["status"], "success")
        group = await GroupClient.objects.aget()
        self.assertEqual(await group.clients.filter(status=Client.VALIDE).acount(), 10)

    async def test_unknown_profile_is_a_clean_400(self):
        with self.assertRaises(HttpError) as ctx:
            await ClientService.create_voucher_service(self.network, "inconnu", 10)
        self.assertEqual(ctx.exception.status_code, 400)
        self.gwn.assert_not_awaited()

    def test_quantity_limits(self):
        for number in (1, 200):
            VoucherIn(profil_slug="x", voucher_number=number)
        for number in (0, 201, 1000):
            with self.subTest(number), self.assertRaises(ValidationError):
                VoucherIn(profil_slug="x", voucher_number=number)
