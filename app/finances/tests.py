import json
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.test import TestCase
from ninja.errors import HttpError
from ninja_simple_jwt.jwt.token_operations import get_access_token_for_user

from app.finances.models import GainSysteme, Withdrawal, WithdrawalPasswordAttempt, WithdrawalStatus
from app.finances.services import request_withdrawal
from app.finances.utils import calcul_deduction
from app.gdms.models import Network, NetworkOwner
from app.permissions.tests import JwtKeysMixin
from app.transactions.models import TransactionStatus, TransactionType
from app.transactions.tasks import webhook
from app.users.models import User

PASSWORD = "Secret123"
PAYOUT = "app.finances.services.adapeter_payement.payOut"


def payout_webhook(payout_id, status):
    return {"payout": {"payoutId": payout_id, "status": status}}


class WithdrawalFixtureMixin:
    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@test.com", password=PASSWORD, first_name="A", last_name="B", phone_number="620000000"
        )
        self.network = Network.objects.create(
            name="Zone A", commission_rate=Decimal("15.00"), wallet_balance=Decimal("100000")
        )
        patcher = patch(PAYOUT, new_callable=AsyncMock, return_value={"payoutId": "PO-1"})
        self.payout = patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, key="key-1", amount=50000, password=PASSWORD):
        data = {"amount": Decimal(amount), "password": password, "provider": "OM"}
        return request_withdrawal(self.network, self.user, data, key)

    def balance(self):
        self.network.refresh_from_db()
        return self.network.wallet_balance

    def assertHttp(self, status, func, *args, **kwargs):
        with self.assertRaises(HttpError) as ctx:
            func(*args, **kwargs)
        self.assertEqual(ctx.exception.status_code, status)


class CommissionTests(TestCase):
    def test_commission_rounded_to_whole_franc(self):
        self.assertEqual(calcul_deduction(Decimal("50000"), Decimal("15")), (Decimal("42500"), Decimal("7500")))
        self.assertEqual(calcul_deduction(Decimal("10001"), Decimal("12.5")), (Decimal("8751"), Decimal("1250")))
        self.assertEqual(calcul_deduction(Decimal("10000"), Decimal("0")), (Decimal("10000"), Decimal("0")))


class WithdrawalTests(WithdrawalFixtureMixin, TestCase):
    def test_request_debits_and_sends_net_amount(self):
        withdrawal, created = self.request()

        self.assertTrue(created)
        self.assertEqual(withdrawal.status, WithdrawalStatus.PROCESSING)
        self.assertEqual((withdrawal.amount, withdrawal.commission_amount, withdrawal.net_amount),
                         (Decimal("50000"), Decimal("7500"), Decimal("42500")))
        self.assertEqual(withdrawal.payout_id, "PO-1")
        self.assertEqual(withdrawal.transaction.transaction_id, "PO-1")
        self.assertEqual(withdrawal.transaction.type, TransactionType.WITHDRAWAL_OWNER)
        self.assertEqual(self.balance(), Decimal("50000"))
        self.assertEqual(self.payout.await_args.kwargs["amount"], 42500)

    def test_same_idempotency_key_does_not_debit_or_pay_twice(self):
        first, _ = self.request()
        second, created = self.request()

        self.assertFalse(created)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(self.balance(), Decimal("50000"))
        self.assertEqual(self.payout.await_count, 1)

    def test_invalid_requests_change_nothing(self):
        self.request()
        self.assertHttp(409, self.request, amount=20000)        # même clé, autre montant
        self.assertHttp(400, self.request, key=None)
        self.assertHttp(400, self.request, key="k2", amount=5000)    # sous le minimum
        self.assertHttp(400, self.request, key="k3", amount=60000)   # solde insuffisant
        Network.objects.filter(pk=self.network.pk).update(admin_blocked=True)
        self.assertHttp(403, self.request, key="k4", amount=10000)
        self.assertEqual(self.balance(), Decimal("50000"))
        self.assertEqual(Withdrawal.objects.count(), 1)

    def test_password_locked_after_three_failures(self):
        self.assertHttp(403, self.request, key="a", password="bad")
        self.assertHttp(403, self.request, key="b", password="bad")
        self.assertHttp(429, self.request, key="c", password="bad")
        self.assertHttp(429, self.request, key="d")  # même le bon mot de passe est bloqué
        self.assertEqual(self.balance(), Decimal("100000"))

        WithdrawalPasswordAttempt.objects.all().delete()
        self.request(key="e")
        self.assertEqual(self.balance(), Decimal("50000"))

    def test_success_resets_password_failures(self):
        self.assertHttp(403, self.request, key="a", password="bad")
        self.request(key="b")
        self.assertFalse(WithdrawalPasswordAttempt.objects.exists())

    def test_refused_payout_refunds(self):
        self.payout.return_value = None
        withdrawal, _ = self.request()

        self.assertEqual(withdrawal.status, WithdrawalStatus.FAILED)
        self.assertEqual(withdrawal.transaction.status, TransactionStatus.FAILED)
        self.assertEqual(self.balance(), Decimal("100000"))

    def test_payout_exception_refunds(self):
        self.payout.side_effect = RuntimeError("boom")
        withdrawal, _ = self.request()
        self.assertEqual(withdrawal.status, WithdrawalStatus.FAILED)
        self.assertEqual(self.balance(), Decimal("100000"))

    def test_webhook_success_records_system_gain_once(self):
        withdrawal, _ = self.request()
        webhook("payout", payout_webhook("PO-1", "SUCCESS"))
        webhook("payout", payout_webhook("PO-1", "SUCCESS"))

        withdrawal.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalStatus.COMPLETED)
        self.assertEqual(GainSysteme.objects.get().amount, Decimal("7500"))
        self.assertEqual(self.balance(), Decimal("50000"))

    def test_webhook_failure_refunds_once(self):
        withdrawal, _ = self.request()
        webhook("payout", payout_webhook("PO-1", "FAILED"))
        webhook("payout", payout_webhook("PO-1", "FAILED"))

        withdrawal.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalStatus.FAILED)
        self.assertEqual(self.balance(), Decimal("100000"))
        self.assertFalse(GainSysteme.objects.exists())


class FinanceApiTests(JwtKeysMixin, WithdrawalFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        User.objects.filter(pk=self.user.pk).update(is_superuser=True)  # contourne les groupes de permissions
        NetworkOwner.objects.create(network=self.network, user=self.user)
        token = get_access_token_for_user(self.user)[0]
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def post_withdrawal(self, key):
        extra = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
        return self.client.post(
            f"/api/finances/network/{self.network.slug}/withdrawals",
            data=json.dumps({"amount": 50000, "password": PASSWORD, "provider": "OM"}),
            content_type="application/json",
            **self.headers, **extra,
        )

    def test_request_and_list(self):
        self.assertEqual(self.post_withdrawal(None).status_code, 400)
        first = self.post_withdrawal("abc")
        second = self.post_withdrawal("abc")
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["slug"], second.json()["slug"])
        self.assertEqual(first.json()["net_amount"], "42500.00")
        self.assertEqual(self.balance(), Decimal("50000"))

        listing = self.client.get(f"/api/finances/network/{self.network.slug}/withdrawals", **self.headers)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()["total"], 1)

        dash = self.client.get(f"/api/dashboard/network/{self.network.slug}", **self.headers)
        self.assertEqual(dash.status_code, 200, dash.content)
        self.assertEqual(dash.json()["withdrawals"]["processing_count"], 1)

        admin = self.client.get("/api/dashboard/admin", **self.headers)
        self.assertEqual(admin.status_code, 200, admin.content)
        self.assertEqual(admin.json()["withdrawals"]["processing_count"], 1)
