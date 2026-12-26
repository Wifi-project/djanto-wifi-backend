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
from app.gdms.models import Status as ProfilStatus
from asgiref.sync import async_to_sync,sync_to_async
from app.transactions.models import Transaction,TransactionType,PaymentMethod,TransactionStatus
import secrets
from app.api_extern.nimba_sms import send_sms
from app.commone.email import sender_email
import logging
from app.utils.pagination import paginate_queryset, apaginate_queryset
from django.db.models import Prefetch



logger = logging.getLogger(__name__)


SYSTEM_VOUCHER_CHUNK_SIZE = 200
SYSTEM_VOUCHER_BATCH_SIZE = 200
ALPHABET = "".join(c for c in string.ascii_uppercase if c not in "OIL")  
NUMBER = "".join(c for c in string.digits if c != "0")
LONGUEUR = 8
MIX = f"{NUMBER}{ALPHABET}"

VOUCHER_LOCK_NAMESPACE = 1001
VOUCHER_LOCK_TIMEOUT_SECONDS = 60   
VOUCHER_LOCK_POLL_SECONDS = 0.2     


class VoucherGenerationError(Exception):
    """La génération d'un lot de vouchers sur GDMS a échoué."""

def _gen_candidat_code(codes,n,character):
    return {"".join(secrets.choice(character) for _ in range(LONGUEUR))
                        for _ in range(n - len(codes))
                    }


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
    profile = await Profil.objects.filter(slug=profil_slug, network=network, status=ProfilStatus.ACTIVE).afirst()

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




def _gen_new_codes(n,voucher_format):
    """Retourne n codes absents de la base."""
    codes = set()
    while len(codes) < n:

        candidats = set()
        if voucher_format == 0:
            candidats = _gen_candidat_code(codes=codes,n=n,character=NUMBER)
        elif voucher_format == 1 :
            candidats = _gen_candidat_code(codes=codes,n=n,character=MIX)
        else:
            candidats = _gen_candidat_code(codes=codes,n=n,character=ALPHABET)

        existants = set(Client.objects.filter(code__in=candidats).values_list("code", flat=True))
        codes |= candidats - existants
    return list(codes)


def creer_tickets(
        voucher_numbers:int,
        profile_name:str,
        profil:Profil,
        amount,network:Network,
        generate:str,
        voucher_format: int
        ):
    """Crée n tickets uniques en base et retourne leurs codes."""
    for _ in range(3):
        codes = _gen_new_codes(voucher_numbers,voucher_format=voucher_format)
        try:
            with transaction.atomic():
                Client.objects.bulk_create(
                    [Client(
                        code=c,
                        profil_name=profile_name,
                        profil = profil,
                        limit_uptime=profil.session_timeout,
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



GWN_CREATE_ATTEMPTS = 3
GWN_LIST_DELAY_SECONDS = 1


def _find_gwn_group_id(network: Network, chunk_name: str) -> int | None:
    """
    Cherche sur GWN le groupe nommé exactement `chunk_name` et renvoie son id (None s'il n'existe pas).
    La recherche GWN porte sur une partie du nom : on garde seulement le nom identique.
    Lève HttpError si GWN ne répond pas correctement.
    """
    response = async_to_sync(gdms_service.list_group_voucher)(
        network_id=network.network_id,
        page_num=1,
        page_size=50,
        search=chunk_name
    )
    if not response or not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_GATEWAY,
            message=f"une erreur backend s'est produit {(response or {}).get('data')}"
        )

    result = (response.get('data') or {}).get('result') or []
    for group in result:
        if group.get('name') == chunk_name and group.get('id') is not None:
            return group['id']
    return None


def _create_gwn_chunk(profil: Profil, network: Network, chunk_name: str, chunk_codes: list, voucher_format: int) -> int:
    """
    Crée un lot sur GWN et renvoie l'id du groupe.
    Avant chaque nouvel essai, on vérifie si le groupe existe déjà : si GWN l'a créé mais que
    sa réponse s'est perdue, renvoyer les mêmes codes créerait un doublon ou une erreur.
    """
    for attempt in range(GWN_CREATE_ATTEMPTS):
        if attempt > 0:
            group_id = _find_gwn_group_id(network, chunk_name)
            if group_id is not None:
                return group_id

        created = async_to_sync(gdms_service.create_vouchers)(
            network_id=network.network_id,
            upRate=profil.up_rate,
            downRate=profil.down_rate,
            name=chunk_name,
            count=len(chunk_codes),
            effect_duration_map=profil.session_timeout_dict,
            max_devices=profil.shared_users,
            codes=chunk_codes,
            voucher_format=voucher_format,
            length=LONGUEUR,
        )
        if created and created.get("status"):
            # GWN peut mettre un instant à lister un groupe qu'il vient de créer.
            for _ in range(2):
                group_id = _find_gwn_group_id(network, chunk_name)
                if group_id is not None:
                    return group_id
                time.sleep(GWN_LIST_DELAY_SECONDS)
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"Groupe {chunk_name} introuvable cote fournisseur."
            )

    # Dernière vérification : le dernier essai a pu être créé malgré une réponse en erreur.
    group_id = _find_gwn_group_id(network, chunk_name)
    if group_id is not None:
        return group_id

    raise HttpError(
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
        message="Erreur de generation de voucher cote fournisseur."
    )


def generate_and_save_voucher(
        profil: Profil,
        network: Network,
        name: str,generate:str,
        voucher_format:int,
        voucher_numbers: int) -> int:
    """
    Crée les codes en base, les envoie sur GWN par lots de SYSTEM_VOUCHER_BATCH_SIZE et
    les passe en VALIDE lot par lot. Appels réseau : ne jamais appeler dans un bloc atomic.

    En cas d'échec au milieu, les lots déjà créés sur GWN restent VALIDE et dans le groupe ;
    les codes jamais envoyés (encore en CREATE) sont supprimés, puis l'erreur est relancée.
    """
    codes = creer_tickets(
        voucher_numbers=voucher_numbers,
        profile_name=profil.name,
        amount=profil.price,
        profil=profil,
        network=network,
        generate=generate,
        voucher_format=voucher_format
    )

    nb_codes = len(codes)
    if nb_codes == 0:
        raise HttpError(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            message="Aucun code voucher généré."
        )

    turn_num = (nb_codes + SYSTEM_VOUCHER_BATCH_SIZE - 1) // SYSTEM_VOUCHER_BATCH_SIZE
    group_client = None

    try:
        # Groupe créé avant la boucle : les lots déjà validés y restent rattachés même si la suite échoue.
        # Il est dans le try : si sa création échoue, les codes déjà créés en base sont nettoyés.
        group_client = GroupClient.objects.create(
            name=name,
            number_voucher=nb_codes,
            network=network
        )
        group_client.clients.set(Client.objects.filter(code__in=codes))

        for i in range(turn_num):
            chunk_codes = codes[i * SYSTEM_VOUCHER_BATCH_SIZE : (i + 1) * SYSTEM_VOUCHER_BATCH_SIZE]
            chunk_name = f"{name}_{i}"

            group_id = _create_gwn_chunk(
                profil=profil,
                network=network,
                chunk_name=chunk_name,
                chunk_codes=chunk_codes,
                voucher_format=voucher_format,
            )

            Client.objects.filter(
                code__in=chunk_codes,
                generate=generate,
                profil=profil,
                status=Client.CREATE
            ).update(status=Client.VALIDE, groupid=group_id, group_name=chunk_name)
    except Exception:
        # Les codes jamais envoyés sur GWN ne serviront à rien : on les retire (et du groupe avec).
        Client.objects.filter(code__in=codes, status=Client.CREATE).delete()
        if group_client is not None:
            validated = group_client.clients.count()
            if validated:
                GroupClient.objects.filter(pk=group_client.pk).update(number_voucher=validated)
            else:
                group_client.delete()
        raise

    return nb_codes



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

        return generate_and_save_voucher(
            profil=profil,
            network=network,
            name=name,
            generate=Client.SYSTEME,
            voucher_format=2,
            voucher_numbers=SYSTEM_VOUCHER_BATCH_SIZE
        )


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
        try:
            generate_system_vouchers(network = transaction.network, profil= transaction.profil)
        except Exception as exc:
            # Le paiement est déjà enregistré : l'achat reste dans les échecs et pourra être relivré.
            logger.exception("Génération système impossible (transaction %s).", transaction.slug)
            return {"status": "error", "message": f"Génération des vouchers impossible : {getattr(exc, 'message', exc)}"}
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
    async def create_voucher_service(
        network:Network,
        profil_slug:str,
        voucher_number:int,
        voucher_format:int,
        user: User | None = None
        ) -> dict:

        from app.clients.tasks import generate_owner_vouchers_task 

        profil = await network.profils.filter(slug=profil_slug,status=ProfilStatus.ACTIVE).afirst()

        if voucher_number > 1000:
            raise HttpError(
                status_code=HTTPStatus.BAD_REQUEST,
                message="le nombre maximum de ticket est de 1000"
            )  

        if not profil:
            raise HttpError(
                status_code=HTTPStatus.BAD_REQUEST,
                message="Aucun slug correspondant a ce profil."
            )

        if voucher_format not in [0,1,2]:
            raise HttpError(
                status_code=400,
                message="Le format non autoriser"
            )

        await sync_to_async(generate_owner_vouchers_task.delay)(
            network_slug = network.slug,
            profil_slug = profil.slug,
            voucher_format = voucher_format,
            voucher_numbers=voucher_number,
            user_slug = user.slug
        )

        return {'status':'success','message':"la generation en cours vous serez notifié des que c'est fini"}

            
    @staticmethod
    async def list_voucher_group_service(network: Network,page_size:int=10, page_num:int=1,search:str | None = None) -> dict:
        """Groupes de vouchers actifs du réseau, lus en base, du plus récent au plus ancien."""
        qs = GroupClient.objects.filter(network=network, status=Status.ACTIVE)
        if search:
            qs = qs.filter(name__icontains=search)

        return await apaginate_queryset(
            qs=qs.order_by('-created_at', '-pk'),
            page_num=page_num,
            page_size=page_size
        )


    @staticmethod
    async def list_voucher_in_group_service(network: Network,page_num:int,page_size:int,group_slug:str,search:str | None = None) -> dict:
        """
        Vouchers d'un groupe actif du réseau, lus en base.
        Les codes jamais envoyés sur GWN (CREATE) et les vouchers désactivés ne sont pas affichés.
        """
        group = await GroupClient.objects.filter(
            network=network, slug=group_slug, status=Status.ACTIVE
        ).afirst()

        if not group:
            raise HttpError(
                status_code=HTTPStatus.NOT_FOUND,
                message="Aucun groupe correspondant trouvé."
            )

        qs = group.clients.exclude(status__in=[Client.CREATE, Client.DISABLE])
        if search:
            qs = qs.filter(code__icontains=search)

        return await apaginate_queryset(
            qs=qs.order_by('pk'),
            page_num=page_num,
            page_size=page_size
        )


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
    async def delete_voucher_group_service(network: Network,group_slug:str):
        """
        Supprime un groupe de vouchers : suppression réelle sur GWN, suppression logique en base.

        - Sur GWN, tous les lots du groupe sont supprimés (un groupe de 1000 vouchers = 5 lots).
        - En base, rien n'est effacé : le groupe passe en DISABLE et ses vouchers non vendus aussi,
          pour qu'ils ne soient plus vendus ni affichés.
        - Les vouchers vendus (BUY) ne sont pas touchés : ils restent liés à leur transaction
          pour la comptabilité.
        """
        group = await GroupClient.objects.filter(
            network=network, slug=group_slug, status=Status.ACTIVE
        ).afirst()

        if not group:
            raise HttpError(
                status_code=HTTPStatus.NOT_FOUND,
                message="Aucun groupe correspondant trouvé."
            )

        groups_id = [
            gid async for gid in group.clients.exclude(groupid=None)
            .values_list('groupid', flat=True).distinct()
        ]

        # Un groupe sans lot sur GWN (génération ratée) n'a rien à supprimer chez le fournisseur.
        if groups_id:
            res = await gdms_service.delete_voucher_group(
                group_id=groups_id,
                network_id=network.network_id
            )

            if not res.get('status'):
                raise HttpError(
                    status_code=HTTPStatus.BAD_GATEWAY,
                    message=f"Une erreur lors de la suppression {res.get('data')}"
                )

        await group.clients.exclude(status=Client.BUY).aupdate(status=Client.DISABLE)
        await GroupClient.objects.filter(pk=group.pk).aupdate(status=Status.DISABLE)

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


