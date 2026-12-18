from datetime import date

from ninja import Query, Router

from app.dashboard.failures import list_failures, redeliver_voucher
from app.dashboard.schemas import (
    AdminDashboardOut,
    FailureListOut,
    NetworkDashboardOut,
    RedeliveryOut,
)
from app.dashboard.services import admin_dashboard, network_dashboard
from app.permissions.checker import PermissionsChecker
from app.permissions.enum_permissions import PermissionsEnum

dashboard_router = Router(tags=["Dashboard"])

PERIOD_HELP = "Par défaut : les 30 derniers jours. Période maximale : 366 jours."


@dashboard_router.get(
    "/network/{network_slug}",
    response=NetworkDashboardOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_READ_SUMMARY], owner=True),
    summary="Tableau de bord du gérant de réseau",
    description=f"Solde, ventes, retraits, stock de vouchers et ventes par jour. {PERIOD_HELP}",
)
def network_dashboard_view(
    request,
    network_slug: str,
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
):
    return network_dashboard(request.network, date_from, date_to)


@dashboard_router.get(
    "/admin",
    response=AdminDashboardOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.GAIN_SYSTEME_READ_ALL]),
    summary="Tableau de bord du super admin",
    description=(
        "Utilisateurs, réseaux, ventes, revenus de la plateforme (commissions sur retraits, "
        f"abonnements, configurations), retraits en cours, évolution par jour et top réseaux. {PERIOD_HELP}"
    ),
)
def admin_dashboard_view(
    request,
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
):
    return admin_dashboard(date_from, date_to)



# -------------------------- Suivi des échecs ------------------------- #

FAILURES_HELP = (
    "`kind=payment` : paiements échoués · `kind=delivery` : payés mais voucher non livré "
    "(aucun voucher attribué ou SMS non envoyé) · vide : les deux. "
    "Période par défaut : les 30 derniers jours."
)


@dashboard_router.get(
    "/network/{network_slug}/failures",
    response=FailureListOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.DEPOSIT_READ], owner=True),
    summary="Échecs de paiement et de livraison des vouchers du réseau",
    description=FAILURES_HELP,
)
def network_failures_view(
    request,
    network_slug: str,
    kind: str | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return list_failures(request.network, kind, date_from, date_to, page_num, page_size)


@dashboard_router.post(
    "/network/{network_slug}/failures/{transaction_slug}/redeliver",
    response=RedeliveryOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.DEPOSIT_RETRY], owner=True),
    summary="Relivrer le voucher d'un achat payé (génère le voucher si besoin, renvoie le SMS)",
    description="Sans risque de doublon : n'attribue jamais un second voucher ni ne renvoie un SMS déjà parti.",
)
def network_redeliver_view(request, network_slug: str, transaction_slug: str):
    return redeliver_voucher(transaction_slug, network=request.network)


@dashboard_router.get(
    "/admin/failures",
    response=FailureListOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.DEPOSIT_READ_ALL]),
    summary="Échecs de paiement et de livraison sur toute la plateforme",
    description=FAILURES_HELP,
)
def admin_failures_view(
    request,
    kind: str | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return list_failures(None, kind, date_from, date_to, page_num, page_size)


@dashboard_router.post(
    "/admin/failures/{transaction_slug}/redeliver",
    response=RedeliveryOut,
    # DEPOSIT_RETRY peut être donné aux propriétaires (route réseau ci-dessus, avec owner=True) :
    # sans contrôle de réseau ici, il faut une permission réservée à l'administration.
    auth=PermissionsChecker(permissions=[PermissionsEnum.DEPOSIT_RETRY_ALL]),
    summary="Relivrer le voucher d'un achat payé (admin)",
)
def admin_redeliver_view(request, transaction_slug: str):
    return redeliver_voucher(transaction_slug)
