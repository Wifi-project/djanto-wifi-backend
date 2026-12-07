from decimal import Decimal, ROUND_HALF_UP

from django.db import migrations
from django.utils import timezone


def forwards(apps, schema_editor):
    Network = apps.get_model("gdms", "Network")
    WalletEntry = apps.get_model("finances", "WalletEntry")
    Transaction = apps.get_model("transactions", "Transaction")

    # 1. Solde d'ouverture : le grand livre démarre sur le solde actuel de chaque réseau.
    now = timezone.now()
    entries = [
        WalletEntry(
            network_id=network.pk,
            kind="opening",
            amount=network.wallet_balance,
            balance_after=network.wallet_balance,
            description="Solde d'ouverture du grand livre",
            created_at=now,
        )
        for network in Network.objects.all()
        if not WalletEntry.objects.filter(network_id=network.pk).exists()
    ]
    WalletEntry.objects.bulk_create(entries)

    # 2. Ventes passées : commission figée avec le taux actuel du réseau (seule valeur connue).
    sales = Transaction.objects.filter(
        type="voucher_purchase", status="completed", commission_amount__isnull=True, network__isnull=False
    ).select_related("network")
    for sale in sales.iterator():
        rate = sale.network.commission_rate
        commission = (sale.amount * rate / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        Transaction.objects.filter(pk=sale.pk).update(commission_rate=rate, commission_amount=commission)


class Migration(migrations.Migration):
    dependencies = [
        ("finances", "0002_withdrawal_reconciliation_alert_at_and_more"),
        ("transactions", "0007_transaction_commission_amount_and_more"),
        ("gdms", "0007_networkinvitation"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
