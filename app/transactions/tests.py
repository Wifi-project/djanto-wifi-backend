from decimal import Decimal
from unittest import skipUnless
from contextlib import nullcontext
from unittest.mock import AsyncMock, patch

from django.db import connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from app.clients import services as client_services
from app.clients.models import Client
from app.clients.services import VoucherGenerationError, credit_network_wallet
from app.gdms.models import Network, Profil
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.transactions.tasks import webhook_task


def webhook(event_type, webhook_data):
    """
    Exécute la tâche Celery directement, sans broker (comme le worker le ferait).
    Une exception est re-levée telle quelle : en appel direct, Celery ne planifie pas de retry.
    """
    return webhook_task.run(event_type=event_type, webhook_data=webhook_data)


# Le verrou de génération est un advisory lock PostgreSQL. Sur SQLite il est remplacé
# par un contexte vide ; le vrai verrou est testé dans SystemVoucherGenerationLockTests (Postgres).
NO_PG_LOCK = patch.object(client_services, "_network_generation_lock", lambda network_id: nullcontext())

SMS_OK = {"status": "success", "message": "sms envoyé avec succès."}
SMS_KO = {"status": "failled", "message": "erreur lors de l'envoie du sms."}


def payment_data(transaction_id="TX-1", status="SUCCESS", paid_amount=1000, received_amount=1000):
    """Le contenu de `data` d'un webhook Djomy (format plat), tel que reçu par webhook_task."""
    data = {"transactionId": transaction_id, "status": status, "receivedAmount": received_amount}
    if paid_amount is not None:
        data["paidAmount"] = paid_amount
    return data


def gdms_mocks(ok=True):
    """Faux GdmsService : les codes sont générés en base, GWN reçoit seulement le lot."""
    result = {"status": True, "data": None} if ok else {"status": False, "data": "erreur"}
    return {"create_vouchers": AsyncMock(return_value=result)}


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
            # Ticket en stock = même profil, validé sur GWN, généré par le système.
            Client.objects.create(
                network=self.network, profil=self.profil, profil_name=self.profil.name,
                code=f"V{i}", status=Client.VALIDE, generate=Client.SYSTEME,
            )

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
        self.assertEqual(voucher.status, Client.BUY)
        self.assertEqual(voucher.profil_id, self.profil.pk)
        self.assertTrue(voucher.sms_send)
        sms.assert_awaited_once()
        self.assertEqual(sms.await_args.args[0], "620000000")
        self.assertIn(voucher.code, sms.await_args.kwargs["message"])

    def test_duplicate_webhook_does_not_credit_or_deliver_twice(self, sms):
        webhook("payment.success", payment_data())
        result = webhook("payment.success", payment_data())

        self.refresh()
        self.assertEqual(result["message"], "Voucher déjà livré.")
        self.assertEqual(self.network.wallet_balance, Decimal("1000"))
        self.assertEqual(Client.objects.filter(status=Client.BUY).count(), 1)
        sms.assert_awaited_once()

    def test_failed_payment_changes_nothing_else(self, sms):
        webhook("payment.failed", payment_data(status="FAILED"))

        self.refresh()
        self.assertEqual(self.transaction.status, TransactionStatus.FAILED)
        self.assertEqual(self.network.wallet_balance, Decimal("0"))
        self.assertFalse(Client.objects.filter(status=Client.BUY).exists())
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
        self.assertEqual(webhook("x", {"status": "SUCCESS"})["status"], "error")
        self.assertEqual(webhook("x", {})["status"], "error")
        sms.assert_not_awaited()

    def test_empty_stock_generates_vouchers_on_gdms(self, sms):
        Client.objects.all().delete()
        mocks = gdms_mocks()
        with patch.multiple("app.clients.services.gdms_service", **mocks), NO_PG_LOCK:
            result = webhook("payment.success", payment_data())

        self.assertEqual(result["status"], "success")
        mocks["create_vouchers"].assert_awaited_once()
        batch = client_services.SYSTEM_VOUCHER_BATCH_SIZE
        self.assertEqual(Client.objects.filter(network=self.network, profil=self.profil).count(), batch)
        voucher = Client.objects.get(transaction=self.transaction)
        self.assertEqual(voucher.status, Client.BUY)
        self.assertTrue(voucher.sms_send)

    def test_stock_of_another_profil_is_not_used(self, sms):
        """Un ticket d'un autre profil ne doit jamais être livré : un lot du bon profil est généré."""
        other = Profil.objects.create(name="1 semaine", price=Decimal("5000"), network=self.network,
                                      session_timeout="7d", session_timeout_dict={"d": 7, "h": 0, "m": 0})
        Client.objects.update(profil=other, profil_name=other.name)
        with patch.multiple("app.clients.services.gdms_service", **gdms_mocks()), NO_PG_LOCK:
            webhook("payment.success", payment_data())

        voucher = Client.objects.get(transaction=self.transaction)
        self.assertEqual(voucher.profil_id, self.profil.pk)
        self.assertEqual(Client.objects.filter(profil=other, status=Client.BUY).count(), 0)

    def test_gdms_failure_keeps_payment_and_retry_delivers(self, sms):
        Client.objects.all().delete()
        with patch.multiple("app.clients.services.gdms_service", **gdms_mocks(ok=False)), NO_PG_LOCK:
            with self.assertRaises(VoucherGenerationError):
                webhook("payment.success", payment_data())

        # Le paiement est enregistré et le solde crédité même si GDMS est en panne.
        self.refresh()
        self.assertEqual(self.transaction.status, TransactionStatus.COMPLETED)
        self.assertEqual(self.network.wallet_balance, Decimal("1000"))
        sms.assert_not_awaited()

        # Le webhook renvoyé par le fournisseur relance uniquement la livraison.
        with patch.multiple("app.clients.services.gdms_service", **gdms_mocks()), NO_PG_LOCK:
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
        self.assertEqual(Client.objects.filter(status=Client.BUY).count(), 1)
        self.assertEqual(sms.await_count, 2)

    def test_amount_mismatch_is_rejected_without_credit_or_voucher(self, sms):
        result = webhook("payment.success", payment_data(paid_amount=10))

        self.refresh()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.transaction.status, TransactionStatus.FAILED)
        self.assertEqual(self.network.wallet_balance, Decimal("0"))
        self.assertFalse(Client.objects.filter(status=Client.BUY).exists())
        sms.assert_not_awaited()

    def test_success_without_paid_amount_is_rejected(self, sms):
        result = webhook("payment.success", payment_data(paid_amount=None))

        self.refresh()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.network.wallet_balance, Decimal("0"))

    def test_unknown_status_is_ignored(self, sms):
        result = webhook("payment.x", payment_data(status="REFUNDED"))

        self.refresh()
        self.assertEqual(result["status"], "ignored")
        self.assertEqual(self.transaction.status, TransactionStatus.PENDING)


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
        mocks = gdms_mocks()
        for mock in mocks.values():
            original = mock.return_value
            mock.side_effect = lambda *a, _r=original, **k: (self.assert_not_in_atomic(), _r)[1]

        sms = AsyncMock(side_effect=lambda *a, **k: (self.assert_not_in_atomic(), SMS_OK)[1])
        with patch.multiple("app.clients.services.gdms_service", **mocks), NO_PG_LOCK, \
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
            },
        }

    def post(self, **headers):
        return self.client.post(self.url, self.payload(), content_type="application/json", headers=headers)

    @patch("app.transactions.services.webhook_task")
    def test_missing_signature_is_rejected(self, task):
        self.assertEqual(self.post().status_code, 400)
        task.delay.assert_not_called()

    @patch("app.transactions.services.webhook_task")
    def test_malformed_signature_is_rejected(self, task):
        self.assertEqual(self.post(**{"X-Webhook-Signature": "pas-de-separateur"}).status_code, 401)
        task.delay.assert_not_called()

    @patch("app.transactions.services.webhook_task")
    def test_wrong_signature_is_rejected(self, task):
        response = self.post(**{"X-Webhook-Signature": "v1:" + "0" * 64})
        self.assertEqual(response.status_code, 401)
        task.delay.assert_not_called()

    @patch("app.transactions.services.webhook_task")
    @patch("app.transactions.services.djomy_client.webhook_signature_check", return_value=True)
    def test_valid_signature_is_queued(self, check, task):
        response = self.post(**{"X-Webhook-Signature": "v1:signature"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(check.call_args.kwargs["signature_header"], "v1:signature")
        task.delay.assert_called_once()
        self.assertEqual(task.delay.call_args.kwargs["event_type"], "payment.success")
        self.assertEqual(task.delay.call_args.kwargs["webhook_data"]["transactionId"], "TX-1")


@skipUnless(connection.vendor == "postgresql", "advisory lock : nécessite PostgreSQL (lancer dans Docker)")
class SystemVoucherGenerationLockTests(TransactionTestCase):
    """
    Deux achats simultanés avec un stock vide : un seul lot doit être généré sur GDMS.
    Le verrou est le VRAI advisory lock Postgres (chaque thread a sa propre connexion,
    comme deux workers). Le stock, les tickets et GDMS sont simulés.
    """

    def test_concurrent_calls_generate_only_one_batch(self):
        import threading
        import time
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from app.clients import services

        stock = {"free": False}  # le stock simulé : vide au départ

        def fake_free_vouchers(network, profil=None):
            return SimpleNamespace(exists=lambda: stock["free"])

        def slow_create_vouchers(**kwargs):
            time.sleep(0.2)  # GDMS lent : laisse au second thread le temps d'arriver
            return {"status": True, "data": None}

        fake_client = MagicMock()
        fake_client.objects.filter.return_value.update.side_effect = lambda **kw: stock.update(free=True)

        network = SimpleNamespace(pk=999, network_id=1)
        profil = SimpleNamespace(name="1h", price=1000, up_rate=1, down_rate=1,
                                 session_timeout_dict={"d": 0, "h": 1, "m": 0}, shared_users=1)
        create = AsyncMock(side_effect=slow_create_vouchers)
        results = []

        def run_in_own_connection():
            from django.db import connection as thread_connection
            try:
                results.append(services.generate_system_vouchers(network, profil))
            finally:
                thread_connection.close()  # chaque thread ferme sa connexion Postgres

        with patch.object(services, "_free_system_vouchers", fake_free_vouchers), \
             patch.object(services, "creer_tickets", return_value=["AAAAAAAA"]), \
             patch.object(services, "Client", fake_client), \
             patch.object(services.gdms_service, "create_vouchers", create):
            threads = [
                threading.Thread(target=run_in_own_connection) for _ in range(2)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(create.await_count, 1)       # un seul lot créé sur GDMS
        self.assertEqual(sorted(results), [0, 1])     # le second appel n'a rien généré


class PostgresAdvisoryLockTests(SimpleTestCase):
    """Le chemin Postgres du verrou, avec une connexion simulée (pas besoin de Postgres)."""

    def _fake_connection(self, try_lock_results):
        from unittest.mock import MagicMock

        conn = MagicMock()
        conn.vendor = "postgresql"
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [(r,) for r in try_lock_results]
        return conn, cursor

    def _sql_calls(self, cursor):
        return [c.args[0] for c in cursor.execute.call_args_list]

    def test_lock_is_released_even_if_generation_fails(self):
        from app.clients import services

        conn, cursor = self._fake_connection([True])
        with patch.object(services, "connection", conn):
            with self.assertRaises(VoucherGenerationError):
                with services._network_generation_lock(7):
                    raise VoucherGenerationError("GDMS en panne")

        sql = self._sql_calls(cursor)
        self.assertIn("pg_try_advisory_lock", sql[0])
        self.assertIn("pg_advisory_unlock", sql[-1])
        self.assertEqual(cursor.execute.call_args_list[-1].args[1], [services.VOUCHER_LOCK_NAMESPACE, 7])

    def test_gives_up_after_timeout_without_unlocking(self):
        from app.clients import services

        conn, cursor = self._fake_connection([False] * 100)
        with patch.object(services, "connection", conn), \
             patch.object(services, "VOUCHER_LOCK_TIMEOUT_SECONDS", 0.05), \
             patch.object(services, "VOUCHER_LOCK_POLL_SECONDS", 0.01):
            with self.assertRaises(VoucherGenerationError):
                with services._network_generation_lock(7):
                    self.fail("ne doit pas entrer sans le verrou")

        # Verrou jamais obtenu : on ne libère pas celui d'un autre worker.
        self.assertFalse(any("pg_advisory_unlock" in s for s in self._sql_calls(cursor)))


class WebhookSignatureTests(SimpleTestCase):
    """
    Vérification RÉELLE de la signature Djomy (aucun mock sur le calcul HMAC),
    contrairement à WebhookEndpointSignatureTests qui simule webhook_signature_check.
    """
    SECRET = "client-secret-de-test"
    API_KEY = "client-id-de-test"
    BODY = (
        b'{"message":"Statut du paiement","eventType":"payment.success",'
        b'"eventId":"8bfd5709-737c-4254-99a7-57a3d630b349",'
        b'"data":{"transactionId":"TX-1","status":"SUCCESS","paidAmount":1000},'
        b'"timestamp":"2026-01-01T00:00:00Z"}'
    )

    def sign(self, body, secret=None):
        import hashlib
        import hmac as _hmac
        return "v1:" + _hmac.new((secret or self.SECRET).encode(), body, hashlib.sha256).hexdigest()

    def check(self, body, header):
        from app.api_extern.djomy import HmacGen
        return HmacGen.verify_webhook_signature(self.SECRET, body, header)

    # --- la fonction de vérification seule ---

    def test_correct_signature_is_accepted(self):
        self.assertTrue(self.check(self.BODY, self.sign(self.BODY)))

    def test_uppercase_hex_is_accepted(self):
        self.assertTrue(self.check(self.BODY, self.sign(self.BODY).upper().replace("V1:", "v1:")))

    def test_modified_body_is_rejected(self):
        # Un attaquant reprend une vraie signature et change le montant.
        forged = self.BODY.replace(b'"paidAmount":1000', b'"paidAmount":9000000')
        self.assertFalse(self.check(forged, self.sign(self.BODY)))

    def test_old_formula_hmac_of_api_key_is_rejected(self):
        # L'ancienne vérification : HMAC(secret, api_key), la valeur fixe.
        import hashlib
        import hmac as _hmac
        old = "v1:" + _hmac.new(self.SECRET.encode(), self.API_KEY.encode(), hashlib.sha256).hexdigest()
        self.assertFalse(self.check(self.BODY, old))

    def test_wrong_secret_is_rejected(self):
        self.assertFalse(self.check(self.BODY, self.sign(self.BODY, secret="autre-secret")))

    def test_unknown_version_or_bad_format_is_rejected(self):
        sig = self.sign(self.BODY).split(":", 1)[1]
        self.assertFalse(self.check(self.BODY, "v2:" + sig))
        self.assertFalse(self.check(self.BODY, sig))          # pas de "v1:"
        self.assertFalse(self.check(self.BODY, ""))

    def test_missing_secret_rejects_everything(self):
        from app.api_extern.djomy import HmacGen
        self.assertFalse(HmacGen.verify_webhook_signature("", self.BODY, self.sign(self.BODY, secret="")))
        self.assertFalse(HmacGen.verify_webhook_signature(None, self.BODY, self.sign(self.BODY)))

    # --- le service handle_transaction_webhook (vrai calcul HMAC) ---

    def call_service(self, header):
        import json
        from app.transactions import services
        with patch.object(services.djomy_client, "secret_key", self.SECRET), \
             patch.object(services, "webhook_task") as task:
            try:
                result = services.handle_transaction_webhook(header, self.BODY, json.loads(self.BODY))
            except Exception as exc:  # HttpError
                return exc, task
            return result, task

    def test_service_queues_valid_webhook(self):
        result, task = self.call_service(self.sign(self.BODY))
        self.assertEqual(result["status"], "success")
        task.delay.assert_called_once()
        self.assertEqual(task.delay.call_args.kwargs["event_type"], "payment.success")
        self.assertEqual(task.delay.call_args.kwargs["webhook_data"]["paidAmount"], 1000)

    def test_service_rejects_invalid_webhook_with_401_and_does_not_queue(self):
        from ninja.errors import HttpError
        result, task = self.call_service("v1:" + "0" * 64)
        self.assertIsInstance(result, HttpError)
        self.assertEqual(result.status_code, 401)
        task.delay.assert_not_called()
