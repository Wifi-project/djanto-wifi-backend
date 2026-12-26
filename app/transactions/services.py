from app.transactions.models import Transaction,TransactionType
from django.db.models import Q
from app.utils.pagination import paginate_queryset
from ninja.errors import HttpError
from app.api_extern.djomy import djomy_client
from app.utils.enum import WebhookEvent
from app.transactions.tasks import webhook_task
from asgiref.sync import async_to_sync
import logging as _logging

_webhook_logger = _logging.getLogger("app.transactions.webhook")


def list_transaction_log(search:str,status:str,page_num:int,page_size:int,type=str):
    qs = Transaction.objects.select_related("network", "profil", "category").order_by("-created_at")
    
    if search:
        qs = qs.filter(
            Q(transaction_id__icontains=search) |
            Q(phone_number__icontains=search)   |
            Q(network_name__icontains=search)
        )
    if status:
        qs = qs.filter(status=status)
    if type:
        qs = qs.filter(type=type)

    return paginate_queryset(qs, page_num, page_size)



def list_subscriptions_for_network(network):
    return Transaction.objects.filter(
        network=network,
        type__in=[TransactionType.CONFIGURATION,TransactionType.SUBSCRIPTION,TransactionType.SUBSCRIPTION_RENEWAL],
    )[:5]



def log_transactions_for_owner_network(
    network,
    search: str,
    status: str,
    page_num: int,
    page_size: int,
):
    qs = Transaction.objects.filter(
        network=network,
        type__in=[TransactionType.VOUCHER_PURCHASE],
    ).prefetch_related('client_transactions').order_by('-created_at')

    if search:
        qs = qs.filter(phone_number__icontains=search)   

    if status:
        qs = qs.filter(status=status)                    

    return paginate_queryset(qs=qs, page_size=page_size, page_num=page_num)



def handle_transaction_webhook(signature_header: str, raw_body: bytes, data: dict):

    if not djomy_client.webhook_signature_check(raw_body=raw_body, signature_header=signature_header):
        _webhook_logger.warning(
            "Webhook Djomy refusé : signature invalide (eventId=%s, eventType=%s)",
            data.get("eventId"), data.get("eventType"),
        )
        raise HttpError(401, "Signature du webhook invalide")

    event_type = data.get("eventType")
    webhook_data = data.get("data", {})

    webhook_task.delay(
        event_type=event_type,
        webhook_data=webhook_data,
    )

    return {'status':"success", "message":"webhook reçus avec success."}
