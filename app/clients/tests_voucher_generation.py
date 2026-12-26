from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.test import TestCase
from ninja.errors import HttpError

from app.clients.models import Client, GroupClient
from app.clients.services import SYSTEM_VOUCHER_BATCH_SIZE, generate_and_save_voucher
from app.gdms.models import Network, Profil

GDMS = "app.clients.services.gdms_service"


def groups(*named):
    """Réponse GWN de voucher/list avec les groupes (nom, id) donnés."""
    return {"status": True, "data": {"result": [{"name": n, "id": i} for n, i in named]}}


@patch("app.clients.services.time.sleep")
class GenerateAndSaveVoucherTests(TestCase):
    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=10)
        self.profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")

    def run_generation(self, count):
        return generate_and_save_voucher(
            profil=self.profil, network=self.network, name="lot",
            generate=Client.OWNER, voucher_format=2, voucher_numbers=count,
        )

    def test_success_validates_every_chunk_with_its_exact_group(self, _sleep):
        with patch(GDMS) as gdms:
            gdms.create_vouchers = AsyncMock(return_value={"status": True})
            # La recherche GWN renvoie aussi un nom proche : seul le nom exact doit être retenu.
            gdms.list_group_voucher = AsyncMock(side_effect=lambda **kw: groups(
                (kw["search"] + "0", 999), (kw["search"], 100 + int(kw["search"][-1]))
            ))
            created = self.run_generation(SYSTEM_VOUCHER_BATCH_SIZE + 5)

        self.assertEqual(created, SYSTEM_VOUCHER_BATCH_SIZE + 5)
        self.assertEqual(Client.objects.filter(status=Client.VALIDE, groupid=100).count(), SYSTEM_VOUCHER_BATCH_SIZE)
        self.assertEqual(Client.objects.filter(status=Client.VALIDE, groupid=101).count(), 5)
        group = GroupClient.objects.get()
        self.assertEqual(group.number_voucher, created)
        self.assertEqual(group.clients.count(), created)

    def test_lost_response_is_not_sent_twice(self, _sleep):
        """GWN a créé le groupe mais a répondu en erreur : le nouvel essai le retrouve sans renvoyer les codes."""
        with patch(GDMS) as gdms:
            gdms.create_vouchers = AsyncMock(return_value={"status": False, "data": "timeout"})
            gdms.list_group_voucher = AsyncMock(return_value=groups(("lot_0", 42)))
            self.run_generation(3)

        self.assertEqual(gdms.create_vouchers.await_count, 1)
        self.assertEqual(Client.objects.filter(status=Client.VALIDE, groupid=42).count(), 3)

    def test_retry_after_real_failure(self, _sleep):
        with patch(GDMS) as gdms:
            gdms.create_vouchers = AsyncMock(side_effect=[{"status": False}, {"status": True}])
            gdms.list_group_voucher = AsyncMock(side_effect=[groups(), groups(("lot_0", 7))])
            self.run_generation(3)

        self.assertEqual(gdms.create_vouchers.await_count, 2)
        self.assertEqual(Client.objects.filter(status=Client.VALIDE, groupid=7).count(), 3)

    def test_failure_in_middle_keeps_sent_chunk_and_removes_the_rest(self, _sleep):
        def create(**kw):
            return {"status": kw["name"] == "lot_0"}

        def search(**kw):
            return groups(("lot_0", 1)) if kw["search"] == "lot_0" else groups()

        with patch(GDMS) as gdms:
            gdms.create_vouchers = AsyncMock(side_effect=create)
            gdms.list_group_voucher = AsyncMock(side_effect=search)
            with self.assertRaises(HttpError):
                self.run_generation(SYSTEM_VOUCHER_BATCH_SIZE + 5)

        self.assertEqual(Client.objects.filter(status=Client.CREATE).count(), 0)
        self.assertEqual(Client.objects.filter(status=Client.VALIDE).count(), SYSTEM_VOUCHER_BATCH_SIZE)
        group = GroupClient.objects.get()
        self.assertEqual(group.number_voucher, SYSTEM_VOUCHER_BATCH_SIZE)
        self.assertEqual(group.clients.count(), SYSTEM_VOUCHER_BATCH_SIZE)

    def test_total_failure_leaves_nothing(self, _sleep):
        with patch(GDMS) as gdms:
            gdms.create_vouchers = AsyncMock(return_value={"status": False})
            gdms.list_group_voucher = AsyncMock(return_value=groups())
            with self.assertRaises(HttpError):
                self.run_generation(3)

        self.assertEqual(gdms.create_vouchers.await_count, 3)
        self.assertFalse(Client.objects.exists())
        self.assertFalse(GroupClient.objects.exists())

    def test_group_creation_error_cleans_up_codes(self, _sleep):
        from django.db import IntegrityError

        with patch(GDMS) as gdms, \
             patch("app.clients.services.GroupClient.objects.create", side_effect=IntegrityError("status null")):
            gdms.create_vouchers = AsyncMock(return_value={"status": True})
            with self.assertRaises(IntegrityError):
                self.run_generation(5)

        gdms.create_vouchers.assert_not_awaited()
        self.assertFalse(Client.objects.exists())
        self.assertFalse(GroupClient.objects.exists())

    def test_group_status_has_database_default(self, _sleep):
        """Un INSERT sans status (worker avec un ancien code) prend 'active' côté base."""
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clients_groupclient (slug, created_at, update_at, name, number_voucher, network_id) "
                "VALUES (%s, CURRENT_DATE, CURRENT_DATE, %s, 0, %s)",
                ["slug-brut", "lot-brut", self.network.pk],
            )
        self.assertEqual(GroupClient.objects.get(slug="slug-brut").status, "active")

    def test_gwn_list_error_cleans_up(self, _sleep):
        with patch(GDMS) as gdms:
            gdms.create_vouchers = AsyncMock(return_value={"status": True})
            gdms.list_group_voucher = AsyncMock(return_value={"status": False, "data": "token"})
            with self.assertRaises(HttpError) as ctx:
                self.run_generation(3)

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertFalse(Client.objects.exists())
        self.assertFalse(GroupClient.objects.exists())


class OwnerTaskEmailTests(TestCase):
    """La task de génération owner ne doit jamais échouer à cause d'un email."""

    def setUp(self):
        from app.users.models import User

        self.network = Network.objects.create(name="Zone A", network_id=10)
        self.profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")
        self.user = User.objects.create_user(
            email="gerant@example.com", password="x", first_name="G", last_name="N", phone_number="620000001",
        )

    def run_task(self, user_slug, **gen):
        from app.clients.tasks import generate_owner_vouchers_task

        with patch("app.clients.services.generate_and_save_voucher", **gen):
            return generate_owner_vouchers_task.run(
                network_slug=self.network.slug, profil_slug=self.profil.slug,
                voucher_numbers=5, user_slug=user_slug,
            )

    def test_success_even_if_email_fails(self):
        with patch("app.clients.tasks.sender_email", side_effect=Exception("SMTP down")) as mail:
            result = self.run_task(self.user.slug, return_value=5)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["count"], 5)
        mail.assert_called_once()

    def test_failure_reported_even_if_email_fails(self):
        with patch("app.clients.tasks.sender_email", side_effect=Exception("SMTP down")):
            result = self.run_task(self.user.slug, side_effect=HttpError(502, "GWN"))
        self.assertEqual(result["status"], "failed")

    def test_unknown_user_gets_no_email(self):
        with patch("app.clients.tasks.sender_email") as mail:
            ok = self.run_task("inconnu", return_value=5)
            ko = self.run_task(None, side_effect=HttpError(502, "GWN"))
        self.assertEqual((ok["status"], ko["status"]), ("success", "failed"))
        mail.assert_not_called()


class DeliverVoucherGenerationErrorTests(TestCase):
    def test_generation_error_returns_error_instead_of_raising(self):
        from app.clients.services import deliver_voucher
        from app.transactions.models import Transaction, TransactionStatus, TransactionType

        network = Network.objects.create(name="Zone A", network_id=10)
        profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=network, session_timeout="1h")
        transaction = Transaction.objects.create(
            network=network, profil=profil, phone_number="620000000", amount=Decimal("1000"),
            payment_method="OM", type=TransactionType.VOUCHER_PURCHASE, status=TransactionStatus.COMPLETED,
        )
        with patch("app.clients.services.generate_system_vouchers", side_effect=HttpError(502, "GWN injoignable")), \
             patch("app.clients.services.send_sms") as sms:
            result = deliver_voucher(transaction)

        self.assertEqual(result["status"], "error")
        self.assertIn("GWN injoignable", result["message"])
        sms.send.assert_not_called()


class DeleteVoucherGroupTests(TestCase):
    """Suppression réelle sur GWN, suppression logique en base, vouchers vendus conservés."""

    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=10)
        self.profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")
        self.group = GroupClient.objects.create(name="lot", number_voucher=5, network=self.network)
        # 2 lots GWN (100 et 101), un voucher vendu, un voucher jamais envoyé sur GWN.
        self.vouchers = [
            Client.objects.create(code=f"C{i}", profil=self.profil, network=self.network, generate=Client.OWNER,
                                  status=status, groupid=gid)
            for i, (status, gid) in enumerate([
                (Client.VALIDE, 100), (Client.VALIDE, 100), (Client.BUY, 101), (Client.VALIDE, 101), (Client.CREATE, None),
            ])
        ]
        self.group.clients.set(self.vouchers)

    def delete(self, slug=None, network=None, response=None):
        from asgiref.sync import async_to_sync

        from app.clients.services import ClientService

        with patch(GDMS) as gdms:
            gdms.delete_voucher_group = AsyncMock(return_value=response or {"status": True})
            result = async_to_sync(ClientService.delete_voucher_group_service)(
                network=network or self.network, group_slug=slug or self.group.slug,
            )
        return result, gdms.delete_voucher_group

    def test_deletes_every_gwn_lot_and_disables_in_db_but_keeps_sold(self):
        result, gwn = self.delete()

        self.assertEqual(result["status"], "success")
        gwn.assert_awaited_once()
        self.assertEqual(sorted(gwn.await_args.kwargs["group_id"]), [100, 101])
        self.assertEqual(gwn.await_args.kwargs["network_id"], 10)

        self.group.refresh_from_db()
        self.assertEqual(self.group.status, "disable")
        # Aucune suppression physique.
        self.assertEqual(Client.objects.count(), 5)
        self.assertEqual(self.group.clients.count(), 5)
        statuses = dict(Client.objects.values_list("code", "status"))
        self.assertEqual(statuses, {"C0": "disable", "C1": "disable", "C2": "buy", "C3": "disable", "C4": "disable"})

    def test_deleted_group_cannot_be_deleted_twice(self):
        self.delete()
        with self.assertRaises(HttpError) as ctx:
            self.delete()
        self.assertEqual(ctx.exception.status_code, 404)

    def test_gwn_error_changes_nothing(self):
        with self.assertRaises(HttpError) as ctx:
            self.delete(response={"status": False, "data": "en cours d'utilisation"})

        self.assertEqual(ctx.exception.status_code, 502)
        self.group.refresh_from_db()
        self.assertEqual(self.group.status, "active")
        self.assertFalse(Client.objects.filter(status=Client.DISABLE).exists())

    def test_group_of_another_network_is_not_found(self):
        other = Network.objects.create(name="Zone B", network_id=20)
        with self.assertRaises(HttpError) as ctx:
            self.delete(network=other)
        self.assertEqual(ctx.exception.status_code, 404)
        self.group.refresh_from_db()
        self.assertEqual(self.group.status, "active")

    def test_group_without_gwn_lot_skips_gwn(self):
        Client.objects.update(groupid=None)
        result, gwn = self.delete()
        self.assertEqual(result["status"], "success")
        gwn.assert_not_awaited()


class ListVoucherGroupsTests(TestCase):
    """Listes lues en base, paginées, sans requête ORM synchrone dans le service async."""

    def setUp(self):
        self.network = Network.objects.create(name="Zone A", network_id=10)
        self.other = Network.objects.create(name="Zone B", network_id=20)
        self.profil = Profil.objects.create(name="1h", price=Decimal("1000"), network=self.network, session_timeout="1h")
        self.groups = [GroupClient.objects.create(name=f"lot-{i}", number_voucher=3, network=self.network) for i in range(3)]
        GroupClient.objects.create(name="lot-supprime", network=self.network, status="disable")
        GroupClient.objects.create(name="lot-autre-reseau", network=self.other)

        statuses = [Client.VALIDE, Client.BUY, Client.VALIDE, Client.CREATE, Client.DISABLE]
        vouchers = [
            Client.objects.create(code=f"AB{i}X", profil=self.profil, network=self.network, status=s, groupid=1,
                                  profil_name="1h", generate=Client.OWNER)
            for i, s in enumerate(statuses)
        ]
        self.groups[0].clients.set(vouchers)

    def call(self, name, **kwargs):
        from asgiref.sync import async_to_sync

        from app.clients.services import ClientService

        return async_to_sync(getattr(ClientService, name))(network=self.network, **kwargs)

    def test_groups_only_active_of_the_network_paginated(self):
        from app.clients.schemas import VoucherGroupListResponseSchema

        page1 = self.call("list_voucher_group_service", page_num=1, page_size=2)
        page2 = self.call("list_voucher_group_service", page_num=2, page_size=2)

        self.assertEqual((page1["total"], page1["totalPage"], page1["currentPage"]), (3, 2, 1))
        self.assertEqual(len(page1["result"]), 2)
        self.assertEqual(len(page2["result"]), 1)
        names = {g.name for g in page1["result"] + page2["result"]}
        self.assertEqual(names, {"lot-0", "lot-1", "lot-2"})
        out = VoucherGroupListResponseSchema.model_validate(page1)
        self.assertTrue(out.result[0].slug)

    def test_groups_search_and_page_limits(self):
        found = self.call("list_voucher_group_service", page_num=1, page_size=10, search="LOT-1")
        self.assertEqual([g.name for g in found["result"]], ["lot-1"])
        clamped = self.call("list_voucher_group_service", page_num=0, page_size=10_000)
        self.assertEqual((clamped["currentPage"], clamped["total"]), (1, 3))

    def test_vouchers_of_group_hide_create_and_disabled(self):
        from app.clients.schemas import PaginatedResponseVoucherInGroupSchema

        page = self.call("list_voucher_in_group_service", group_slug=self.groups[0].slug, page_num=1, page_size=2)
        self.assertEqual((page["total"], page["totalPage"]), (3, 2))
        self.assertEqual([v.code for v in page["result"]], ["AB0X", "AB1X"])
        PaginatedResponseVoucherInGroupSchema.model_validate(page)

        found = self.call("list_voucher_in_group_service", group_slug=self.groups[0].slug, page_num=1, page_size=10, search="ab2")
        self.assertEqual([v.code for v in found["result"]], ["AB2X"])

    def test_vouchers_of_unknown_or_foreign_group_404(self):
        foreign = GroupClient.objects.get(name="lot-autre-reseau")
        deleted = GroupClient.objects.get(name="lot-supprime")
        for slug in ("inconnu", foreign.slug, deleted.slug):
            with self.assertRaises(HttpError) as ctx:
                self.call("list_voucher_in_group_service", group_slug=slug, page_num=1, page_size=10)
            self.assertEqual(ctx.exception.status_code, 404)
