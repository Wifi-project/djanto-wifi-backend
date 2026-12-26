"""Tableaux de bord (gérant de réseau et super admin). Lecture seule."""
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone
from ninja.errors import HttpError

from app.clients.models import Client
from app.finances.models import GainSysteme, Withdrawal, WithdrawalStatus
from app.gdms.models import Network
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.users.models import User

DEFAULT_PERIOD_DAYS = 30
MAX_PERIOD_DAYS = 366
TOP_LIMIT = 10
ZERO = Decimal("0")


def resolve_period(date_from: date | None, date_to: date | None, max_days: int = MAX_PERIOD_DAYS) -> tuple[date, date]:
    date_to = date_to or timezone.localdate()
    date_from = date_from or (date_to - timedelta(days=DEFAULT_PERIOD_DAYS - 1))
    if date_from > date_to:
        raise HttpError(400, "La date de début doit précéder la date de fin.")
    if (date_to - date_from).days + 1 > max_days:
        raise HttpError(400, f"La période ne peut pas dépasser {max_days} jours.")
    return date_from, date_to


def _sum(field: str, filter: Q | None = None):
    return Coalesce(Sum(field, filter=filter), Value(ZERO), output_field=DecimalField(max_digits=14, decimal_places=2))


def _total(qs) -> dict:
    return qs.aggregate(amount=_sum("amount"), count=Count("id"))


def _by_day(qs, date_field: str, date_from: date, date_to: date, is_datetime: bool = False) -> dict:
    """{jour: montant} sur la période, jours sans activité à zéro."""
    day = TruncDate(date_field) if is_datetime else F(date_field)
    rows = qs.annotate(day=day).values("day").annotate(amount=_sum("amount"))
    found = {row["day"]: row["amount"] for row in rows}
    days = [date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)]
    return {d: found.get(d, ZERO) for d in days}


def _paid(**filters):
    return Transaction.objects.filter(status=TransactionStatus.COMPLETED, **filters)


def _period(date_from: date, date_to: date) -> dict:
    return {"date_from": date_from, "date_to": date_to, "days": (date_to - date_from).days + 1}


# --------------------------------------------------------------------------- #
#  Gérant de réseau
# --------------------------------------------------------------------------- #

def network_dashboard(network: Network, date_from: date | None = None, date_to: date | None = None) -> dict:
    date_from, date_to = resolve_period(date_from, date_to)
    network = Network.objects.get(pk=network.pk) 

    sales = _paid(network=network, type=TransactionType.VOUCHER_PURCHASE)
    period_sales = sales.filter(created_at__range=(date_from, date_to))

    voucher = Client.objects.filter(network=network).exclude(status=Client.CREATE)

    return {
        "network": {
            "slug": network.slug,
            "name": network.name,
            "status": network.status,
            "admin_blocked": network.admin_blocked,
            "subscription_active": network.subscription,
            "subscription_expire_at": network.subscription_expire_at,
            "days_remaining": network.days_remaining,
            "configuration_paid": network.configuration_paid
        },
        "cards":{
            'balance':  network.wallet_balance,
            'total_voucher': voucher.count(),
            'generate_by_admin': voucher.filter(generate=Client.OWNER).count(),
            'buy_by_system': voucher.filter(status=Client.BUY, generate=Client.SYSTEME).count()
        },
        "withdrawals": Withdrawal.objects.filter(network=network).aggregate(
            pending=Count("id", filter=Q(status= WithdrawalStatus.PENDING )),
            processing =Count("id", filter=Q(status= WithdrawalStatus.PROCESSING )),
            completed =Count("id", filter=Q(status= WithdrawalStatus.COMPLETED )),
            failed =Count("id", filter=Q(status= WithdrawalStatus.FAILED )),
            cancelled =Count("id", filter=Q(status= WithdrawalStatus.CANCELLED )),
        ),
        "sales_by_day": [
            {"date": d, "amount": amount}
            for d, amount in _by_day(period_sales, "created_at", date_from, date_to).items()
        ],
    }


# --------------------------------------------------------------------------- #
#  Super admin
# --------------------------------------------------------------------------- #


def admin_dashboard(date_from: date | None = None, date_to: date | None = None) -> dict:
    date_from, date_to = resolve_period(date_from, date_to)
    today = timezone.localdate()

    transactions = (
    _paid(type__in=[TransactionType.CONFIGURATION, TransactionType.SUBSCRIPTION])
    .aggregate(
            total_amount=_sum('receivedAmount'),
            configuration_amount=_sum('receivedAmount', filter=Q(type=TransactionType.CONFIGURATION)),
            subscription_amount=_sum('receivedAmount', filter=Q(type=TransactionType.SUBSCRIPTION)),
        )
    )

    gains = GainSysteme.objects.aggregate(
        total_amount=_sum('amount')
    )

    total_gains = transactions["total_amount"] + gains["total_amount"]

    network = Network.objects.aggregate(
        total=Count('id'),
        with_subscription=Count(
            'id',
            filter=Q(subscription_expire_at__gte=today),
        ),
        without_subscription=Count(
            'id',
            filter=Q(subscription_expire_at__lt=today) | Q(subscription_expire_at__isnull=True),
        ),
        blocked=Count('id', filter=Q(admin_blocked=True)),
    )

    user = User.objects.aggregate(
        total = Count('id'),
        actif = Count('id',filter=Q(is_active=True)),
        network_owner = Count('id', filter=Q(user_type=User.OWNERMICROTIK)),
        admin = Count('id', filter=Q(user_type=User.ADMIN))
    )

    windraw = Withdrawal.objects.aggregate(
        total = Count('id'),
        pending = Count('id', filter=Q(status=WithdrawalStatus.PENDING)),
        processing = Count('id', filter=Q(status=WithdrawalStatus.PROCESSING)),
        completed = Count('id', filter=Q(status=WithdrawalStatus.COMPLETED)),
        cancelled = Count('id', filter=Q(status=WithdrawalStatus.CANCELLED)),
        failed = Count('id', filter=Q(status=WithdrawalStatus.FAILED))
    )

    # Graphique : montants encaissés par jour sur la période.
    in_period = Q(created_at__range=(date_from, date_to))
    subscriptions_by_day = _by_day(_paid(type=TransactionType.SUBSCRIPTION).filter(in_period), "created_at", date_from, date_to)
    tickets_by_day = _by_day(_paid(type=TransactionType.VOUCHER_PURCHASE).filter(in_period), "created_at", date_from, date_to)
    
    return {
        "cards": {
            'total_amount': total_gains,
            'total_amount_config': transactions['configuration_amount'],
            'total_amount_subscriptions': transactions['subscription_amount'],
            'total_amount_ticket': gains['total_amount']
        },
        'networks': network,
        'user':user,
        'windraw':windraw,
        'period': _period(date_from, date_to),
        'chart': [
            {"date": d, "subscription": subscriptions_by_day[d], "ticket": tickets_by_day[d]}
            for d in subscriptions_by_day
        ],
    }
