from unittest.mock import AsyncMock, patch

from django.test import TestCase
from django.urls import reverse
from ninja.errors import HttpError

from app.gdms.models import Gdms, Network
from app.gdms.schemas import GdmsOutSchemas
from app.gdms.services import create_gdms_service, delete_device_service, reboot_device_service
from app.users.models import User

MAC = "00:0B:82:AA:BB:CC"
DATA = {"mac": "000b82aabbcc", "password": "secret", "description": "Entrée"}


def ok(data=None):
    return {"status": True, "data": data}


class CreateDeviceTests(TestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=1, site_id="10")
        service = patch("app.gdms.services.gdms_service").start()
        self.addCleanup(patch.stopall)
        self.add = service.device_add_ap = AsyncMock(return_value=ok())
        self.list = service.device_list_aps = AsyncMock(return_value=ok({"result": [], "totalPage": 1}))

    async def create(self, **extra):
        return await create_gdms_service(data={**DATA, **extra}, user=None, network=self.network)

    async def test_device_is_saved_and_response_is_serializable(self):
        gdms = await self.create()

        saved = await Gdms.objects.aget()
        self.assertEqual((saved.mac_address, saved.description, saved.gdms_site_id), (MAC, "Entrée", "10"))
        self.assertTrue(saved.device_add)
        self.assertEqual(GdmsOutSchemas.from_orm(gdms).mac_address, MAC)

    async def test_device_already_on_this_gwn_network_is_recovered(self):
        self.add.return_value = {"status": False, "data": "déjà associé", "code": 30005}
        self.list.return_value = ok({"result": [{"mac": MAC}], "totalPage": 1})

        await self.create()
        self.assertEqual(await Gdms.objects.acount(), 1)

    async def test_gwn_refusal_saves_nothing(self):
        self.add.return_value = {"status": False, "data": "erreur de mot de passe", "code": 30006}

        with self.assertRaises(HttpError) as ctx:
            await self.create()
        self.assertIn("erreur de mot de passe", str(ctx.exception))
        self.assertEqual(await Gdms.objects.acount(), 0)

    async def test_invalid_data_never_reaches_gwn(self):
        for extra in ({"mac": "pas-une-mac"}, {"password": "x" * 51}):
            with self.subTest(extra), self.assertRaises(HttpError):
                await self.create(**extra)
        self.add.assert_not_awaited()


class DeleteAndRebootDeviceTests(TestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=1)
        Gdms.objects.create(network=self.network, mac_address=MAC.lower())
        service = patch("app.gdms.services.gdms_service").start()
        self.addCleanup(patch.stopall)
        self.delete = service.device_delete = AsyncMock(return_value=ok())
        self.reboot = service.device_reboot_aps = AsyncMock(return_value=ok())
        self.list = service.device_list_aps = AsyncMock(return_value=ok({"result": [{"mac": MAC}], "totalPage": 1}))

    async def test_delete_removes_device_from_gwn_and_database(self):
        await delete_device_service(network=self.network, data={"mac": [MAC]})
        self.delete.assert_awaited_once_with(mac_list=[MAC])
        self.assertEqual(await Gdms.objects.acount(), 0)

    async def test_gwn_refusal_keeps_database_row(self):
        self.delete.return_value = {"status": False, "data": "erreur"}
        with self.assertRaises(HttpError):
            await delete_device_service(network=self.network, data={"mac": [MAC]})
        self.assertEqual(await Gdms.objects.acount(), 1)

    async def test_device_already_gone_from_gwn_is_cleaned_up(self):
        self.list.return_value = ok({"result": [], "totalPage": 1})
        await delete_device_service(network=self.network, data={"mac": [MAC]})
        self.delete.assert_not_awaited()
        self.assertEqual(await Gdms.objects.acount(), 0)

    async def test_device_of_another_network_is_refused(self):
        data = {"mac": [MAC, "00:0B:82:00:00:01"]}
        for service in (delete_device_service, reboot_device_service):
            with self.subTest(service.__name__), self.assertRaises(HttpError) as ctx:
                await service(network=self.network, data=data)
            self.assertEqual(ctx.exception.status_code, 404)
        self.delete.assert_not_awaited()
        self.reboot.assert_not_awaited()


class AdminAddDeviceTests(TestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=1, site_id="10")
        admin = User(email="admin@test.com", is_staff=True, is_superuser=True, is_active=True)
        admin.set_password("x")
        admin.save()
        self.client.force_login(admin)
        service = patch("app.gdms.services.gdms_service").start()
        self.addCleanup(patch.stopall)
        self.add = service.device_add_ap = AsyncMock(return_value=ok())
        service.device_list_aps = AsyncMock(return_value=ok({"result": [], "totalPage": 1}))
        self.url = reverse("admin:gdms_gdms_add")

    def post(self, **extra):
        data = {"network": self.network.pk, "mac_address": "000b82aabbcc", "password": "secret", **extra}
        return self.client.post(self.url, data)

    def test_device_is_added_on_gwn_and_in_database(self):
        self.assertContains(self.client.get(self.url), "mac_address")
        self.assertRedirects(self.post(), reverse("admin:gdms_gdms_changelist"))

        self.add.assert_awaited_once_with(network_id=1, mac=MAC, password="secret", name="Zone A")
        saved = Gdms.objects.get()
        self.assertEqual((saved.mac_address, saved.network, saved.gdms_site_id), (MAC, self.network, "10"))

    def test_gwn_refusal_is_shown_and_saves_nothing(self):
        self.add.return_value = {"status": False, "data": "erreur de mot de passe"}
        self.assertContains(self.post(), "erreur de mot de passe")
        self.assertFalse(Gdms.objects.exists())

    def test_invalid_form_never_reaches_gwn(self):
        Gdms.objects.create(network=self.network, mac_address="00:0B:82:00:00:01")
        local = Network.objects.create(name="Sans GWN")
        for extra in ({"mac_address": "xyz"}, {"mac_address": "00:0b:82:00:00:01"}, {"password": ""}, {"network": local.pk}):
            with self.subTest(extra):
                self.assertEqual(self.post(**extra).status_code, 200)
        self.add.assert_not_awaited()

    def test_edit_keeps_network_and_mac(self):
        gdms = Gdms.objects.create(network=self.network, mac_address=MAC, password="secret")
        url = reverse("admin:gdms_gdms_change", args=[gdms.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {"slug": gdms.slug, "mac_address": "00:0B:82:00:00:01", "password": "secret", "description": "Toit", "status": "active"})
        self.assertEqual(response.status_code, 302)
        gdms.refresh_from_db()
        self.assertEqual((gdms.mac_address, gdms.description), (MAC, "Toit"))
        self.add.assert_not_awaited()
