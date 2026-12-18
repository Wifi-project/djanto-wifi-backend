from ninja import Query, Router

from app.finances.models import WithdrawalStatus
from app.finances.schemas import WithdrawalIn, WithdrawalListOut, WithdrawalOut, WithdrawalRejectIn
from app.finances.services import (
    approve_withdrawal,
    cancel_withdrawal,
    get_withdrawal_detail,
    list_all_withdrawals,
    list_network_withdrawals,
    reject_withdrawal,
    request_withdrawal,
    take_withdrawal,
)
from app.permissions.checker import PermissionsChecker
from app.permissions.enum_permissions import PermissionsEnum

finances_router = Router(tags=["Finances"])

STATUS_HELP = " | ".join(WithdrawalStatus.values)  # pending | processing | completed | failed | cancelled


# =========================================================================== #
#  Côté réseau (propriétaire / gérant) : /network/{network_slug}/withdrawals
# =========================================================================== #
@finances_router.post(
    "/network/{network_slug}/withdrawals",
    response={201: WithdrawalOut},
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_REQUEST_WITHDRAW], owner=True),
    summary="Demander un retrait",
    description=(
        "Débite le montant du portefeuille du réseau et crée le retrait au statut `pending`. "
        "La commission est figée à la demande. Un admin le prend ensuite en charge (`processing`) "
        "puis l'accepte (`completed`) ou le refuse (`failed`, montant restitué).\n\n"
        "Un seul retrait `pending` ou `processing` à la fois par réseau (sinon 409).\n\n"
        "**Mot de passe :** 3 échecs bloquent les retraits temporairement."
    ),
)
def withdrawal_request(request, network_slug: str, data: WithdrawalIn):
    return 201, request_withdrawal(network=request.network, user=request.user, data=data.model_dump())


@finances_router.get(
    "/network/{network_slug}/withdrawals",
    response=WithdrawalListOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_READ_WITHDRAW], owner=True),
    summary="Liste des retraits du réseau",
    description="Un propriétaire ne voit que ses propres retraits ; l'administration voit tous ceux du réseau.",
)
def withdrawal_list(
    request,
    network_slug: str,
    status: WithdrawalStatus | None = Query(None, description=STATUS_HELP),
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return list_network_withdrawals(request.network, request.user, status, page_num, page_size)


@finances_router.get(
    "/network/{network_slug}/withdrawals/{withdrawal_slug}",
    response=WithdrawalOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_READ_WITHDRAW], owner=True),
    summary="Détail d'un retrait du réseau",
    description="404 si le retrait n'existe pas, n'est pas de ce réseau, ou appartient à un autre utilisateur.",
)
def withdrawal_detail(request, network_slug: str, withdrawal_slug: str):
    return get_withdrawal_detail(withdrawal_slug, request.user, network=request.network)


@finances_router.post(
    "/network/{network_slug}/withdrawals/{withdrawal_slug}/cancel",
    response=WithdrawalOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_CANCEL_WITHDRAW], owner=True),
    summary="Annuler son retrait",
    description=(
        "Seul le demandeur peut annuler, et uniquement tant que le retrait est `pending`. "
        "Le montant est restitué au portefeuille. Une fois pris en charge (`processing`) : 409."
    ),
)
def withdrawal_cancel(request, network_slug: str, withdrawal_slug: str):
    return cancel_withdrawal(withdrawal_slug, request.user, network=request.network)


# =========================================================================== #
#  Administration : /withdrawals (tous réseaux)
# =========================================================================== #
@finances_router.get(
    "/withdrawals",
    response=WithdrawalListOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_READ_ALL_WITHDRAW]),
    summary="[Admin] Tous les retraits",
    description="File de traitement, plus anciens d'abord. Ex. `?status=pending` pour les retraits à prendre en charge.",
)
def admin_withdrawal_list(
    request,
    status: WithdrawalStatus | None = Query(None, description=STATUS_HELP),
    network_slug: str | None = Query(None, description="Filtrer sur un réseau"),
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return list_all_withdrawals(status, network_slug, page_num, page_size)


@finances_router.get(
    "/withdrawals/{withdrawal_slug}",
    response=WithdrawalOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_READ_ALL_WITHDRAW]),
    summary="[Admin] Détail d'un retrait",
)
def admin_withdrawal_detail(request, withdrawal_slug: str):
    return get_withdrawal_detail(withdrawal_slug, request.user)


@finances_router.post(
    "/withdrawals/{withdrawal_slug}/take",
    response=WithdrawalOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_APPROVE_WITHDRAW]),
    summary="[Admin] Prendre en charge un retrait",
    description="`pending` → `processing`. Le demandeur ne peut plus l'annuler. 409 si déjà pris ou clôturé.",
)
def admin_withdrawal_take(request, withdrawal_slug: str):
    return take_withdrawal(withdrawal_slug, request.user)


@finances_router.post(
    "/withdrawals/{withdrawal_slug}/approve",
    response=WithdrawalOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_APPROVE_WITHDRAW]),
    summary="[Admin] Accepter un retrait (paiement effectué)",
    description=(
        "`processing` → `completed` : confirme que le montant net a été envoyé. "
        "Enregistre la commission. 409 si le retrait n'a pas été pris en charge ou est déjà clôturé."
    ),
)
def admin_withdrawal_approve(request, withdrawal_slug: str):
    return approve_withdrawal(withdrawal_slug, request.user)


@finances_router.post(
    "/withdrawals/{withdrawal_slug}/reject",
    response=WithdrawalOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_REJECT_WITHDRAW]),
    summary="[Admin] Refuser un retrait avec motif",
    description="`pending` ou `processing` → `failed`. Le montant est restitué et le motif envoyé par email.",
)
def admin_withdrawal_reject(request, withdrawal_slug: str, data: WithdrawalRejectIn):
    return reject_withdrawal(withdrawal_slug, request.user, data.reason)
