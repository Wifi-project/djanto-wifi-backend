from celery import shared_task
from celery.utils.log import get_task_logger

from app.commone.email import sender_email

logger = get_task_logger(__name__)


def _send_mail(user, subject: str, message: str) -> None:
    """Un mail qui ne part pas est seulement noté dans les logs : le rapport reste calculé."""
    if user is None or not user.email:
        return
    try:
        sender_email(subject=subject, message=message, recipient_list=[user.email])
    except Exception:
        logger.exception("Mail '%s' non envoyé à l'utilisateur %s.", subject, user.pk)


@shared_task(name="reports.tasks.generate_report_task")
def generate_report_task(report_slug: str) -> str:
    """Calcule un rapport demandé par un gérant, puis le prévient par mail."""
    from app.reports.models import Report, ReportStatus
    from app.reports.services import build_report

    report = (
        Report.objects.select_related("network", "created_by")
        .filter(slug=report_slug, status=ReportStatus.PENDING)
        .first()
    )
    if report is None:
        return "Rapport introuvable ou déjà traité."

    period = f"du {report.date_from:%d/%m/%Y} au {report.date_to:%d/%m/%Y}"
    try:
        build_report(report)
    except Exception as exc:
        logger.exception("Échec du rapport %s.", report_slug)
        report.status = ReportStatus.FAILED
        report.error = str(exc)[:500]
        report.save(update_fields=["status", "error"])
        _send_mail(
            report.created_by,
            subject="Échec de votre rapport",
            message=f"Le rapport du réseau {report.network.name} {period} n'a pas pu être généré. Veuillez réessayer.",
        )
        return "failed"

    _send_mail(
        report.created_by,
        subject="Votre rapport est prêt",
        message=(
            f"Le rapport du réseau {report.network.name} {period} est prêt.\n\n"
            f"Tickets générés : {report.tickets_generated}\n"
            f"Tickets vendus : {report.tickets_sold} ({report.sold_amount} GNF)\n"
            f"Tickets restants : {report.tickets_remaining} ({report.remaining_amount} GNF)\n"
            f"Montant total attendu : {report.expected_amount} GNF\n"
            f"Ventes sur le portail : {report.portal_sold} ({report.portal_amount} GNF)\n"
            f"Retraits : {report.withdrawals_count} ({report.withdrawals_amount} GNF)\n\n"
            f"Vous pouvez consulter le détail dans votre espace."
        ),
    )
    return "done"
