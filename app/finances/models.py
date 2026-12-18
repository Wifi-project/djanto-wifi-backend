import secrets

from django.db import models
from django.utils import timezone

from app.commone.models import Base
from app.gdms.models import Network
from app.transactions.models import Transaction
from app.users.models import User


class WithdrawalStatus(models.TextChoices):
    PENDING = "pending", "En attente"                       
    PROCESSING = "processing", "Pris en charge"             
    COMPLETED = "completed", "Payé"
    FAILED = "failed", "Échoué (montant restitué)"
    CANCELLED = "cancelled", "Annulé par le demandeur (montant restitué)"


def generate_reference():
    return f"R-{timezone.now():%d%m%y}-{secrets.token_hex(4).upper()}"


class Withdrawal(Base):
    """
    Retrait d'un gérant : `amount` est débité du portefeuille, la commission de la
    plateforme est prélevée dessus et `net_amount` est envoyé au gérant.
    """

    reference = models.CharField(max_length=50, unique=True, editable=False, default=generate_reference)
    network = models.ForeignKey(Network, related_name="withdrawals", on_delete=models.PROTECT)
    user = models.ForeignKey(User, related_name="withdrawals", on_delete=models.PROTECT)
    transaction = models.OneToOneField(
        Transaction, related_name="withdrawal", on_delete=models.PROTECT, null=True, blank=True
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Montant débité du portefeuille")
    commission_rate = models.DecimalField(max_digits=5, decimal_places=2, help_text="Taux appliqué (figé)")
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Montant envoyé au gérant")
    phone_number = models.CharField(max_length=20)
    provider = models.CharField(max_length=50)
    status = models.CharField(max_length=20, choices=WithdrawalStatus, default=WithdrawalStatus.PENDING)
    idempotency_key = models.CharField(max_length=100)
    payout_id = models.CharField(max_length=250, null=True, blank=True, unique=True)
    failure_reason = models.CharField(max_length=500, null=True, blank=True)
    requested_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)
    # Admin qui a accepté ou refusé le retrait. Vide tant que le retrait est en attente
    # (obligatoire, il ferait échouer la création du retrait dans request_withdrawal).
    approve_by = models.ForeignKey(
        User, related_name="approved_withdrawals", on_delete=models.PROTECT, null=True, blank=True
    )

    class Meta:
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "idempotency_key"], name="uniq_withdrawal_user_idempotency_key"),
        ]

    def __str__(self):
        return self.reference


class WithdrawalPasswordAttempt(models.Model):
    """Échec de mot de passe lors d'une demande de retrait (limitation des essais)."""

    user = models.ForeignKey(User, related_name="withdrawal_password_attempts", on_delete=models.CASCADE)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)


class GainSysteme(Base):
    """Commission encaissée par la plateforme sur un retrait payé."""

    network = models.ForeignKey(Network, related_name="system_gains", on_delete=models.PROTECT)
    withdrawal = models.OneToOneField(Withdrawal, related_name="gain", on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    earned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-earned_at"]
