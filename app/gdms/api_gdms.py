import asyncio
import hashlib
import json
import logging
import time
import os
import weakref
from typing import Any

from app.api_extern.baseService import BaseService
from app.utils.get_api import post_data, get_data, StatusRequest
from django.utils import timezone
from datetime import timedelta, datetime

logger = logging.getLogger(__name__)

# Marge de sécurité avant l'expiration annoncée par GWN (expires_in, en secondes).
TOKEN_EXPIRY_MARGIN_SECONDS = 300


class GdmsService(BaseService):
    def __init__(self):
        self.BASE_URL = os.getenv('GWN_DOMAIN','https://www.gwn.cloud')
        self.code = "GDMS"
        # Variable dédiée : "SECRET_KEY" est déjà la clé secrète de Django.
        self.secret_key = os.getenv("GWN_SECRET_KEY", "")
        self.app_id = os.getenv('APP_ID')
        self.admin_user_id = int(os.getenv("ADMIN_USER_ID"))
        self.organization_id = int(os.getenv("ORGANIZATION_ID"))
        self.template_network_id = int(os.getenv("TEMPLATE_NETWORK_ID"))

        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

    # ============================================================
    # URLS
    # ============================================================
    def urls(self, url: str) -> str | None:
        GWN_ENDPOINTS = {
            "token": "/oauth/token",
            "network_create": "/oapi/v1.0.0/network/create",
            "network_list": "/oapi/v1.0.0/network/list",
            "network_delete": "/oapi/v1.0.0/network/delete",
            "network_update": "/oapi/v1.0.0/network/update",
            "network_detail": "/oapi/v1.0.0/network/detail",
            "portal_list": "/oapi/v1.0.0/portal/list",
            "inventory_list": "/oapi/v1.0.0/inventory/list",
            "ap_move": "/oapi/v1.0.0/ap/move",
            "client_history": "/oapi/v1.0.0/client/history/list",
            "statistics_bandwidth": "/oapi/v1.0.0/statistics/bandwidth",
            "statistics_client": "/oapi/v1.0.0/statistics/client",
            "ap_add": "/oapi/v1.0.0/ap/add",
            "ap_list": "/oapi/v1.0.0/ap/list",
            "device_reset": "/oapi/v1.0.0/ap/reset",
            "device_reboot": "/oapi/v1.0.0/ap/reboot",
            "device_info": "/oapi/v1.0.0/ap/info",
            "device_delete": "/oapi/v1.0.0/ap/delete",
            "ssid_create": "/oapi/v1.0.0/ssid/create",
            "ssid_list": "/oapi/v1.0.0/ssid/list",
            "ssid_update": "/oapi/v1.0.0/ssid/update",
            "ssid_configuration": "/oapi/v1.0.0/ssid/configuration",
            "ssid_delete": "/oapi/v1.0.0/ssid/delete",
            "client_list": "/oapi/v1.0.0/client/list",
            "client_retrieve": "/oapi/v1.0.0/client/info",
            "client_block": "/oapi/v1.0.0/client/block",
            "client_online": "/oapi/v1.0.0/portal/monitor/list",
            "client_kick": "/oapi/v1.0.0/portal/kick",
            "client_pass": "/oapi/v1.0.0/portal/pass",
            "voucher_group_list": "/oapi/v1.0.0/voucher/list",
            "voucher_in_group": "/oapi/v1.0.0/voucher/vouchers/list",
            "voucher_renew": "/oapi/v1.0.0/voucher/vouchers/renew",
            "voucher_create": "/oapi/v1.0.0/voucher/save",
            "voucher_delete": "/oapi/v1.0.0/voucher/vouchers/delete",
            "delete_voucher_group": "/oapi/v1.0.0/voucher/delete",
            "voucher_status": "/oapi/v1.0.0/voucher/vouchers/states",
        }
        return f"{self.BASE_URL}{GWN_ENDPOINTS.get(url)}"

    def code_response(self, action: str, code: int) -> str | None:
        code_map = {
            'network': {
                50006: "(Permission refusée)",
                21004: "refus de clonage de l'identifiant réseau",
                21003: "le code pays du réseau est nul",
                21002: "le fuseau horaire du réseau est nul",
                20004: "le nom du réseau existe déjà",
                21000: "le nom du réseau est vide",
                20007: "le réseau actuel n'existe pas",
                21001: "l'identifiant du réseau est nul",
                20009: "le réseau a été supprimé",
                20010: "le réseau n'a pas d'autorité",
            },
            'app_device': {
                50101: "la version de l'appareil n'est pas prise en charge",
                30006: "erreur de mot de passe",
                30008: "le point d'accès n'existe pas",
                30012: "le point d'accès est déjà associé à un autre compte",
                30005: "le point d'accès est déjà associé au réseau actuel",
                50004: "erreur de service",
                50005: "paramètre invalide",
                47404: "le groupe d'appareils n'existe pas",
                19005: "paramètres manquants",
                20002: "le point d'accès est hors ligne",
                50007: "adresse MAC invalide",
            },
            'ssid': {
                70003: "l'identifiant SSID est vide",
                70005: "le SSID n'a pas d'autorité",
                70006: "le SSID n'existe pas !",
                70011: "bridge et NAT ne peuvent pas être activés en même temps",
                20004: "le nom du réseau existe déjà",
                20006: "n'a pas d'autorité dans ce réseau",
                21001: "l'identifiant du réseau est nul",
            },
            'client': {
                47404: "le groupe d'appareils n'existe pas",
                50005: "paramètre invalide",
                50007: "adresse MAC invalide",
                40001: "le client n'existe pas",
                50004: "erreur de service",
                40004: "longueur du client erronée, 0-64",
                50003: "échec de l'authentification",
                19001: "horodatage invalide",
            },
            'portal': {
                23001: "auth_type trop long (64 caractères max)",
                70006: "le SSID n'existe pas !",
                70005: "le SSID n'a pas d'autorité",
                30030: "le point d'accès n'est rattaché à aucune entreprise",
                30008: "le point d'accès n'existe pas",
                19005: "paramètres manquants",
                50007: "adresse MAC invalide",
                50005: "paramètre invalide",
                20010: "le réseau n'a pas d'autorité",
            },
            'voucher': {
                50005: "paramètre invalide",
                16024: "le voucher ne peut pas être supprimé lorsqu'il est en cours d'utilisation !",
                16016: "le voucher n'existe pas !",
                16032: "le nombre de vouchers dépasse la limite",
                16031: "erreur de format du mot de passe du voucher",
                16030: "le mot de passe du voucher est requis",
                16029: "le mot de passe du voucher existe déjà",
                16014: "le nom du groupe de vouchers existe déjà !",
                16013: "erreur d'échelle des minutes !",
                16012: "erreur d'échelle des heures !",
                16011: "erreur d'échelle des jours !",
                16010: "la durée effective ne peut pas être nulle !",
                16009: "la durée effective ne peut pas être vide !",
                16007: "les notes du voucher sont trop longues !",
                16006: "erreur d'échelle de validité du voucher !",
                16003: "erreur d'échelle du nombre d'appareils du voucher !",
                16002: "erreur de format du nom du voucher !",
                16001: "erreur d'échelle du numéro du voucher !",
            },
        }

        service = code_map.get(action)
        if not service:
            return None

        return service.get(code, 'une erreur inconue')

    def response(self, data: Any, status: bool = True, code: int | None = None) -> dict[str, Any]:
        result = {
            'status': status,
            'data': data
        }
        if code is not None:
            result['code'] = code
        return result

    # ============================================================
    # AUTH
    # ============================================================
    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = self._locks[loop] = asyncio.Lock()
        return lock

    def _invalidate_token(self) -> None:
        self._token = None
        self._token_expires_at = 0.0

    async def authentication(self) -> str | None:
        """Demande un token et le met en cache pour la durée annoncée par GWN (expires_in, en secondes, ~3 h)."""
        if not self.secret_key:
            raise ValueError("GWN_SECRET_KEY doit être défini dans l'environnement.")

        url = self.urls(url="token")

        params = {
            "grant_type": "client_credentials",
            "client_id": self.app_id,
            "client_secret": self.secret_key,
        }

        response = await get_data(url=url, params=params)

        if response.get("status") == StatusRequest.success.value:
            data = response.get("message") or {}
            token = data.get("access_token")
            if token:
                expires_in = int(data.get("expires_in") or 3600)
                self._token = token
                self._token_expires_at = time.time() + max(expires_in - TOKEN_EXPIRY_MARGIN_SECONDS, 60)
                return token
        return None


    async def get_token(self, force_refresh: bool = False) -> str | None:
        if not force_refresh and self._token and time.time() < self._token_expires_at:
            return self._token

        async with self._lock():
            if not force_refresh and self._token and time.time() < self._token_expires_at:
                return self._token
            self._invalidate_token()
            return await self.authentication()

    # ============================================================
    # SIGNATURE + REQUÊTE GÉNÉRIQUE
    # ============================================================
    async def signature(self, token: str, timestamp: str, payload: dict | None = None) -> str:
        params_str = (
            f"access_token={token}&"
            f"appID={self.app_id}&"
            f"secretKey={self.secret_key}&"
            f"timestamp={timestamp}"
        )

        if payload is not None:
            body_json_str = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            body_hash = hashlib.sha256(body_json_str.encode("utf-8")).hexdigest()
            string_to_sign = f"&{params_str}&{body_hash}&"
        else:
            string_to_sign = f"&{params_str}&"

        return hashlib.sha256(string_to_sign.encode("utf-8")).hexdigest().lower()


    async def send_request(self, url: str, payload: dict | None = None, action: str | None = None, _retry: bool = True) -> dict:
        timestamp = str(int(time.time() * 1000))

        try:
            token = await self.get_token()
        except ValueError as exc:
            return self.response(data=str(exc), status=False)

        if not token:
            return self.response(data=f'la requette token a echouer {token}',status=False)

        signature = await self.signature(token=token, timestamp=timestamp, payload=payload)

        query_url = (
            f"{url}?"
            f"access_token={token}&"
            f"appID={self.app_id}&"
            f"timestamp={timestamp}&"
            f"signature={signature}"
        )

        headers = {"Content-Type": "application/json;charset=UTF-8"}
        # Jamais le payload ni l'URL complète : ils contiennent les codes de vouchers
        # (`passwords`) et l'access_token. On ne journalise qu'un résumé.
        logger.debug(
            "GWN %s -> %s (champs : %s, codes : %s)",
            action, url,
            sorted(payload) if isinstance(payload, dict) else type(payload).__name__,
            len(payload.get("passwords") or []) if isinstance(payload, dict) else 0,
        )

        json_payload = (
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            if payload is not None
            else None
        )

        response = await post_data(url=query_url, payload=json_payload, headers=headers,is_data=True)
        if response.get("status") != StatusRequest.success.value:
            # Token expiré/invalide (HTTP 401) : on en redemande un et on rejoue l'appel une fois.
            if _retry and "401" in str(response.get("message")):
                self._invalidate_token()
                return await self.send_request(url=url, payload=payload, action=action, _retry=False)
            return self.response(data=f'{response}', status=False)

        msg = response.get("message") or {}
        logger.debug("GWN %s <- retCode %s", action, msg.get("retCode") if isinstance(msg, dict) else None)
        if msg:
            r_code = msg.get("retCode")
            if r_code == 0:
                return self.response(data=msg.get('data'), status=True)

            translated = self.code_response(action=action, code=r_code)
            if not translated or translated == 'une erreur inconue':
                translated = msg.get("msg") or f"erreur GWN (retCode {r_code})"
            return self.response(data=translated, status=False, code=r_code)

        
        return self.response(data=f'une erreur inconue {response}',status=False)

    # ============================================================
    # 1. NETWORKS
    # ============================================================
    async def create_network(self, network_name: str) -> int | None:
        admin_user_id = self.admin_user_id
        organization_id = self.organization_id
        url = self.urls(url="network_create")

        payload = {
            "networkName": network_name,
            "country": "GN",
            "timezone": "Etc/GMT",
            "networkAdministrators": [int(admin_user_id)],
            "organizationId": int(organization_id),
            "cloneNetworkId": self.template_network_id,
        }

        res = await self.send_request(url=url, payload=payload,action='network')
        if res.get("status"):
            id = res.get("data")
            return id
        return res


    async def list_networks(self, page_num: int = 1, page_size: int = 100) -> dict:
        url = self.urls(url="network_list")
        payload = {"pageNum": page_num, "pageSize": page_size}
        return await self.send_request(url=url, payload=payload,action='network')


    async def update_network(self,network_id:int,network_name:str) -> dict:
        admin_user_id = self.admin_user_id
        organization_id = self.organization_id

        url = self.urls(url='network_update')
        payload = {
                "id": network_id,
                "networkName": network_name,
                "country": "GN",
                "timezone": "Etc/GMT",
                "networkAdministrators": [int(admin_user_id)],
                "organizationId": int(organization_id),
            }

        return await self.send_request(url=url, payload=payload,action='network')


    async def delete_nework(self,network_id:int) -> dict:
        url = self.urls(url='network_delete')
        payload = {
            'id': network_id
        }
        return await self.send_request(url=url, payload=payload, action='network')


    async def get_network(self, network_id: int) -> dict:
        """Détail d'un réseau : nom, pays, fuseau, administrateurs (networkAdmins)."""
        return await self.send_request(url=self.urls(url="network_detail"), payload={"id": network_id}, action='network')


    async def list_portals(self, network_id: int) -> dict:
        """Portails captifs du réseau : data = {"result": [{"id", "name"}]}. L'id sert à create_ssid."""
        return await self.send_request(url=self.urls(url="portal_list"), payload={"networkId": network_id}, action='ssid')


    async def list_inventory(self, network_id: int) -> dict:
        """Bornes réclamées par le compte : modèle, MAC, n° de série, réseau, dernière connexion (lastSeenTime)."""
        return await self.send_request(url=self.urls(url="inventory_list"), payload={"networkId": network_id}, action='app_device')


    # ============================================================
    # 2. DEVICES / AP
    # ============================================================
    async def device_add_ap(self, network_id: int, mac: str, password: str, name: str) -> str:
        url = self.urls(url="ap_add")
        payload = {
            "networkId": network_id,
            "name": name,
            "password": password,
            # "mac": mac.upper(),
            "mac": mac,
        }

        return await self.send_request(url=url, payload=payload,action='app_device')


    async def device_list_aps(self, network_id: int, page_num: int = 1, page_size: int = 100) -> dict:
        url = self.urls(url="ap_list")
        payload = {
            "networkId": network_id,
            "pageNum": page_num,
            "pageSize": page_size,
        }
        return await self.send_request(url=url, payload=payload, action='app_device')


    async def device_reboot_aps(self, network_id: int, mac_list: list) -> str:
        url = self.urls(url="device_reboot")
        payload = {"mac": mac_list}  # la doc GWN attend "mac" (liste), pas "macs"
        return await self.send_request(url=url, payload=payload,action="app_device")


    async def device_info(self, network_id: int, mac_list: list | None = None) -> dict:
        url = self.urls(url="device_info")
        payload = {"mac": mac_list or []}  # la doc GWN attend "mac" (liste), pas "macs"
        return await self.send_request(url=url, payload=payload, action="app_device")


    async def device_reset_aps(self, mac_list: list) -> dict:
        """Remise à zéro usine des bornes (irréversible). Code 20002 si la borne est hors ligne."""
        return await self.send_request(url=self.urls(url="device_reset"), payload={"mac": mac_list}, action="app_device")


    async def device_move_aps(self, mac_list: list, target_network_id: int) -> dict:
        """Déplace des bornes vers un autre réseau du compte."""
        payload = {"mac": mac_list, "networkId": str(target_network_id)}
        return await self.send_request(url=self.urls(url="ap_move"), payload=payload, action="app_device")


    async def device_delete(self,mac_list:list) -> dict:
        url = self.urls(url='device_delete')
        payload = {
            'mac': mac_list
        }
        return await self.send_request(url=url, payload=payload,action="app_device")


    # ============================================================
    # 3. SSIDs
    # ============================================================
    async def create_ssid(self, network_id: int, ssid_name: str, portal_id: int | None = None) -> dict:
        """
        Crée un SSID ouvert avec portail captif.
        Les portails sont propres à chaque réseau : portal_id doit venir de list_portals(network_id).
        Sans portal_id, le premier portail du réseau est utilisé.
        Sans portail trouvé, rien n'est créé (un SSID ouvert sans portail donnerait un accès gratuit).
        """
        url = self.urls(url="ssid_create")

        if not portal_id:
            portals = await self.list_portals(network_id)
            result = ((portals.get("data") or {}).get("result") or []) if portals.get("status") else []
            if not result:
                return self.response(data="Aucun portail captif trouvé pour ce réseau : SSID non créé.", status=False)
            portal_id = result[0]["id"]

        payload = {
            "networkId": network_id,
            "ssidSsid": ssid_name,
            "bindMacs": [],
            "ssidSecurityType": 0,          # 0 = Open
            "ssidPortalEnable": 1,          # 1 = Portail captif actif (obligatoire)
            "ssidPortalPolicy": int(portal_id),
            "scheduleId": 0,                # Toujours actif
            "ssidMacFiltering": 0,
            "ssidMaclistWhites": [],
            "ssidMaclistBlacks": [],
        }
        response = await self.send_request(url=url, payload=payload,action="ssid")
        return response


    async def list_network_ssids(self, network_id: int, page_num: int = 1, page_size: int = 10) -> dict:
        """Récupère la liste des SSIDs d'un réseau donné avec leurs états."""
        url = self.urls(url="ssid_list") 
        
        payload = {
            "networkId": network_id,
            "pageNum": page_num,
            "pageSize": page_size
        }
    
        response_data = await self.send_request(url=url, payload=payload, action="ssid")
        return response_data


    async def get_ssid_configuration(self, ssid_id: int) -> dict:
        """Configuration complète d'un SSID (nom, sécurité, ssidPortalEnable, ssidPortalPolicy...)."""
        return await self.send_request(url=self.urls(url="ssid_configuration"), payload={"id": ssid_id}, action="ssid")


    async def setup_cloned_network_ssid(
        self,
        network_id: int,
        ssid_name: str,
        portal_name: str = "TEMPLATE_PORTAIL_POLICIE",
    ) -> dict:
        """
        Après un clone (create_network avec cloneNetworkId) : renomme l'unique SSID du réseau,
        le passe en ouvert et active le portail captif recopié par le clone.

        Pourquoi une seconde requête : network/create n'accepte aucun champ SSID et ne renvoie que {"id"}.
        Le clone recopie le SSID du modèle tel quel (même nom, même sécurité, portail tel qu'il est sur le modèle).
        Le portail est aussi recopié, mais avec un NOUVEL id : on le relit avec list_portals.

        Succès : data = {"ssid_id": ..., "portal_id": ...}.
        """
        # 1. Le SSID cloné : un seul, celui du modèle. Petite relance si GWN n'a pas fini le clone.
        ssid = None
        for _ in range(3):
            res = await self.list_network_ssids(network_id, page_size=10)
            items = ((res.get("data") or {}).get("result") or []) if res.get("status") else []
            if items:
                ssid = items[0]
                break
            await asyncio.sleep(1)
        if not ssid:
            return self.response(data="Aucun SSID trouvé sur le réseau cloné.", status=False)

        # 2. Le portail recopié par le clone (id différent pour chaque réseau).
        res = await self.list_portals(network_id)
        portals = ((res.get("data") or {}).get("result") or []) if res.get("status") else []
        portal = next((p for p in portals if p.get("name") == portal_name), portals[0] if portals else None)
        if not portal:
            # Sans portail, un SSID ouvert donnerait un accès gratuit : on ne touche à rien.
            return self.response(data="Aucun portail captif sur le réseau cloné : SSID non modifié.", status=False)

        # 3. Une seule mise à jour : nom + réseau ouvert + portail captif.
        # ssidRemark, ssidWpaKey et bindMacs sont exigés par GWN (sinon : 70034 "ssid remark format error").
        payload = {
            "id": ssid["id"],
            "networkId": network_id,
            "ssidSsid": ssid_name,
            "ssidRemark": "",
            "ssidEnable": 1,
            "ssidEncryption": 4,                    # 4 = OPEN : l'accès est contrôlé par le portail
            "ssidWpaKey": "",
            "bindMacs": [],
            "ssidPortalEnable": "1",                # chaînes, comme l'indique la doc GWN
            "ssidPortalPolicy": str(portal["id"]),
        }
        res = await self.send_request(url=self.urls(url="ssid_update"), payload=payload, action="ssid")
        if res.get("status"):
            res["data"] = {"ssid_id": ssid["id"], "portal_id": portal["id"]}
        return res


    async def delete_ssid(self, ssid_id: int) -> dict:
        return await self.send_request(url=self.urls(url="ssid_delete"), payload={"id": ssid_id}, action="ssid")


    # Réglages renvoyés à chaque ssid/update : GWN met à null ceux qu'on omet.
    # La valeur est celle d'un SSID sain, utilisée seulement si GWN n'en a plus.
    SSID_DEFAULTS = {
        "ssidSsidHidden": 0,
        "ssidBridgeEnable": 0,
        "ssidClientIPAssignment": 0,
        "ssidVoiceEnterprise": 0,
        "ssid11V": 1,
        "ssid11R": 0,
        "ssid11K": 1,
        "ssidDtimPeriod": 1,
        "ssidMcastToUcast": 0,
        "ssidProxyarp": 1,
        "ssidStaIdleTimeout": 300,
        "ssidBms": 0,
    }
    # ssid/configuration renvoie un libellé, ssid/update attend un nombre.
    SSID_ISOLATION_MODES = {"radio": 0, "internet": 1, "gateway": 2}
    SSID_OPEN = 4

    async def _network_macs(self, network_id: int) -> list[str] | None:
        """MAC de toutes les bornes du réseau, ou None si GWN n'a pas répondu."""
        macs, page_num, page_size = [], 1, 100
        while True:
            res = await self.device_list_aps(network_id, page_num=page_num, page_size=page_size)
            if not res.get("status"):
                return None
            data = res.get("data")  # "" quand le réseau n'a aucune borne
            items = data if isinstance(data, list) else (data.get("result") or []) if isinstance(data, dict) else []
            macs += [ap["mac"] for ap in items if ap.get("mac")]
            if len(items) < page_size:
                return macs
            page_num += 1

    async def _change_ssid(self, network_id: int, ssid_id: int, **changes) -> dict:
        """
        Modifie seulement `changes` sur un SSID, en renvoyant tout le reste à l'identique.

        ssid/update remplace la configuration : `bindMacs: []` détache toutes les bornes (elles
        n'émettent plus) et les réglages omis passent à null. On relit donc l'état réel avant d'écrire,
        et on n'écrit rien si la lecture échoue.
        """
        ssids = await self.list_network_ssids(network_id, page_size=100)
        if not ssids.get("status"):
            return ssids
        items = (ssids.get("data") or {}).get("result") or []
        ssid = next((s for s in items if str(s.get("id")) == str(ssid_id)), None)
        if not ssid:
            return self.response(data="SSID introuvable sur ce réseau : rien n'a été modifié.", status=False)

        res = await self.get_ssid_configuration(ssid_id)
        if not res.get("status"):
            return res
        config = (res.get("data") or {}).get("configuration") or {}
        if isinstance(config, str):
            config = json.loads(config)

        macs = await self._network_macs(network_id)
        if macs is None:
            return self.response(data="Bornes du réseau illisibles : SSID non modifié.", status=False)

        encryption = config.get("ssidEncryption")
        if encryption is None:
            encryption = ssid.get("securityMode")
        wpa_key = config.get("ssidWpaKey") or ""
        if encryption != self.SSID_OPEN and not wpa_key:
            # Envoyer une clé vide transformerait un SSID protégé en réseau ouvert.
            return self.response(data="SSID protégé dont la clé est illisible : rien n'a été modifié.", status=False)

        payload = {
            "id": ssid_id,
            "networkId": network_id,
            "ssidSsid": ssid.get("ssidName"),
            "ssidRemark": ssid.get("ssidRemark") or "",
            "ssidEnable": ssid.get("wifiEnabled"),
            "ssidEncryption": encryption,
            "ssidWepKey": config.get("ssidWepKey") or "",
            "ssidWpaKey": wpa_key,
            "bindMacs": macs,
            "ssidTimedClientPolicy": config.get("ssidTimedClientPolicy") or 0,
            "ssidIsolation": ssid.get("clientIsolationEnabled") or 0,
            "ssidMacFiltering": ssid.get("macFilteringEnabled") or 0,
        }
        for field, default in self.SSID_DEFAULTS.items():
            value = config.get(field)
            payload[field] = default if value is None else value

        mode = config.get("ssidIsolationMode")
        if payload["ssidIsolation"] and mode is not None:
            payload["ssidIsolationMode"] = self.SSID_ISOLATION_MODES.get(mode, mode)

        # Le portail se lit dans ssid/list : la configuration le met à null sur un SSID désactivé.
        if ssid.get("portalEnabled"):
            if not config.get("ssidPortalPolicy"):
                return self.response(data="Portail captif illisible : SSID non modifié.", status=False)
            payload["ssidPortalEnable"] = "1"
            payload["ssidPortalPolicy"] = str(config["ssidPortalPolicy"])

        payload.update(changes)
        return await self.send_request(url=self.urls(url="ssid_update"), payload=payload, action="ssid")


    async def update_ssid(
        self,
        network_id: int,
        ssid_id: int,
        new_name: str | None = None,
        current_ssid_name: str = "",
    ) -> dict:
        """Renomme un SSID."""
        name = new_name or current_ssid_name
        return await self._change_ssid(network_id, ssid_id, **({"ssidSsid": name} if name else {}))


    async def block_unblock_ssid(
        self,
        network_id: int,
        ssid_id: int,
        current_ssid_name: str = "",
        block: bool = True,
    ) -> dict:
        """
        Coupe ou rétablit un SSID, sans toucher à son nom, ses bornes ni son portail.
        Le déblocage rattache toutes les bornes du réseau, même détachées par un ancien blocage.
        `current_ssid_name` n'est plus utilisé : le nom réel est relu sur GWN.
        """
        return await self._change_ssid(network_id, ssid_id, ssidEnable=0 if block else 1)


    async def set_client_isolation(
        self,
        network_id: int,
        ssid_id: int,
        ssid_name: str = "",
        enable: bool = True,
    ) -> dict:
        """Active ou coupe l'isolation des clients. `ssid_name` n'est plus utilisé."""
        changes = {"ssidIsolation": 1, "ssidIsolationMode": 1} if enable else {"ssidIsolation": 0, "ssidIsolationMode": 0}
        return await self._change_ssid(network_id, ssid_id, **changes)


    # ============================================================
    # 4. CLIENTS
    # ============================================================
    async def list_clients(
            self, network_id: int, page_num: int = 1, 
            page_size: int = 100,start_at:str|None=None,
            end_date:str | None = None ) -> dict:

        yesterday = timezone.now() - timedelta(days=100)
        now = timezone.now()
        timestamp_ms = int(now.timestamp() * 1000)
        yesterday_ms = int(yesterday.timestamp() * 1000)
        
        url = self.urls(url="client_list")
        payload = {
            "networkId": network_id,
            "pageNum": page_num,
            "pageSize": page_size,
            "type": "desc",
            "order": "ip",
            # "search": "ap",
            # "endDate":  yesterday_ms,
            # "startDate": timestamp_ms
        }
        return await self.send_request(url=url, payload=payload,action="client")


    async def block_disblock_client(self, network_id: int, client_id: str, enable: bool = True) -> str:
        url = self.urls(url="client_block")
        payload = {
            "block": 0 if enable else 1,
            "clientId": client_id,
            "networkId": network_id,
        }
        return await self.send_request(url=url, payload=payload,action="client")


    async def client_retrieve(self, network_id: int, client_id: str) -> dict:
        url = self.urls(url="client_retrieve")
        payload = {"clientId": client_id, "networkId": network_id}
        return await self.send_request(url=url, payload=payload,action="client")


    async def list_clients_history(
        self,
        network_id: int,
        page_num: int = 1,
        page_size: int = 20,
        search: str = "",
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> dict:
        """Historique des clients (filtre sur lastSeen si start_time et end_time, en millisecondes)."""
        payload = {
            "networkId": network_id,
            "pageNum": page_num,
            "pageSize": page_size,
            "search": search,
            "type": "desc",
            "order": "clientId",
        }
        if start_time is not None and end_time is not None:
            payload.update({"startTime": start_time, "endTime": end_time})
        return await self.send_request(url=self.urls(url="client_history"), payload=payload, action="client")


    async def get_bandwidth_statistics(self, network_id: int, period: int = 1, ssid_id: str = "all_ssid") -> dict:
        """Débit du réseau. period : 0 = 2 h, 1 = 1 jour, 2 = 1 semaine, 3 = 1 mois. data = {rxBandwidth, txBandwidth, time}."""
        payload = {"networkId": network_id, "type": period, "ssidId": ssid_id}
        return await self.send_request(url=self.urls(url="statistics_bandwidth"), payload=payload, action="client")


    async def get_client_statistics(self, network_id: int, period: int = 1, ssid_id: str = "all_ssid") -> dict:
        """Nombre de clients du réseau sur la période (mêmes valeurs de period que get_bandwidth_statistics)."""
        payload = {"networkId": network_id, "type": period, "ssidId": ssid_id}
        return await self.send_request(url=self.urls(url="statistics_client"), payload=payload, action="client")


    async def get_online_guests(self, network_id: int, page_num: int = 1, page_size: int = 20) -> dict:
        """
        Récupère la liste des invités actuellement connectés au portail captif.
        
        """
        url = self.urls(url='client_online')
                
        payload = {
            "networkId": network_id,
            "pageNum": page_num,
            "pageSize": page_size,
            "order": "loginTimeStr",
            "type": "descending"
        }
                    
        response = await self.send_request(url=url,payload=payload, action="client")
        return response


    async def kick_guest(self, ap_mac: str, client_mac: str, ssid_name: str) -> dict:
        """
        Expulse (déconnecte) un client spécifique d'une borne Wi-Fi (AP).
        """
        url = self.urls(url='client_kick')
        
        payload = {
            "mac": ap_mac,           
            "client_mac": client_mac, 
            "ssid_name": ssid_name   
        }
        
        response = await self.send_request(url=url,payload=payload,action="client")
        return response


    async def pass_guest(
        self,
        ap_mac: str,
        client_mac: str,
        ssid_name: str,
        auth_type: str = "",
        start_use_time: int | None = None,
        end_use_time: int | None = None,
    ) -> dict:
        """
        Autorise un client sur le portail captif sans voucher (POST /portal/pass).

        - ap_mac / client_mac : MAC de la borne et du client, avec ou sans « : », casse libre.
        - ssid_name : nom exact du SSID sur GWN (pas le nom du réseau en base).
        - auth_type : libellé libre (0-64 caractères), ex. « djanto ».
        - start_use_time / end_use_time : timestamps en millisecondes (13 chiffres).
          None => champ vide, GWN applique alors sa valeur par défaut.
        """
        if len(auth_type) > 64:
            return self.response(data="auth_type trop long (64 caractères max)", status=False, code=23001)

        url = self.urls(url="client_pass")
        payload = {
            "mac": ap_mac,
            "client_mac": client_mac,
            "ssid_name": ssid_name,
            "auth_type": auth_type,
            "start_use_time": str(start_use_time) if start_use_time is not None else "",
            "end_use_time": str(end_use_time) if end_use_time is not None else "",
        }

        return await self.send_request(url=url, payload=payload, action="portal")


    # ============================================================
    # 5. VOUCHERS
    # ============================================================
    async def list_group_voucher(self, network_id: int, page_num: int, page_size: int,search:str) -> dict:
        url = self.urls(url="voucher_group_list")
        payload = {
            "search": search,
            "order": "createTimeStr",
            "pageNum": page_num,
            "pageSize": page_size,
            "networkId": network_id,
        }
        return await self.send_request(url=url, payload=payload,action="voucher")


    async def list_voucher_in_group(self, search:str,group_id:int,network_id:int, page_num:int=1,page_size:int=1000) -> dict[str,str]:
        url = self.urls(url='voucher_in_group')
        payload = {
                "search": search or "",
                "order": "",
                "type": "desc",
                "pageNum": page_num,
                "pageSize": page_size,
                "filter": {
                    "state": ""
                },
                "groupId": group_id,
                "networkId": network_id
            }

        return await self.send_request(url=url,payload=payload,action='voucher')


    async def create_vouchers(
        self,
        network_id: int,
        upRate: int,
        downRate: int,
        name: str = "Lot_Vouchers1",
        count: int = 1,
        effect_duration_map: dict | None = None,
        max_devices: int = 1,
        expiration_days: int = 30,
        length: int = 8,
        voucher_format: int = 2,
        codes: list = []
    ) -> dict:
        url = self.urls(url="voucher_create")

        if effect_duration_map is None:
            effect_duration_map = {'d': 0, 'h': 0, 'm': 30}

        payload = {
            "networkId": network_id,
            "name": name,
            "vocherNum": count,
            "upRate": upRate,
            "downRate": downRate,
            "deviceNum": max_devices,
            "expiration": expiration_days,
            "effectDurationMap": effect_duration_map,
            "voucherType": 1,
            "passwords": codes,
            "voucherLength": length,
            "voucherFormat": voucher_format,
            "usageLimitType": 0,
        }
        return await self.send_request(url=url, payload=payload,action="voucher")


    async def renew_voucher(self,network_id:int,voucher_id:int) -> dict[str,str]:
        url = self.urls(url='voucher_renew')
        payload = {
            "networkId": network_id,
            "id": voucher_id
        }

        return await self.send_request(url=url, payload=payload, action='voucher')


    async def delete_voucher(self, network_id: int, voucher_id: int) -> dict:
        url = self.urls(url="voucher_delete")
        payload = {"id": voucher_id, "networkId": network_id}
        return await self.send_request(url=url, payload=payload,action="voucher")


    async def delete_voucher_group(self, network_id: int, group_id: list) -> dict:
        url = self.urls(url="delete_voucher_group")
        payload = {
            "groupIds": group_id, 
            "networkId": network_id
            }
        return await self.send_request(url=url, payload=payload,action="voucher")



gdms_service = GdmsService()


##########################################################
# POUR LES TASKS
#########################################################

async def provision_gdms(
        network_name:str, 
        mac:str, 
        ap_password:str, 
        device_name:str, 
        ssid_name:str,
        subwg_slug:str
        ):
    
    service = GdmsService()
    subscription = await SubscriptionWG.objects.filter(slug=subwg_slug).afirst()

    network_id = None 

    if not subscription.gdms_network_id:
        network_id = await service.create_network(network_name=network_name)
        subscription.gdms_network_id = network_id
        await subscription.asave(update_fields=['gdms_network_id'])
    else: 
        network_id = subscription.gdms_network_id

    if not subscription.device_name:
        await service.device_add_ap(
            network_id=network_id,
            mac=mac,
            password=ap_password,
            name=device_name,
        )
        subscription.device_name = device_name
        await subscription.asave(update_fields=['device_name'])

    ssid_id = await service.create_ssid(
        network_id=network_id,
        ssid_name=ssid_name
    )
    subscription.gdms_site_id = ssid_id
    await subscription.asave(update_fields=["gdms_site_id"])

    return {"network_id": network_id, "ssid_id": ssid_id}