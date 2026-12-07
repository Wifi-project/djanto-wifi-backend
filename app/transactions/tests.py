from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.db import connection
from django.test import TestCase, TransactionTestCase

from app.clients.models import Client
from app.clients.services import VoucherGenerationError, credit_network_wallet
from app.gdms.models import Network, Profil
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.transactions.tasks import webhook

SMS_OK = {"status": "success", "message": "sms envoyé avec succès."}
SMS_KO = {"status": "failled", "message": "erreur lors de l'envoie du sms."}


def payment_data(transaction_id="TX-1", status="SUCCESS", received_amount=1000):
    return {
        "payment": {
            "transactionId": transaction_id,
            "status": status,
            "receivedAmount": received_amount,
        }
    }


def gdms_mocks(passwords):
    """Faux GdmsService : création du lot, recherche du groupe, liste des vouchers."""
    return {
        "create_vouchers": AsyncMock(return_value={"status": True, "data": None}),
        "list_group_voucher": AsyncMock(return_value={"status": True, "data": {"result": [{"id": 42}]}}),
        "list_voucher_in_group": AsyncMock(
            return_value={"status": True, "data": {"result": [{"password": p} for p in passwords]}}
        ),
    }


class WebhookFixtureMixin:
    def make_fixtures(self, stock=2):
        self.network = Network.objects.create(name="Zone A", network_id=1, wallet_balance=Decimal("0"))
        self.profil = Profil.objects.create(
            name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h",
            session_timeout_dict={"d": 0, "h": 1, "m": 0},
        )
        self.transaction = Transaction.objects.create(
            transaction_id="TX-1",
            phone_number="620000000",
            amount=Decimal("1000"),
            network=self.network,
            profil=self.profil,
            payment_method="OM",
            type=TransactionType.VOUCHER_PURCHASE,
        )
        for i in range(stock):
            Client.objects.create(network=self.network, code_username=f"V{i}", code_password=f"V{i}")

    def refresh(self):
        self.network.refresh_from_db()
        self.transaction.refresh_from_db()


@patch("app.clients.services.send_sms.send", new_callable=AsyncMock, return_value=SMS_OK)
class VoucherPurchaseWebhookTests(WebhookFixtureMixin, TestCase):
    def setUp(self):
        self.make_fixtures()

    def test_success_completes_credits_reserves_and_sends_sms(self, sms):
        result = webhook("payment.success", payment_data())

        self.refresh()
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.transaction.status, TransactionStatus.COMPLETED)
        self.assertEqual(self.transaction.receivedAmount, Decimal("1000"))
        self.assertEqual(self.network.wallet_balance, Decimal("1000"))

        voucher = Client.objects.get(transaction=self.transaction)
        self.assertTrue(voucher.buy)
        self.assertTrue(voucher.sms_send)
        sms.assert_awaited_once()
        self.assertEqual(sms.await_args.args[0], "620000000")
        self.assertIn(voucher.code_password, sms.await_args.kwargs["message"])

    def test_duplicate_webhook_does_not_credit_or_deliver_twice(self, sms):
        webhook("payment.success", payment_data())
        result = webhook("payment.success", payment_data())

        self.refresh()
        self.assertEqual(result["message"], "Voucher déjà livré.")
        self.assertEqual(self.network.wallet_balance, Decimal("1000"))
        self.assertEqual(Client.objects.filter(buy=True).count(), 1)
        sms.assert_awaited_once()

    def test_failed_payment_changes_nothing_else(self, sms):
        webhook("payment.failed", payment_data(status="FAILED"))

        self.refresh()
        self.assertEqual(self.transaction.status, TransactionStatus.FAILED)
        self.assertEqual(self.network.wallet_balance, Decimal("0"))
        self.assertFalse(Client.objects.filter(buy=True).exists())
        sms.assert_not_awaited()

    def test_success_after_failure_is_ignored(self, sms):
        webhook("payment.failed", payment_data(status="FAILED"))
        result = webhook("payment.success", payment_data())

        self.refresh()
        self.assertEqual(result["status"], "ignored")
        self.assertEqual(self.transaction.status, TransactionStatus.FAILED)
        self.assertEqual(self.network.wallet_balance, Decimal("0"))
        sms.assert_not_awaited()

    def test_pending_status_only_updates_transaction(self, sms):
        webhook("payment.pending", payment_data(status="PENDING"))

        self.refresh()
        self.assertEqual(self.transaction.status, TransactionStatus.PENDING)
        self.assertEqual(self.network.wallet_balance, Decimal("0"))
        sms.assert_not_awaited()

    def test_unknown_or_missing_transaction_id(self, sms):
        self.assertEqual(webhook("x", payment_data(transaction_id="NOPE"))["status"], "error")
        self.assertEqual(webhook("x", {"payment": {"status": "SUCCESS"}})["status"], "error")
        self.assertEqual(webhook("x", {})["status"], "error")
        sms.assert_not_awaited()

    def test_empty_stock_generates_vouchers_on_gdms(self, sms):
        Client.objects.all().delete()
        mocks = gdms_mocks(["A1", "A2", "A3"])
        with patch.multiple("app.clients.services.gdms_service", **mocks):
            result = webhook("payment.success", payment_data())

        self.assertEqual(result["status"], "success")
        mocks["create_vouchers"].assert_awaited_once()
        self.assertEqual(Client.objects.filter(network=self.network).count(), 3)
        voucher = Client.objects.get(transaction=self.transaction)
        self.assertTrue(voucher.buy and voucher.sms_send)

    def test_gdms_failure_keeps_payment_and_retry_delivers(self, sms):
        Client.objects.all().delete()
        failing = gdms_mocks([])
        failing["create_vouchers"] = AsyncMock(return_value={"status": False, "data": "erreur"})
        with patch.multiple("app.clients.services.gdms_service", **failing):
            with self.assertRaises(VoucherGenerationError):
                webhook("payment.success", payment_data())

        # Le paiement est enregistré et le solde crédité même si GDMS est en panne.
        self.refresh()
        self.assertEqual(self.transaction.status, TransactionStatus.COMPLETED)
        self.assertEqual(self.network.wallet_balance, Decimal("1000"))
        sms.assert_not_awaited()

        # Le webhook renvoyé par le fournisseur relance uniquement la livraison.
        with patch.multiple("app.clients.services.gdms_service", **gdms_mocks(["B1"])):
            result = webhook("payment.success", payment_data())

        self.refresh()
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.network.wallet_balance, Decimal("1000"))
        self.assertTrue(Client.objects.get(transaction=self.transaction).sms_send)

    def test_sms_failure_then_retry_resends_same_voucher(self, sms):
        sms.return_value = SMS_KO
        first = webhook("payment.success", payment_data())
        voucher_id = Client.objects.get(transaction=self.transaction).pk

        sms.return_value = SMS_OK
        second = webhook("payment.success", payment_data())

        self.assertEqual(first["status"], "warning")
        self.assertEqual(second["status"], "success")
        self.assertEqual(Client.objects.get(transaction=self.transaction).pk, voucher_id)
        self.assertEqual(Client.objects.filter(buy=True).count(), 1)
        self.assertEqual(sms.await_count, 2)


class CreditWalletTests(TestCase):
    def test_credit_is_applied_in_database_not_from_stale_instance(self):
        network = Network.objects.create(name="Zone B", wallet_balance=Decimal("500"))
        stale = Network.objects.get(pk=network.pk)

        credit_network_wallet(network.pk, Decimal("100"))
        credit_network_wallet(stale.pk, Decimal("250"))

        network.refresh_from_db()
        self.assertEqual(network.wallet_balance, Decimal("850"))


class NetworkCallsOutsideDbTransactionTests(WebhookFixtureMixin, TransactionTestCase):
    """GDMS et SMS ne doivent jamais être appelés pendant qu'une transaction DB est ouverte."""

    def assert_not_in_atomic(self, *args, **kwargs):
        self.assertFalse(connection.in_atomic_block, "appel réseau effectué dans un bloc atomic")

    def test_gdms_and_sms_called_outside_atomic_block(self):
        self.make_fixtures(stock=0)
        mocks = gdms_mocks(["C1"])
        for mock in mocks.values():
            original = mock.return_value
            mock.side_effect = lambda *a, _r=original, **k: (self.assert_not_in_atomic(), _r)[1]

        sms = AsyncMock(side_effect=lambda *a, **k: (self.assert_not_in_atomic(), SMS_OK)[1])
        with patch.multiple("app.clients.services.gdms_service", **mocks), \
                patch("app.clients.services.send_sms.send", sms):
            result = webhook("payment.success", payment_data())

        self.assertEqual(result["status"], "success")
        for mock in mocks.values():
            mock.assert_awaited_once()
        sms.assert_awaited_once()


class WebhookEndpointSignatureTests(TestCase):
    url = "/api/transactions/webhook/transactions"

    def payload(self):
        return {
            "message": "ok",
            "eventType": "payment.success",
            "eventId": "evt-1",
            "timestamp": "2026-01-01T00:00:00Z",
            "data": {
                "payment": {
                    "transactionId": "TX-1",
                    "status": "SUCCESS",
                    "paidAmount": 1000,
                    "receivedAmount": 1000,
                    "fees": 0,
                    "paymentMethod": "OM",
                    "merchantPaymentReference": "ref",
                    "payerIdentifier": "620000000",
                    "currency": "GNF",
                    "createdAt": "2026-01-01T00:00:00Z",
                }
            },
        }

    def post(self, **headers):
        return self.client.post(self.url, self.payload(), content_type="application/json", headers=headers)

    @patch("app.transactions.services.webhook")
    def test_missing_signature_is_rejected(self, processed):
        self.assertEqual(self.post().status_code, 400)
        processed.assert_not_called()

    @patch("app.transactions.services.webhook")
    def test_malformed_signature_is_rejected(self, processed):
        self.assertEqual(self.post(**{"X-Webhook-Signature": "pas-de-separateur"}).status_code, 400)
        processed.assert_not_called()

    @patch("app.transactions.services.webhook")
    def test_wrong_signature_is_rejected(self, processed):
        response = self.post(**{"X-Webhook-Signature": "v1:" + "0" * 64})
        self.assertGreaterEqual(response.status_code, 400)
        processed.assert_not_called()

    @patch("app.transactions.services.webhook", return_value={"status": "success"})
    @patch("app.transactions.services.DjomyClient.webhook_signature_check", new_callable=AsyncMock, return_value=True)
    def test_valid_signature_is_processed(self, check, processed):
        response = self.post(**{"X-Webhook-Signature": "v1:signature"})

        self.assertEqual(response.status_code, 200)
        check.assert_awaited_once_with(received_signature="signature")
        processed.assert_called_once()
