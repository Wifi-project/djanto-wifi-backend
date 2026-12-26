from decimal import Decimal, InvalidOperation

from celery import shared_task
from app.commone.tasks import sender_email
from config import settings
from app.transactions.models import Transaction,TransactionType,TransactionStatus
from app.utils.enum import WebhookEvent
from django.db import transaction as db_transaction
from celery.exceptions import MaxRetriesExceededError
import logging
from asgiref.sync import sync_to_async, async_to_sync

logger = logging.getLogger(__name__)



# # @shared_task(
# #     bind=True,
# #     autoretry_for=(Exception,), 
# #     retry_kwargs={'max_retries': 3},  
# #     retry_backoff=5,  
# #     retry_jitter=True 
# # )
# def webhook(self, event_type, webhook_data: dict):
#     from app.subscriptions.services import ( 
#         return_url_config_service,
#         return_url_subscription_service,
#     )
#     from app.clients.services import webhook_voucher

#     payment_info = webhook_data.get("payment") or webhook_data.get("payout") or {}
#     transaction_id = payment_info.get("transactionId") or payment_info.get("payoutId")
    
#     if not transaction_id:
#         return {"status": "error", "message": "Transaction ID manquant"}

#     raw_status = payment_info.get("status")
#     if raw_status in ["SUCCESS", "COMPLETED"]:
#         new_status = TransactionStatus.COMPLETED
#     elif raw_status in ["FAILED", "REJECTED"]:
#         new_status = TransactionStatus.FAILED
#     else:
#         new_status = TransactionStatus.PENDING

#     receivedAmount = payment_info.get("receivedAmount")

#     try:
#         with db_transaction.atomic():
#             transaction = (
#                 Transaction.objects
#                 .select_for_update()
#                 .filter(transaction_id=transaction_id)
#                 .select_related("category", "network", "profil")
#                 .first()
#             )
            
#             if not transaction:
#                 return {"status": "error", "message": "Transaction introuvable en base"}

#             if transaction.status in [TransactionStatus.COMPLETED, TransactionStatus.FAILED]:
#                 print(f"⚠️ Webhook en double ignoré pour la transaction {transaction_id} (Déjà {transaction.status})")
#                 return {"status": "ignored", "message": "Transaction déjà traitée (idempotence respectée)"}

#             transaction.status = new_status
#             if receivedAmount is not None:
#                 transaction.receivedAmount = receivedAmount
            
#             transaction.save(update_fields=['status', 'receivedAmount'])

#             if new_status == TransactionStatus.COMPLETED:
#                 transaction_type = transaction.type

#                 if transaction_type == TransactionType.CONFIGURATION:
#                     return_url_config_service(transaction=transaction)

#                 elif transaction_type == TransactionType.SUBSCRIPTION:
#                     return_url_subscription_service(
#                         network=transaction.network,
#                         transaction=transaction
#                     )

#                 elif transaction_type == TransactionType.VOUCHER_PURCHASE:
#                     webhook_voucher(transaction)

#     except Exception as exc:
#         print(f"❌ Erreur lors du traitement du webhook pour {transaction_id}: {exc}")
#         # Déclenche la relance Celery selon les paramètres définis au dessus
#         raise self.retry(exc=exc)

#     return {"status": "success", "message": "Webhook traité avec succès"}


def _amount_matches(paid_amount, expected) -> bool:
    """True si le montant payé est présent, valide et strictement égal au montant attendu.
    Decimal évite les erreurs de float : Decimal("1000") == Decimal("1000.00")."""
    if paid_amount is None:
        return False
    try:
        return Decimal(str(paid_amount)) == expected
    except (InvalidOperation, ValueError):
        return False


@shared_task(
    name='transactions.tasks.webhook_task',
    bind=True,
    # Ack APRÈS le traitement : si le worker s'arrête en pleine tâche (coupure, redémarrage),
    # RabbitMQ garde le message et le redonne. Sans risque : le traitement est idempotent.
    acks_late=True,
    # Processus tué brutalement (OOM, kill -9) : remettre le message dans la file au lieu de l'acquitter.
    reject_on_worker_lost=True,
    autoretry_for=(Exception,), 
    retry_kwargs={'max_retries': 5},  
    retry_backoff=8,  
    retry_jitter=True 
)
def webhook_task(self,event_type, webhook_data: dict):
    """
    Traite un webhook de paiement Djomy.

    1. Dans une transaction DB courte : verrouille la Transaction, met à jour son
        statut et, pour un achat de voucher, crédite le portefeuille (UPDATE atomique)
        et réserve un voucher. Aucun appel réseau ici.
    2. Après le commit : livraison du voucher (génération GDMS si besoin + SMS).

    Idempotence : un webhook rejoué pour une transaction déjà traitée ne modifie
    plus le statut ni le solde ; pour un achat de voucher, il relance seulement la
    livraison, ce qui permet de récupérer un échec GDMS/SMS.
    """
    from app.subscriptions.services import (
        return_url_config_service,
        return_url_subscription_service,
    )
    from app.clients.services import (
        credit_network_wallet, 
        deliver_voucher, 
        freeze_sale_commission, 
        reserve_voucher,
    )

    from app.gdms.models import Status
    from app.gdms.services import unblock_ssid_service

    # Statuts Djomy -> statut local.
    STATUS_MAP = {
        "SUCCESS": TransactionStatus.COMPLETED,
        "PENDING": TransactionStatus.PENDING,
        "FAILED": TransactionStatus.FAILED,
    }

    raw_status = webhook_data.get("status", "")
    transaction_id = webhook_data.get("transactionId", "")

    if not transaction_id:
        return {"status": "error", "message": "Transaction ID manquant"}

    new_status = STATUS_MAP.get(raw_status)
    if new_status is None:
        logger.warning("Webhook %s : statut inconnu %r", transaction_id, raw_status)
        return {"status": "ignored", "message": f"Statut inconnu : {raw_status}"}

    paid_amount = webhook_data.get("paidAmount")
    fees = webhook_data.get("fees")
    received_amount = webhook_data.get("receivedAmount")
    payer_identifier = webhook_data.get("payerIdentifier")

    already_processed = False
    amount_rejected = False

    try:
        with db_transaction.atomic():
            transaction = (
                Transaction.objects
                # of=("self",) : on ne verrouille que la transaction. Postgres refuse FOR UPDATE
                # sur le côté nullable d'un LEFT JOIN (category/network/profil peuvent être nuls).
                .select_for_update(of=("self",))
                .filter(transaction_id=transaction_id)
                .select_related("category", "network", "profil")
                .first()
            )

            if not transaction:
                return {"status": "error", "message": "Transaction introuvable en base"}

            if transaction.status in [TransactionStatus.COMPLETED, TransactionStatus.FAILED]:
                already_processed = True
            else:
                if (
                    new_status == TransactionStatus.COMPLETED
                    and not _amount_matches(paid_amount, transaction.amount)
                ):
                    logger.error(
                        "Webhook %s rejeté : montant payé %r différent du montant attendu %s. "
                        "Vérification / remboursement manuel requis.",
                        transaction_id, paid_amount, transaction.amount,
                    )
                    new_status = TransactionStatus.FAILED
                    amount_rejected = True

                transaction.status = new_status
                fields = ["status"]
                if received_amount is not None:
                    transaction.receivedAmount = received_amount
                    fields.append("receivedAmount")
                if fees is not None:
                    transaction.fees = fees
                    fields.append("fees")
                if payer_identifier:
                    transaction.payerIdentifier = payer_identifier
                    fields.append("payerIdentifier")
                transaction.save(update_fields=fields)

                if new_status == TransactionStatus.COMPLETED:
                    if transaction.type == TransactionType.CONFIGURATION:
                        return_url_config_service(transaction=transaction)

                    elif transaction.type == TransactionType.SUBSCRIPTION:
                        return_url_subscription_service(
                            network=transaction.network,
                            transaction=transaction
                        )

                    elif transaction.type == TransactionType.VOUCHER_PURCHASE:
                        freeze_sale_commission(transaction)
                        credit_network_wallet(transaction.network_id, transaction.amount, transaction=transaction)
                        reserve_voucher(transaction, transaction.profil)

        # ---- Hors transaction DB : appels réseau (GDMS, SMS) ----
        if (
            transaction.status == TransactionStatus.COMPLETED
            and transaction.type == TransactionType.VOUCHER_PURCHASE
        ):
            return deliver_voucher(transaction)

        if(
            transaction.status == TransactionStatus.COMPLETED
            and transaction.type == TransactionType.SUBSCRIPTION
        ):
            network = transaction.network
            if network.status == Status.DISABLE:
                async_to_sync(unblock_ssid_service)(network=network)

    except Exception:
        logger.exception("Erreur lors du traitement du webhook pour %s", transaction_id)
        raise

    if already_processed:
        logger.info("Webhook en double ignoré pour la transaction %s (%s)", transaction_id, transaction.status)
        return {"status": "ignored", "message": "Transaction déjà traitée (idempotence respectée)"}

    if amount_rejected:
        return {"status": "rejected", "message": "Montant payé différent du montant attendu"}

    return {"status": "success", "message": "Webhook traité avec succès"}
