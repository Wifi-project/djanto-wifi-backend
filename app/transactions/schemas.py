from ninja.schema import Schema
from typing import Optional
from datetime import datetime,date
from decimal import Decimal
from typing import Optional

class PaymentMethodIn(Schema):
    name: str
    code: str


class PaymentMethodOut(Schema):
    slug: str
    name: str
    code: str

    class Config:
        from_attributes = True


class PaymentMethodUpdate(Schema):
    name: Optional[str] = None
    code: Optional[str] = None



#__________TRANSACTION____________


class TransactionOut(Schema):
    slug: str
    transaction_id: Optional[str] = None
    phone_number: Optional[str] = None
    amount: Decimal
    network_name: Optional[str] = None
    network_description: Optional[str] = None
    payment_method: str
    type: str
    status: str
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True

    # @staticmethod
    # def resolve_network_slug(obj):
    #     return obj.network.slug if obj.network else None

    # @staticmethod
    # def resolve_profil_name(obj):
    #     return obj.profil.name if obj.profil else None

    # @staticmethod
    # def resolve_category_name(obj):
    #     return obj.category.name if obj.category else None



#____________ voucher paiement ______________

class ClientLogTransactions(Schema):
    phone_number: str | None = None
    code: str | None = None
    profil_name: str | None = None
    amount: Decimal = Decimal("0")
    sms_send: bool = False

    class Config:
        from_attributes = True


class TransactionOutIntransaction(Schema):
    slug: str
    transaction_id: Optional[str] = None
    phone_number: Optional[str] = None
    amount: Decimal
    payment_method: str
    type: str
    status: str
    client_transactions: ClientLogTransactions | None = None
    created_at: date

    class Config:
        from_attributes = True

    @staticmethod
    def resolve_client_transactions(obj):
        # Relation inverse (FK Client.transaction) : un achat livre un seul voucher.
        clients = list(obj.client_transactions.all())
        return clients[0] if clients else None


class TransactionVoucherListOut(Schema):
    result: list[TransactionOutIntransaction]
    total: int
    totalPage: int
    currentPage: int


class TransactionListOut(Schema):
    result: list[TransactionOut]
    total: int
    totalPage: int
    currentPage: int



#-------------- Webhook -----------------

from typing import Optional, Any, Dict
from pydantic import BaseModel, Field
from datetime import datetime

# --- 1. Données internes pour les paiements ---
class PaymentData(Schema):
    transactionId: str
    status: str
    paidAmount: int
    receivedAmount: int
    fees: int
    paymentMethod: str
    merchantPaymentReference: str
    payerIdentifier: str
    currency: str
    createdAt: datetime

# --- 2. Données internes pour les transferts (Payouts) ---
class PayoutData(Schema):
    payoutId: str
    reference: str
    orderReference: Optional[str] = None
    status: str
    amount: int
    fees: int
    currency: str
    provider: str
    destinationAccountNumber: str
    beneficiaryName: str
    providerReference: Optional[str] = None
    createdAt: datetime


class DataSchemas(Schema):
    transactionId: str
    status: str
    paidAmount: int | None = None
    receivedAmount: int | None = None
    fees: int | None = None
    paymentMethod: str | None = None
    merchantPaymentReference: str | None = None
    payerIdentifier: str | None = None
    currency: str | None = None
    createdAt: datetime | None = None

    
class WebhookDataContainer(Schema):
    payment: Optional[PaymentData] = None
    payout: Optional[PayoutData] = None

class WebhookPayload(Schema):
    message: str
    eventType: str
    eventId: str
    data: DataSchemas
    paymentLinkReference: Optional[str] = None
    timestamp: datetime
    metadata: Optional[Dict[str, Any]] = None



class ResponseSchemas(Schema):
    status: str
    message: str