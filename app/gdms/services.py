from __future__ import annotations
from app.gdms.models import Gdms,Profil,NetworkOwner,Network,Status
from app.users.models import User
from ninja.errors import HttpError
from http import HTTPStatus
from app.utils.def_utils import  profil_duration,parse_mikrotik_rate
import re
import secrets
from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from app.permissions.models import PermissionGroup
from app.gdms.utils import PermissionGroupEnum
from app.commone.email import send_mail_creation
from config import settings
# from app.gdms.tasks import provision_gdms_task
from app.gdms.api_gdms import gdms_service
from datetime import timedelta
from django.utils import timezone
from django.utils.timezone import now

#---------------------Network---------------------------------#

async def check_network_name_service(name:str) -> dict[str,str]:
    """Cette fonction cree le network et fait la configuration ssid automatiquement."""
    from app.transactions.models import Transaction, TransactionStatus
    if await Network.objects.filter(name=name).aexists() :
        return {"status": 'failled', "message":"Erreur ce nom de resau exist deja."}

    if await Transaction.objects.filter(
        network_name=name,
        created_at__gte=now() - timedelta(minutes=15), 
        status__in = [TransactionStatus.COMPLETED,TransactionStatus.PENDING, TransactionStatus.PROCESSING]
        ).aexists():
        return {"status": 'failled', "message":"Erreur ce nom de resau est momentanement reserver."}
    
    return {"status": 'success', "message":"nom de reseau valide."}


async def create_network_service(data: dict, user) -> Network:
    network_name = data.get('name', '')
    if not network_name:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="le name est obligatoir."
        )

    if await Network.objects.filter(name=network_name).aexists():
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="erreur ce nom de reseau existe deja"
        )

    response = await gdms_service.create_network(network_name=network_name)

    if isinstance(response, dict):
        if response.get("status") is False:
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"Échec routeur: {response.get('data')}",
            )
        network_id = response.get("id")
    else:
        network_id = response

    if not network_id:
        raise HttpError(
            status_code=HTTPStatus.BAD_GATEWAY,
            message=f"Identifiant réseau absent: {response}",
        )

    ssid = await gdms_service.setup_cloned_network_ssid(
            network_id=network_id,
            ssid_name=network_name
        )
    if not ssid.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur de la configuration du ssid {ssid.get('data')}"
        )

    ssid_data = ssid.get('data', {})
    ssid_id = ssid_data.get('ssid_id')

    network = await Network.objects.acreate(
        **data, 
        network_id=network_id, 
        site_id=ssid_id  
    )

    group = await PermissionGroup.objects.filter(
        slug=PermissionGroupEnum.PROPRIETAIRE_NETWORK.value
    ).afirst()

    network_owner = await NetworkOwner.objects.acreate(
        network=network,
        user=user,
    )

    if group:
        await network_owner.group_permissions.aadd(group)

    return network



def list_network_service(user:User)-> Network:
    if user.user_type in [User.OWNERSYSTEME,User.ADMIN]:
        return Network.objects.all()
    network = Network.objects.filter(owners = user)
    return network


def retrive_network_service(user:User,network_slug:str):
    return Network.objects.filter(slug=network_slug).first()


async def update_network_service(network:Network, data:dict[str,str]) -> Network:
    network_id = network.network_id
    ssid = network.site_id

    new_name = data.get('name')
    description = data.get("description")

    response = await gdms_service.update_network(
        network_id=network_id,
        network_name=new_name
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors de la modification de network {response.get('data')}"
        )

    response_ssid = await gdms_service.update_ssid(
        network_id=network_id,
        ssid_id=ssid,
        new_name= new_name,
        current_ssid_name= network.name
        )


    if not response_ssid.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors de la modification du ssid {response_ssid.get('data')}"
        )

    db_network = await Network.objects.filter(slug=network.slug).afirst()
    db_network.name = new_name
    db_network.description = description
    db_network.asave(update_fields=['name','description'])

    return db_network


async def delete_network_service(network:Network) -> Network:
    network_id = network.network_id

    if network.gdms_network.exists():
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="erreur vous ne pouvez pas supprimer un reseau qui as des entaines."
        )

    response = await gdms_service.delete_nework(
        network_id=network_id
    )

    if response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur de suppression du reseau {response.get('data')}"
        )

    return {"status": 'success', 'message': 'suppression effectuer avec susccess.'}



#--------------------- Gdms ---------------------------#

def normalize_mac(mac: str) -> str | None:
    """Met une adresse MAC au format GWN (00:0B:82:AA:BB:CC), ou None si elle est invalide."""
    digits = re.sub(r"[\s:.\-]", "", mac or "").upper()
    if not re.fullmatch(r"[0-9A-F]{12}", digits):
        return None
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


async def _gwn_network_macs(network_id: int) -> set[str] | None:
    """MAC (normalisées) des bornes de ce réseau sur GWN Cloud, ou None si GWN ne répond pas."""
    macs = set()
    page_num = 1
    while True:
        response = await gdms_service.device_list_aps(network_id=network_id, page_num=page_num, page_size=100)
        if not response.get("status"):
            return None
        data = response.get("data") or {}
        macs.update(normalize_mac(ap.get("mac")) for ap in data.get("result") or [])
        if page_num >= (data.get("totalPage") or 1):
            return macs - {None}
        page_num += 1


async def _check_network_devices(network: Network, macs: list[str]) -> tuple[list[str], set[str]]:
    """
    Vérifie que toutes les bornes demandées appartiennent à ce réseau : GWN ne contrôle que
    le compte, commun à tous les réseaux. Renvoie (MAC demandées, MAC présentes sur GWN).
    """
    wanted = list(dict.fromkeys(normalize_mac(mac) for mac in macs or []))
    if not wanted or None in wanted:
        raise HttpError(status_code=HTTPStatus.BAD_REQUEST, message="Adresse MAC manquante ou invalide.")

    on_gwn = await _gwn_network_macs(network.network_id)
    if on_gwn is None:
        raise HttpError(
            status_code=HTTPStatus.BAD_GATEWAY,
            message="Impossible de vérifier les bornes du réseau sur GWN Cloud, réessayez."
        )
    in_db = {normalize_mac(m) async for m in network.gdms_network.values_list("mac_address", flat=True)}
    if any(mac not in on_gwn and mac not in in_db for mac in wanted):
        raise HttpError(status_code=HTTPStatus.NOT_FOUND, message="Cette borne n'appartient pas à ce réseau.")
    return wanted, on_gwn


async def create_gdms_service(data: dict[str, str | int], user: User, network: Network) -> Gdms:
    password = data.get("password", "")

    if not data.get("mac") or not password:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Le MAC et le password sont obligatoires."
        )

    mac = normalize_mac(data["mac"])
    if not mac:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Adresse MAC invalide (format attendu : 00:0B:82:AA:BB:CC)."
        )

    if await Gdms.objects.filter(mac_address__iexact=mac).aexists():
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Erreur : Cette antenne/borne a déjà été ajoutée."
        )

    # Construit et validé AVANT l'appel GWN : une donnée invalide ne doit pas laisser
    # une borne ajoutée sur GWN Cloud mais absente de notre base.
    gdms = Gdms(
        network=network,
        mac_address=mac,
        password=password,
        description=data.get("description"),
        gdms_site_id=network.site_id,
        device_add=True,
    )
    try:
        await sync_to_async(gdms.clean_fields)()
    except ValidationError as exc:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"Données invalides : {' '.join(exc.messages)}"
        )

    response = await gdms_service.device_add_ap(
        network_id=network.network_id,
        mac=mac,
        password=password,
        name=network.name
    )

    # Borne déjà sur ce réseau côté GWN (ajout précédent interrompu avant l'enregistrement
    # en base) : on l'enregistre au lieu de renvoyer une erreur.
    if not response.get("status") and mac not in (await _gwn_network_macs(network.network_id) or ()):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"Une erreur est survenue lors de l'ajout de la borne AP : {response.get('data')}"
        )

    await gdms.asave()
    return gdms


async def list_device_service(network:Network,page_num:int=1,page_size:int=100):
    network_id:int = network.network_id

    response = await gdms_service.device_list_aps(
        network_id=network_id,
        page_num=page_num,
        page_size=page_size
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"Erreur lors de l'affichage de la liste des devices: {response.get('data')}"
        )

    return response.get("data")



async def check_device_online_service(network: Network, mac: str) -> dict[str, str | bool | int | None]:
    """Dit si une borne du réseau est en ligne, d'après son `status` lu en direct sur GWN Cloud (1 = en ligne)."""
    wanted = normalize_mac(mac)
    if not wanted:
        raise HttpError(status_code=HTTPStatus.BAD_REQUEST, message="Adresse MAC manquante ou invalide.")

    page_num = 1
    while True:
        response = await gdms_service.device_list_aps(network_id=network.network_id, page_num=page_num, page_size=100)
        if not response.get("status"):
            raise HttpError(
                status_code=HTTPStatus.BAD_GATEWAY,
                message=f"Impossible de lire l'état de la borne sur GWN Cloud : {response.get('data')}"
            )
        data = response.get("data") or {}
        ap = next((a for a in data.get("result") or [] if normalize_mac(a.get("mac")) == wanted), None)
        if ap:
            break
        if page_num >= (data.get("totalPage") or 1):
            raise HttpError(status_code=HTTPStatus.NOT_FOUND, message="Cette borne n'appartient pas à ce réseau.")
        page_num += 1

    online = ap.get("status") == 1
    name = ap.get("name") or None

    gdms = Gdms.objects.filter(mac_address=mac, network=network).first()
    gdms.is_online = True if online else False
    gdms.save(update_fields=['is_online'])

    return {
        "status": "success" if online else "failed",
        "message": f"La borne '{name or wanted}' est {'en ligne' if online else 'hors ligne'}.",
        "mac": wanted,
        "name": name,
        "online": online,
        "clients": (ap.get("clients") or 0) if online else 0,
    }


async def reboot_device_service(network:Network, data:dict[str,list[str]]) -> dict[str,str]:
    macs, _ = await _check_network_devices(network, data.get('mac'))

    response = await gdms_service.device_reboot_aps(
        network_id=network.network_id,
        mac_list=macs
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur de redemarrage {response.get('data')}"
        )

    return {'status':'success', 'message': 'redemarrer avec success.'}


async def delete_device_service(network:Network, data:dict[str,list[str]]) -> dict[str,str]:
    macs, on_gwn = await _check_network_devices(network, data.get('mac'))

    # Une borne déjà retirée de GWN mais restée en base est simplement nettoyée en base.
    to_delete = [mac for mac in macs if mac in on_gwn]
    if to_delete:
        response = await gdms_service.device_delete(mac_list=to_delete)

        if not response.get('status'):
            raise HttpError(
                status_code=HTTPStatus.BAD_REQUEST,
                message=f"erreur de suppresssion {response.get('data')}"
            )

    ids = [gdms.pk async for gdms in network.gdms_network.all() if normalize_mac(gdms.mac_address) in macs]
    await Gdms.objects.filter(pk__in=ids).adelete()

    return {'status': 'success', 'message': 'suppression effectuer avec success.'}


async def ssid_update_service(network:Network, new_name:str) -> Gdms:
    network_id = network.network_id
    name = network.name
    ssid_id = network.site_id

    response = await gdms_service.update_ssid(
        network_id=network_id,
        ssid_id=ssid_id,
        new_name=new_name,
        current_ssid_name=name
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors de la mise a jours {response.get('data')}"
        )
    
    return network


async def ssid_list_service(network:Network,page_num:int,page_size:int):
    if not network:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Erreur veillez entrer un reseau valide."
        )
    network_id = network.network_id
    response = await gdms_service.list_network_ssids(
        network_id=network_id,
        page_num=page_num,
        page_size=page_size
        )
    
    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors de la de la recuperation de la liste: {response.get('data')}"
        )
    return response.get("data")



async def ssid_check_connexion_service(network: Network) -> dict[str, str]:
    if not network:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Erreur veillez entrer un reseau valide."
        )
    
    network_id = network.network_id
    response = await gdms_service.list_network_ssids(
        network_id=network_id
    )
    
    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"Erreur lors de la connexion: {response.get('message', 'Erreur inconnue')}"
        )
    
    data = response.get("data", {})
    result_list = data.get("result", [])
    if not result_list:
        return {'status': 'failed', 'message': 'Aucun SSID trouvé pour ce réseau.'}
    
    first_ssid = result_list[0]
    wifi_enabled = first_ssid.get("wifiEnabled")
    ssid_name = first_ssid.get("ssidName", "Inconnu")

    if wifi_enabled == 0:
        return {'status': 'failed', 'message': f"Le SSID '{ssid_name}' est hors ligne."}
    elif wifi_enabled == 1:
        return {'status': 'success', 'message': f"Le SSID '{ssid_name}' est en ligne."}
    
    return {'status': 'failed', 'message': "État du SSID inconnu."}



async def block_ssid_service(network:Network) -> Gdms:
    network_id = network.network_id
    name = network.name
    ssid_id = network.site_id

    response = await gdms_service.block_unblock_ssid(
        network_id=network_id,
        ssid_id=ssid_id,
        current_ssid_name=name,
        block=True
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors du blocage ssid {response.get('data')}"
        )
    network.status = Status.DISABLE
    network.admin_blocked = True
    await network.asave(update_fields=['status','admin_blocked'])

    return {'status': 'success', 'message':'le blocage effectuer avec success.'}


async def unblock_ssid_service(network:Network) -> Gdms:
    network_id = network.network_id
    name = network.name
    ssid_id = network.site_id

    response = await gdms_service.block_unblock_ssid(
        network_id=network_id,
        ssid_id=ssid_id,
        current_ssid_name=name,
        block=False
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors du deblocage ssid {response.get('data')}"
        )
    network.status = Status.ACTIVE
    network.admin_blocked = False
    await network.asave(update_fields=['status','admin_blocked'])

    return {'status': 'success', 'message':'le deblocage effectuer avec success.'}


async def isolation_ssid_service(network:Network, enable:bool) -> Gdms:
    network_id = network.network_id
    name = network.name
    ssid_id = network.site_id

    response = await gdms_service.set_client_isolation(
        network_id=network_id,
        ssid_id=ssid_id,
        ssid_name=name,
        enable=enable
    )

    if not response.get('status'):
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message=f"erreur lors de l'isolation ssid {response.get('data')}"
        )
    network.set_isloation = enable
    await network.asave(update_fields=['set_isloation'])

    return {'status': 'success', 'message':'isolation effectuer avec success.'}



#----------------------OWNER MICROTIK----------------------------------

def create_owner_service(network:Network,owner_data:dict) -> NetworkOwner:
    email = owner_data.get("email", "")
    if User.objects.filter(email=email).exists():
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message={'Ce address email exist est deja attribuer à un user.'}
            )
    pwd = secrets.token_urlsafe(8)
    user = User.objects.create_user(**owner_data,user_type=User.OWNERMICROTIK, password=pwd)
    group = PermissionGroup.objects.filter(slug = PermissionGroupEnum.GERANT_NETWORK.value).first()

    network_owner = NetworkOwner.objects.create(
        network=network,
        user = user
    )
    if group:
        network_owner.group_permissions.add(group)
    username = f"{user.first_name} {user.last_name}"
    from app.users.tokens import ACTIVATION, make_token
    send_mail_creation(
        username=username,
        email=user.email,
        pwd=pwd,
        activation_token=make_token(user, ACTIVATION),
    )

    return network_owner


# L'ajout direct d'un utilisateur existant (add_owner_service) est remplacé par une
# invitation à accepter ou refuser : voir app/gdms/invitations.py.



def remove_owner_service(network:Network, email:str) -> dict:
    user = User.objects.filter(email=email).first()
    if not user:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Aucun utilisateur associer à ce slug."
        )
    NetworkOwner.objects.filter(
        network=network,
        user=user
    ).first().delete()

    return {"status":"success","message":"La suppression effectuer avec success."}

#--------aucune utiliter pour le moment-----------------#
def add_owner_group_service(network:Network, slug_user:str, slug_group:str) -> NetworkOwner:
    user = User.objects.filter(slug=slug_user).first()
    if not user:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message='Aucun utilisateur attribuer a ce slug.'
        )

    group = PermissionGroup.objects.filter(slug=slug_group).first()
    if not group:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message='Aucun groupe de permissions trouvé avec ce slug.'
        )
    
    permissions = group.permissions.all()

    microtik_owner = NetworkOwner.objects.filter(
        network=network,
        user=user
    ).first()

    microtik_owner.permissions.add(*permissions)
    return {"status":"success", "message":"Utilisateur ajouter dans le group avec success."}



def remove_owner_group_service(network:Network, slug:str, slug_group:str) -> NetworkOwner:
    """Retirer les permission d'un gestionnaire"""

    user = User.objects.filter(slug=slug).first()
    if not user:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message='Aucun utilisateur attribuer a ce slug.'
        )

    group = PermissionGroup.objects.filter(slug=slug_group).first()
    if not group:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message='Aucun groupe de permissions trouvé avec ce slug.'
        )
    
    slug_permissions = group.permissions.values_list('slug')

    microtik_owner = NetworkOwner.objects.filter(
        network=network,
        user=user
    ).first()

    resist_perms = microtik_owner.permissions.exclude(slug__in=slug_permissions)
    microtik_owner.permissions.set(*resist_perms)
    return {"status":"success", "message":"Utilisateur ajouter dans le group avec success."}



#-------------- Profil ------------------------#

def create_profil_service(data: dict, network: Network) -> Profil:

    type_session = data.pop('type_session', 'h')
    duration = data.pop('duration', 1)
    session_timeout,session_timeout_dict = profil_duration(duration=duration, type_session=type_session)
    price = data.get("price", 0.00)
    
    profile_name = data.get("name", "default_profil")
    rate_limit = data.get("rate_limit", "512k/1M")
    shared_users = str(data.get("shared_users", 1))
    up_rate, down_rate = parse_mikrotik_rate(rate_limit)

    return Profil.objects.create(
        name=profile_name,
        rate_limit=rate_limit,
        shared_users=int(shared_users),
        session_timeout=session_timeout,
        session_timeout_dict = session_timeout_dict,
        price=price,
        network=network,
        up_rate= up_rate,
        down_rate = down_rate
    )
        


def update_profil_service(network: Network, slug_profil: str, data: dict) -> Profil:

    profil = network.profils.filter(slug=slug_profil).first()
    if not profil: 
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Aucun profil correspondant à ce slug."
        )
    
    type_session = data.pop('type_session', '')
    duration = data.pop('duration', '')
    
    session_timeout,session_timeout_dict = None,None
    if type_session and duration:
        session_timeout,session_timeout_dict = profil_duration(duration=duration, type_session=type_session)
        data['session_timeout'] = session_timeout
        data['session_timeout_dict'] = session_timeout_dict
        
    rate_limit = data.get('rate_limit','')
    if rate_limit:
        up_rate, down_rate = parse_mikrotik_rate(rate_limit)
        data['up_rate'] = up_rate
        data['down_rate'] = down_rate

    for key, value in data.items():
        if hasattr(profil, key):  
            setattr(profil, key, value)
    profil.save()

    return profil


def delete_profil_service(network: Network, profil_slug: str) -> dict:
    profil = network.profils.filter(slug=profil_slug).first()
    if not profil: 
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Aucun profil correspondant à ce slug."
        )
    
    profil.is_active = Status.DISABLE
    profil.save(update_fields=['status'])
        
    return {"status": "success", "message": "Profil supprimé avec succès."}
        


def profil_liste_service(network_slug:str):
    microtik = Network.objects.filter(slug=network_slug).first()
    
    profil = microtik.profils.filter(status=Status.ACTIVE)

    return profil



