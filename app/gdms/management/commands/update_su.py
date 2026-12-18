from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from app.gdms.models import Network


class Command(BaseCommand):
    help = "Met à jour l'abonnement de tous les réseaux : début aujourd'hui, expiration dans 51 jours."

    def handle(self, *args, **opts):
        today = timezone.now().date()

        self.stdout.write("Mise à jour des abonnements des réseaux...")
        count = Network.objects.all().update(
            subscription_at=today,
            subscription_expire_at=today + timedelta(days=51),
        )
        self.stdout.write(self.style.SUCCESS(f"{count} réseau(x) mis à jour avec succès."))
