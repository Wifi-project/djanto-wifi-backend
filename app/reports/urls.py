from ninja import Query, Router

from app.permissions.checker import PermissionsChecker
from app.permissions.enum_permissions import PermissionsEnum
from app.reports import services
from app.reports.schemas import ReportCreatedOut, ReportDetailOut, ReportIn, ReportListOut

reports_router = Router(tags=["Rapports"])


@reports_router.post(
    "/network/{network_slug}/",
    response=ReportCreatedOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.REPORT_CREATE], owner=True),
    summary="Demander le rapport d'une période",
    description="Le calcul se fait en arrière-plan. Un mail est envoyé quand le rapport est prêt.",
)
def create_report(request, network_slug: str, data: ReportIn):
    report = services.create_report(request.network, request.user, data.date_from, data.date_to)
    return {
        "slug": report.slug,
        "status": report.status,
        "message": "Votre rapport est en cours de préparation. Vous serez prévenu par mail une fois terminé.",
    }


@reports_router.get(
    "/network/{network_slug}/",
    response=ReportListOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.REPORT_READ], owner=True),
    summary="Liste des rapports du réseau",
)
def list_reports(
    request,
    network_slug: str,
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return services.list_reports(request.network, page_num, page_size)


@reports_router.get(
    "/network/{network_slug}/{report_slug}/",
    response=ReportDetailOut,
    auth=PermissionsChecker(permissions=[PermissionsEnum.REPORT_READ], owner=True),
    summary="Détail d'un rapport",
)
def get_report(request, network_slug: str, report_slug: str):
    return services.get_report(request.network, report_slug)


# Suppression désactivée pour le moment : un rapport supprimé permettrait d'en refaire un le même jour.
# @reports_router.delete(
#     "/network/{network_slug}/{report_slug}/",
#     auth=PermissionsChecker(permissions=[PermissionsEnum.REPORT_DELETE], owner=True),
#     summary="Supprimer un rapport",
# )
# def delete_report(request, network_slug: str, report_slug: str):
#     services.delete_report(request.network, report_slug)
#     return {"message": "Rapport supprimé."}
