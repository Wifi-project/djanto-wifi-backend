import logging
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
from app.transactions.models import Transaction, TransactionStatus, TransactionType
from app.users.models import User
from app.utils.pagination import paginate_queryset

logger = logging.getLogger(__name__)

MIN_WITHDRAWAL_AMOUNT = Decimal(str(getattr(settings, "WITHDRAWAL_MIN_AMOUNT", 10000)))
MAX_PASSWORD_ATTEMPTS = 3
PASSWORD_LOCK_MINUTES = 15
IDEMPOTENCY_KEY_MAX_LENGTH = 100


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


def _find_replay(user: User, key: str, network: Network, amount: Decimal) -> Withdrawal | None:
    existing = Withdrawal.objects.filter(user=user, idempotency_key=key).first()
    if existing and (existing.network != network or existing.amount != amount):
        raise HttpError(409, "Cette clé d'idempotence a déjà été utilisée pour une autre demande de retrait.")
    return existing


def _extract_payout_id(response) -> str | None:
    if not isinstance(response, dict):
        return None
    payout_id = response.get("payoutId") or response.get("id") or response.get("transactionId")
    if not payout_id:
        items = response.get("items") or []
        if items and isinstance(items[0], dict):
            payout_id = items[0].get("payoutId") or items[0].get("id")
    return str(payout_id) if payout_id else None


def _fail_and_refund(withdrawal: Withdrawal, reason: str) -> bool:
    """PROCESSING -> FAILED et restitution du montant. Ne fait rien si déjà clôturé."""
    with db_transaction.atomic():
        changed = Withdrawal.objects.filter(slug=withdrawal.slug, status=WithdrawalStatus.PROCESSING).update(
            status=WithdrawalStatus.FAILED, failure_reason=reason[:500],
        )
        if not changed:
            return False
        Network.objects.filter(slug=withdrawal.network.slug).update(wallet_balance=F("wallet_balance") + withdrawal.amount)
        Transaction.objects.filter(slug=withdrawal.transaction.slug).update(status=TransactionStatus.FAILED)
    return True


def request_withdrawal(network: Network, user: User, data: dict, idempotency_key: str | None) -> tuple[Withdrawal, bool]:
    """
    Débite le portefeuille, prélève la commission et envoie le montant net au gérant.
    Retourne (retrait, created) ; created=False si la requête est un rejeu.
    """
    key = (idempotency_key or "").strip()
    if not key:
        raise HttpError(400, "L'en-tête Idempotency-Key est obligatoire pour initier un retrait.")
    if len(key) > IDEMPOTENCY_KEY_MAX_LENGTH:
        raise HttpError(400, f"L'en-tête Idempotency-Key ne doit pas dépasser {IDEMPOTENCY_KEY_MAX_LENGTH} caractères.")

    _verify_password(user, data.get("password"))
    amount = _to_amount(data.get("amount"))

    replay = _find_replay(user, key, network, amount)
    if replay:
        return replay, False

    if amount < MIN_WITHDRAWAL_AMOUNT:
        raise HttpError(400, f"Le montant minimum pour un retrait est de {MIN_WITHDRAWAL_AMOUNT:.0f} GNF.")

    phone_number = (user.phone_number or "").strip()
    if not phone_number:
        raise HttpError(400, "Aucun numéro de téléphone bénéficiaire.")
    provider = data.get("provider")
    provider = getattr(provider, "value", provider)

    # ---- 1. Débit + création du retrait (transaction DB courte) ----
    try:
        with db_transaction.atomic():
            locked = Network.objects.select_for_update().get(pk=network.pk)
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
                payment_method=provider,
                type=TransactionType.WITHDRAWAL_OWNER,
                status=TransactionStatus.PROCESSING,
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
                provider=provider,
                idempotency_key=key,
            )
    except IntegrityError:
        # Deux requêtes simultanées avec la même clé : la seconde est annulée (débit compris).
        replay = _find_replay(user, key, network, amount)
        if replay:
            return replay, False
        raise

    # ---- 2. Paiement chez le fournisseur (hors transaction DB) ----
    try:
        response = async_to_sync(adapeter_payement.payOut)(
            message=f"Retrait DjantoWifi {withdrawal.reference}",
            amount=int(net_amount),
            beneficiary_name=user.get_username,
            number=phone_number,
            provider=provider,
        )
    except Exception as exc:
        logger.exception("Échec de l'appel payout pour le retrait %s", withdrawal.reference)
        response, error = None, str(exc)
    else:
        error = None

    payout_id = _extract_payout_id(response)
    if payout_id:
        # Le webhook payout retrouve la transaction par cet identifiant.
        Withdrawal.objects.filter(pk=withdrawal.pk).update(payout_id=payout_id)
        Transaction.objects.filter(pk=transaction.pk).update(transaction_id=payout_id)
    else:
        _fail_and_refund(withdrawal, f"Paiement refusé par le fournisseur{f' ({error[:200]})' if error else ''}.")

    withdrawal.refresh_from_db()
    return withdrawal, True


def list_network_withdrawals(network: Network, status: str | None, page_num: int, page_size: int):
    qs = Withdrawal.objects.filter(network=network).select_related("network", "user")
    if status:
        qs = qs.filter(status=status)
    return paginate_queryset(qs, page_num, page_size)


# --------------------------------------------------------------------------- #
#  Webhook payout (appelé DANS le bloc atomic du webhook : uniquement du DB)
# --------------------------------------------------------------------------- #

def complete_withdrawal_from_webhook(transaction: Transaction) -> bool:
    withdrawal = Withdrawal.objects.filter(transaction=transaction).first()
    if not withdrawal:
        logger.error("Webhook payout sans retrait associé (transaction %s)", transaction.pk)
        return False

    changed = Withdrawal.objects.filter(pk=withdrawal.pk, status=WithdrawalStatus.PROCESSING).update(
        status=WithdrawalStatus.COMPLETED, completed_at=timezone.now(), failure_reason=None,
    )
    if changed and withdrawal.commission_amount > 0:
        GainSysteme.objects.get_or_create(
            withdrawal=withdrawal,
            defaults={"network_id": withdrawal.network_id, "amount": withdrawal.commission_amount},
        )
    return bool(changed)


def fail_withdrawal_from_webhook(transaction: Transaction) -> bool:
    withdrawal = Withdrawal.objects.filter(transaction=transaction).first()
    if not withdrawal:
        logger.error("Webhook payout sans retrait associé (transaction %s)", transaction.pk)
        return False
    return _fail_and_refund(withdrawal, "Paiement refusé par le fournisseur.")
