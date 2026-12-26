from celery import shared_task
from celery.utils.log import get_task_logger
from app.commone.email import sender_email
from app.users.models import User

logger = get_task_logger(__name__)


def _notify_user(user, subject: str, message: str) -> None:
    """Prévient l'utilisateur par email. Un échec d'envoi est seulement journalisé : il ne doit pas faire échouer la task."""
    if user is None or not user.email:
        logger.warning("Email '%s' non envoyé : utilisateur introuvable ou sans email.", subject)
        return
    try:
        sender_email(subject=subject, message=message, recipient_list=[user.email])
    except Exception:
        logger.exception("Échec de l'envoi de l'email '%s' à l'utilisateur %s.", subject, user.pk)


@shared_task(
    name="clients.tasks.generate_owner_vouchers_task",
    bind=True,
)
def generate_owner_vouchers_task(self, network_slug: str, profil_slug: str, voucher_numbers: int, voucher_format: int = 2, name: str | None = None, user_slug: User | None = None) -> dict:
    """
    Génère en arrière-plan les vouchers demandés par un gestionnaire.

    Reçoit des identifiants et non des objets : les messages Celery sont en JSON, et le
    worker recharge ainsi le réseau et le forfait à jour au moment où il travaille.
    """
    import secrets

    from django.utils import timezone

    from app.clients.models import Client
    from app.clients.services import generate_and_save_voucher
    from app.gdms.models import Network, Profil, Status, NetworkOwner

    network = Network.objects.filter(slug=network_slug).first()
    profil = Profil.objects.filter(slug=profil_slug, network=network, status=Status.ACTIVE).first()

    user = User.objects.filter(slug=user_slug).first()

    if network is None or profil is None:
        logger.warning("Vouchers non générés : réseau %s ou forfait %s introuvable ou désactivé.", network_slug, profil_slug)
        return {"status": "failed", "message": "Réseau ou forfait introuvable ou désactivé.", "count": 0}

    name = name or f"voucher_{profil.name}-{timezone.now().date()}-{secrets.token_urlsafe(2)}"

    try:
        created = generate_and_save_voucher(
            profil=profil,
            network=network,
            name=name,
            voucher_numbers=voucher_numbers,
            generate=Client.OWNER,
            voucher_format=voucher_format,
        )
    except Exception as exc:  
        logger.exception("Échec de la génération de %s vouchers (réseau %s, lot %s).", voucher_numbers, network_slug, name)
        _notify_user(
            user,
            subject="Echec de creation voucher",
            message=f"Votre demande de creation de voucher sur le reseau {network.name} a echouer veuillez relancer.",
        )
        return {"status": "failed", "message": str(getattr(exc, "message", exc)), "count": 0}

    logger.info("%s vouchers générés (réseau %s, lot %s).", created, network_slug, name)
    _notify_user(
        user,
        subject="Creation voucher",
        message=f"Votre demande de creation de voucher sur le reseau {network.name} est terminé avec success vous pouvez consulter le voucher",
    )
    return {"status": "success", "message": "Vouchers générés.", "count": created, "name": name}
