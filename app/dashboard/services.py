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
    today = timezone.localdate()
    network = Network.objects.get(pk=network.pk)  # solde à jour

    sales = _paid(network=network, type=TransactionType.VOUCHER_PURCHASE)
    period_sales = sales.filter(created_at__range=(date_from, date_to))
    paid = Q(status=WithdrawalStatus.COMPLETED)
    # "En cours" = pas encore clôturé : en attente OU pris en charge (argent débité, pas encore payé).
    processing = Q(status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.PROCESSING])

    return {
        "period": _period(date_from, date_to),
        "network": {
            "slug": network.slug,
            "name": network.name,
            "status": network.status,
            "admin_blocked": network.admin_blocked,
            "subscription_active": network.subscription,
            "subscription_expire_at": network.subscription_expire_at,
            "days_remaining": network.days_remaining,
        },
        "wallet": {"balance": network.wallet_balance, "commission_rate": network.commission_rate},
        "sales": {
            "today": _total(sales.filter(created_at=today)),
            "month": _total(sales.filter(created_at__gte=today.replace(day=1))),
            "period": _total(period_sales),
            "all_time": _total(sales),
        },
        "withdrawals": Withdrawal.objects.filter(network=network).aggregate(
            paid_count=Count("id", filter=paid),
            paid_amount=_sum("amount", paid),
            net_received=_sum("net_amount", paid),
            commission_paid=_sum("commission_amount", paid),
            processing_count=Count("id", filter=processing),
            processing_amount=_sum("amount", processing),
        ),
        "vouchers": Client.objects.filter(network=network).aggregate(
            available=Count("id", filter=Q(status=Client.VALIDE)),
            sold=Count("id", filter=Q(status=Client.BUY)),
        ),
        "sales_by_day": [
            {"date": d, "amount": amount}
            for d, amount in _by_day(period_sales, "created_at", date_from, date_to).items()
        ],
    }


# --------------------------------------------------------------------------- #
#  Super admin
# --------------------------------------------------------------------------- #

def _revenue(in_period: Q, gains_in_period: Q) -> dict:
    """Revenu de la plateforme = commissions sur retraits payés + abonnements + configurations."""
    commissions = GainSysteme.objects.filter(gains_in_period).aggregate(amount=_sum("amount"))["amount"]
    subscriptions = _total(_paid(type__in=(TransactionType.SUBSCRIPTION, TransactionType.SUBSCRIPTION_RENEWAL)).filter(in_period))["amount"]
    configurations = _total(_paid(type=TransactionType.CONFIGURATION).filter(in_period))["amount"]
    return {
        "commissions": commissions,
        "subscriptions": subscriptions,
        "configurations": configurations,
        "total": commissions + subscriptions + configurations,
    }


def admin_dashboard(date_from: date | None = None, date_to: date | None = None) -> dict:
    date_from, date_to = resolve_period(date_from, date_to)
    today = timezone.localdate()
    in_period = Q(created_at__range=(date_from, date_to))
    gains_in_period = Q(earned_at__date__range=(date_from, date_to))

    sales = _paid(type=TransactionType.VOUCHER_PURCHASE)
    platform = _paid(type__in=(
        TransactionType.SUBSCRIPTION, TransactionType.SUBSCRIPTION_RENEWAL, TransactionType.CONFIGURATION,
    ))
    sales_days = _by_day(sales.filter(in_period), "created_at", date_from, date_to)
    platform_days = _by_day(platform.filter(in_period), "created_at", date_from, date_to)
    gain_days = _by_day(GainSysteme.objects.filter(gains_in_period), "earned_at", date_from, date_to, is_datetime=True)

    networks = Network.objects.aggregate(
        total=Count("id"),
        active_subscription=Count("id", filter=Q(subscription_expire_at__gte=today)),
        blocked=Count("id", filter=Q(admin_blocked=True)),
        wallet_total=_sum("wallet_balance"),
    )
    # "En cours" = pas encore clôturé : en attente OU pris en charge (argent débité, pas encore payé).
    processing = Q(status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.PROCESSING])
    paid_in_period = Q(status=WithdrawalStatus.COMPLETED, completed_at__date__range=(date_from, date_to))

    top_networks = (
        sales.filter(in_period, network__isnull=False)
        .values("network__slug", "network__name")
        .annotate(amount=_sum("amount"), count=Count("id"))
        .order_by("-amount")[:TOP_LIMIT]
    )

    return {
        "period": _period(date_from, date_to),
        "users": User.objects.aggregate(
            total=Count("id"),
            active=Count("id", filter=Q(is_active=True)),
            network_owners=Count("id", filter=Q(user_type=User.OWNERMICROTIK)),
            new_in_period=Count("id", filter=Q(date_joined__date__range=(date_from, date_to))),
        ),
        "networks": networks,
        "sales": {"period": _total(sales.filter(in_period)), "all_time": _total(sales)},
        "revenue": {"period": _revenue(in_period, gains_in_period), "all_time": _revenue(Q(), Q())},
        "withdrawals": Withdrawal.objects.aggregate(
            processing_count=Count("id", filter=processing),
            processing_amount=_sum("amount", processing),
            paid_in_period_count=Count("id", filter=paid_in_period),
            paid_in_period_net_amount=_sum("net_amount", paid_in_period),
        ),
        "by_day": [
            {"date": d, "sales": sales_days[d], "revenue": gain_days[d] + platform_days[d]}
            for d in sales_days
        ],
        "top_networks": [
            {"slug": r["network__slug"], "name": r["network__name"], "amount": r["amount"], "count": r["count"]}
            for r in top_networks
        ],
    }
