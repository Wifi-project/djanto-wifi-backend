import json
import time
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from app.gdms.api_gdms import GdmsService

TOKEN_OK = {"status": "success", "message": {"access_token": "tok-1", "expires_in": 10716}}


def ok(data=None):
    return {"status": "success", "message": {"retCode": 0, "msg": "", "data": data}}


class GdmsServiceTests(SimpleTestCase):
    def setUp(self):
        self.service = GdmsService()
        self.service.secret_key = "secret-de-test"
        self.get_data = patch("app.gdms.api_gdms.get_data", new=AsyncMock(return_value=TOKEN_OK)).start()
        self.post_data = patch("app.gdms.api_gdms.post_data", new=AsyncMock(return_value=ok())).start()
        self.addCleanup(patch.stopall)

    def sent(self, call_index=-1):
        """(url, payload) d'un appel à post_data."""
        call = self.post_data.await_args_list[call_index]
        return call.kwargs["url"], json.loads(call.kwargs["payload"])

    # ---------- token ----------
    async def test_token_is_cached_for_expires_in_seconds_not_minutes(self):
        await self.service.get_token()
        await self.service.get_token()

        self.assertEqual(self.get_data.await_count, 1)
        remaining = self.service._token_expires_at - time.time()
        self.assertLess(remaining, 10716)
        self.assertGreater(remaining, 10716 - 600)

    async def test_expired_token_is_renewed(self):
        await self.service.get_token()
        self.service._token_expires_at = time.time() - 1
        await self.service.get_token()
        self.assertEqual(self.get_data.await_count, 2)

    async def test_http_401_renews_token_and_retries_once(self):
        self.post_data.side_effect = [
            {"status": "failled", "message": "Statut invalide: 401 Unauthorized"},
            ok({"id": 1}),
        ]
        result = await self.service.get_network(1)

        self.assertTrue(result["status"])
        self.assertEqual(self.get_data.await_count, 2)
        self.assertEqual(self.post_data.await_count, 2)

    async def test_http_401_twice_gives_up(self):
        self.post_data.return_value = {"status": "failled", "message": "Statut invalide: 401 Unauthorized"}
        result = await self.service.get_network(1)
        self.assertFalse(result["status"])
        self.assertEqual(self.post_data.await_count, 2)

    async def test_missing_secret_returns_error_without_calling_gwn(self):
        self.service.secret_key = ""
        result = await self.service.get_network(1)
        self.assertFalse(result["status"])
        self.assertIn("GWN_SECRET_KEY", result["data"])
        self.post_data.assert_not_awaited()

    # ---------- erreurs ----------
    async def test_unknown_ret_code_keeps_gwn_message_and_code(self):
        self.post_data.return_value = {"status": "success", "message": {"retCode": 99999, "msg": "boom", "data": ""}}
        result = await self.service.get_network(1)
        self.assertEqual(result, {"status": False, "data": "boom", "code": 99999})

    async def test_known_ret_code_is_translated(self):
        self.post_data.return_value = {"status": "success", "message": {"retCode": 20002, "msg": "ap off line", "data": []}}
        result = await self.service.device_reboot_aps(1, ["AA"])
        self.assertEqual(result["data"], "le point d'accès est hors ligne")
        self.assertEqual(result["code"], 20002)

    # ---------- corps des requêtes (doc GWN) ----------
    async def test_reboot_and_info_send_mac_key(self):
        await self.service.device_reboot_aps(1, ["AA", "BB"])
        self.assertEqual(self.sent()[1], {"mac": ["AA", "BB"]})
        await self.service.device_info(1, ["AA"])
        self.assertEqual(self.sent()[1], {"mac": ["AA"]})

    async def test_kick_guest_uses_portal_kick_url(self):
        result = await self.service.kick_guest("AP", "CLIENT", "SSID")
        url, payload = self.sent()
        self.assertTrue(result["status"])
        self.assertIn("/oapi/v1.0.0/portal/kick?", url)
        self.assertEqual(payload, {"mac": "AP", "client_mac": "CLIENT", "ssid_name": "SSID"})

    async def test_online_guests_is_awaitable_and_returns_result(self):
        result = await self.service.get_online_guests(1)
        self.assertEqual(result, {"status": True, "data": None})

    async def test_renew_voucher_returns_result(self):
        self.assertEqual(await self.service.renew_voucher(1, 2), {"status": True, "data": None})

    # ---------- SSID + portail ----------
    async def test_create_ssid_uses_the_network_portal(self):
        self.post_data.side_effect = [ok({"result": [{"id": 45497, "name": "STALINE"}]}), ok({"id": 7})]
        result = await self.service.create_ssid(322467, "ZONE")

        url, payload = self.sent()
        self.assertTrue(result["status"])
        self.assertIn("/ssid/create?", url)
        self.assertEqual(payload["ssidPortalEnable"], 1)
        self.assertEqual(payload["ssidPortalPolicy"], 45497)

    async def test_create_ssid_refuses_without_portal(self):
        self.post_data.return_value = ok({"result": []})
        result = await self.service.create_ssid(322467, "ZONE")

        self.assertFalse(result["status"])
        self.assertEqual(self.post_data.await_count, 1)  # seulement list_portals, aucun SSID créé
        self.assertIn("/portal/list?", self.sent()[0])

    async def test_create_ssid_with_explicit_portal_skips_lookup(self):
        await self.service.create_ssid(1, "ZONE", portal_id=50557)
        self.assertEqual(self.post_data.await_count, 1)
        self.assertEqual(self.sent()[1]["ssidPortalPolicy"], 50557)

    async def test_create_vouchers_default_duration_is_not_shared(self):
        await self.service.create_vouchers(network_id=1, upRate=1, downRate=1)
        self.assertEqual(self.sent()[1]["effectDurationMap"], {"d": 0, "h": 0, "m": 30})


class SsidChangeTests(SimpleTestCase):
    """ssid/update remplace toute la configuration : bornes, nom et portail doivent être renvoyés."""

    def setUp(self):
        self.service = GdmsService()
        self.service.secret_key = "secret-de-test"
        self.ssid = {
            "id": 7, "ssidName": "Karim WiFi zone", "ssidRemark": None, "wifiEnabled": 1,
            "portalEnabled": 1, "securityMode": 4, "macFilteringEnabled": 0, "clientIsolationEnabled": 1,
        }
        self.config = {
            "ssidEncryption": 4, "ssidPortalPolicy": 46905, "ssidPortalEnable": None,
            "ssidIsolationMode": "radio", "ssid11K": None, "ssidMcastToUcast": 2,
        }
        self.aps = ok({"result": [{"mac": "AA"}, {"mac": "BB"}]})
        self.updates = []

        async def post(url, payload, **kwargs):
            if "/ssid/list" in url:
                return ok({"result": [self.ssid]})
            if "/ssid/configuration" in url:
                return ok({"configuration": json.dumps(self.config)})
            if "/ap/list" in url:
                return self.aps
            self.updates.append((url, json.loads(payload)))
            return ok()

        patch("app.gdms.api_gdms.get_data", new=AsyncMock(return_value=TOKEN_OK)).start()
        patch("app.gdms.api_gdms.post_data", new=post).start()
        self.addCleanup(patch.stopall)

    async def test_block_only_switches_the_ssid_off(self):
        result = await self.service.block_unblock_ssid(1, 7, "AUTRE NOM", block=True)

        self.assertTrue(result["status"])
        (url, payload), = self.updates
        self.assertIn("/ssid/update", url)
        self.assertEqual(payload["ssidEnable"], 0)
        self.assertEqual(payload["bindMacs"], ["AA", "BB"])
        self.assertEqual(payload["ssidSsid"], "Karim WiFi zone")
        self.assertEqual((payload["ssidPortalEnable"], payload["ssidPortalPolicy"]), ("1", "46905"))
        self.assertEqual((payload["ssidIsolation"], payload["ssidIsolationMode"]), (1, 0))
        self.assertEqual((payload["ssid11K"], payload["ssidMcastToUcast"]), (1, 2))

    async def test_unblock_rebinds_the_access_points_and_keeps_the_portal(self):
        self.ssid["wifiEnabled"] = 0
        await self.service.block_unblock_ssid(1, "7", block=False)

        payload = self.updates[0][1]
        self.assertEqual(payload["ssidEnable"], 1)
        self.assertEqual(payload["bindMacs"], ["AA", "BB"])
        self.assertEqual(payload["ssidPortalEnable"], "1")

    async def test_rename_and_isolation_keep_the_access_points(self):
        await self.service.update_ssid(1, 7, new_name="Nouveau")
        await self.service.set_client_isolation(1, 7, enable=False)

        rename, isolation = (p for _, p in self.updates)
        self.assertEqual((rename["ssidSsid"], rename["ssidEnable"]), ("Nouveau", 1))
        self.assertEqual((isolation["ssidSsid"], isolation["ssidIsolation"]), ("Karim WiFi zone", 0))
        self.assertEqual(rename["bindMacs"], isolation["bindMacs"])
        self.assertEqual(rename["bindMacs"], ["AA", "BB"])

    async def test_network_without_access_point(self):
        self.aps = ok("")
        self.assertTrue((await self.service.block_unblock_ssid(1, 7))["status"])
        self.assertEqual(self.updates[0][1]["bindMacs"], [])

    async def test_nothing_is_written_when_the_state_is_unreadable(self):
        self.aps = {"status": "failled", "message": "timeout"}
        self.assertFalse((await self.service.block_unblock_ssid(1, 7))["status"])

        self.aps = ok("")
        self.config["ssidPortalPolicy"] = None
        self.assertFalse((await self.service.block_unblock_ssid(1, 7, block=False))["status"])

        self.config.update(ssidPortalPolicy=1, ssidEncryption=3)  # protégé, clé absente
        self.assertFalse((await self.service.block_unblock_ssid(1, 7))["status"])

        self.assertFalse((await self.service.block_unblock_ssid(1, 999))["status"])
        self.assertEqual(self.updates, [])
