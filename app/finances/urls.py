from ninja import Header, Query, Router

from app.finances.schemas import WithdrawalIn, WithdrawalListOut, WithdrawalOut
from app.finances.services import list_network_withdrawals, request_withdrawal
from app.permissions.checker import PermissionsChecker
from app.permissions.enum_permissions import PermissionsEnum

finances_router = Router(tags=["Finances"])


@finances_router.post(
    "/network/{network_slug}/withdrawals",
    response={200: WithdrawalOut, 201: WithdrawalOut},
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_REQUEST_WITHDRAW], owner=True),
    summary="Effectuer un retrait",
    description=(
        "Débite le montant du portefeuille du réseau, prélève la commission et envoie "
        "le montant net au numéro du gérant. Si le fournisseur refuse le paiement, le "
        "retrait passe en `failed` et le montant est restitué.\n\n"
        "**Idempotence :** l'en-tête `Idempotency-Key` (UUID généré par le client, une valeur par "
        "demande) est obligatoire. Rejouer la même requête renvoie le retrait existant (200) "
        "sans nouveau débit ; réutiliser la clé pour un autre montant renvoie 409.\n\n"
        "**Mot de passe :** 3 échecs bloquent les retraits pendant 15 minutes."
    ),
)
def withdrawal_request(
    request,
    network_slug: str,
    data: WithdrawalIn,
    idempotency_key: str = Header(None, alias="Idempotency-Key"),
):
    withdrawal, created = request_withdrawal(
        network=request.network,
        user=request.user,
        data=data.model_dump(),
        idempotency_key=idempotency_key,
    )
    return (201 if created else 200), withdrawal


@finances_router.get(
    "/network/{network_slug}/withdrawals",
    response=WithdrawalListOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.FINANCE_READ_WITHDRAW], owner=True),
    summary="Liste des retraits du réseau",
)
def withdrawal_list(
    request,
    network_slug: str,
    status: str | None = Query(None, description="processing | completed | failed"),
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return list_network_withdrawals(request.network, status, page_num, page_size)
