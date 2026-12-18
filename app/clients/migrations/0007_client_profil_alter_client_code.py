"""
Client.profil (stock de vouchers par profil) + Client.code unique.

Les tickets existants n'ont pas de profil : la colonne est d'abord ajoutée nullable,
remplie, puis rendue obligatoire comme dans le modèle.

Remplissage, dans l'ordre :
  1. le profil de la transaction d'achat (transaction.profil) ;
  2. le profil du même réseau qui porte le même nom (profil_name).
Si un ticket reste sans profil, la migration s'arrête avec la liste des cas :
mieux vaut corriger à la main que rattacher un ticket au mauvais forfait.
Elle vérifie aussi l'absence de doublons de `code` avant d'ajouter la contrainte unique.
"""
import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Count, F, Q


def fill_profil(apps, schema_editor):
    Client = apps.get_model("clients", "Client")
    Profil = apps.get_model("gdms", "Profil")

    # Tickets créés avant la colonne `code` (migration 0006) : leur code est dans code_password.
    (Client.objects.filter(Q(code__isnull=True) | Q(code=""))
        .exclude(code_password__isnull=True).exclude(code_password="")
        .update(code=F("code_password")))
    # Rien à récupérer : NULL plutôt que "" (plusieurs NULL sont permis par la contrainte unique).
    Client.objects.filter(code="").update(code=None)

    duplicates = list(
        Client.objects.exclude(code__isnull=True)
        .values("code").annotate(n=Count("id")).filter(n__gt=1)
        .values_list("code", flat=True)[:20]
    )
    if duplicates:
        raise RuntimeError(f"Codes de vouchers en double, à corriger avant migration : {duplicates}")

    for client in Client.objects.filter(profil__isnull=True).select_related("transaction").iterator():
        profil_id = client.transaction.profil_id if client.transaction_id and client.transaction else None
        if profil_id is None:
            profil_id = (
                Profil.objects.filter(network_id=client.network_id, name=client.profil_name)
                .values_list("pk", flat=True).first()
            )
        if profil_id is not None:
            Client.objects.filter(pk=client.pk).update(profil_id=profil_id)

    orphans = Client.objects.filter(profil__isnull=True)
    if orphans.exists():
        sample = list(orphans.values_list("pk", "network_id", "profil_name")[:20])
        raise RuntimeError(
            f"{orphans.count()} ticket(s) sans profil correspondant (id, réseau, profil_name) : {sample}. "
            "Créez le profil manquant ou supprimez ces tickets, puis relancez migrate."
        )

    # PostgreSQL : les UPDATE ci-dessus laissent des contrôles de clé étrangère différés en attente,
    # et l'ALTER TABLE suivant (dans la même transaction) serait refusé
    # (« cannot ALTER TABLE ... because it has pending trigger events »). On les exécute maintenant.
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):

    dependencies = [
        ("clients", "0006_client_code_alter_client_code_password_and_more"),
        ("gdms", "0007_networkinvitation"),
        ("transactions", "0008_transaction_fees_transaction_payeridentifier"),
    ]

    operations = [
        migrations.AddField(
            model_name="client",
            name="profil",
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, to="gdms.profil"
            ),
        ),
        migrations.RunPython(fill_profil, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="client",
            name="profil",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="gdms.profil"),
        ),
        migrations.AlterField(
            model_name="client",
            name="code",
            field=models.CharField(max_length=50, null=True, unique=True),
        ),
    ]
