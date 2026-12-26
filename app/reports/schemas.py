from datetime import date
from decimal import Decimal

from ninja import Schema


class ReportIn(Schema):
    date_from: date
    date_to: date


class ReportCreatedOut(Schema):
    slug: str
    status: str
    message: str


class ReportOut(Schema):
    """Une ligne de la liste des rapports."""
    slug: str
    date_from: date
    date_to: date
    status: str
    expected_amount: Decimal
    created_at: date


class ReportListOut(Schema):
    result: list[ReportOut]
    total: int
    totalPage: int
    currentPage: int


class ReportLineOut(Schema):
    """Détail d'un forfait dans le rapport."""
    profil: str
    price: Decimal
    generated: int
    sold: int
    sold_amount: Decimal
    remaining: int
    remaining_amount: Decimal
    expired: int


class ReportDetailOut(ReportOut):
    network_name: str
    error: str | None = None
    tickets_generated: int
    tickets_sold: int
    tickets_remaining: int
    tickets_expired: int
    sold_amount: Decimal
    remaining_amount: Decimal
    portal_sold: int
    portal_amount: Decimal
    withdrawals_count: int
    withdrawals_amount: Decimal
    details: list[ReportLineOut]

    @staticmethod
    def resolve_network_name(report) -> str:
        return report.network.name
