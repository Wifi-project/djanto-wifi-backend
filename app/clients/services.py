from __future__ import annotations
from datetime import datetime
import string,secrets
import contextlib
import time
from django.db import connection
from django.utils import timezone
from ninja.errors import HttpError
from http import HTTPStatus
from app.clients.models import  Client,Status
from typing import TYPE_CHECKING
from app.users.models import User
from django.db import transaction,IntegrityError
from django.db.models import F
from app.api_extern.adapterPayement import adapeter_payement
from django.db import transaction as db_transaction
from app.gdms.api_gdms import gdms_service
from app.clients.models import GroupClient
from app.gdms.models import Network
from app.gdms.models import Profil
from asgiref.sync import async_to_sync,sync_to_async
from app.transactions.models import Transaction,TransactionType,PaymentMethod,TransactionStatus
import secrets
from app.api_extern.nimba_sms import send_sms
from app.commone.email import sender_email


SYSTEM_VOUCHER_BATCH_SIZE = 200
ALPHABET = "".join(c for c in string.ascii_uppercase if c not in "OIL")  
LONGUEUR = 8

VOUCHER_LOCK_NAMESPACE = 1001
VOUCHER_LOCK_TIMEOUT_SECONDS = 60   
VOUCHER_LOCK_POLL_SECONDS = 0.2     


class VoucherGenerationError(Exception):
    """La génération d'un lot de vouchers sur GDMS a échoué."""



async def deposit_voucher(network_slug: str, data: dict):
    payementMethod = data.get('paymentMethod', "")
    profil_slug = data.get("profil_slug", "")
    phone_number = data.get('phone_number', "")

    network = await (Network.objects.filter(
        slug=network_slug,
        status= Status.ACTIVE,
        admin_blocked=False)
        .afirst()
    )

    if not network:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Erreur ce reseau nest pas disponible."
        )
    
    if not payementMethod or not profil_slug or not phone_number:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Erreur le veuillez vous rassurer que tous les champs sont renseigner."
        )

    payemant_method = await PaymentMethod.objects.filter(code=payementMethod, is_active=True).afirst()
    profile = await Profil.objects.filter(slug = profil_slug,network=network).afirst()

    if not payemant_method or not profile:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"Erreur le moyen de payement selectionne ou profil n'est pas disponible. "
        )

    transaction_init = await Transaction.objects.acreate(
        phone_number = phone_number,
        amount = profile.price,
        network = network,
        network_description = network.description,
        network_name = network.name,
        profil= profile,
        payment_method = payemant_method.code,
        type = TransactionType.VOUCHER_PURCHASE
    )

    response = await adapeter_payement.payeIn(
        amount=profile.price,
        method=payemant_method.code,
        number=phone_number,
        reference="",
        description=f"achat de voucher par om sur le {network.name}"
    )

    if response and response.get("transactionId"):
        transaction_init.transaction_id = response.get("transactionId")
        await transaction_init.asave(update_fields=['transaction_id'])
    
        return {
            'status':'success',
            'message':'payement initier avec success.'
        }

    return {
        'status':'failled',
        'message':"Erreur d'initialisation de paiement."
    }


def _gen_new_codes(n):
    """Retourne n codes absents de la base."""
    codes = set()
    while len(codes) < n:
        candidats = {"".join(secrets.choice(ALPHABET) for _ in range(LONGUEUR))
                        for _ in range(n - len(codes))
                    }

        existants = set(Client.objects.filter(code__in=candidats).values_list("code", flat=True))
        codes |= candidats - existants
    return list(codes)


def creer_tickets(voucher_numbers:int,profile_name:str,profil:Profil,amount,network:Network,generate:str):
    """Crée n tickets uniques en base et retourne leurs codes."""
    for _ in range(3):
        codes = _gen_new_codes(voucher_numbers)
        try:
            with transaction.atomic():
                Client.objects.bulk_create(
                    [Client(
                        code=c,
                        profil_name=profile_name,
                        profil = profil,
                        amount=amount,
                        network=network,
                        generate=generate,
                        ) for c in codes],
                    # batch_size=500,
                )
            return codes
        except IntegrityError:
            continue
    raise RuntimeError("Création des tickets impossible")



def credit_network_wallet(network_id: int, amount, transaction: Transaction | None = None) -> None:
    """Crédite le portefeuille du réseau (UPDATE atomique wallet_balance = wallet_balance + amount)."""
    Network.objects.filter(pk=network_id).update(wallet_balance=F("wallet_balance") + amount)


def freeze_sale_commission(transaction: Transaction) -> None:
    """Fige sur la vente le taux de commission du réseau et la commission de la plateforme."""
    from app.finances.utils import calcul_deduction

    rate = Network.objects.filter(slug=transaction.network.slug).values_list("commission_rate", flat=True).first()
    if rate is None:
        return
    _, commission = calcul_deduction(transaction.amount, rate)
    transaction.commission_rate = rate
    transaction.commission_amount = commission
    transaction.save(update_fields=["commission_rate", "commission_amount"])



@contextlib.contextmanager
def _network_generation_lock(network_id: int):
    """Advisory lock Postgres de session sur le réseau, pris HORS transaction : aucune ligne n'est bloquée."""
    deadline = time.monotonic() + VOUCHER_LOCK_TIMEOUT_SECONDS
    with connection.cursor() as cursor:
        while True:
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [VOUCHER_LOCK_NAMESPACE, network_id])
            if cursor.fetchone()[0]:
                break
            if time.monotonic() > deadline:
                raise VoucherGenerationError("Génération déjà en cours pour ce réseau, réessayez.")
            time.sleep(VOUCHER_LOCK_POLL_SECONDS)

    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [VOUCHER_LOCK_NAMESPACE, network_id])


def _free_system_vouchers(network: Network,profil:Profil):
    """
    Les tickets système disponibles à la vente pour un réseau.
    Utilisé par reserve_voucher ET par la vérification sous verrou : une seule définition
    de "ticket libre", pour que les deux soient toujours d'accord.
    """
    return Client.objects.filter(
        network=network, 
        status=Client.VALIDE, 
        generate=Client.SYSTEME,
        profil = profil
        )


def reserve_voucher(transaction: Transaction,profil:Profil) -> Client | None:
    """
    Attribue un voucher libre du réseau à la transaction.
    Idempotent : si un voucher est déjà lié à cette transaction, il est renvoyé.
    Uniquement des requêtes DB : peut être appelé à l'intérieur d'un bloc atomic.
    """
    with db_transaction.atomic():
        existing = Client.objects.filter(transaction=transaction,profil=profil).first()
        if existing:
            return existing

        voucher = (
            _free_system_vouchers(transaction.network,profil=profil)
            .select_for_update(skip_locked=True)
            .first()
        )
        if not voucher:
            return None

        voucher.status = Client.BUY
        voucher.transaction = transaction
        voucher.save(update_fields=["status", "transaction"])
        return voucher


def generate_system_vouchers(network: Network, profil: Profil) -> int:
    """
    Crée un lot de vouchers sur GDMS et les enregistre en base.
    Appels réseau longs : ne jamais appeler dans un bloc atomic.

    Protégé par un verrou par réseau : si deux achats arrivent en même temps avec un
    stock vide, un seul lot est généré. Renvoie le nombre de tickets créés (0 si un
    autre appel a déjà rempli le stock pendant l'attente du verrou).
    """

    with _network_generation_lock(network.pk):
        if _free_system_vouchers(network,profil=profil).exists():
            return 0

        name = f"systeme_voucher_{secrets.token_urlsafe(10)}"

        codes = creer_tickets(
            voucher_numbers=SYSTEM_VOUCHER_BATCH_SIZE,
            profile_name=profil.name,
            amount=profil.price,
            profil=profil,
            network=network,
            generate=Client.SYSTEME
        )

        created = async_to_sync(gdms_service.create_vouchers)(
            network_id=network.network_id,
            upRate=profil.up_rate,
            downRate=profil.down_rate,
            name=name,
            count=SYSTEM_VOUCHER_BATCH_SIZE,
            effect_duration_map=profil.session_timeout_dict,
            max_devices=profil.shared_users,
            codes=codes,
            voucher_format=2,
            length=8,
        )
        if not created or not created.get("status"):
            raise VoucherGenerationError("Échec de la création des vouchers sur GDMS")

        Client.objects.filter(code__in=codes,generate=Client.SYSTEME, profil=profil, status=Client.CREATE).update(status=Client.VALIDE)
        return len(codes)


def deliver_voucher(transaction: Transaction) -> dict:
    """
    Livre le voucher d'un achat payé : réservation, génération GDMS si le stock
    est vide, puis envoi du SMS.
    À appeler HORS transaction DB. Idempotent : peut être rejoué (webhook renvoyé)
    sans attribuer un second voucher ni renvoyer un SMS déjà parti.
    """
    voucher = reserve_voucher(transaction=transaction, profil= transaction.profil)

    if voucher is None:
        if transaction.profil is None:
            return {"status": "error", "message": "Profil introuvable pour cette transaction."}
        generate_system_vouchers(network = transaction.network, profil= transaction.profil)
        voucher = reserve_voucher(transaction, transaction.profil)

    if voucher is None:
        return {"status": "error", "message": "Aucun voucher disponible pour ce réseau."}

    if voucher.sms_send:
        return {"status": "success", "message": "Voucher déjà livré."}

    response_sms = async_to_sync(send_sms.send)(
        transaction.phone_number,
        message=f"Votre voucher de connexion : \n {voucher.code} \n prix: {transaction.amount}",
    )

    if response_sms and response_sms.get("status") == "success":
        voucher.sms_send = True
        voucher.save(update_fields=["sms_send"])
        return {"status": "success", "message": "Voucher attribué et SMS envoyé."}

    return {"status": "warning", "message": "Voucher attribué mais échec de l'envoi du SMS."}



class ClientService:
    #----------------------La gestion voucher-----------------------
    @staticmethod
    async def create_voucher_service(network:Network,profil_slug,voucher_number):
        profil = await network.profils.filter(slug=profil_slug).afirst()

        if voucher_number > 200:
            raise HttpError(
                status_code=HTTPStatus.BAD_REQUEST,
                message="le nombre maximum de ticket est de 200"
            )  

        if not profil:
            raise HttpError(
                status_code=HTTPStatus.BAD_REQUEST,
                message="Aucun slug correspondant a ce profil."
            )

        name = f"voucher_{profil.name}-{timezone.now().date()}-{secrets.token_urlsafe(2)}"

        codes = await sync_to_async(creer_tickets)(
            voucher_numbers=voucher_number,
            profile_name=profil.name,
            amount=profil.price,
            network=network,
            profil=profil,
            generate=Client.OWNER
            )

        tickets = await gdms_service.create_vouchers(
            network_id= network.network_id,
            upRate= profil.up_rate,
            downRate=profil.down_rate,
            name = name,
            length=8,
            count=voucher_number,
            effect_duration_map=profil.session_timeout_dict,
            max_devices= profil.shared_users,
            codes=codes,
            voucher_format=2
        )
        if tickets and tickets.get('status'):
            await Client.objects.filter(code__in=codes).aupdate(status=Client.VALIDE)

            groupe = await GroupClient.objects.acreate(
                name = name,
                network = network,
                number_voucher = voucher_number
            )
            clients = [client async for client in Client.objects.filter(code__in=codes)]
            await groupe.clients.aadd(*clients)

            return {'status':'success','message':"la generation effecuteur avec success."}

        raise HttpError(
            status_code=504,
            message=f"une erreur lors de la generation des coupons {tickets.get('data')} "
        )

            
    @staticmethod
    async def list_voucher_group_service(network: Network,page_size:int=10, page_num:int=1,search:str | None = None) -> dict:
        res = await gdms_service.list_group_voucher(
            network_id=network.network_id,
            page_size=page_size,
            page_num=page_num,
            search = search
        )
        if not res.get('status'):
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"une erreur backend s'est produit {res.get('data')}"
            )
        return res.get('data')


    @staticmethod
    async def list_voucher_in_group_service(network: Network,page_num:int,page_size:int,group_id:int,search:str | None = None) -> dict:
        res = await gdms_service.list_voucher_in_group(
            network_id=network.network_id,
            group_id=group_id,
            search = search,
            page_num=page_num,
            page_size=page_size
        )
        if not res.get('status'):
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"une erreur backend s'est produit {res.get('data')}"
            )
        
        return res.get('data')



    @staticmethod
    async def delete_voucher_service(network: Network,voucher_id:int):
        res = await gdms_service.delete_voucher(
            voucher_id=voucher_id,
            network_id=network.network_id
        )

        if not res.get('status'):
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"Une erreur lors de la suppression {res.get('data')}"
            )

        return {'status':'success', 'message':"la suppression effectuer avec success."}



    @staticmethod
    async def delete_voucher_group_service(network: Network,group_id:list):
        res = await gdms_service.delete_voucher_group(
            group_id=group_id,
            network_id=network.network_id
        )

        if not res.get('status'):
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"Une erreur lors de la suppression {res.get('data')}"
            )

        return {'status':'success', 'message':"la suppression effectuer avec success."}


    #---------------la gestion client--------------------------------
    @staticmethod
    async def list_client_service(network: Network,start_at:int|None = None,end_at:int|None = None, page_num:int=1, page_size:int=10) -> dict:
        """Afficher le liste des clients"""
        response = await gdms_service.list_clients(
            network_id=network.network_id,
            page_num=page_num,
            page_size=page_size,
            start_at=start_at,
            end_date=end_at
        )

        if not response.get('status'):
            raise HttpError(
                status_code=500,
                message=f"Une erreur f{response.get('data')}"
            )
        return response.get("data")


    # @staticmethod
    # def retrieve_client_service(microtik: Microtik,subscription:SubscriptionWG, client_id: str) -> Client:
    #     """ Afficher les details user d'un microtik """
    #     res = gdms_service.client_retrieve(
    #         network_id=subscription.gdms_network_id,
    #         client_id=client_id
    #     )

    #     client = Client.objects.filter(client_id=client_id).first()
    #     client.status = Status.DISABLE
    #     client.save(update_fields=['status'])
    #     return res


    @staticmethod
    async def blocked_unlocked_client_service(network: Network, client_id: str, enable: bool):

        response = await gdms_service.block_disblock_client(
            network_id=network.network_id,
            client_id=client_id,
            enable=enable
        )
        if not response.get('status'):
            raise HttpError(
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                message=f'une erreur inatandu sest produit {response.get("data")}'
            )
        
        return {'status':'success','message':'Le client blocker avec success.'}
        


    @staticmethod
    async def actif_list_client_service(network: Network, page_num:int=10, page_size:int=0) -> dict[str,str]:
        
        res = await gdms_service.get_online_guests(
            network_id=network.network_id,
            page_num=page_num,
            page_size=page_size
        ) 

        if not res.get("status"):
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"Une erreur {res.get('data')}"
            )
        
        return res.get("data")


