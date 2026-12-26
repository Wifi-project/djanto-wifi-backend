from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError

from app.clients.models import Client
from app.finances.models import Withdrawal, WithdrawalStatus
from app.gdms.models import Network, Profil
from app.reports.models import Report, ReportStatus
from app.reports.schemas import ReportDetailOut
from app.reports.services import create_report
from app.reports.tasks import generate_report_task
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.users.models import User


def gdms_group(group_id, created, total, used, available):
    return {"id": group_id, "createTimeStr": created, "vocherNum": total,
            "usedVoucherNum": used, "availableVoucherNum": available}


GROUPS = {"status": True, "data": {"totalPage": 1, "result": [
    gdms_group(1, "2026/12/10 05:33AM", 100, 30, 70),   # forfait 1h à 1000
    gdms_group(2, "2026/12/11 09:00PM", 50, 20, 25),    # forfait 1h à 1000, 5 expirés
    gdms_group(3, "2026/12/12 10:00AM", 10, 10, 0),     # créé sur GDMS : forfait inconnu
    gdms_group(4, "2026/11/01 10:00AM", 500, 0, 500),   # hors période
]}}


class ReportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="o@test.com", password="x", first_name="A", last_name="B", phone_number="620000000"
        )
        self.network = Network.objects.create(name="Zone A", network_id=1)
        profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")
        for group_id in (1, 2):
            Client.objects.create(network=self.network, profil=profil, code=f"c{group_id}", groupid=group_id, status=Client.VALIDE)
        Transaction.objects.create(network=self.network, type=TransactionType.VOUCHER_PURCHASE,
                                   status=TransactionStatus.COMPLETED, amount=Decimal("1000"), payment_method="OM")
        Withdrawal.objects.create(
            network=self.network, user=self.user, amount=Decimal("10000"), commission_rate=Decimal("15"),
            commission_amount=Decimal("1500"), net_amount=Decimal("8500"), phone_number="620000000",
            provider="OM", idempotency_key="k", status=WithdrawalStatus.COMPLETED,
        )
        today = timezone.localdate()
        self.report = Report.objects.create(network=self.network, created_by=self.user,
                                            date_from=date(2026, 12, 1), date_to=max(today, date(2026, 12, 31)))

    @patch("app.reports.tasks.sender_email")
    @patch("app.reports.services.gdms_service.list_group_voucher", new_callable=AsyncMock, return_value=GROUPS)
    def test_report_numbers(self, gdms, mail):
        self.assertEqual(generate_report_task(self.report.slug), "done")
        self.report.refresh_from_db()
        r = self.report
        self.assertEqual(r.status, ReportStatus.DONE)
        self.assertEqual((r.tickets_generated, r.tickets_sold, r.tickets_remaining, r.tickets_expired), (160, 60, 95, 5))
        self.assertEqual(r.sold_amount, Decimal("50000"))        # 50 tickets 1h vendus x 1000
        self.assertEqual(r.remaining_amount, Decimal("95000"))
        self.assertEqual(r.expected_amount, Decimal("145000"))
        self.assertEqual((r.portal_sold, r.portal_amount), (1, Decimal("1000")))
        self.assertEqual((r.withdrawals_count, r.withdrawals_amount), (1, Decimal("10000")))
        self.assertEqual({line["profil"] for line in r.details}, {"1h", "Forfait inconnu"})
        self.assertEqual(ReportDetailOut.from_orm(r).network_name, "Zone A")
        mail.assert_called_once()
        self.assertEqual(mail.call_args.kwargs["subject"], "Votre rapport est prêt")

    @patch("app.reports.tasks.sender_email")
    @patch("app.reports.services.gdms_service.list_group_voucher", new_callable=AsyncMock,
           return_value={"status": False, "data": "network has no authority"})
    def test_gdms_error_marks_failed_and_mails(self, gdms, mail):
        self.assertEqual(generate_report_task(self.report.slug), "failed")
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, ReportStatus.FAILED)
        self.assertIn("network has no authority", self.report.error)
        self.assertEqual(mail.call_args.kwargs["subject"], "Échec de votre rapport")

    @patch("app.reports.tasks.generate_report_task.delay")
    def test_create_report_rules(self, delay):
        with self.assertRaises(HttpError):  # un rapport est déjà en cours (setUp)
            create_report(self.network, self.user, date(2026, 12, 1), date(2026, 12, 2))
        self.report.status = ReportStatus.DONE
        self.report.save()
        with self.assertRaises(HttpError):  # dates inversées
            create_report(self.network, self.user, date(2026, 12, 2), date(2026, 12, 1))
        with self.assertRaises(HttpError):  # plus d'un mois (32 jours)
            create_report(self.network, self.user, date(2026, 11, 1), date(2026, 12, 2))
        with self.assertRaises(HttpError) as ctx:  # déjà un rapport aujourd'hui (celui du setUp)
            create_report(self.network, self.user, date(2026, 12, 1), date(2026, 12, 2))
        self.assertEqual(ctx.exception.status_code, 429)

        self.report.status = ReportStatus.FAILED  # un rapport échoué ne bloque pas
        self.report.save()
        report = create_report(self.network, self.user, date(2026, 12, 1), date(2026, 12, 2))
        delay.assert_called_once_with(report.slug)

        Report.objects.filter(pk=report.pk).update(status=ReportStatus.DONE, created_at=timezone.localdate() - timedelta(days=1))
        create_report(self.network, self.user, date(2026, 12, 1), date(2026, 12, 2))  # le lendemain : autorisé

    # Suppression désactivée pour le moment (voir reports/urls.py).
    # def test_delete(self):
    #     with self.assertRaises(HttpError):  # en cours : refusé
    #         delete_report(self.network, self.report.slug)
    #     self.report.status = ReportStatus.DONE
    #     self.report.save()
    #     delete_report(self.network, self.report.slug)
    #     self.assertFalse(Report.objects.exists())
