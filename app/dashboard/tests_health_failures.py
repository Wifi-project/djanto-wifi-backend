from decimal import Decimal
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase, TransactionTestCase
from ninja.errors import HttpError

from app.clients.models import Client
from app.dashboard.failures import list_failures, redeliver_voucher
from app.dashboard.health import network_health, platform_health
from app.gdms.models import Gdms, Network, Profil
from app.transactions.models import Transaction, TransactionStatus, TransactionType

APS = "app.dashboard.health.gdms_service.device_list_aps"
SMS = "app.clients.services.send_sms.send"


def ap_page(*aps, total_page=1):
    return {"status": True, "data": {"result": list(aps), "totalPage": total_page}}


ONLINE = {"status": 1, "mac": "00:0B:82:AA:AA:AA", "name": "Salon", "apType": "GWN7600", "clients": 4, "upTime": 3600}
OFFLINE = {"status": 0, "mac": "00:0B:82:BB:BB:BB", "name": "", "apType": "GWN7600LR", "clients": 2, "upTime": None}


class NetworkHealthTests(TransactionTestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=10)
        Gdms.objects.create(network=self.network, mac_address="00:0b:82:bb:bb:bb", is_online=True)

    def test_counts_devices_and_clients_and_syncs_local_status(self):
        with patch(APS, new_callable=AsyncMock, return_value=ap_page(ONLINE, OFFLINE)):
            data = async_to_sync(network_health)(self.network)

        self.assertEqual(data["status"], "degraded")
        self.assertEqual((data["devices_online"], data["devices_offline"]), (1, 1))
        self.assertEqual(data["clients_connected"], 4)  # les clients d'une borne hors ligne ne comptent pas
        self.assertFalse(data["devices"][0]["online"])  # bornes hors ligne en premier
        self.assertEqual(data["devices"][1]["uptime_seconds"], 3600)
        self.assertFalse(Gdms.objects.get().is_online)

    def test_follows_pagination(self):
        pages = [ap_page(ONLINE, total_page=2), ap_page(dict(ONLINE, mac="CC"), total_page=2)]
        with patch(APS, new_callable=AsyncMock, side_effect=pages) as aps:
            data = async_to_sync(network_health)(self.network)
        self.assertEqual(aps.await_count, 2)
        self.assertEqual((data["status"], data["devices_total"]), ("ok", 2))

    def test_errors(self):
        with self.assertRaises(HttpError) as ctx:
            async_to_sync(network_health)(Network.objects.create(name="Sans GWN"))
        self.assertEqual(ctx.exception.status_code, 400)

        with patch(APS, new_callable=AsyncMock, return_value={"status": False, "data": "token"}):
            with self.assertRaises(HttpError) as ctx:
                async_to_sync(network_health)(self.network)
        self.assertEqual(ctx.exception.status_code, 502)

    def test_platform_health_puts_problems_first_and_isolates_errors(self):
        Network.objects.create(name="Zone B", network_id=20)
        Network.objects.create(name="Zone C", network_id=30)

        async def fake(network_id, page_num, page_size):
            if network_id == 20:
                return {"status": False, "data": "injoignable"}
            return ap_page(ONLINE) if network_id == 30 else ap_page(OFFLINE)

        with patch(APS, new=fake):
            data = async_to_sync(platform_health)()

        self.assertEqual([n["status"] for n in data["networks"]], ["down", "unreachable", "ok"])
        self.assertEqual((data["networks_ok"], data["networks_with_issue"]), (1, 2))
        self.assertEqual(data["clients_connected"], 4)


class FailuresTests(TestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=1)
        self.other = Network.objects.create(name="Zone B")
        self.profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")

        self.failed = self.purchase(TransactionStatus.FAILED)
        self.no_voucher = self.purchase(TransactionStatus.COMPLETED)
        self.sms_not_sent = self.purchase(TransactionStatus.COMPLETED)
        Client.objects.create(network=self.network, profil=self.profil, code_username="A", code_password="A", buy=True,
                              transaction=self.sms_not_sent)
        delivered = self.purchase(TransactionStatus.COMPLETED)
        Client.objects.create(network=self.network, profil=self.profil, code_username="B", code_password="B", buy=True,
                              sms_send=True, transaction=delivered)
        self.purchase(TransactionStatus.FAILED, network=self.other)

    def purchase(self, status, network=None):
        return Transaction.objects.create(
            network=network or self.network, profil=self.profil, phone_number="620000000",
            amount=Decimal("1000"), payment_method="OM", type=TransactionType.VOUCHER_PURCHASE, status=status,
        )

    def test_lists_failures_by_kind(self):
        data = list_failures(self.network, None, None, None, 1, 20)
        self.assertEqual(data["summary"], {"failed_payments": 1, "undelivered": 2, "no_voucher": 1, "sms_not_sent": 1})
        reasons = {row["slug"]: row["reason"] for row in data["result"]}
        self.assertEqual(reasons, {
            self.failed.slug: "payment_failed",
            self.no_voucher.slug: "no_voucher",
            self.sms_not_sent.slug: "sms_not_sent",
        })
        self.assertEqual(list_failures(self.network, "payment", None, None, 1, 20)["total"], 1)
        self.assertEqual(list_failures(self.network, "delivery", None, None, 1, 20)["total"], 2)
        self.assertEqual(list_failures(None, "payment", None, None, 1, 20)["total"], 2)  # admin : tous réseaux

    @patch(SMS, new_callable=AsyncMock, return_value={"status": "success"})
    def test_redeliver_sends_sms_once(self, sms):
        result = redeliver_voucher(self.sms_not_sent.slug, network=self.network)
        again = redeliver_voucher(self.sms_not_sent.slug, network=self.network)

        self.assertTrue(result["sms_sent"])
        self.assertEqual(again["message"], "Voucher déjà livré.")
        sms.assert_awaited_once()
        self.assertEqual(list_failures(self.network, "delivery", None, None, 1, 20)["total"], 1)

    @patch(SMS, new_callable=AsyncMock, return_value={"status": "success"})
    def test_redeliver_assigns_stock_voucher(self, sms):
        # Ticket en stock : même profil que l'achat, validé, généré par le système.
        Client.objects.create(network=self.network, profil=self.profil, code_username="S", code_password="S",
                              status=Client.VALIDE, generate=Client.SYSTEME)
        result = redeliver_voucher(self.no_voucher.slug)
        self.assertTrue(result["voucher_assigned"] and result["sms_sent"])

    def test_redeliver_guards(self):
        with self.assertRaises(HttpError) as ctx:
            redeliver_voucher(self.failed.slug, network=self.network)
        self.assertEqual(ctx.exception.status_code, 409)
        with self.assertRaises(HttpError) as ctx:
            redeliver_voucher(self.no_voucher.slug, network=self.other)  # achat d'un autre réseau
        self.assertEqual(ctx.exception.status_code, 404)
