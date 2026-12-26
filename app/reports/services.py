from datetime import date, datetime
from decimal import Decimal

from asgiref.sync import async_to_sync
from django.db.models import Count, Sum
from django.utils import timezone
from ninja.errors import HttpError

from app.clients.models import Client
from app.finances.models import Withdrawal, WithdrawalStatus
from app.gdms.api_gdms import gdms_service
from app.gdms.models import Network
from app.reports.models import Report, ReportStatus
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.utils.pagination import paginate_queryset

MAX_DAYS = 31  # un rapport couvre au plus un mois
GDMS_PAGE_SIZE = 100
ZERO = Decimal("0")


# --------------------------------------------------------------------------- #
#  Calcul du rapport (exécuté par le worker)
# --------------------------------------------------------------------------- #

def _gdms_groups(network: Network) -> list[dict]:
    """Tous les groupes de tickets du réseau sur GDMS, page par page."""
    groups, page = [], 1
    while True:
        response = async_to_sync(gdms_service.list_group_voucher)(
            network_id=network.network_id, page_num=page, page_size=GDMS_PAGE_SIZE, search=""
        )
        if not response or not response.get("status"):
            raise ValueError(f"GDMS ne répond pas correctement : {(response or {}).get('data')}")
        data = response.get("data") or {}
        groups += data.get("result") or []
        if page >= (data.get("totalPage") or 1):
            return groups
        page += 1


def _created_on(group: dict) -> date | None:
    """Date de création d'un groupe GDMS, donnée sous la forme '2026/12/12 05:33AM'."""
    try:
        return datetime.strptime(group["createTimeStr"], "%Y/%m/%d %I:%M%p").date()
    except (KeyError, TypeError, ValueError):
        return None


def _profils_of_groups(network: Network, group_ids: list[int]) -> dict:
    """{id du groupe GDMS: (nom du forfait, prix)}, d'après les tickets enregistrés chez nous."""
    rows = (
        Client.objects.filter(network=network, groupid__in=group_ids)
        .values_list("groupid", "profil__name", "profil__price")
        .distinct()
    )
    return {group_id: (name, price) for group_id, name, price in rows}


def build_report(report: Report) -> None:
    network = report.network

    # 1. Tickets : les groupes créés sur GDMS pendant la période.
    groups = [g for g in _gdms_groups(network) if report.date_from <= (_created_on(g) or date.min) <= report.date_to]
    profils = _profils_of_groups(network, [g["id"] for g in groups])

    lines = {}  # une ligne par forfait (nom + prix)
    for group in groups:
        # Un groupe créé directement sur GDMS n'a pas de tickets chez nous : forfait inconnu, prix 0.
        name, price = profils.get(group["id"], ("Forfait inconnu", ZERO))
        line = lines.setdefault((name, price), {
            "profil": name, "price": price, "generated": 0, "sold": 0, "remaining": 0, "expired": 0,
        })
        generated = group.get("vocherNum") or 0
        sold = group.get("usedVoucherNum") or 0          # utilisés ou en cours d'utilisation
        remaining = group.get("availableVoucherNum") or 0  # jamais utilisés
        line["generated"] += generated
        line["sold"] += sold
        line["remaining"] += remaining
        line["expired"] += max(generated - sold - remaining, 0)

    details = []
    for line in lines.values():
        line["sold_amount"] = line["sold"] * line["price"]
        line["remaining_amount"] = line["remaining"] * line["price"]
        details.append(line)

    report.tickets_generated = sum(line["generated"] for line in details)
    report.tickets_sold = sum(line["sold"] for line in details)
    report.tickets_remaining = sum(line["remaining"] for line in details)
    report.tickets_expired = sum(line["expired"] for line in details)
    report.sold_amount = sum((line["sold_amount"] for line in details), ZERO)
    report.remaining_amount = sum((line["remaining_amount"] for line in details), ZERO)
    report.expected_amount = report.sold_amount + report.remaining_amount

    # Les montants passent en texte : un JSONField n'accepte pas les Decimal.
    report.details = [
        {**line, "price": str(line["price"]), "sold_amount": str(line["sold_amount"]),
         "remaining_amount": str(line["remaining_amount"])}
        for line in details
    ]

    # 2. Ventes par le portail : paiements de tickets réussis pendant la période.
    portal = Transaction.objects.filter(
        network=network,
        type=TransactionType.VOUCHER_PURCHASE,
        status=TransactionStatus.COMPLETED,
        created_at__range=(report.date_from, report.date_to),
    ).aggregate(count=Count("id"), amount=Sum("amount"))
    report.portal_sold = portal["count"]
    report.portal_amount = portal["amount"] or ZERO

    # 3. Retraits payés au gérant pendant la période.
    withdrawals = Withdrawal.objects.filter(
        network=network,
        status=WithdrawalStatus.COMPLETED,
        requested_at__date__range=(report.date_from, report.date_to),
    ).aggregate(count=Count("id"), amount=Sum("amount"))
    report.withdrawals_count = withdrawals["count"]
    report.withdrawals_amount = withdrawals["amount"] or ZERO

    report.status = ReportStatus.DONE
    report.error = None
    report.save()


# --------------------------------------------------------------------------- #
#  Demande, liste, détail, suppression (appelés par les routes)
# --------------------------------------------------------------------------- #

def create_report(network: Network, user, date_from: date, date_to: date) -> Report:
    from app.reports.tasks import generate_report_task

    if date_from > date_to:
        raise HttpError(400, "La date de début doit précéder la date de fin.")
    if (date_to - date_from).days + 1 > MAX_DAYS:
        raise HttpError(400, f"La période d'un rapport ne peut pas dépasser un mois ({MAX_DAYS} jours).")
    if Report.objects.filter(network=network, status=ReportStatus.PENDING).exists():
        raise HttpError(409, "Un rapport est déjà en cours pour ce réseau, patientez.")
    # Un seul rapport par jour et par réseau (un rapport échoué ne compte pas : on peut relancer).
    if Report.objects.filter(network=network, created_at=timezone.localdate()).exclude(status=ReportStatus.FAILED).exists():
        raise HttpError(429, "Vous avez déjà généré un rapport aujourd'hui pour ce réseau. Réessayez demain.")

    report = Report.objects.create(network=network, created_by=user, date_from=date_from, date_to=date_to)
    try:
        generate_report_task.delay(report.slug)
    except Exception:
        report.delete()
        raise HttpError(503, "Le service de rapports est indisponible, réessayez plus tard.")
    return report


def list_reports(network: Network, page_num: int, page_size: int) -> dict:
    return paginate_queryset(Report.objects.filter(network=network), page_num, page_size)


def get_report(network: Network, report_slug: str) -> Report:
    report = Report.objects.select_related("network").filter(network=network, slug=report_slug).first()
    if report is None:
        raise HttpError(404, "Rapport introuvable.")
    return report


# Suppression désactivée pour le moment : un rapport supprimé permettrait d'en refaire un le même jour.
# def delete_report(network: Network, report_slug: str) -> None:
#     report = get_report(network, report_slug)
#     if report.status == ReportStatus.PENDING:
#         raise HttpError(409, "Ce rapport est en cours de calcul, il ne peut pas être supprimé.")
#     report.delete()
