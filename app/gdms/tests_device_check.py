from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase
from ninja.errors import HttpError

from app.gdms.models import Network
from app.gdms.services import check_device_online_service

MAC = "00:0B:82:AA:BB:CC"


def page(*aps, total=1):
    return {"status": True, "data": {"result": list(aps), "totalPage": total}}


class CheckDeviceOnlineTests(SimpleTestCase):
    def setUp(self):
        service = patch("app.gdms.services.gdms_service").start()
        self.addCleanup(patch.stopall)
        self.aps = service.device_list_aps = AsyncMock()

    async def check(self, mac=MAC):
        return await check_device_online_service(Network(name="Zone A", network_id=1), mac)

    async def assert_error(self, code, mac=MAC):
        with self.assertRaises(HttpError) as ctx:
            await self.check(mac)
        self.assertEqual(ctx.exception.status_code, code)

    async def test_online_device_with_unformatted_mac(self):
        self.aps.return_value = page({"mac": MAC, "name": "Entrée", "status": 1, "clients": 3})
        result = await self.check("000b82aabbcc")
        self.assertEqual((result["status"], result["online"], result["clients"]), ("success", True, 3))

    async def test_offline_device(self):
        self.aps.return_value = page({"mac": MAC, "name": "Entrée", "status": 0, "clients": 0})
        result = await self.check()
        self.assertEqual((result["status"], result["online"]), ("failed", False))

    async def test_device_on_second_page_is_found(self):
        self.aps.side_effect = [page(total=2), page({"mac": MAC, "status": 1}, total=2)]
        self.assertTrue((await self.check())["online"])

    async def test_device_of_another_network_is_404(self):
        self.aps.return_value = page({"mac": "00:0B:82:00:00:01", "status": 1})
        await self.assert_error(404)

    async def test_invalid_mac_is_400(self):
        await self.assert_error(400, "abc")
        self.aps.assert_not_awaited()

    async def test_gwn_error_is_502(self):
        self.aps.return_value = {"status": False, "data": "erreur de service"}
        await self.assert_error(502)
