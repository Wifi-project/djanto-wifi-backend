from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError

from app.clients.models import Client
from app.dashboard.services import admin_dashboard, network_dashboard
from app.finances.models import GainSysteme, Withdrawal, WithdrawalStatus
from app.gdms.models import Network, Profil
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.users.models import User


class DashboardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="o@test.com", password="x", first_name="A", last_name="B", phone_number="620000000"
        )
        self.network = Network.objects.create(name="Zone A", wallet_balance=Decimal("3000"))
        self.other = Network.objects.create(name="Zone B")
        self.profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")
        for status in (TransactionStatus.COMPLETED, TransactionStatus.COMPLETED, TransactionStatus.FAILED):
            self.tx(self.network, TransactionType.VOUCHER_PURCHASE, status, "1000", profil=self.profil)
        self.tx(self.other, TransactionType.VOUCHER_PURCHASE, TransactionStatus.COMPLETED, "5000")
        self.tx(self.network, TransactionType.SUBSCRIPTION, TransactionStatus.COMPLETED, "15000")
        self.tx(None, TransactionType.CONFIGURATION, TransactionStatus.COMPLETED, "950000")
        Client.objects.create(network=self.network, profil=self.profil, code_username="v", code_password="v")
        Client.objects.create(network=self.network, profil=self.profil, code_username="w", code_password="w", buy=True)
        w = Withdrawal.objects.create(
            network=self.network, user=self.user, amount=Decimal("10000"), commission_rate=Decimal("15"),
            commission_amount=Decimal("1500"), net_amount=Decimal("8500"), phone_number="620000000",
            provider="OM", idempotency_key="k", status=WithdrawalStatus.COMPLETED, completed_at=timezone.now(),
        )
        GainSysteme.objects.create(network=self.network, withdrawal=w, amount=Decimal("1500"))

    def tx(self, network, type, status, amount, **extra):
        return Transaction.objects.create(
            network=network, type=type, status=status, amount=Decimal(amount), payment_method="OM", **extra
        )

    def test_network_dashboard_only_counts_own_completed_sales(self):
        data = network_dashboard(self.network)
        self.assertEqual(data["sales"]["period"], {"amount": Decimal("2000"), "count": 2})
        self.assertEqual(data["sales"]["today"]["count"], 2)
        self.assertEqual(data["wallet"]["balance"], Decimal("3000"))
        self.assertEqual(data["withdrawals"]["commission_paid"], Decimal("1500"))
        self.assertEqual(data["withdrawals"]["net_received"], Decimal("8500"))
        self.assertEqual(data["vouchers"], {"available": 1, "sold": 1})
        self.assertEqual(len(data["sales_by_day"]), 30)
        self.assertEqual(data["sales_by_day"][-1]["amount"], Decimal("2000"))

    def test_admin_dashboard(self):
        old = self.tx(self.network, TransactionType.VOUCHER_PURCHASE, TransactionStatus.COMPLETED, "10000")
        Transaction.objects.filter(pk=old.pk).update(created_at=timezone.localdate() - timedelta(days=400))

        data = admin_dashboard()
        self.assertEqual(data["sales"]["period"], {"amount": Decimal("7000"), "count": 3})
        self.assertEqual(data["sales"]["all_time"]["amount"], Decimal("17000"))
        self.assertEqual(data["revenue"]["period"], {
            "commissions": Decimal("1500"),
            "subscriptions": Decimal("15000"),
            "configurations": Decimal("950000"),
            "total": Decimal("966500"),
        })
        self.assertEqual(data["top_networks"][0]["name"], "Zone B")
        self.assertEqual(data["by_day"][-1], {"date": timezone.localdate(), "sales": Decimal("7000"), "revenue": Decimal("966500")})
        self.assertEqual(data["networks"]["total"], 2)
        self.assertEqual(data["networks"]["wallet_total"], Decimal("3000"))
        self.assertEqual(data["withdrawals"]["paid_in_period_net_amount"], Decimal("8500"))

    def test_invalid_period(self):
        today = timezone.localdate()
        with self.assertRaises(HttpError):
            admin_dashboard(today, today - timedelta(days=1))
        with self.assertRaises(HttpError):
            admin_dashboard(today - timedelta(days=400), today)
