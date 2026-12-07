from celery import shared_task
from app.commone.tasks import sender_email
from config import settings
from app.transactions.models import Transaction,TransactionType,TransactionStatus
from app.utils.enum import WebhookEvent
from django.db import transaction as db_transaction
from celery.exceptions import MaxRetriesExceededError
import logging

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



def webhook(event_type, webhook_data: dict):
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
        credit_network_wallet, deliver_voucher, freeze_sale_commission, reserve_voucher,
    )
    from app.finances.services import complete_withdrawal_from_webhook, fail_withdrawal_from_webhook

    payment_info = webhook_data.get("payment") or webhook_data.get("payout") or {}
    transaction_id = payment_info.get("transactionId") or payment_info.get("payoutId")

    if not transaction_id:
        return {"status": "error", "message": "Transaction ID manquant"}

    raw_status = payment_info.get("status")
    if raw_status in ["SUCCESS", "COMPLETED"]:
        new_status = TransactionStatus.COMPLETED
    elif raw_status in ["FAILED", "REJECTED"]:
        new_status = TransactionStatus.FAILED
    else:
        new_status = TransactionStatus.PENDING

    receivedAmount = payment_info.get("receivedAmount")
    already_processed = False

    try:
        with db_transaction.atomic():
            transaction = (
                Transaction.objects
                .select_for_update()
                .filter(transaction_id=transaction_id)
                .select_related("category", "network", "profil")
                .first()
            )

            if not transaction:
                return {"status": "error", "message": "Transaction introuvable en base"}

            if transaction.status in [TransactionStatus.COMPLETED, TransactionStatus.FAILED]:
                already_processed = True
                if (
                    transaction.type == TransactionType.WITHDRAWAL_OWNER
                    and new_status not in (TransactionStatus.PENDING, transaction.status)
                ):
                    # Ex. retrait clôturé manuellement en échec (remboursé) puis payé par le fournisseur.
                    logger.error(
                        "Webhook payout incohérent pour %s : statut local %s, fournisseur %s. Vérification manuelle requise.",
                        transaction_id, transaction.status, raw_status,
                    )
            else:
                transaction.status = new_status
                if receivedAmount is not None:
                    transaction.receivedAmount = receivedAmount
                transaction.save(update_fields=['status', 'receivedAmount'])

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
                        reserve_voucher(transaction)

                    elif transaction.type == TransactionType.WITHDRAWAL_OWNER:
                        complete_withdrawal_from_webhook(transaction)

                elif new_status == TransactionStatus.FAILED:
                    if transaction.type == TransactionType.WITHDRAWAL_OWNER:
                        # Restitue le montant réservé au portefeuille du réseau.
                        fail_withdrawal_from_webhook(transaction)

        # ---- Hors transaction DB : appels réseau (GDMS, SMS) ----
        if (
            transaction.status == TransactionStatus.COMPLETED
            and transaction.type == TransactionType.VOUCHER_PURCHASE
        ):
            return deliver_voucher(transaction)

    except Exception:
        logger.exception("Erreur lors du traitement du webhook pour %s", transaction_id)
        raise

    if already_processed:
        logger.info("Webhook en double ignoré pour la transaction %s (%s)", transaction_id, transaction.status)
        return {"status": "ignored", "message": "Transaction déjà traitée (idempotence respectée)"}

    return {"status": "success", "message": "Webhook traité avec succès"}
