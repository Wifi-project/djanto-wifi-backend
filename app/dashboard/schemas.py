from datetime import date
from decimal import Decimal

from ninja import Schema
from pydantic import Field


class PeriodOut(Schema):
    date_from: date
    date_to: date
    days: int


# ------------------------------ Gérant ------------------------------ #

class NetworkInfoOut(Schema):
    slug: str
    name: str
    status: str
    admin_blocked: bool
    subscription_active: bool
    subscription_expire_at: date | None = None
    days_remaining: int
    configuration_paid: bool


class NetworkCardsOut(Schema):
    balance: Decimal
    total_voucher: int
    generate_by_admin: int
    buy_by_system: int


class NetworkWithdrawalsOut(Schema):
    pending: int
    processing: int
    completed: int
    failed: int
    cancelled: int


class DayAmountOut(Schema):
    date: date
    amount: Decimal


class NetworkDashboardOut(Schema):
    network: NetworkInfoOut
    cards: NetworkCardsOut
    withdrawals: NetworkWithdrawalsOut
    sales_by_day: list[DayAmountOut]


# ---------------------------- Super admin ---------------------------- #

class AdminCardsOut(Schema):
    total_amount: Decimal
    total_amount_config: Decimal
    total_amount_subscriptions: Decimal
    total_amount_ticket: Decimal


class AdminNetworksOut(Schema):
    total: int
    with_subscription: int
    without_subscription: int
    blocked: int


class AdminUsersOut(Schema):
    total: int
    actif: int
    network_owner: int
    admin: int


class AdminWithdrawalsOut(Schema):
    total: int
    pending: int
    processing: int
    completed: int
    cancelled: int
    failed: int


class AdminChartDayOut(Schema):
    date: date
    subscription: Decimal
    ticket: Decimal


class AdminDashboardOut(Schema):
    cards: AdminCardsOut
    networks: AdminNetworksOut
    user: AdminUsersOut
    windraw: AdminWithdrawalsOut
    period: PeriodOut
    chart: list[AdminChartDayOut]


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
