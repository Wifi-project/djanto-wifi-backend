from datetime import date
from decimal import Decimal

from ninja import Schema
from pydantic import Field


class PeriodOut(Schema):
    date_from: date
    date_to: date
    days: int


class AmountCountOut(Schema):
    amount: Decimal
    count: int


class TopItemOut(AmountCountOut):
    slug: str | None = None
    name: str | None = None


# ------------------------------ Gérant ------------------------------ #

class NetworkInfoOut(Schema):
    slug: str
    name: str
    status: str
    admin_blocked: bool
    subscription_active: bool
    subscription_expire_at: date | None = None
    days_remaining: int


class WalletOut(Schema):
    balance: Decimal
    commission_rate: Decimal


class SalesOut(Schema):
    today: AmountCountOut
    month: AmountCountOut
    period: AmountCountOut
    all_time: AmountCountOut


class NetworkWithdrawalsOut(Schema):
    paid_count: int
    paid_amount: Decimal
    net_received: Decimal
    commission_paid: Decimal
    processing_count: int
    processing_amount: Decimal


class VoucherStockOut(Schema):
    available: int
    sold: int


class DayAmountOut(Schema):
    date: date
    amount: Decimal


class NetworkDashboardOut(Schema):
    period: PeriodOut
    network: NetworkInfoOut
    wallet: WalletOut
    sales: SalesOut
    withdrawals: NetworkWithdrawalsOut
    vouchers: VoucherStockOut
    sales_by_day: list[DayAmountOut]


# ---------------------------- Super admin ---------------------------- #

class UsersStatsOut(Schema):
    total: int
    active: int
    network_owners: int
    new_in_period: int


class NetworksStatsOut(Schema):
    total: int
    active_subscription: int
    blocked: int
    wallet_total: Decimal = Field(..., description="Total dû aux gérants (somme des portefeuilles)")


class PlatformSalesOut(Schema):
    period: AmountCountOut
    all_time: AmountCountOut


class RevenueOut(Schema):
    commissions: Decimal = Field(..., description="Commissions prélevées sur les retraits payés")
    subscriptions: Decimal
    configurations: Decimal
    total: Decimal


class PlatformRevenueOut(Schema):
    period: RevenueOut
    all_time: RevenueOut


class PlatformWithdrawalsOut(Schema):
    processing_count: int
    processing_amount: Decimal
    paid_in_period_count: int
    paid_in_period_net_amount: Decimal


class AdminDayOut(Schema):
    date: date
    sales: Decimal
    revenue: Decimal


class AdminDashboardOut(Schema):
    period: PeriodOut
    users: UsersStatsOut
    networks: NetworksStatsOut
    sales: PlatformSalesOut
    revenue: PlatformRevenueOut
    withdrawals: PlatformWithdrawalsOut
    by_day: list[AdminDayOut]
    top_networks: list[TopItemOut]


# ------------------------- Santé des réseaux ------------------------- #

class DeviceHealthOut(Schema):
    mac: str | None = None
    name: str | None = None
    model: str | None = None
    ip: str | None = None
    online: bool
    clients: int
    uptime_seconds: int | None = None
    firmware: str | None = None


class NetworkHealthOut(Schema):
    network_slug: str
    network_name: str
    status: str = Field(..., description="ok | degraded | down | no_device")
    devices_total: int
    devices_online: int
    devices_offline: int
    clients_connected: int
    devices: list[DeviceHealthOut]


class NetworkHealthRowOut(Schema):
    slug: str
    name: str
    admin_blocked: bool
    status: str = Field(..., description="ok | degraded | down | no_device | unreachable")
    devices_total: int
    devices_online: int
    devices_offline: int
    clients_connected: int
    error: str | None = None


class PlatformHealthOut(Schema):
    networks_total: int
    networks_ok: int
    networks_with_issue: int
    devices_total: int
    devices_online: int
    devices_offline: int
    clients_connected: int
    networks: list[NetworkHealthRowOut]


# -------------------------- Suivi des échecs ------------------------- #

class FailureSummaryOut(Schema):
    failed_payments: int
    undelivered: int
    no_voucher: int
    sms_not_sent: int


class FailureOut(Schema):
    slug: str
    reason: str = Field(..., description="payment_failed | no_voucher | sms_not_sent")
    status: str
    phone_number: str | None = None
    amount: Decimal
    payment_method: str
    profil_name: str | None = None
    network_slug: str | None = None
    network_name: str | None = None
    created_at: date | None = None
    can_redeliver: bool


class FailureListOut(Schema):
    period: dict
    summary: FailureSummaryOut
    result: list[FailureOut]
    total: int
    totalPage: int
    currentPage: int


class RedeliveryOut(Schema):
    status: str | None = None
    message: str | None = None
    voucher_assigned: bool
    sms_sent: bool
