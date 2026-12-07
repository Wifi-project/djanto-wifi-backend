from __future__ import annotations
from datetime import datetime
from django.utils import timezone
from ninja.errors import HttpError
from http import HTTPStatus
from app.clients.models import  Client,Status
from typing import TYPE_CHECKING
from app.users.models import User
from django.db import transaction
from django.db.models import F
from app.api_extern.adapterPayement import adapeter_payement
from django.db import transaction as db_transaction
from app.gdms.api_gdms import gdms_service
from app.clients.models import GroupClient
from app.gdms.models import Network
from app.gdms.models import Profil
from asgiref.sync import async_to_sync
from app.transactions.models import Transaction,TransactionType,PaymentMethod,TransactionStatus
import secrets
from app.api_extern.nimba_sms import send_sms
from app.commone.email import sender_email

async def deposit_voucher(network_slug: str, data: dict):
    payementMethod = data.get('paymentMethod', "")
    profil_slug = data.get("profil_slug", "")
    phone_number = data.get('phone_number', "")

    network = await Network.objects.filter(slug=network_slug,status= Status.ACTIVE,admin_blocked=False).afirst()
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
    profile = await Profil.objects.filter(slug = profil_slug).afirst()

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



# ---------------------- Livraison des vouchers achetés ----------------------
# Règle : aucun appel réseau (GDMS, SMS) ne doit être fait pendant qu'une
# transaction DB est ouverte ou qu'une ligne est verrouillée.

SYSTEM_VOUCHER_BATCH_SIZE = 500


class VoucherGenerationError(Exception):
    """La génération d'un lot de vouchers sur GDMS a échoué."""


def credit_network_wallet(network_id: int, amount, transaction: Transaction | None = None) -> None:
    """Crédite le portefeuille du réseau (UPDATE atomique wallet_balance = wallet_balance + amount)."""
    Network.objects.filter(pk=network_id).update(wallet_balance=F("wallet_balance") + amount)


def freeze_sale_commission(transaction: Transaction) -> None:
    """Fige sur la vente le taux de commission du réseau et la commission de la plateforme."""
    from app.finances.utils import calcul_deduction

    rate = Network.objects.filter(pk=transaction.network_id).values_list("commission_rate", flat=True).first()
    if rate is None:
        return
    _, commission = calcul_deduction(transaction.amount, rate)
    transaction.commission_rate = rate
    transaction.commission_amount = commission
    transaction.save(update_fields=["commission_rate", "commission_amount"])


def reserve_voucher(transaction: Transaction) -> Client | None:
    """
    Attribue un voucher libre du réseau à la transaction.
    Idempotent : si un voucher est déjà lié à cette transaction, il est renvoyé.
    Uniquement des requêtes DB : peut être appelé à l'intérieur d'un bloc atomic.
    """
    with db_transaction.atomic():
        existing = Client.objects.filter(transaction=transaction).first()
        if existing:
            return existing

        voucher = (
            Client.objects
            .select_for_update(skip_locked=True)
            .filter(network_id=transaction.network_id, buy=False)
            .first()
        )
        if not voucher:
            return None

        voucher.buy = True
        voucher.transaction = transaction
        voucher.save(update_fields=["buy", "transaction"])
        return voucher


def generate_system_vouchers(network: Network, profil: Profil) -> int:
    """
    Crée un lot de vouchers sur GDMS et les enregistre en base.
    Appels réseau longs : ne jamais appeler dans un bloc atomic.
    """
    name = f"systeme_voucher_{secrets.token_urlsafe(10)}"

    created = async_to_sync(gdms_service.create_vouchers)(
        network_id=network.network_id,
        upRate=profil.up_rate,
        downRate=profil.down_rate,
        name=name,
        count=SYSTEM_VOUCHER_BATCH_SIZE,
        effect_duration_map=profil.session_timeout_dict,
        max_devices=profil.shared_users,
    )
    if not created or not created.get("status"):
        raise VoucherGenerationError("Échec de la création des vouchers sur GDMS")

    groups = async_to_sync(gdms_service.list_group_voucher)(
        network_id=network.network_id,
        page_num=1,
        page_size=10,
        search=name,
    )
    if not groups or not groups.get("status"):
        raise VoucherGenerationError("Échec de la récupération du groupe de vouchers")

    group_result = (groups.get("data") or {}).get("result") or []
    group_id = group_result[0].get("id") if group_result else None
    if not group_id:
        raise VoucherGenerationError("ID du groupe GDMS introuvable")

    vouchers = async_to_sync(gdms_service.list_voucher_in_group)(
        search="",
        group_id=group_id,
        network_id=network.network_id,
        page_num=1,
        page_size=SYSTEM_VOUCHER_BATCH_SIZE,
    )
    if not vouchers or not vouchers.get("status"):
        raise VoucherGenerationError("Échec de la récupération des vouchers du groupe GDMS")

    voucher_result = (vouchers.get("data") or {}).get("result") or []
    clients = [
        Client(
            code_password=voucher["password"],
            code_username=voucher["password"],
            network=network,
        )
        for voucher in voucher_result
        if voucher.get("password")
    ]
    if not clients:
        raise VoucherGenerationError("Aucun voucher retourné par le groupe GDMS")

    Client.objects.bulk_create(clients)
    return len(clients)


def deliver_voucher(transaction: Transaction) -> dict:
    """
    Livre le voucher d'un achat payé : réservation, génération GDMS si le stock
    est vide, puis envoi du SMS.
    À appeler HORS transaction DB. Idempotent : peut être rejoué (webhook renvoyé)
    sans attribuer un second voucher ni renvoyer un SMS déjà parti.
    """
    voucher = reserve_voucher(transaction)

    if voucher is None:
        if transaction.profil is None:
            return {"status": "error", "message": "Profil introuvable pour cette transaction."}
        generate_system_vouchers(transaction.network, transaction.profil)
        voucher = reserve_voucher(transaction)

    if voucher is None:
        return {"status": "error", "message": "Aucun voucher disponible pour ce réseau."}

    if voucher.sms_send:
        return {"status": "success", "message": "Voucher déjà livré."}

    response_sms = async_to_sync(send_sms.send)(
        transaction.phone_number,
        message=f"Votre voucher de connexion : \n {voucher.code_password} \n prix: {transaction.amount}",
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
        name = f"voucher_{profil.name}-{timezone.now().date()}-{secrets.token_urlsafe(2)}"
        if not profil:
            raise HttpError(
                status_code=HTTPStatus.BAD_REQUEST,
                message="Aucun slug correspondant a ce profil."
            )

        tickets = None 

        tickets = await gdms_service.create_vouchers(
            network_id= network.network_id,
            upRate= profil.up_rate,
            downRate=profil.down_rate,
            name = name,
            count=voucher_number,
            effect_duration_map=profil.session_timeout_dict,
            max_devices= profil.shared_users,
        )
        if tickets.get('status'):
            GroupClient.objects.acreate(
                name = name,
                network = network,
                number_voucher = voucher_number
            )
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


    # @staticmethod
    # def kick_client_service(microtik: Microtik, username: str, subscription: SubscriptionWG) -> dict:
    #     """Expulse un utilisateur de la session active sans désactiver son ticket."""
    #     res = gdms_service.kick_guest(

    #     )




