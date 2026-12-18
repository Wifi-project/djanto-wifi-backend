"""
Invitations de gérants : un utilisateur qui a déjà un compte n'est plus ajouté
directement à un réseau, il reçoit une invitation qu'il accepte ou refuse.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction as db_transaction
from django.utils import timezone
from ninja.errors import HttpError

from app.gdms.models import InvitationStatus, Network, NetworkInvitation, NetworkOwner
from app.gdms.utils import PermissionGroupEnum
from app.permissions.models import PermissionGroup
from app.users.models import User

logger = logging.getLogger(__name__)

INVITATION_TTL_DAYS = int(getattr(settings, "NETWORK_INVITATION_TTL_DAYS", 7))


def _qs():
    return NetworkInvitation.objects.select_related("network", "invited_user", "invited_by")


def _expire_stale(qs=None) -> None:
    (qs if qs is not None else NetworkInvitation.objects).filter(
        status=InvitationStatus.PENDING, expires_at__lte=timezone.now()
    ).update(status=InvitationStatus.EXPIRED)


def _email(subject: str, message: str, to: str | None) -> None:
    from app.commone.tasks import sender_email

    if not to:
        return
    try:
        sender_email(subject=subject, message=message, recipient_list=[to])
    except Exception:
        logger.exception("Échec de l'envoi du mail d'invitation '%s'", subject)


def _send_invitation_email(invitation: NetworkInvitation) -> None:
    inviter = invitation.invited_by.get_username if invitation.invited_by else "Un administrateur"
    _email(
        subject=f"Invitation à gérer le réseau {invitation.network.name}",
        message=(
            f"Bonjour {invitation.invited_user.get_username},\n\n"
            f"{inviter} vous invite à devenir gérant du réseau « {invitation.network.name} » sur Djanto wifi.\n\n"
            f"Connectez-vous à votre compte pour accepter ou refuser cette invitation. "
            f"Elle expire le {timezone.localtime(invitation.expires_at):%d/%m/%Y à %H:%M}.\n\n"
            "Cordialement,\nL'équipe Djanto wifi"
        ),
        to=invitation.invited_user.email,
    )


# ------------------------------ Côté réseau ------------------------------ #

def invite_owner(network: Network, inviter: User, email: str) -> tuple[NetworkInvitation, bool]:
    """
    Invite un utilisateur existant. Retourne (invitation, created).
    Une invitation déjà en attente est renvoyée (et le mail renvoyé) au lieu d'en créer une seconde.
    """
    user = User.objects.filter(email__iexact=(email or "").strip()).first()
    if not user:
        raise HttpError(
            404,
            "Aucun compte n'est associé à ce mail. Utilisez la création de compte gérant pour l'inviter.",
        )
    if user.pk == inviter.pk:
        raise HttpError(400, "Vous ne pouvez pas vous inviter vous-même.")
    if NetworkOwner.objects.filter(network=network, user=user).exists():
        raise HttpError(400, "Cet utilisateur figure déjà parmi les gérants de ce réseau.")

    _expire_stale(NetworkInvitation.objects.filter(network=network, invited_user=user))
    pending = _qs().filter(network=network, invited_user=user, status=InvitationStatus.PENDING).first()
    if pending:
        _send_invitation_email(pending)
        return pending, False

    try:
        invitation = NetworkInvitation.objects.create(
            network=network,
            invited_user=user,
            invited_by=inviter,
            expires_at=timezone.now() + timedelta(days=INVITATION_TTL_DAYS),
        )
    except IntegrityError:  # deux invitations simultanées : on garde la première
        return _qs().get(network=network, invited_user=user, status=InvitationStatus.PENDING), False

    invitation = _qs().get(pk=invitation.pk)
    db_transaction.on_commit(lambda: _send_invitation_email(invitation))
    return invitation, True


def list_network_invitations(network: Network, status: str | None):
    _expire_stale(NetworkInvitation.objects.filter(network=network))
    qs = _qs().filter(network=network)
    return qs.filter(status=status) if status else qs


def cancel_invitation(network: Network, slug: str) -> NetworkInvitation:
    invitation = _qs().filter(network=network, slug=slug).first()
    if not invitation:
        raise HttpError(404, "Invitation introuvable.")
    if invitation.status == InvitationStatus.CANCELLED:
        return invitation
    changed = NetworkInvitation.objects.filter(pk=invitation.pk, status=InvitationStatus.PENDING).update(
        status=InvitationStatus.CANCELLED, responded_at=timezone.now()
    )
    if not changed:
        raise HttpError(409, f"Cette invitation ne peut plus être annulée ({invitation.get_status_display()}).")
    return _qs().get(pk=invitation.pk)


# ---------------------------- Côté invité ---------------------------- #

def my_invitations(user: User, status: str | None):
    _expire_stale(NetworkInvitation.objects.filter(invited_user=user))
    qs = _qs().filter(invited_user=user)
    return qs.filter(status=status) if status else qs


def respond_invitation(user: User, slug: str, accept: bool) -> NetworkInvitation:
    with db_transaction.atomic():
        invitation = (
            # of=("self",) : verrouille seulement l'invitation. invited_by peut être vide
            # (LEFT JOIN), et PostgreSQL refuse FOR UPDATE sur ce côté de la jointure.
            NetworkInvitation.objects.select_for_update(of=("self",))
            .select_related("network", "invited_by", "invited_user")
            .filter(invited_user=user, slug=slug)
            .first()
        )
        if not invitation:
            raise HttpError(404, "Invitation introuvable.")

        target = InvitationStatus.ACCEPTED if accept else InvitationStatus.DECLINED
        if invitation.status == target:
            return invitation  # réponse rejouée
        if invitation.status == InvitationStatus.PENDING and invitation.is_expired:
            invitation.status = InvitationStatus.EXPIRED
            invitation.save(update_fields=["status"])
            # sortie de l'atomic pour que le statut « expirée » soit bien enregistré
        elif invitation.status != InvitationStatus.PENDING:
            raise HttpError(409, f"Cette invitation n'est plus valable ({invitation.get_status_display()}).")
        else:
            if accept:
                owner, _ = NetworkOwner.objects.get_or_create(network=invitation.network, user=user)
                group = PermissionGroup.objects.filter(slug=PermissionGroupEnum.GERANT_NETWORK.value).first()
                if group:
                    owner.group_permissions.add(group)
            invitation.status = target
            invitation.responded_at = timezone.now()
            invitation.save(update_fields=["status", "responded_at"])

            if invitation.invited_by:
                verb = "accepté" if accept else "refusé"
                inviter_email = invitation.invited_by.email
                subject = f"Invitation {verb}e : {invitation.network.name}"
                body = (
                    f"Bonjour {invitation.invited_by.get_username()},\n\n"
                    f"{user.get_username()} ({user.email}) a {verb} votre invitation à gérer "
                    f"le réseau « {invitation.network.name} ».\n\nL'équipe Djanto wifi"
                )
                db_transaction.on_commit(lambda: _email(subject, body, inviter_email))
            return invitation

    raise HttpError(410, "Cette invitation a expiré. Demandez une nouvelle invitation.")
