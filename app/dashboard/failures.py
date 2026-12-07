"""
Suivi des échecs sur les achats de vouchers :
- paiements échoués ;
- paiements réussis mais voucher non livré : aucun voucher attribué (génération
  GDMS en échec) ou voucher attribué mais SMS non envoyé.

La relivraison réutilise `deliver_voucher`, idempotente : elle n'attribue jamais un
second voucher et ne renvoie pas un SMS déjà parti.
"""
from datetime import date

from django.core.cache import cache
from django.db.models import Exists, OuterRef, Q
from ninja.errors import HttpError

from app.clients.models import Client
from app.clients.services import VoucherGenerationError, deliver_voucher
from app.dashboard.services import resolve_period
from app.gdms.models import Network
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.utils.pagination import paginate_queryset

REDELIVERY_LOCK_SECONDS = 120


def _purchases(network: Network | None):
    qs = Transaction.objects.filter(type=TransactionType.VOUCHER_PURCHASE).select_related("network", "profil")
    return qs.filter(network=network) if network else qs


def _undelivered(qs):
    has_voucher = Client.objects.filter(transaction=OuterRef("pk"))
    sms_sent = Client.objects.filter(transaction=OuterRef("pk"), sms_send=True)
    return (
        qs.filter(status=TransactionStatus.COMPLETED)
        .annotate(has_voucher=Exists(has_voucher), sms_sent=Exists(sms_sent))
        .filter(Q(has_voucher=False) | Q(sms_sent=False))
    )


def _row(tx) -> dict:
    if tx.status == TransactionStatus.FAILED:
        reason = "payment_failed"
    elif not getattr(tx, "has_voucher", True):
        reason = "no_voucher"
    else:
        reason = "sms_not_sent"
    return {
        "slug": tx.slug,
        "reason": reason,
        "status": tx.status,
        "phone_number": tx.phone_number,
        "amount": tx.amount,
        "payment_method": tx.payment_method,
        "profil_name": tx.profil.name if tx.profil else None,
        "network_slug": tx.network.slug if tx.network else None,
        "network_name": tx.network.name if tx.network else tx.network_name,
        "created_at": tx.created_at,
        "can_redeliver": reason != "payment_failed",
    }


def list_failures(
    network: Network | None,
    kind: str | None,
    date_from: date | None,
    date_to: date | None,
    page_num: int,
    page_size: int,
) -> dict:
    """kind : 'payment' (paiements échoués), 'delivery' (vouchers non livrés) ou None (les deux)."""
    if kind not in (None, "", "payment", "delivery"):
        raise HttpError(400, "kind doit valoir 'payment' ou 'delivery'.")
    date_from, date_to = resolve_period(date_from, date_to)
    purchases = _purchases(network).filter(created_at__range=(date_from, date_to))

    failed = purchases.filter(status=TransactionStatus.FAILED)
    undelivered = _undelivered(purchases)

    summary = {
        "failed_payments": failed.count(),
        "undelivered": undelivered.count(),
        "no_voucher": undelivered.filter(has_voucher=False).count(),
        "sms_not_sent": undelivered.filter(has_voucher=True, sms_sent=False).count(),
    }

    if kind == "payment":
        qs = failed
    elif kind == "delivery":
        qs = undelivered
    else:
        has_voucher = Client.objects.filter(transaction=OuterRef("pk"))
        qs = purchases.filter(
            Q(pk__in=undelivered.values("pk")) | Q(status=TransactionStatus.FAILED)
        ).annotate(has_voucher=Exists(has_voucher))

    page = paginate_queryset(qs.order_by("-created_at", "-pk"), page_num, page_size)
    page["result"] = [_row(tx) for tx in page["result"]]
    return {"period": {"date_from": date_from, "date_to": date_to}, "summary": summary, **page}


def redeliver_voucher(transaction_slug: str, network: Network | None = None) -> dict:
    """Relance la livraison (génération GDMS si besoin, puis SMS) d'un achat payé."""
    transaction = _purchases(network).filter(slug=transaction_slug).first()
    if not transaction:
        raise HttpError(404, "Achat introuvable.")
    if transaction.status != TransactionStatus.COMPLETED:
        raise HttpError(409, "Seul un achat payé peut être relivré.")

    lock = f"voucher-redelivery:{transaction.pk}"
    if not cache.add(lock, 1, REDELIVERY_LOCK_SECONDS):
        raise HttpError(409, "Une relivraison de cet achat est déjà en cours.")
    try:
        result = deliver_voucher(transaction)
    except VoucherGenerationError as exc:
        raise HttpError(502, f"La génération du voucher sur GDMS a échoué : {exc}")
    finally:
        cache.delete(lock)

    voucher = Client.objects.filter(transaction=transaction).first()
    return {
        "status": result.get("status"),
        "message": result.get("message"),
        "voucher_assigned": voucher is not None,
        "sms_sent": bool(voucher and voucher.sms_send),
    }
