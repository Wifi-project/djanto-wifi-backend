from django.db import models
from app.commone.models import Base
from app.gdms.models import Network,Profil
from app.transactions.models import Transaction
class Status(models.TextChoices):
    DISABLE = "disable", "Desactiver"
    ACTIVE = "active", "Activer le compte"


class Client(Base):
    SYSTEME = "systeme"
    OWNER = "owner"

    BUY = "buy"
    CREATE = "create"
    VALIDE = "valide"
    DISABLE = "disable"

    generate_choice = (
        (SYSTEME,"generer par le systeme",),
        (OWNER, "generer par le owner",),
    )

    status_choice = (
        (BUY, 'Ticket Acheter',),
        (CREATE, 'Ticket Nouvellement cree',),
        (VALIDE, 'Ticket valide'),
        (DISABLE, 'Ticket desactiver (groupe supprime)'),
    )

    phone_number = models.CharField(max_length=10, null=True,blank=True)
    # code_username = models.CharField(max_length=50, null=True,blank=True)
    # code_password = models.CharField(max_length=50, null=True,blank=True)
    code = models.CharField(unique=True, max_length=50, null=True,blank=False)
    group_name = models.CharField(max_length=250, null=True,blank=True)
    groupid = models.IntegerField(null=True,blank=True)
    limit_uptime = models.CharField(max_length=50)
    profil_name = models.CharField(max_length=50)
    profil = models.ForeignKey(Profil,on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    network = models.ForeignKey(
        Network, 
        on_delete=models.CASCADE, 
        related_name='clients', 
        related_query_name='clients'
        )
    transaction = models.ForeignKey(
        Transaction,
        on_delete=models.CASCADE, 
        related_name="client_transactions",
        null=True
        )
    shared_users = models.IntegerField(default=1)
    generate = models.CharField(max_length=20, choices=generate_choice, default=SYSTEME)
    sms_send= models.BooleanField(default=False)
    # buy = models.BooleanField(default=False)
    status = models.CharField(choices=status_choice, default=CREATE)

    def __str__(self):
        return self.code or str(self.pk)


class GroupClient(Base):
    name = models.CharField(max_length=250)
    clients = models.ManyToManyField(Client, related_name='group_client')
    number_voucher = models.IntegerField(default=0)
    # Suppression logique : un groupe supprimé passe en DISABLE, ses lignes restent en base.
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE,
        # Valeur par défaut aussi côté PostgreSQL : un worker avec un code en retard ne peut pas insérer NULL.
        db_default=Status.ACTIVE,
    )
    network = models.ForeignKey(
        Network, 
        on_delete=models.CASCADE, 
        related_name='groups_vouchers', 
        )



