from typing import Literal
from ninja import File, Form, Query, Router
from ninja.files import UploadedFile
from app.users.models import User
from ninja.pagination import paginate,LimitOffsetPagination
from typing import List
from ninja.errors import HttpError
from app.gdms.models import Network,NetworkOwner,Gdms,Profil,Status
from django.db.models import Prefetch


from app.gdms.services import (
    check_network_name_service,
    create_network_service,
    list_network_service,
    retrive_network_service,
    update_network_service,
    delete_network_service,

    create_gdms_service,
    reboot_device_service,
    list_device_service,
    check_device_online_service,
    delete_device_service,
    ssid_update_service,
    ssid_list_service,
    block_ssid_service,
    unblock_ssid_service,
    isolation_ssid_service,
    ssid_check_connexion_service,

    create_owner_service,
    remove_owner_service,

    create_profil_service,
    update_profil_service,
    delete_profil_service,
    profil_liste_service,

)

from app.gdms.schemas import (
    NetworkInSchemas,
    NetworkOutSchemas,
    NetworkRetrieveSchemas,
    CheckNetworkName,


    GdmsOutInNetwork,
    GdmsOutSchemas,
    GdmsInSchemas,
    GdmsRebootSchemas,
    ApListOutSchema,
    DeviceStatusOutSchema,
    GdmsDeviceBlockSchemas,
    SsidListOutSchema,
    SsiIsolationSchemas,

    ProfilOutSchema,
    ProfilUpdateSchema,
    ProfilInSchema,
    NetworkUpdateSchemas,  

    ResponseStatus,
    InvitationOut,
    HotspotCustomizationOut,
    HotspotRequestAdminListOut,
    MyNetworkPermissionsOut,

    NetworkWithProfil,
)
from app.gdms.hotspot import create_request, latest_request, list_requests
from app.gdms.invitations import (
    cancel_invitation,
    invite_owner,
    list_network_invitations,
    my_invitations,
    respond_invitation,
)

from app.permissions.checker import PermissionsChecker, get_network_owner, get_user_permission_codes
from app.permissions.enum_permissions import PermissionsEnum
from app.users.schemas import (
    CreateOwnerSchemas,
    AddOwnerSchemas,

    )


gdms = Router(tags=["GDMS"], auth=[PermissionsChecker()])


#--------------------------GESTION NETWORK----------------------#
@gdms.post(
        "/network/create/",
        tags=["Network"],
        response=ResponseStatus,
        auth=PermissionsChecker(permissions=[PermissionsEnum.NETWORK_CREATE]),
        description="La creation d'un network",
        )
async def create_network(request,data:NetworkInSchemas):
    from app.subscriptions.services import init_configuration
    user = request.user 
    data_dict = data.model_dump()
    configuration = data_dict.get('configuration',{})
    network = data_dict.get('network', {})

    return await init_configuration(
        data=configuration, 
        network_data=network,
        user=user
        )


@gdms.patch(
        "/network/update/{network_slug}/",
        tags=["Network"],
        auth=PermissionsChecker(permissions=[PermissionsEnum.NETWORK_UPDATE], owner=True, has_subscription=True),
        response=NetworkOutSchemas)
async def update_network(request,network_slug:str,data:NetworkUpdateSchemas) -> Network:
    network = request.network
    return await update_network_service(data=data.model_dump(exclude_unset=True), network=network)


@gdms.post(
        "/check-network-name/", 
        tags=["Network"],
        response=ResponseStatus, 
        auth=PermissionsChecker(permissions=[]),
        description="verifier la disponibiliter d'un nom network"
        )
async def check_network_name(request,data:CheckNetworkName) -> dict[str,str] :
    return await check_network_name_service(name=data.name)


@gdms.get(
    "/network/list/", 
    tags=["Network"],
    response=list[NetworkOutSchemas],
    description="afficher la liste des network de user connecter et tous les networks pour un admin",
    auth=[PermissionsChecker(permissions=[PermissionsEnum.NETWORK_READ])]  
)
@paginate(LimitOffsetPagination, papage_size=100)
def list_network(request) -> list[Network]:
    user = request.user   
    return list_network_service(user = user)


@gdms.get(
        "/network/retrieve/{network_slug}", 
        response=NetworkRetrieveSchemas, 
        auth=PermissionsChecker(permissions=[PermissionsEnum.NETWORK_READ],owner=True, has_subscription=True),
        tags=["Network"],
        description="afficher detail d'un reseau network,")
def retrieve_network(request, network_slug):
    user = request.user
    qs = (
        Network.objects
        .prefetch_related(Prefetch('profils', queryset=Profil.objects.filter(status=Status.ACTIVE)))
        .filter(slug=network_slug)
        )

    if user.user_type in [User.ADMIN, User.OWNERSYSTEME]:
        network = qs.first()
    else:
        network = qs.filter(owners=user).first()
    if network is None:
        raise HttpError(404, "Réseau introuvable.")
    return network



@gdms.delete(
        "/network/delete/{network_slug}/", 
        tags=["Network"],
        response=ResponseStatus,
        auth=PermissionsChecker(permissions=[PermissionsEnum.NETWORK_DELETE], owner=True, has_subscription=True),
        description="supprimer un network"
        )
async def delete_network(request,network_slug:str) -> dict[str,str]:
    network = request.network
    return await delete_network_service(network=network)



@gdms.get(
        "/network/{ssid_name}/info/",
        tags=['Network'],
        auth=None,
        response=NetworkWithProfil,
        summary="Optenir les infos d'un reseau en fonction de son ssid",
        description="Cette route permet d'optenir des informations d'un reseau en fonction de son mac.\n"
        "utiliser sur la route de paiement de ticket en ligne.",

)
def network_ssid(request,ssid_name):
    # Le portail ne propose que les forfaits actifs.
    network = (
        Network.objects
        .prefetch_related(Prefetch('profils', queryset=Profil.objects.filter(status=Status.ACTIVE)))
        .filter(slug=ssid_name)
        .first()
    )

    if not network:
        raise HttpError(
            status_code=404,
            message="aucun reseau correspondant trouver."
        )

    return 200, network


#------------------------GESTION GDMS---------------------------------#

@gdms.post(
        "/device/create/{network_slug}/", 
        tags=["GDMS"],
        response=GdmsOutSchemas,
        auth=PermissionsChecker(permissions=[PermissionsEnum.GDMS_CREATE], owner=True, has_subscription=True),
        description="cree un gdms."
        )
async def create_gdms(request,network_slug:str, data:GdmsInSchemas) -> Gdms:
    network = request.network
    user = request.user
    return await create_gdms_service(
        network=network,
        data=data.model_dump(),
        user=user
        )


@gdms.get('/device/list/{network_slug}/',
            tags=["GDMS"],
            response={200:ApListOutSchema},
            auth=PermissionsChecker(permissions=[PermissionsEnum.GDMS_READ], owner=True, has_subscription=True),
            description="afficher la list des devices"
            )
async def list_device(request,network_slug:str,page_num:int=1,page_size:int=100):
    network = request.network

    return await list_device_service(
        network=network,
        page_size=page_size,
        page_num=page_num
    )


@gdms.get(
    '/device/check/connexion/{network_slug}/',
    tags=["GDMS"],
    response=DeviceStatusOutSchema,
    auth=PermissionsChecker(permissions=[PermissionsEnum.GDMS_READ], owner=True, has_subscription=True),
    description="vérifier si une borne est en ligne ou hors ligne à partir de son adresse MAC"
)
async def check_device_online(request, network_slug: str, mac: str) -> dict:
    return await check_device_online_service(network=request.network, mac=mac)


@gdms.post(
        "/device/reboot/{network_slug}/", 
        tags=["GDMS"],
        response=ResponseStatus,
        auth=PermissionsChecker(permissions=[PermissionsEnum.GDMS_UPDATE], owner=True, has_subscription=True),
        description="cree un gdms."
        )
async def reboot_gdms(request,network_slug:str, data:GdmsRebootSchemas) -> dict[str,str]:
    network = request.network
    return await reboot_device_service(network=network,data=data.model_dump(),)


@gdms.delete(
        '/device/delete/{network_slug}/',
        tags=['GDMS'],
        response=ResponseStatus,
        auth=PermissionsChecker(permissions=[PermissionsEnum.GDMS_DELETE], owner=True, has_subscription=True),
        description="supprimer un device"
)
async def delete_device(request,network_slug:str,data:GdmsRebootSchemas) -> dict[str,str]:

    return await delete_device_service(network=request.network, data=data.model_dump())


@gdms.patch(
        '/ssid/block/{network_slug}/',
        tags=['GDMS'],
        response=ResponseStatus,
        auth=PermissionsChecker(permissions=[PermissionsEnum.SSID_BLOCK], owner=True, has_subscription=True),
        description="bloquer un device "
)
async def block_ssid(request,network_slug:str) -> dict[str,str]:
    network = request.network

    return await block_ssid_service(
        network=network,
        )


@gdms.patch(
        '/ssid/unblock/{network_slug}/',
        tags=['GDMS'],
        response=ResponseStatus,
        auth=PermissionsChecker(permissions=[PermissionsEnum.SSID_UNLOCK], owner=True, has_subscription=True),
        description="debloquer un device"
)
async def unblock_ssid(request,network_slug:str) -> dict[str,str]:
    network = request.network

    return await unblock_ssid_service(
        network=network,
        )


@gdms.get(
    '/ssid/list/{network_slug}/',
    tags=['GDMS'],
    response=SsidListOutSchema,
    auth=PermissionsChecker(permissions=[PermissionsEnum.SSID_READ], owner=True, has_subscription=True),
    description="afficher la liste des ssid"
)
async def list_ssid(request, network_slug: str, page_num: int = 1, page_size: int = 100) -> dict:
    network = request.network

    return await ssid_list_service(
        network=network,
        page_size=page_size,  
        page_num=page_num     
    )


@gdms.get(
    '/ssid/check/connexion/{network_slug}/',
    tags=['GDMS'],
    response=ResponseStatus,
    auth=PermissionsChecker(permissions=[PermissionsEnum.SSID_READ], owner=True, has_subscription=True),
    description="tester la connexion"
)
async def check_ssid_connexion(request, network_slug: str) -> dict:
    network = request.network

    return await ssid_check_connexion_service(
        network=network,
    )



@gdms.post(
    '/ssid/isolation/{network_slug}/',
    tags=['GDMS'],
    response=ResponseStatus,
    auth=PermissionsChecker(
        permissions=[PermissionsEnum.GDMS_UPDATE],
        owner=True,
        has_subscription=True,
    ),
    description="appliquer l'isolation"
)
async def ssid_isolation(request,network_slug:str, data: SsiIsolationSchemas) -> dict[str, str]:
    network = request.network

    return await isolation_ssid_service(
        network=network,
        enable=data.isolation
    )


# @gdms.patch(
#         '/gdms/ssid/update/{network_slug}/',
#         tags=['GDMS'],
#         response=GdmsOutSchemas,
#         description="faire la mise a jours d'un ssid gdms"
# )
# async def update_device(request) -> Gdms:
#     await ssid_update_service()




#------------------------------LES PROFILES -------------------------------#

@gdms.post(
        '/{network_slug}/profile-create/', 
        tags=["Routeurs Profile"],
        auth=PermissionsChecker(permissions=[PermissionsEnum.PROFIL_CREATE], owner=True, has_subscription=True),
        response=ProfilOutSchema, 
        description="creation des profil pour un microtik"
        )
def profile_create(request,data:ProfilInSchema, network_slug:str) -> Profil:
    network = request.network

    return create_profil_service(
        data=data.model_dump(),
        network=network
        )


@gdms.patch(
        '/{network_slug}/update-profile/{slug_profil}/', 
        tags=["Routeurs Profile"],
        auth=PermissionsChecker(permissions=[PermissionsEnum.PROFIL_UPDATE], owner=True, has_subscription=True),
        response=ProfilOutSchema,
        description="La mise a jour du profile microtik"
        )
def profile_update(request,data:ProfilUpdateSchema,slug_profil:str,network_slug:str) -> Profil:

    return update_profil_service(
        network=request.network,
        slug_profil=slug_profil, 
        data=data.model_dump(exclude_unset=True)
        )


@gdms.delete(
        '/{network_slug}/delete-profil/{slug_profil}/',
        tags=["Routeurs Profile"],
        auth=PermissionsChecker(permissions=[PermissionsEnum.PROFIL_DELETE], owner=True, has_subscription=True),
        response=ResponseStatus,
        description="Supprimer un profil"
        )
def delete_profil(request,slug_profil:str,network_slug:str) -> Profil:

    return delete_profil_service(
        network=request.network,
        profil_slug=slug_profil,
    )


@gdms.get(
        '/{network_slug}/list-profil/', 
        tags=["Routeurs Profile"],
        response= List[ProfilOutSchema],
        description="Afficher la liste des proles d'un microtik.",
        auth=None
        )
def list_profil(request,network_slug:str):
    # user = request.user 
    return profil_liste_service(
        network_slug=network_slug
        )




#-------------------------GESTION DES OWNERS ----------------------------------#

@gdms.post(
        "{network_slug}/owner/create/",
        tags=["Gestionnaire Network"],
        auth=[PermissionsChecker(permissions=[], owner=True)]
        )
def create_owner(request,data:CreateOwnerSchemas,network_slug:str):
    network = request.network
    return create_owner_service(
        network=network,
        owner_data=data.model_dump()
        )


@gdms.get(
        "{network_slug}/me/permissions/",
        tags=["Gestionnaire Network"],
        response=MyNetworkPermissionsOut,
        auth=[PermissionsChecker(owner=True)],
        summary="Mes permissions sur ce réseau (affichage des onglets du front)",
        description=(
            "Renvoie les codes de permission effectifs de l'utilisateur connecté sur ce réseau : "
            "groupes globaux + groupes de son NetworkOwner. Ce sont exactement les codes vérifiés "
            "par les endpoints. Un superuser reçoit toutes les permissions actives."
        ),
        )
def my_network_permissions(request, network_slug: str):
    from app.permissions.models import Permissions

    user = request.user
    network = request.network
    owner_network = get_network_owner(user, network)

    if user.is_superuser:
        codes = set(Permissions.objects.filter(is_active=True).values_list("code", flat=True))
    else:
        codes = get_user_permission_codes(user, network, owner_network=owner_network)

    return {
        "network_slug": network.slug,
        "network_name": network.name,
        "user_type": user.user_type,
        "is_superuser": user.is_superuser,
        "is_network_owner": owner_network is not None,
        "network_groups": list(owner_network.group_permissions.all()) if owner_network else [],
        "global_groups": list(user.custom_permission_groups.all()),
        "permissions": sorted(codes),
    }


@gdms.post(
        "{network_slug}/owner/add/",
        tags=["Gestionnaire Network"],
        response={200: InvitationOut, 201: InvitationOut},
        auth=[PermissionsChecker(permissions=[], owner=True)],
        summary="Inviter un utilisateur existant à gérer le réseau",
        description=(
            "L'utilisateur n'est plus ajouté directement : il reçoit une invitation (mail + "
            "GET /gdms/invitations/me/) qu'il accepte ou refuse. Renvoie 201 à la création, "
            "200 si une invitation est déjà en attente (le mail est renvoyé)."
        ),
        )
def add_owner(request,network_slug:str,data:AddOwnerSchemas):
    invitation, created = invite_owner(
        network=request.network,
        inviter=request.user,
        email=data.email,
    )
    return (201 if created else 200), invitation


@gdms.get(
        "{network_slug}/owner/invitations/",
        tags=["Gestionnaire Network"],
        response=List[InvitationOut],
        auth=[PermissionsChecker(permissions=[], owner=True)],
        summary="Invitations envoyées pour ce réseau",
        )
def network_invitations(request, network_slug: str, status: str | None = None):
    return list_network_invitations(request.network, status)


@gdms.post(
        "{network_slug}/owner/invitations/{invitation_slug}/cancel/",
        tags=["Gestionnaire Network"],
        response=InvitationOut,
        auth=[PermissionsChecker(permissions=[], owner=True)],
        summary="Annuler une invitation en attente",
        )
def network_invitation_cancel(request, network_slug: str, invitation_slug: str):
    return cancel_invitation(request.network, invitation_slug)


@gdms.get(
        "/invitations/me/",
        tags=["Invitations"],
        response=List[InvitationOut],
        auth=[PermissionsChecker()],
        summary="Mes invitations à gérer un réseau",
        description="Par défaut, seulement celles en attente (status=pending). status=all pour tout l'historique.",
        )
def my_network_invitations(request, status: str = "pending"):
    return my_invitations(request.user, None if status == "all" else status)


@gdms.post(
        "/invitations/{invitation_slug}/accept/",
        tags=["Invitations"],
        response=InvitationOut,
        auth=[PermissionsChecker()],
        summary="Accepter une invitation (vous devenez gérant du réseau)",
        )
def accept_network_invitation(request, invitation_slug: str):
    return respond_invitation(request.user, invitation_slug, accept=True)


@gdms.post(
        "/invitations/{invitation_slug}/decline/",
        tags=["Invitations"],
        response=InvitationOut,
        auth=[PermissionsChecker()],
        summary="Refuser une invitation",
        )
def decline_network_invitation(request, invitation_slug: str):
    return respond_invitation(request.user, invitation_slug, accept=False)


#-------------------- PERSONNALISATION DU PORTAIL HOTSPOT --------------------#

@gdms.get(
        "/hotspot/customization/list/",
        tags=["Hotspot"],
        response=HotspotRequestAdminListOut,
        auth=PermissionsChecker(),
        summary="Toutes les demandes de personnalisation (admin)",
        )
def list_hotspot_requests(
    request,
    page_num: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str = "",
    status: Literal["pending", "applied", "rejected"] | None = None,
):
    user = request.user
    if not user.is_superuser and user.user_type not in [User.ADMIN, User.OWNERSYSTEME]:
        raise HttpError(403, "Permission refusée")
    return list_requests(page_num=page_num, page_size=page_size, search=search, status=status)


@gdms.get(
        "/{network_slug}/hotspot/customization/",
        tags=["Hotspot"],
        response=HotspotCustomizationOut,
        auth=PermissionsChecker(owner=True, has_subscription=True),
        summary="Dernière demande de personnalisation du réseau (404 si aucune)",
        )
def get_hotspot_request(request, network_slug: str):
    return latest_request(request.network)


@gdms.post(
        "/{network_slug}/hotspot/customization/",
        tags=["Hotspot"],
        response={201: HotspotCustomizationOut},
        auth=PermissionsChecker(owner=True, has_subscription=True),
        summary="Demander une personnalisation du portail de connexion",
        )
def send_hotspot_request(
    request,
    network_slug: str,
    title: str = Form(""),
    description: str = Form(""),
    background_color: str = Form(""),
    text_color: str = Form(""),
    remove_image: bool = Form(False),
    image: UploadedFile | None = File(None),
):
    return 201, create_request(
        network=request.network,
        user=request.user,
        title=title,
        description=description,
        background_color=background_color,
        text_color=text_color,
        image=image,
        remove_image=remove_image,
    )


@gdms.patch(
        "{network_slug}/owner/remove/",
        tags=["Gestionnaire Network"],
        auth=[PermissionsChecker(permissions=[], owner=True)]
        )
def remove_owner(request,network_slug:str,data:AddOwnerSchemas):
    network = request.network

    return remove_owner_service(
        email=data.email,
        network=network
    )


# @gdms.post(
#         "{microtik_slug}/owner/add-group/{slug_group}/",
#         tags=["Gestionnaire Routeurs"],
#         auth=[PermissionsChecker(permissions=[], owner=True)]
#         )
# def add_owner_group(request,microtik_slug:str,data:AddOwnerGroup,slug_group:str):
#     microtik = request.microtik
#     return add_owner_group_service(
#         microtik=microtik,
#         slug_user=data.slug_user,
#         slug_group=slug_group
#     )


# @gdms.patch(
#         "{microtik_slug}/owner/remove-group/{slug_group}/",
#         tags=["Gestionnaire Routeurs"],
#         auth=[PermissionsChecker(permissions=[], owner=True)]
#         )
# def remove_group(request,data:AddOwnerGroup, microtik_slug:str,slug_group:str):
#     microtik = request.microtik
#     return remove_owner_group_service(
#         microtik=microtik,
#         slug=data.slug_user,
#         slug_group=slug_group
#     )





