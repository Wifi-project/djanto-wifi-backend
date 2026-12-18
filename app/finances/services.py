import logging
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.db import IntegrityError, transaction as db_transaction
from django.db.models import F
from django.utils import timezone
from ninja.errors import HttpError

from app.api_extern.adapterPayement import adapeter_payement
from app.finances.models import GainSysteme, Withdrawal, WithdrawalPasswordAttempt, WithdrawalStatus
from app.finances.utils import calcul_deduction
from app.gdms.models import Network
from app.transactions.models import Transaction, TransactionStatus, TransactionType,PaymentMethod
from app.users.models import User
from app.utils.pagination import paginate_queryset

logger = logging.getLogger(__name__)

MIN_WITHDRAWAL_AMOUNT = Decimal(str(getattr(settings, "WITHDRAWAL_MIN_AMOUNT", 10000)))
MAX_PASSWORD_ATTEMPTS = 3
PASSWORD_LOCK_MINUTES = 30
ADMIN_TYPES = (User.ADMIN, User.OWNERSYSTEME)


def _to_amount(value) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HttpError(400, "Montant invalide.")
    if amount <= 0 or amount != amount.to_integral_value():
        raise HttpError(400, "Le montant doit être un nombre entier positif de GNF.")
    return amount


def _verify_password(user: User, password: str) -> None:
    """Bloque les retraits pendant PASSWORD_LOCK_MINUTES après MAX_PASSWORD_ATTEMPTS échecs."""
    since = timezone.now() - timedelta(minutes=PASSWORD_LOCK_MINUTES)
    failures = WithdrawalPasswordAttempt.objects.filter(user=user, created_at__gte=since).count()
    locked = f"Trop de tentatives de mot de passe. Retraits bloqués pendant {PASSWORD_LOCK_MINUTES} minutes."
    if failures >= MAX_PASSWORD_ATTEMPTS:
        raise HttpError(429, locked)

    if not check_password(password or "", user.password):
        WithdrawalPasswordAttempt.objects.create(user=user)
        remaining = MAX_PASSWORD_ATTEMPTS - failures - 1
        if remaining <= 0:
            raise HttpError(429, locked)
        raise HttpError(403, f"Mot de passe incorrect. Il vous reste {remaining} tentative(s).")

    WithdrawalPasswordAttempt.objects.filter(user=user).delete()



def request_withdrawal(network: Network, user: User, data: dict) -> Withdrawal:
    """
    Débite le portefeuille, prélève la commission et crée le retrait en PENDING.
    Le paiement est fait ensuite par un admin (take_withdrawal puis approve_withdrawal).
    """
    if Withdrawal.objects.filter(
        network=network, status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.PROCESSING]
    ).exists():
        raise HttpError(
            status_code=409,
            message="Vous ne pouvez pas avoir plus de un retrait en attente veuillez patienter que ce retrait soit traiter."
        )
    
    _verify_password(user, data.get("password"))
    amount = _to_amount(data.get("amount"))

    if amount < MIN_WITHDRAWAL_AMOUNT:
        raise HttpError(400, f"Le montant minimum pour un retrait est de {MIN_WITHDRAWAL_AMOUNT:.0f} GNF.")

    phone_number = (user.phone_number or "").strip()
    if not phone_number:
        raise HttpError(400, "Aucun numéro de téléphone bénéficiaire.")
    provider = data.get("provider")
    if not provider:
        raise HttpError(400, "Aucun moyen de paiement selectionné.")
    
    payement_method = PaymentMethod.objects.filter(code=provider,is_active=True).first()
    if payement_method is None:
        raise HttpError(400, "Ce moyen de paiement n'est pas disponible.")

    # ---- 1. Débit + création du retrait (transaction DB courte) ----
    with db_transaction.atomic():
        locked = Network.objects.select_for_update().get(slug=network.slug)
        if locked.admin_blocked:
            raise HttpError(403, "Ce réseau est bloqué par l'administration : retrait impossible.")

        debited = Network.objects.filter(slug=locked.slug, wallet_balance__gte=amount).update(
            wallet_balance=F("wallet_balance") - amount
        )
        if not debited:
            raise HttpError(400, f"Solde insuffisant. Solde disponible : {locked.wallet_balance:.0f} GNF.")

        net_amount, commission = calcul_deduction(amount, locked.commission_rate)
        transaction = Transaction.objects.create(
            user=user,
            phone_number=phone_number,
            amount=net_amount,
            network=locked,
            network_name=locked.name,
            payment_method=payement_method.code,
            type=TransactionType.WITHDRAWAL_OWNER,
            status=TransactionStatus.PENDING,   
            commission_amount = commission,
            commission_rate = locked.commission_rate
        )
        withdrawal = Withdrawal.objects.create(
            network=locked,
            user=user,
            transaction=transaction,
            amount=amount,
            commission_rate=locked.commission_rate,
            commission_amount=commission,
            net_amount=net_amount,
            phone_number=phone_number,
            provider=payement_method.code,
            # Contrainte unique (user, idempotency_key) : une clé vide ferait échouer
            # le 2e retrait du même utilisateur. Clé unique générée côté serveur.
            idempotency_key=uuid.uuid4().hex,
        )
        # Email « demande enregistrée » seulement si la transaction DB est validée.
        db_transaction.on_commit(lambda: _notify(withdrawal))

        return withdrawal



def _get_withdrawal(withdrawal_slug: str, network: Network | None = None) -> Withdrawal:
    qs = Withdrawal.objects.select_related("network", "user", "transaction", "approve_by")
    if network is not None:
        qs = qs.filter(network=network)
    withdrawal = qs.filter(slug=withdrawal_slug).first()
    if not withdrawal:
        raise HttpError(404, "Retrait introuvable.")
    return withdrawal


def _ensure_admin(user: User) -> None:
    if user.user_type not in ADMIN_TYPES:
        raise HttpError(403, "Seule l'administration peut traiter un retrait.")


def _wrong_status(withdrawal: Withdrawal, action: str) -> HttpError:
    """409 avec le statut actuel (relu en base : l'objet en mémoire peut être périmé)."""
    withdrawal.refresh_from_db(fields=["status"])
    label = WithdrawalStatus(withdrawal.status).label
    return HttpError(409, f"Impossible de {action} ce retrait : il est au statut « {label} ».")


def _notify(withdrawal: Withdrawal) -> None:
    """Email au demandeur après le commit. Un échec d'envoi ne doit jamais annuler l'opération."""
    from app.commone.email import send_mail_withdrawal

    try:
        withdrawal.refresh_from_db()
        send_mail_withdrawal(withdrawal)
    except Exception:
        logger.exception("Email du retrait %s non envoyé", withdrawal.reference)


def _close_with_refund(
    withdrawal: Withdrawal,
    from_statuses: list[str],
    status: str,
    transaction_status: str,
    reason: str,
    closed_by: User | None = None,
) -> bool:
    """from_statuses -> status (FAILED ou CANCELLED) et restitution du montant au wallet. False si refusé."""
    fields = {"status": status, "failure_reason": reason[:500], "completed_at": timezone.now()}
    if closed_by is not None:
        fields["approve_by"] = closed_by

    with db_transaction.atomic():
        changed = Withdrawal.objects.filter(pk=withdrawal.pk, status__in=from_statuses).update(**fields)
        if not changed:
            return False
        Network.objects.filter(slug=withdrawal.network.slug).update(wallet_balance=F("wallet_balance") + withdrawal.amount)
        if withdrawal.transaction:
            Transaction.objects.filter(slug=withdrawal.transaction.slug).update(status=transaction_status)
    return True


def get_withdrawal_detail(withdrawal_slug: str, user: User, network: Network | None = None) -> Withdrawal:
    """
    Détail d'un retrait.
    - ADMIN / OWNERSYSTEME : tous les retraits (du réseau si `network` est donné).
    - Autres utilisateurs : uniquement leurs propres retraits (même règle que la liste).
    """
    withdrawal = _get_withdrawal(withdrawal_slug, network)
    if user.user_type not in ADMIN_TYPES and withdrawal.user.slug != user.slug:
        raise HttpError(404, "Retrait introuvable.") 
    return withdrawal


def take_withdrawal(withdrawal_slug: str, admin: User, network: Network | None = None) -> Withdrawal:
    """
    Un admin prend en charge un retrait : PENDING -> PROCESSING.
    `approve_by` enregistre qui le traite. À partir de là, le demandeur ne peut plus l'annuler.
    """
    _ensure_admin(admin)
    withdrawal = _get_withdrawal(withdrawal_slug, network)

    if withdrawal.status in [WithdrawalStatus.FAILED,WithdrawalStatus.CANCELLED, WithdrawalStatus.COMPLETED]:
        raise HttpError(404, "Cette demande de retrait ne peux pas etre prise en charge.") 

    with db_transaction.atomic():
        changed = Withdrawal.objects.filter(pk=withdrawal.pk, status=WithdrawalStatus.PENDING).update(
            status=WithdrawalStatus.PROCESSING,
            approve_by=admin,
        )
        if not changed:
            raise _wrong_status(withdrawal, "prendre en charge")
        if withdrawal.transaction:
            Transaction.objects.filter(slug=withdrawal.transaction.slug).update(status=TransactionStatus.PROCESSING)

    logger.info("Retrait %s pris en charge par %s", withdrawal.reference, admin.pk)
    _notify(withdrawal)
    return withdrawal


def approve_withdrawal(withdrawal_slug: str, admin: User, network: Network | None = None) -> Withdrawal:
    """
    Accepte un retrait pris en charge : l'admin confirme que le montant net a été envoyé.
    PROCESSING -> COMPLETED, transaction COMPLETED, commission enregistrée dans GainSysteme.
    Le wallet a déjà été débité à la demande : rien à débiter ici.
    Un retrait encore PENDING doit d'abord être pris en charge (take_withdrawal).
    """
    _ensure_admin(admin)
    withdrawal = _get_withdrawal(withdrawal_slug, network)

    with db_transaction.atomic():
        changed = Withdrawal.objects.filter(pk=withdrawal.pk, status=WithdrawalStatus.PROCESSING).update(
            status=WithdrawalStatus.COMPLETED,
            completed_at=timezone.now(),
            approve_by=admin,
            failure_reason=None,
        )
        if not changed:
            raise _wrong_status(withdrawal, "accepter")

        if withdrawal.transaction:
            Transaction.objects.filter(slug=withdrawal.transaction.slug).update(status=TransactionStatus.COMPLETED)

        GainSysteme.objects.get_or_create(
            withdrawal=withdrawal,
            defaults={"network_id": withdrawal.network_id, "amount": withdrawal.commission_amount},
        )

    logger.info("Retrait %s accepté par %s", withdrawal.reference, admin.pk)
    _notify(withdrawal)
    return withdrawal


def reject_withdrawal(withdrawal_slug: str, admin: User, reason: str, network: Network | None = None) -> Withdrawal:
    """
    Refuse un retrait (PENDING ou PROCESSING) avec un motif obligatoire, envoyé au demandeur par email.
    -> FAILED, montant restitué au wallet du réseau, transaction FAILED.
    """
    _ensure_admin(admin)
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise HttpError(400, "Le motif du refus est obligatoire (5 caractères minimum).")

    withdrawal = _get_withdrawal(withdrawal_slug, network)
    if not _close_with_refund(
        withdrawal,
        from_statuses=[WithdrawalStatus.PENDING, WithdrawalStatus.PROCESSING],
        status=WithdrawalStatus.FAILED,
        transaction_status=TransactionStatus.FAILED,
        reason=f"Refusé : {reason}",
        closed_by=admin,
    ):
        raise _wrong_status(withdrawal, "refuser")

    logger.info("Retrait %s refusé par %s : %s", withdrawal.reference, admin.pk, reason)
    _notify(withdrawal)
    return withdrawal


def cancel_withdrawal(withdrawal_slug: str, user: User, network: Network | None = None) -> Withdrawal:
    """
    Le demandeur annule son propre retrait, UNIQUEMENT tant qu'il est PENDING.
    PENDING -> CANCELLED, montant restitué au wallet du réseau, transaction CANCELLED.
    Une fois pris en charge (PROCESSING), seul un admin peut le refuser.
    """
    withdrawal = _get_withdrawal(withdrawal_slug, network)

    if withdrawal.status in [WithdrawalStatus.PROCESSING, WithdrawalStatus.COMPLETED, WithdrawalStatus.CANCELLED]:
        raise HttpError(
            status_code=404,
            message="Annulation impossible."
        )
    
    if withdrawal.user.slug != user.slug:
        raise HttpError(404, "Retrait introuvable.")

    if not _close_with_refund(
        withdrawal,
        from_statuses=[WithdrawalStatus.PENDING],
        status=WithdrawalStatus.CANCELLED,
        transaction_status=TransactionStatus.CANCELLED,
        reason="Annulé par le demandeur.",
    ):
        raise _wrong_status(withdrawal, "annuler")

    logger.info("Retrait %s annulé par son demandeur %s", withdrawal.reference, user.pk)
    _notify(withdrawal)
    return withdrawal


def list_network_withdrawals(network: Network,user:User, status: str | None, page_num: int, page_size: int):
    qs = Withdrawal.objects.filter(network=network).select_related("network", "user", "approve_by").order_by('created_at')
    if user.user_type == User.OWNERMICROTIK:
        qs = qs.filter(user=user)

    if user.user_type in [User.ADMIN, User.OWNERSYSTEME]:
        qs = qs.all()
    
    if status:
        qs = qs.filter(status=status)
    return paginate_queryset(qs, page_num, page_size)


def list_all_withdrawals(status: str | None, network_slug: str | None, page_num: int, page_size: int):
    """Tous les retraits (administration), les plus anciens d'abord : file de traitement."""
    qs = Withdrawal.objects.select_related("network", "user", "approve_by").order_by("created_at")
    if status:
        qs = qs.filter(status=status)
    if network_slug:
        qs = qs.filter(network__slug=network_slug)
    return paginate_queryset(qs, page_num, page_size)
