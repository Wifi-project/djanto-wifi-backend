from app.commone.tasks import send_async_email_task, sender_email
import os


def send_mail_creation(username: str, email: str, pwd: str, activation_token: str):
    # Construction du lien d'activation complet (ex: https://tondomaine.com/api/profile/users/activate/?token=...)
    reset_link = f"{os.getenv('DJANTO_DOMAINE','https://www.djantowifi.com')}/active/{activation_token}/"

    send_async_email_task.delay(
        subject="Création de votre compte - Bienvenue sur Djanto wifi",
        message=(
            f"Bonjour {username},\n\n"
            f"Nous avons le plaisir de vous informer que votre compte a été créé avec succès sur notre plateforme.\n\n"
            f"Vos informations de connexion :\n"
            f"   • Email : {email}\n"
            f"   • Mot de passe temporaire : {pwd}\n\n"
            f"Veuillez activer votre compte en cliquant sur le lien ci-dessous :\n"
            f" {reset_link}\n\n"
            f"⚠️ Ce lien est valable pendant 24 heures.\n\n"
            f"   • Ne partagez jamais vos identifiants\n\n"
            f"Cordialement,\n"
            f"L'équipe Djanto wifi"
        ),
        recipient_list=[email],
    )


def send_mail_password_update(username: str, email: str, new_pwd: str):
    send_async_email_task.delay(
        subject="Modification de votre mot de passe - Djanto wifi",
        message=(
            f"Bonjour {username},\n\n"
            f"Nous vous informons que votre mot de passe a été modifié avec succès.\n\n"
            f"Vos nouveaux identifiants de connexion :\n"
            f"   • Email : {email}\n"
            f"   • Nouveau mot de passe : {new_pwd}\n\n"
            f"⚠️  IMPORTANT : Si vous n'êtes pas à l'origine de cette modification, veuillez contacter immédiatement l'administrateur de la plateforme.\n\n"
            f"Cordialement,\n"
            f"L'équipe Djanto wifi"
        ),
        recipient_list=[email],
    )


def send_password_reset_mail(username: str, email: str, reset_token: str):
    # Lien pointant vers ton front ou ton API de réinitialisation (ex: /reset-password?token=...)
    reset_link = f"{os.getenv('DJANTO_DOMAINE','https://www.djantowifi.com')}/password/reset/{reset_token}/"
    # reset_link = f"https://www.djantowifi.com/password/reset/{reset_token}/"

    send_async_email_task.delay(
        subject="Réinitialisation de votre mot de passe - Djanto wifi",
        message=(
            f"Bonjour {username},\n\n"
            f"Vous avez demandé la réinitialisation de votre mot de passe sur Djanto wifi.\n\n"
            f"Cliquez sur le lien ci-dessous pour définir un nouveau mot de passe :\n"
            f" {reset_link}\n\n"
            f"⚠️ Ce lien est valable pendant **2 heures** uniquement.\n"
            f"Si vous n'êtes pas à l'origine de cette demande, vous pouvez ignorer cet e-mail.\n\n"
            f"Cordialement,\n"
            f"L'équipe Djanto wifi"
        ),
        recipient_list=[email],
    )

def send_mail_migrated_account(username: str, email: str, reset_token: str, networks: list[str]):
    """
    Compte créé par la migration des réseaux GWN (import_gdms_networks --create-users).
    Aucun mot de passe n'existe : le lien de réinitialisation le fait définir et active le compte
    (set_new_password met is_active=True). Aucun mot de passe n'est envoyé par mail.
    """
    domaine = os.getenv('DJANTO_DOMAINE', 'https://www.djantowifi.com').rstrip('/')
    setup_link = f"{domaine}/password/reset/{reset_token}/"
    network_lines = "".join(f"   • {name}\n" for name in networks)

    send_async_email_task.delay(
        subject="Votre espace Djanto wifi est prêt - Définissez votre mot de passe",
        message=(
            f"Bonjour {username},\n\n"
            f"Un compte Djanto wifi a été créé pour vous avec l'adresse {email}, "
            f"et vous êtes propriétaire de :\n"
            f"{network_lines}\n"
            f"Pour activer votre compte, définissez votre mot de passe avec ce lien :\n"
            f" {setup_link}\n\n"
            f"⚠️ Ce lien est valable pendant 2 heures. Passé ce délai, utilisez "
            f"« Mot de passe oublié » sur la page de connexion avec cette adresse email.\n\n"
            f"Si vous ne gérez aucun de ces réseaux, ignorez ce message.\n\n"
            f"Cordialement,\n"
            f"L'équipe Djanto wifi"
        ),
        recipient_list=[email],
    )


def _format_gnf(amount) -> str:
    """1500000 -> '1 500 000 GNF' (accepte Decimal, int, float ou str)."""
    try:
        value = int(round(float(amount)))
    except (TypeError, ValueError):
        return f"{amount} GNF"
    return f"{value:,}".replace(",", " ") + " GNF"


def _mask_phone(phone: str) -> str:
    """Masque le numéro dans l'email : '622123456' -> '*****3456'."""
    phone = str(phone or "")
    if len(phone) <= 4:
        return phone
    return "*" * (len(phone) - 4) + phone[-4:]


def send_mail_withdrawal(withdrawal):
    """
    Informe l'utilisateur de l'état de son retrait, selon withdrawal.status :
    - pending    : demande enregistrée, encore annulable ;
    - processing : pris en charge par un admin, plus annulable ;
    - completed  : paiement effectué ;
    - failed     : retrait refusé (motif), montant restitué au portefeuille ;
    - cancelled  : retrait annulé par le demandeur, montant restitué.

    Seules des chaînes sont passées à Celery (pas d'objet modèle ni de Decimal).
    Appel conseillé APRÈS le commit de la transaction DB, par exemple :
        db_transaction.on_commit(lambda: send_mail_withdrawal(withdrawal))
    pour ne jamais annoncer un retrait annulé par un rollback.
    """
    from app.finances.models import WithdrawalStatus
    from app.users.models import User

    admis = User.objects.filter(user_type=[User.OWNERSYSTEME, User.ADMIN]).values_list('email')

    user = withdrawal.user
    email = getattr(user, "email", None)
    if not email:
        return

    # User n'a pas de champ username : get_username est une propriété "prénom nom".
    username = (getattr(user, "get_username", "") or "").strip() or email
    network_name = getattr(withdrawal.network, "name", "")
    details = (
        f"   • Référence : {withdrawal.reference}\n"
        f"   • Réseau : {network_name}\n"
        f"   • Montant débité du portefeuille : {_format_gnf(withdrawal.amount)}\n"
        f"   • Commission ({withdrawal.commission_rate} %) : {_format_gnf(withdrawal.commission_amount)}\n"
        f"   • Montant envoyé : {_format_gnf(withdrawal.net_amount)}\n"
        f"   • Bénéficiaire : {withdrawal.provider} {_mask_phone(withdrawal.phone_number)}\n"
    )

    if withdrawal.status == WithdrawalStatus.COMPLETED:
        subject = f"Retrait effectué - {withdrawal.reference} - Djanto wifi"
        intro = "Votre retrait a été payé avec succès."
        outro = "Le montant a été envoyé sur votre compte Mobile Money."
    elif withdrawal.status == WithdrawalStatus.CANCELLED:
        subject = f"Retrait annulé - {withdrawal.reference} - Djanto wifi"
        intro = "Votre demande de retrait a bien été annulée."
        outro = f"Le montant de {_format_gnf(withdrawal.amount)} a été restitué à votre portefeuille."
    elif withdrawal.status == WithdrawalStatus.FAILED:
        subject = f"Retrait refusé - {withdrawal.reference} - Djanto wifi"
        intro = "Votre retrait n'a pas pu être effectué."
        reason = f"Motif : {withdrawal.failure_reason}\n" if withdrawal.failure_reason else ""
        outro = (
            f"{reason}"
            f"Le montant de {_format_gnf(withdrawal.amount)} a été restitué à votre portefeuille. "
            f"Vous pouvez refaire une demande."
        )
    elif withdrawal.status == WithdrawalStatus.PROCESSING:
        subject = f"Retrait pris en charge - {withdrawal.reference} - Djanto wifi"
        intro = "Votre retrait a été pris en charge par notre équipe. Le paiement est en cours."
        outro = (
            "Il ne peut plus être annulé. "
            "Vous recevrez un email dès que le paiement sera confirmé."
        )
    else:  # PENDING
        subject = f"Demande de retrait enregistrée - {withdrawal.reference} - Djanto wifi"
        intro = "Votre demande de retrait a bien été enregistrée. Elle est en attente de traitement."
        outro = (
            "Vous pouvez encore l'annuler tant qu'elle n'a pas été prise en charge. "
            "Vous recevrez un email à chaque étape."
        )

    send_async_email_task.delay(
        subject=subject,
        message=(
            f"Bonjour {username},\n\n"
            f"{intro}\n\n"
            f"Détails du retrait :\n"
            f"{details}\n"
            f"{outro}\n\n"
            f"⚠️  Si vous n'êtes pas à l'origine de ce retrait, changez immédiatement votre mot de passe "
            f"et contactez l'administrateur de la plateforme.\n\n"
            f"Cordialement,\n"
            f"L'équipe Djanto wifi"
        ),
        recipient_list=[email],
    )

    send_async_email_task.delay(
        subject="Demande de retrait",
        message=f"Une nouvelle demande de retrait d'une somme de {_format_gnf(withdrawal.amount)}"
        f"emis par {username} pour le reseau {network_name} sur la plateforme veuillez vous connecter pour la prise en charge.",
        recipient_list = [*admis]
    )


def send_mail_registration(username: str, email: str, activation_token: str):
    """Mail d'inscription libre : l'utilisateur a choisi son mot de passe, il n'est jamais renvoyé."""
    domaine = os.getenv('DJANTO_DOMAINE', 'https://www.djantowifi.com').rstrip('/')
    activation_link = f"{domaine}/active/{activation_token}"

    send_async_email_task.delay(
        subject="Bienvenue sur Djanto wifi - Activez votre compte",
        message=(
            f"Bonjour {username},\n\n"
            f"Votre compte Djanto wifi a été créé avec l'adresse {email}.\n\n"
            f"Veuillez l'activer en cliquant sur le lien ci-dessous :\n"
            f" {activation_link}\n\n"
            f"⚠️ Ce lien est valable pendant 24 heures.\n\n"
            f"Si vous n'êtes pas à l'origine de cette inscription, ignorez ce message.\n\n"
            f"Cordialement,\n"
            f"L'équipe Djanto wifi"
        ),
        recipient_list=[email],
    )
