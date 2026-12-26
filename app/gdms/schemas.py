from ninja.schema import Schema
from ninja import ModelSchema, Field
from typing import Annotated
from pydantic import StringConstraints
from decimal import Decimal
from typing import List
from enum import Enum
from app.users.schemas import UserOwnerOutSchema
from app.permissions.schemas import PermissionGroupsList
from datetime import date
from app.subscriptions.schemas import ConfigurationInSchema
from datetime import datetime, date

class ProfilDuratinEnum(str,Enum):
    MINUTES = "m"
    HOURS = "h"
    DAYS = "d"

class StatusEnum(str,Enum):
    DISABLE = "disable"
    ACTIVE = "active"

class Cureency(str,Enum):
    GNF = "gnf"



class NetworkRateLimit(str, Enum):
    BRONZE_MIN = "256k/512k"
    BRONZE_MAX = "512k/1M"
    SILVER_MIN = "1M/2M"
    SILVER_MAX = "2M/4M"
    GOLD_MIN = "4M/8M"
    GOLD_MAX = "5M/10M"
    PLATINUM = "10M/20M"
    ULTRA = "20M/50M"
    BUSINESS = "50M/100M"
    UNLIMITED = "0/0"

class CurrencyEnum(str, Enum):
    GNF = "gnf"

#------------------PROFIL------------------#

class ProfilBase(Schema):
    name: str
    rate_limit : NetworkRateLimit 
    shared_users: int 
    price: Decimal
    currency: CurrencyEnum


class ProfilOutSchema(ProfilBase):
    slug:str
    # status: str

    model_config = {"from_attributes": True}


class ProfilUpdateSchema(ProfilBase):
    name: str | None = None
    rate_limit : NetworkRateLimit | None = None
    shared_users: int | None = None
    currency: str | None = None
    price: str | None = None
    type_session: ProfilDuratinEnum | None = None
    duration: int | None = None 


class ProfilInSchema(ProfilBase):
    type_session : ProfilDuratinEnum
    duration : int



#--------------Network------------------#

class NetworkWithProfil(Schema):
    slug: str 
    name: str
    profils: list[ProfilOutSchema]

    model_config = {"from_attributes": True}

class NetworkBaseCreateSchemas(Schema):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            pattern=r"^[A-Za-z0-9 _\-]+$", 
            min_length=2, 
            max_length=30
            )
    ]
    description: str
    
class NetworkInSchemas(Schema):
    network: NetworkBaseCreateSchemas
    configuration: ConfigurationInSchema

class NetworkUpdateSchemas(Schema):
    name: str
    description: str 
    

from pydantic import ConfigDict

class NetworkOutSchemas(Schema):
    slug: str
    name: str
    description: str | None = None
    status: StatusEnum | None = None

    model_config = ConfigDict(from_attributes=True)
    

class NetworkRetrieveSchemas(Schema):
    slug: str
    name: str
    description: str | None = None
    network_id: int | str | None = None
    site_id: str | None = None
    set_isloation: bool
    commission_rate: Decimal
    wallet_balance: Decimal
    admin_blocked: bool
    subscription_at: date | None = None
    subscription_expire_at: date | None = None
    subscription: bool
    days_remaining: int
    configuration_paid:bool
    status: str
    created_at: datetime
    gdms_network: list['GdmsOutInNetwork'] = []
    profils: list['ProfilOutSchema'] = []
    network_owners: list['OwnerNetworkOutInNetworkSchemas'] = []

    model_config = ConfigDict(from_attributes=True)


class CheckNetworkName(Schema):
    name: str


#----------------Owner network-----------------#

class OwnerNetworkOutInNetworkSchemas(Schema):
    user: UserOwnerOutSchema | None = None
    group_permissions: list[PermissionGroupsList] = []

    model_config = ConfigDict(from_attributes=True)

#-----------------Gdms---------------------#
class GdmsBaseSchema(Schema):
    slug: str
    description: str 
    gdms_site_id: str 
    mac_address: str 
    serial_number: str 
    is_online: bool
    status: StatusEnum

    class Config: 
        from_attributes = True


class GdmsOutInNetwork(GdmsBaseSchema):
    description: str | None = None
    serial_number: str | None = None
    gdms_site_id: str | None = None
    mac_address: str | None = None


class GdmsOutSchemas(GdmsOutInNetwork):
    network : NetworkOutSchemas



class GdmsInSchemas(Schema):
    mac: str 
    password: str
    description: str 
    # newtwork_slug: str


class GdmsRebootSchemas(Schema):
    mac: list[str]


class GdmsDeviceBlockSchemas(Schema):
    gdms_slug: str

class SsiIsolationSchemas(Schema):
    isolation: bool

class ResponseStatus(Schema):
    status: str
    message: str


class DeviceStatusOutSchema(Schema):
    """État en direct d'une borne sur GWN Cloud."""
    status: str
    message: str
    mac: str
    name: str | None = None
    online: bool
    clients: int = 0


#---------------- SSID -----------------------
class SsidOutSchema(Schema):
    """Un SSID (réseau WiFi) tel que retourné par l'API."""
    id: int
    ssidName: str
    ssidRemark: str | None = None
    wifiEnabled: int          # 0 ou 1
    vlanId: str | None = None
    onlineDevices: int
    scheduleEnabled: int
    portalEnabled: int
    securityMode: int
    macFilteringEnabled: int
    clientIsolationEnabled: int


class SsidListOutSchema(Schema):
    """Réponse paginée de la liste des SSIDs."""
    result: list[SsidOutSchema]
    total: int
    pages: int
    pageSize: int
    pageNum: int


#------------- DEVICE ------------------------

class ApOutSchema(Schema):
    """Un point d'accès (AP) tel que retourné par l'API GDMS."""
    status: int                          
    apType: str
    mac: str
    name: str | None = ""
    ip: str | None = None
    upTime: int | None = None         
    usage: int
    upload: int
    download: int
    channel: int | None = None
    channel5g: int | None = None
    clients: int
    lastFwVersion: str | None = None
    versionFirmware: str | None = None
    networkId: int
    siteId: int
    ipv6: str | None = None
    longitude: str | None = None      
    latitude: str | None = None       
    remarks: str | None = None
    additionalRemarks: str | None = None


class ApListOutSchema(Schema):
    """Réponse paginée de la liste des APs."""
    result: list[ApOutSchema]
    offline: int
    total: int
    totalPage: int
    online: int
    currentPage: int

#------------------------- Invitations de gérants -------------------------#

class InvitationOut(Schema):
    slug: str
    status: str
    network_slug: str
    network_name: str
    invited_email: str
    invited_name: str
    invited_by_name: str | None = None
    sent_at: datetime
    expires_at: datetime
    responded_at: datetime | None = None

    @staticmethod
    def resolve_network_slug(obj):
        return obj.network.slug

    @staticmethod
    def resolve_network_name(obj):
        return obj.network.name

    @staticmethod
    def resolve_invited_email(obj):
        return obj.invited_user.email

    @staticmethod
    def resolve_invited_name(obj):
        return obj.invited_user.get_username

    @staticmethod
    def resolve_invited_by_name(obj):
        return obj.invited_by.get_username if obj.invited_by else None


#------------------- Personnalisation du portail hotspot -------------------#

class HotspotCustomizationOut(Schema):
    slug: str
    title: str | None = None
    description: str | None = None
    background_color: str
    text_color: str
    image_url: str | None = None
    status: str
    admin_note: str | None = None
    created_at: datetime
    updated_at: datetime = Field(..., alias="update_at")

    @staticmethod
    def resolve_title(obj):
        return obj.title or None

    @staticmethod
    def resolve_description(obj):
        return obj.description or None

    @staticmethod
    def resolve_image_url(obj, context):
        return context["request"].build_absolute_uri(obj.image.url) if obj.image else None


class HotspotRequestAdminOut(HotspotCustomizationOut):
    network_slug: str = Field(..., alias="network.slug")
    network_name: str = Field(..., alias="network.name")
    requested_by: str | None = None

    @staticmethod
    def resolve_requested_by(obj):
        return obj.requested_by.get_username if obj.requested_by else None


class HotspotRequestAdminListOut(Schema):
    result: list[HotspotRequestAdminOut]
    total: int
    totalPage: int
    currentPage: int


#------------------- Permissions de l'utilisateur connecté -------------------#

class MyPermissionGroupOut(Schema):
    slug: str
    name: str


class MyNetworkPermissionsOut(Schema):
    network_slug: str
    network_name: str
    user_type: str
    is_superuser: bool
    is_network_owner: bool = Field(..., description="L'utilisateur a une ligne NetworkOwner sur ce réseau")
    network_groups: List[MyPermissionGroupOut] = Field(..., description="Groupes rattachés au NetworkOwner")
    global_groups: List[MyPermissionGroupOut] = Field(..., description="Groupes globaux de l'utilisateur")
    permissions: List[str] = Field(..., description="Codes effectifs (globaux + réseau), triés")
