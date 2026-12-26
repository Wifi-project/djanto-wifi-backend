"""
Suivi des achats de tickets qui ont mal tourné.

Trois cas :
- payment_failed : le paiement a échoué (simple information) ;
- no_voucher     : le client a payé mais n'a reçu aucun ticket ;
- sms_not_sent   : un ticket a été attribué mais le SMS n'est pas parti.

Pour les deux derniers cas, on peut relancer la livraison (redeliver_voucher).
"""
from datetime import date

from django.core.cache import cache
from django.db.models import Exists, OuterRef, Q
from ninja.errors import HttpError

from app.clients.models import Client
from app.clients.services import deliver_voucher
from app.dashboard.services import resolve_period
from app.gdms.models import Network
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.utils.pagination import paginate_queryset

REDELIVERY_LOCK_SECONDS = 120

# Les trois cas, appliqués sur les achats annotés par _purchases().
PAYMENT_FAILED = Q(status=TransactionStatus.FAILED)
NO_VOUCHER = Q(status=TransactionStatus.COMPLETED, has_voucher=False)
SMS_NOT_SENT = Q(status=TransactionStatus.COMPLETED, has_voucher=True, sms_sent=False)


def _purchases(network: Network | None):
    """Achats de tickets (d'un réseau, ou de tous pour l'admin), avec has_voucher et sms_sent."""
    qs = Transaction.objects.filter(type=TransactionType.VOUCHER_PURCHASE).select_related("network", "profil")
    if network:
        qs = qs.filter(network=network)
    return qs.annotate(
        has_voucher=Exists(Client.objects.filter(transaction=OuterRef("pk"))),
        sms_sent=Exists(Client.objects.filter(transaction=OuterRef("pk"), sms_send=True)),
    )


def _reason(tx) -> str:
    if tx.status == TransactionStatus.FAILED:
        return "payment_failed"
    if not tx.has_voucher:
        return "no_voucher"
    return "sms_not_sent"


def _row(tx) -> dict:
    reason = _reason(tx)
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
    """kind : 'payment' (paiements échoués), 'delivery' (tickets non livrés) ou vide (les deux)."""
    date_from, date_to = resolve_period(date_from, date_to)
    purchases = _purchases(network).filter(created_at__range=(date_from, date_to))

    if kind == "payment":
        wanted = PAYMENT_FAILED
    elif kind == "delivery":
        wanted = NO_VOUCHER | SMS_NOT_SENT
    elif not kind:
        wanted = PAYMENT_FAILED | NO_VOUCHER | SMS_NOT_SENT
    else:
        raise HttpError(400, "kind doit valoir 'payment' ou 'delivery'.")

    no_voucher = purchases.filter(NO_VOUCHER).count()
    sms_not_sent = purchases.filter(SMS_NOT_SENT).count()
    summary = {
        "failed_payments": purchases.filter(PAYMENT_FAILED).count(),
        "undelivered": no_voucher + sms_not_sent,
        "no_voucher": no_voucher,
        "sms_not_sent": sms_not_sent,
    }

    page = paginate_queryset(purchases.filter(wanted).order_by("-created_at", "-pk"), page_num, page_size)
    page["result"] = [_row(tx) for tx in page["result"]]
    return {"period": {"date_from": date_from, "date_to": date_to}, "summary": summary, **page}


def redeliver_voucher(transaction_slug: str, network: Network | None = None) -> dict:
    """Relance la livraison d'un achat payé : attribue un ticket si besoin, puis envoie le SMS."""
    transaction = _purchases(network).filter(slug=transaction_slug).first()
    if not transaction:
        raise HttpError(404, "Achat introuvable.")
    if transaction.status != TransactionStatus.COMPLETED:
        raise HttpError(409, "Seul un achat payé peut être relivré.")

    # Verrou : deux clics rapprochés ne lancent pas deux livraisons en même temps.
    lock = f"voucher-redelivery:{transaction.pk}"
    if not cache.add(lock, 1, REDELIVERY_LOCK_SECONDS):
        raise HttpError(409, "Une relivraison de cet achat est déjà en cours.")
    try:
        result = deliver_voucher(transaction)  # ne donne jamais un 2e ticket ni un 2e SMS
    finally:
        cache.delete(lock)

    if result.get("status") == "error":
        raise HttpError(502, result.get("message") or "La livraison du ticket a échoué.")

    voucher = Client.objects.filter(transaction=transaction).first()
    return {
        "status": result.get("status"),
        "message": result.get("message"),
        "voucher_assigned": voucher is not None,
        "sms_sent": bool(voucher and voucher.sms_send),
    }
