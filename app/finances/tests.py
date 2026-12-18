"""
Retraits : cycle manuel
    pending --take (admin)--> processing --approve (admin)--> completed
       |                          |
       +--cancel (demandeur)--> cancelled      (montant restitué)
       +--------reject (admin)--> failed <-----+ (montant restitué)
"""
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError
from ninja_simple_jwt.jwt.token_operations import get_access_token_for_user

from app.finances import services as fs
from app.finances.models import GainSysteme, Withdrawal, WithdrawalPasswordAttempt, WithdrawalStatus
from app.finances.utils import calcul_deduction
from app.gdms.models import Network, NetworkOwner
from app.permissions.enum_permissions import PermissionsEnum as P
from app.permissions.models import PermissionGroup, Permissions
from app.permissions.tests import JwtKeysMixin
from app.transactions.models import PaymentMethod, Transaction, TransactionStatus, TransactionType
from app.users.models import User

PASSWORD = "Secret123"


class WithdrawalFixtureMixin:
    def setUp(self):
        make = lambda email, **extra: User.objects.create_user(  # noqa: E731
            email=email, password=PASSWORD, first_name="A", last_name="B", phone_number="620000000", **extra
        )
        self.user = make("owner@test.com")
        self.other = make("other@test.com")
        self.admin = make("admin@test.com", user_type=User.ADMIN)
        self.network = Network.objects.create(
            name="Zone A", commission_rate=Decimal("15.00"), wallet_balance=Decimal("100000"),
            configuration_paid=True, subscription_expire_at=timezone.localdate() + timedelta(days=30),
        )
        PaymentMethod.objects.create(name="Orange Money", code="OM", is_active=True)
        # Les emails passent par Celery : on n'envoie rien pendant les tests.
        patcher = patch("app.commone.email.send_async_email_task")
        self.mail = patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, amount=50000, password=PASSWORD, provider="OM", user=None):
        data = {"amount": Decimal(amount), "password": password, "provider": provider}
        with self.captureOnCommitCallbacks(execute=True):
            return fs.request_withdrawal(self.network, user or self.user, data)

    def balance(self):
        self.network.refresh_from_db()
        return self.network.wallet_balance

    def reload(self, withdrawal):
        return Withdrawal.objects.select_related("transaction").get(pk=withdrawal.pk)

    def assertHttp(self, status, func, *args, **kwargs):
        with self.assertRaises(HttpError) as ctx:
            func(*args, **kwargs)
        self.assertEqual(ctx.exception.status_code, status)


class CommissionTests(TestCase):
    def test_commission_rounded_to_whole_franc(self):
        self.assertEqual(calcul_deduction(Decimal("50000"), Decimal("15")), (Decimal("42500"), Decimal("7500")))
        self.assertEqual(calcul_deduction(Decimal("10001"), Decimal("12.5")), (Decimal("8751"), Decimal("1250")))
        self.assertEqual(calcul_deduction(Decimal("10000"), Decimal("0")), (Decimal("10000"), Decimal("0")))


class WithdrawalRequestTests(WithdrawalFixtureMixin, TestCase):
    def test_request_debits_and_creates_pending(self):
        w = self.request()

        self.assertEqual(w.status, WithdrawalStatus.PENDING)
        self.assertEqual((w.amount, w.commission_amount, w.net_amount),
                         (Decimal("50000"), Decimal("7500"), Decimal("42500")))
        self.assertEqual(w.transaction.type, TransactionType.WITHDRAWAL_OWNER)
        self.assertEqual(w.transaction.status, TransactionStatus.PENDING)
        self.assertEqual(self.balance(), Decimal("50000"))
        self.assertTrue(w.idempotency_key)
        self.assertIn("enregistrée", self.mail.delay.call_args.kwargs["subject"])

    def test_only_one_withdrawal_in_progress_per_network(self):
        self.request(amount=20000)
        self.assertHttp(409, self.request, amount=20000)
        self.assertEqual(self.balance(), Decimal("80000"))

    def test_second_withdrawal_of_same_user_after_closing(self):
        first = self.request(amount=20000)
        fs.cancel_withdrawal(first.slug, self.user)
        self.request(amount=20000)  # la contrainte (user, idempotency_key) ne bloque plus
        self.assertEqual(Withdrawal.objects.filter(user=self.user).count(), 2)

    def test_invalid_requests_change_nothing(self):
        self.assertHttp(400, self.request, amount=5000)           # sous le minimum
        self.assertHttp(400, self.request, amount=200000)         # solde insuffisant
        self.assertHttp(400, self.request, provider="MOMO")       # moyen de paiement absent
        Network.objects.filter(pk=self.network.pk).update(admin_blocked=True)
        self.assertHttp(403, self.request, amount=10000)
        self.assertEqual(self.balance(), Decimal("100000"))
        self.assertFalse(Withdrawal.objects.exists())

    def test_password_locked_after_three_failures(self):
        self.assertHttp(403, self.request, password="bad")
        self.assertHttp(403, self.request, password="bad")
        self.assertHttp(429, self.request, password="bad")
        self.assertHttp(429, self.request)  # même le bon mot de passe est bloqué
        self.assertEqual(self.balance(), Decimal("100000"))

        WithdrawalPasswordAttempt.objects.all().delete()
        self.request()
        self.assertEqual(self.balance(), Decimal("50000"))

    def test_success_resets_password_failures(self):
        self.assertHttp(403, self.request, password="bad")
        self.request()
        self.assertFalse(WithdrawalPasswordAttempt.objects.exists())


class WithdrawalProcessingTests(WithdrawalFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.w = self.request()

    def test_take_then_approve(self):
        fs.take_withdrawal(self.w.slug, self.admin)
        w = self.reload(self.w)
        self.assertEqual((w.status, w.approve_by_id), (WithdrawalStatus.PROCESSING, self.admin.pk))
        self.assertEqual(w.transaction.status, TransactionStatus.PROCESSING)

        fs.approve_withdrawal(self.w.slug, self.admin)
        w = self.reload(self.w)
        self.assertEqual(w.status, WithdrawalStatus.COMPLETED)
        self.assertIsNotNone(w.completed_at)
        self.assertEqual(w.transaction.status, TransactionStatus.COMPLETED)
        self.assertEqual(GainSysteme.objects.get(withdrawal=w).amount, Decimal("7500"))
        self.assertEqual(self.balance(), Decimal("50000"))  # débité une seule fois, à la demande

    def test_approve_requires_take_and_happens_once(self):
        self.assertHttp(409, fs.approve_withdrawal, self.w.slug, self.admin)
        fs.take_withdrawal(self.w.slug, self.admin)
        self.assertHttp(409, fs.take_withdrawal, self.w.slug, self.admin)
        fs.approve_withdrawal(self.w.slug, self.admin)
        self.assertHttp(409, fs.approve_withdrawal, self.w.slug, self.admin)
        self.assertEqual(GainSysteme.objects.count(), 1)

    def test_only_admin_processes(self):
        self.assertHttp(403, fs.take_withdrawal, self.w.slug, self.user)
        self.assertHttp(403, fs.approve_withdrawal, self.w.slug, self.user)
        self.assertHttp(403, fs.reject_withdrawal, self.w.slug, self.user, "motif valable")
        self.assertEqual(self.reload(self.w).status, WithdrawalStatus.PENDING)

    def test_cancel_pending_refunds(self):
        fs.cancel_withdrawal(self.w.slug, self.user)
        w = self.reload(self.w)
        self.assertEqual(w.status, WithdrawalStatus.CANCELLED)
        self.assertEqual(w.transaction.status, TransactionStatus.CANCELLED)
        self.assertEqual(self.balance(), Decimal("100000"))
        with self.assertRaises(HttpError):  # retrait clôturé : plus de prise en charge
            fs.take_withdrawal(self.w.slug, self.admin)
        self.assertEqual(self.reload(self.w).status, WithdrawalStatus.CANCELLED)

    def test_cannot_cancel_once_taken(self):
        fs.take_withdrawal(self.w.slug, self.admin)
        with self.assertRaises(HttpError):
            fs.cancel_withdrawal(self.w.slug, self.user)
        self.assertEqual(self.reload(self.w).status, WithdrawalStatus.PROCESSING)
        self.assertEqual(self.balance(), Decimal("50000"))

    def test_other_user_cannot_cancel(self):
        self.assertHttp(404, fs.cancel_withdrawal, self.w.slug, self.other)
        self.assertEqual(self.balance(), Decimal("50000"))

    def test_reject_refunds_once_with_reason(self):
        fs.take_withdrawal(self.w.slug, self.admin)
        fs.reject_withdrawal(self.w.slug, self.admin, "Numéro bénéficiaire invalide")
        w = self.reload(self.w)
        self.assertEqual((w.status, w.failure_reason), (WithdrawalStatus.FAILED, "Refusé : Numéro bénéficiaire invalide"))
        self.assertEqual(w.transaction.status, TransactionStatus.FAILED)
        self.assertEqual(self.balance(), Decimal("100000"))

        self.assertHttp(409, fs.reject_withdrawal, self.w.slug, self.admin, "encore une fois")
        self.assertEqual(self.balance(), Decimal("100000"))
        self.assertIn("refusé", self.mail.delay.call_args.kwargs["subject"])

    def test_reject_requires_reason(self):
        self.assertHttp(400, fs.reject_withdrawal, self.w.slug, self.admin, "  ")

    def test_detail_scoping(self):
        self.assertEqual(fs.get_withdrawal_detail(self.w.slug, self.user, self.network).pk, self.w.pk)
        self.assertEqual(fs.get_withdrawal_detail(self.w.slug, self.admin).pk, self.w.pk)
        self.assertHttp(404, fs.get_withdrawal_detail, self.w.slug, self.other, self.network)

    def test_mail_failure_does_not_break_operation(self):
        self.mail.delay.side_effect = RuntimeError("broker down")
        fs.cancel_withdrawal(self.w.slug, self.user)
        self.assertEqual(self.reload(self.w).status, WithdrawalStatus.CANCELLED)


def group_with(*codes):
    group = PermissionGroup.objects.create(name="groupe")
    group.permissions.add(*[
        Permissions.objects.get_or_create(code=c.value, defaults={"name": c.value})[0] for c in codes
    ])
    return group


class FinanceApiTests(JwtKeysMixin, WithdrawalFixtureMixin, TestCase):
    """Routes, avec de vrais jetons JWT et de vraies permissions (pas de superuser)."""

    def setUp(self):
        super().setUp()
        owner_perms = (P.FINANCE_REQUEST_WITHDRAW, P.FINANCE_READ_WITHDRAW, P.FINANCE_CANCEL_WITHDRAW)
        for user in (self.user, self.other):
            link = NetworkOwner.objects.create(network=self.network, user=user)
            link.group_permissions.add(group_with(*owner_perms))
        group_with(P.FINANCE_READ_ALL_WITHDRAW, P.FINANCE_APPROVE_WITHDRAW, P.FINANCE_REJECT_WITHDRAW,
                   P.FINANCE_READ_SUMMARY, P.GAIN_SYSTEME_READ_ALL).users.add(self.admin)
        NetworkOwner.objects.get(user=self.user).group_permissions.add(group_with(P.FINANCE_READ_SUMMARY))

    def h(self, user):
        return {"HTTP_AUTHORIZATION": f"Bearer {get_access_token_for_user(user)[0]}"}

    @property
    def base(self):
        return f"/api/finances/network/{self.network.slug}/withdrawals"

    def post(self, url, user, body=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(url, data=json.dumps(body or {}), content_type="application/json", **self.h(user))

    def ask(self, user=None):
        return self.post(self.base, user or self.user, {"amount": 50000, "password": PASSWORD, "provider": "OM"})

    def test_full_flow_through_routes(self):
        r = self.ask()
        self.assertEqual(r.status_code, 201, r.content)
        w = r.json()
        self.assertEqual((w["status"], w["net_amount"], w["network_name"]), ("pending", "42500", "Zone A"))
        self.assertEqual(self.ask().status_code, 409)

        self.assertEqual(self.client.get(self.base, **self.h(self.user)).json()["total"], 1)
        self.assertEqual(self.client.get(f"{self.base}/{w['slug']}", **self.h(self.user)).status_code, 200)
        self.assertEqual(self.client.get(f"{self.base}/{w['slug']}", **self.h(self.other)).status_code, 404)

        queue = self.client.get("/api/finances/withdrawals?status=pending", **self.h(self.admin))
        self.assertEqual(queue.json()["total"], 1, queue.content)
        self.assertEqual(self.client.get("/api/finances/withdrawals", **self.h(self.user)).status_code, 403)

        admin_url = f"/api/finances/withdrawals/{w['slug']}"
        self.assertEqual(self.post(f"{admin_url}/approve", self.admin).status_code, 409)
        self.assertEqual(self.post(f"{admin_url}/take", self.user).status_code, 403)
        r = self.post(f"{admin_url}/take", self.admin)
        self.assertEqual((r.status_code, r.json()["status"], r.json()["processed_by"]), (200, "processing", "A B"))

        dash = self.client.get(f"/api/dashboard/network/{self.network.slug}", **self.h(self.user))
        self.assertEqual(dash.status_code, 200, dash.content)
        self.assertEqual(dash.json()["withdrawals"]["processing_count"], 1)

        r = self.post(f"{admin_url}/approve", self.admin)
        self.assertEqual((r.status_code, r.json()["status"]), (200, "completed"))
        self.assertEqual(self.balance(), Decimal("50000"))

    def test_cancel_and_reject_through_routes(self):
        w = self.ask().json()
        self.assertEqual(self.post(f"{self.base}/{w['slug']}/cancel", self.other).status_code, 404)
        r = self.post(f"{self.base}/{w['slug']}/cancel", self.user)
        self.assertEqual((r.status_code, r.json()["status"]), (200, "cancelled"))
        self.assertEqual(self.balance(), Decimal("100000"))

        w = self.ask().json()
        reject = f"/api/finances/withdrawals/{w['slug']}/reject"
        self.assertEqual(self.post(reject, self.admin, {"reason": "x"}).status_code, 422)
        r = self.post(reject, self.admin, {"reason": "Numéro invalide"})
        self.assertEqual((r.status_code, r.json()["status"]), (200, "failed"))
        self.assertEqual(self.balance(), Decimal("100000"))

    def test_routes_require_authentication(self):
        self.assertEqual(self.client.get(self.base).status_code, 401)
        self.assertEqual(self.client.get("/api/finances/withdrawals").status_code, 401)
