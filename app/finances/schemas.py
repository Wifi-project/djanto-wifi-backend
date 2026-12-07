from datetime import datetime
from decimal import Decimal

from ninja import Schema
from pydantic import Field

from app.clients.schemas import PaymentMethod


class WithdrawalIn(Schema):
    """Demande de retrait. L'en-tête `Idempotency-Key` est obligatoire."""
    amount: Decimal = Field(..., gt=0, description="Montant débité du portefeuille (commission incluse)")
    password: str = Field(..., min_length=1)
    provider: PaymentMethod
    # phone_number: str | None = Field(None, description="Numéro bénéficiaire, par défaut celui du compte")


class WithdrawalOut(Schema):
    slug: str
    reference: str
    amount: Decimal
    commission_rate: Decimal
    commission_amount: Decimal
    net_amount: Decimal
    phone_number: str
    provider: str
    status: str
    failure_reason: str | None = None
    requested_at: datetime
    completed_at: datetime | None = None
    user_name: str

    @staticmethod
    def resolve_user_name(obj):
        return obj.user.get_username


class WithdrawalListOut(Schema):
    result: list[WithdrawalOut]
    total: int
    totalPage: int
    currentPage: int
