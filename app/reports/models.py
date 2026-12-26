from django.db import models

from app.commone.models import Base
from app.gdms.models import Network
from app.users.models import User


class ReportStatus(models.TextChoices):
    PENDING = "pending", "En cours"
    DONE = "done", "Terminé"
    FAILED = "failed", "Échoué"


class Report(Base):
    """Rapport d'un réseau sur une période. Les chiffres sont remplis par la task Celery."""

    network = models.ForeignKey(Network, related_name="reports", on_delete=models.CASCADE)
    created_by = models.ForeignKey(User, related_name="reports", on_delete=models.SET_NULL, null=True, blank=True)
    date_from = models.DateField()
    date_to = models.DateField()
    status = models.CharField(max_length=20, choices=ReportStatus.choices, default=ReportStatus.PENDING)
    error = models.CharField(max_length=500, null=True, blank=True)

    # Tickets générés sur GDMS pendant la période (lus sur GDMS)
    tickets_generated = models.IntegerField(default=0)
    tickets_sold = models.IntegerField(default=0, help_text="Tickets déjà utilisés sur GDMS")
    tickets_remaining = models.IntegerField(default=0, help_text="Tickets encore disponibles sur GDMS")
    tickets_expired = models.IntegerField(default=0)
    sold_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    remaining_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    expected_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Vendus + restants")

    # Ventes par le portail (paiements mobile money réussis)
    portal_sold = models.IntegerField(default=0)
    portal_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # Retraits payés au gérant
    withdrawals_count = models.IntegerField(default=0)
    withdrawals_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # Détail par forfait : [{"profil", "price", "generated", "sold", "sold_amount", "remaining", ...}]
    details = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-pk"]

    def __str__(self):
        return f"Rapport {self.network} du {self.date_from} au {self.date_to}"
