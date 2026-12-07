"""
Client de l'Open API Ruijie Cloud (même rôle que GdmsService pour GWN Cloud).

Configuration (.env) :
    RUIJIE_BASE_URL    région du compte, ex. https://cloud-eu.ruijienetworks.com
                       (un compte n'existe que sur sa région : ailleurs -> "Login failed")
    RUIJIE_APP_ID      AppID de l'espace développeur Ruijie
    RUIJIE_APP_SECRET  Secret associé

Toutes les méthodes publiques renvoient le même format que GdmsService :
    {"status": True,  "data": <contenu utile>}
    {"status": False, "data": <message d'erreur>, "code": <code Ruijie ou None>}

Vocabulaire Ruijie -> projet :
    group (type BUILDING)       -> Network          (groupId)
    user group / package        -> Profil           (id = userGroupId, authProfileId = profile)
    voucher                     -> Client (voucher vendu)
"""
from __future__ import annotations

import asyncio
import os
import time
import weakref
from typing import Any

import httpx

from app.api_extern.baseService import BaseService

# Valeur fixe imposée par la doc Ruijie pour l'endpoint d'obtention du token ("no need change this value").
RUIJIE_DOC_AUTH_TOKEN = "d63dss0a81e4415a889ac5b78fsc904a"

# Codes renvoyés quand le token est invalide (3) ou expiré (4) : on redemande un token et on rejoue l'appel.
TOKEN_EXPIRED_CODES = {3, 4}

# La doc annonce 30 jours ; on renouvelle chaque jour par prudence (et dès un code 3/4).
TOKEN_TTL_SECONDS = 24 * 60 * 60

MAX_VOUCHERS_PER_CREATE = 500
MAX_VOUCHER_PAGE_SIZE = 200


class RuijieService(BaseService):
    def __init__(self):
        self.BASE_URL = os.getenv("RUIJIE_BASE_URL", "https://cloud-eu.ruijienetworks.com").rstrip("/")
        self.code = "RUIJIE"
        self.app_id = os.getenv("RUIJIE_APP_ID", "")
        self.secret_key = os.getenv("RUIJIE_APP_SECRET", "")
        self.timeout = 20.0

        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self.last_auth_error: str | None = None
        # Un verrou par boucle asyncio (async_to_sync peut en créer plusieurs).
        self._locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

    # ============================================================
    # URLS
    # ============================================================
    def urls(self, url: str, **path) -> str:
        endpoints = {
            "token": "/service/api/oauth20/client/access_token",
            "account_info": "/service/api/org/account/info",
            "group_tree": "/service/api/group/single/tree",
            "group_create": "/service/api/open/v1/group",
            "user_group_list": "/service/api/intl/usergroup/list/{group_id}",
            "profile_list": "/service/api/open/auth/profile/list/{group_id}",
            "profile_detail": "/service/api/open/auth/profile/detail/{group_id}/{auth_profile_id}",
            "profile_create": "/service/api/open/auth/profile/create/{tenant_name}/{user_name}/{group_id}",
            "profile_update": "/service/api/open/auth/profile/update/{tenant_name}/{user_name}/{group_id}",
            "profile_delete": "/service/api/open/auth/profile/{group_id}",
            "wifi": "/service/api/open/v1/wifi",
            "device_list": "/service/api/maint/devices",
            "device_info": "/service/api/device/{sn}",
            "device_logs": "/service/api/open/v1/dev/{sn}/devicemgtlogs",
            "device_performance": "/logbizagent/logbiz/api/sys/current_performance",
            "client_online": "/service/api/open/v1/dev/user/current-user",
            "client_history": "/logbizagent/logbiz/api/sta/sta_users",
            "voucher_create": "/service/api/open/auth/voucher/create/{group_id}",
            "voucher_custom_create": "/service/api/open/auth/voucher/customerCreate/{group_id}/{code}",
            "voucher_list": "/service/api/open/auth/voucher/getList/{group_id}",
            "voucher_detail": "/service/api/open/auth/voucher/getDetail/{group_id}/{voucher_code}",
        }
        return f"{self.BASE_URL}{endpoints[url].format(**path)}"

    # ============================================================
    # FORMAT DE RÉPONSE
    # ============================================================
    @staticmethod
    def response(data: Any, status: bool = True, code: int | None = None) -> dict:
        result = {"status": status, "data": data}
        if not status:
            result["code"] = code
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

    async def authentication(self, attempts: int = 2) -> str | None:
        """
        Demande un nouveau access_token (POST appid/secret).
        Une erreur réseau / réponse illisible est retentée une fois. En cas d'échec, la cause est
        disponible dans `self.last_auth_error`.
        """
        if not self.app_id or not self.secret_key:
            raise ValueError("RUIJIE_APP_ID et RUIJIE_APP_SECRET doivent être définis dans l'environnement.")

        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(
                        self.urls("token"),
                        params={"token": RUIJIE_DOC_AUTH_TOKEN},
                        json={"appid": self.app_id, "secret": self.secret_key},
                    )
                body = response.json()
            except httpx.TimeoutException:
                self.last_auth_error = "timeout lors de la demande de token"
            except httpx.HTTPError as exc:
                self.last_auth_error = f"erreur réseau lors de la demande de token : {type(exc).__name__}"
            except ValueError:
                self.last_auth_error = f"réponse non JSON (HTTP {response.status_code})"
            else:
                if body.get("code") == 0 and body.get("accessToken"):
                    self.last_auth_error = None
                    return body["accessToken"]
                # Refus explicite (identifiants, région, accès API) : inutile de réessayer.
                self.last_auth_error = f"code {body.get('code')} : {body.get('msg')}"
                return None

            if attempt + 1 < attempts:
                await asyncio.sleep(1)

        return None

    async def get_token(self, force_refresh: bool = False) -> str | None:
        if not force_refresh and self._token and time.time() < self._token_expires_at:
            return self._token

        async with self._lock():
            # Double vérification : un autre appel a peut-être déjà renouvelé le token.
            if not force_refresh and self._token and time.time() < self._token_expires_at:
                return self._token

            token = await self.authentication()
            if token:
                self._token = token
                self._token_expires_at = time.time() + TOKEN_TTL_SECONDS
            else:
                self._invalidate_token()
            return token

    def signature(self) -> str:
        """Ruijie n'utilise pas de signature : seul l'access_token (query param) authentifie les appels."""
        return ""

    # ============================================================
    # REQUÊTE GÉNÉRIQUE
    # ============================================================
    async def send_request(
        self,
        method: str,
        url: str,
        params: dict | None = None,
        payload: dict | None = None,
        data_key: str | None = None,
        _retry: bool = True,
    ) -> dict:
        """
        Appelle l'API avec le token en query param.
        Si Ruijie répond "token expiré", le token est renouvelé et l'appel rejoué une fois.
        `data_key` : clé du corps JSON à renvoyer dans `data` (sinon tout le corps sans code/msg).
        """
        try:
            token = await self.get_token()
        except ValueError as exc:
            return self.response(str(exc), status=False)

        if not token:
            return self.response(f"Authentification Ruijie échouée ({self.last_auth_error}).", status=False)

        query = {**(params or {}), "access_token": token}

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.request(method, url, params=query, json=payload)
        except httpx.TimeoutException:
            return self.response("Timeout Ruijie Cloud", status=False)
        except httpx.HTTPError:
            return self.response("Problème de connexion à Ruijie Cloud", status=False)

        if response.status_code == 404:
            return self.response("Endpoint Ruijie introuvable (404)", status=False)

        try:
            body = response.json()
        except ValueError:
            return self.response(f"Réponse non JSON de Ruijie (HTTP {response.status_code})", status=False)

        code = body.get("code")
        if code in TOKEN_EXPIRED_CODES and _retry:
            self._invalidate_token()
            return await self.send_request(method, url, params, payload, data_key, _retry=False)

        if code != 0:
            return self.response(body.get("msg") or "Erreur Ruijie", status=False, code=code)

        if data_key:
            return self.response(body.get(data_key))
        return self.response({k: v for k, v in body.items() if k not in ("code", "msg", "success")})

    # ============================================================
    # 1. COMPTE & RÉSEAUX (groupes)
    # ============================================================
    async def get_account_info(self) -> dict:
        return await self.send_request("GET", self.urls("account_info"))

    async def list_groups(self, depth: str = "BUILDING") -> dict:
        """Arbre des groupes. depth : LOCATION | BUILDING | DEVICE. data = racine de l'arbre."""
        return await self.send_request("GET", self.urls("group_tree"), params={"depth": depth}, data_key="groups")

    @staticmethod
    def flatten_buildings(tree: dict | None) -> list[dict]:
        """Extrait les groupes de type BUILDING (= réseaux/projets) de l'arbre renvoyé par list_groups."""
        buildings, stack = [], [tree] if tree else []
        while stack:
            node = stack.pop()
            if node.get("type") == "BUILDING":
                buildings.append(node)
            stack.extend(node.get("subGroups") or [])
        return buildings

    @staticmethod
    def find_root_group_id(tree: dict | None) -> int | None:
        """groupId du groupe ROOT du compte : parent par défaut pour créer un réseau."""
        stack = [tree] if tree else []
        while stack:
            node = stack.pop()
            if node.get("type") == "ROOT":
                return node.get("groupId")
            stack.extend(node.get("subGroups") or [])
        return None

    async def create_group(
        self,
        parent_group_id: int,
        name: str,
        group_type: str = "BUILDING",
        description: str = "",
        timezone: str = "Africa/Conakry",
        business_type: str = "MARKET",
        longitude: float | None = None,
        latitude: float | None = None,
    ) -> dict:
        """
        Crée un réseau (projet BUILDING par défaut). name : 32 caractères max, lettres/chiffres/_ uniquement.
        data = {"groupId", "name", "type", "createTime", "description"}
        """
        payload = {
            "pGroupId": parent_group_id,
            "name": name,
            "type": group_type,
            "timezone": timezone,
            "businessType": business_type,
        }
        if description:
            payload["description"] = description
        if longitude is not None and latitude is not None:
            payload.update({"longitude": longitude, "latitude": latitude})
        return await self.send_request("POST", self.urls("group_create"), payload=payload, data_key="group")

    # ============================================================
    # 2. PROFILS (user groups / packages)
    # ============================================================
    async def list_user_groups(self, group_id: int, page_index: int = 0, page_size: int = 1000) -> dict:
        """
        Forfaits du réseau. Champs utiles : id (-> userGroupId), authProfileId (-> profile),
        price, timePeriod (minutes), downloadRateLimit/uploadRateLimit (Kbps), noOfDevice.
        """
        return await self.send_request(
            "GET",
            self.urls("user_group_list", group_id=group_id),
            params={"pageIndex": page_index, "pageSize": page_size},
            data_key="data",
        )

    async def list_profiles(self, group_id: int) -> dict:
        """Comme list_user_groups, avec plus de champs (durationCtrlType, limitedTimes, kickOffType, ...)."""
        return await self.send_request("GET", self.urls("profile_list", group_id=group_id), data_key="data")

    async def get_profile(self, group_id: int, auth_profile_id: str) -> dict:
        return await self.send_request(
            "GET",
            self.urls("profile_detail", group_id=group_id, auth_profile_id=auth_profile_id),
            data_key="data",
        )

    async def create_profile(
        self,
        tenant_name: str,
        user_name: str,
        group_id: int,
        name: str,
        price: int,
        time_period: int,
        download_rate_limit: int = 0,
        upload_rate_limit: int = 0,
        no_of_device: int = 1,
        quota: int = 0,
        bind_mac: int = 1,
        duration_ctrl_type: int = 0,
        limited_times: int = 0,
        kick_off_type: int = 0,
    ) -> dict:
        """
        Crée un forfait (user group).
        - price : prix tel que Ruijie l'affichera ; la doc impose un envoi "en centimes" (x100), fait ici.
        - time_period : minutes (0 = illimité, sinon 5..100000 en mode durée totale).
        - rates : kbps (0 = illimité). quota : Mo (0 = illimité).
        - tenant_name / user_name : segments d'URL exigés par la doc (non vérifiés sur ce compte).
        data = {"profileId": ...} -> à utiliser comme `profile` pour create_vouchers.
        """
        payload = {
            "name": name,
            "userGroupName": name,
            "price": str(int(price) * 100),
            "noOfDevice": no_of_device,
            "durationCtrlType": duration_ctrl_type,
            "timePeriod": time_period,
            "limitedTimes": limited_times,
            "uploadRateLimit": upload_rate_limit,
            "downloadRateLimit": download_rate_limit,
            "quota": quota,
            "bindMac": bind_mac,
            "isBindSsid": 0,
            "kickOffType": kick_off_type,
            "lowProfileStatus": 0,
            "lowQuota": 0,
            "lowUploadRateLimit": 0,
            "lowDownloadRateLimit": 0,
            "packageType": "COMMON",
            "groupId": group_id,
        }
        result = await self.send_request(
            "POST",
            self.urls("profile_create", tenant_name=tenant_name, user_name=user_name, group_id=group_id),
            payload=payload,
            data_key="voucherData",
        )
        if result["status"]:
            result["data"] = (result["data"] or {}).get("data")
        return result

    async def update_profile(self, tenant_name: str, user_name: str, group_id: int, profile: dict, **changes) -> dict:
        """
        Modifie un forfait. `profile` = l'objet complet renvoyé par get_profile (la doc exige de tout renvoyer) ;
        `changes` = champs à modifier (ex. timePeriod=1440). Un `price` passé ici est en unités affichées (converti x100).
        """
        payload = {**profile, **changes}
        payload.update({
            "uuid": payload.get("authProfileId"),
            "loading": False,
            "authMethod": "0",
            "staticVlanType": "VLAN_ID",
            "packageType": "COMMON",
            "groupId": group_id,
        })
        if "price" in changes:
            payload["price"] = str(int(changes["price"]) * 100)
        return await self.send_request(
            "POST",
            self.urls("profile_update", tenant_name=tenant_name, user_name=user_name, group_id=group_id),
            payload=payload,
            data_key="voucherData",
        )

    async def delete_profiles(self, group_id: int, user_group_ids: list[int]) -> dict:
        """Supprime des forfaits par leur `id` (userGroupId)."""
        return await self.send_request(
            "DELETE",
            self.urls("profile_delete", group_id=group_id),
            params={"group_id": group_id},
            payload={"list": list(user_group_ids)},
        )

    # ============================================================
    # 3. WIFI / SSID (+ portail captif via authEntity)
    # ============================================================
    async def list_wifi(self, group_id: int) -> dict:
        """
        SSID du réseau (endpoint non documenté mais fonctionnel). Chaque SSID contient `authEntity`
        quand le portail captif est actif (authMode WiFiDog, portalUrl, ...). data = liste des SSID.
        """
        return await self.send_request("GET", self.urls("wifi"), params={"group_id": group_id}, data_key="ssidList")

    @staticmethod
    def build_wireless_conf(
        ssid_name: str,
        password: str | None = None,
        encryption_mode: str | None = None,
        auth_entity: dict | None = None,
        radios: str = "1,2",
        hidden: bool = False,
        enable: bool = True,
        vlan_id: int = 1,
        is_guest: bool = True,
        client_isolation: bool = False,
    ) -> dict:
        """
        Construit `wirelessConfEntity` avec les valeurs par défaut de la doc.
        - Sans password : SSID ouvert ("open"), cas normal d'un hotspot à vouchers.
        - auth_entity : bloc `authEntity` d'un SSID existant (list_wifi) pour réutiliser le même portail voucher.
          Son champ "id" est retiré pour que Ruijie en crée un nouveau.
        """
        if encryption_mode is None:
            encryption_mode = "wpa_wpa2-psk" if password else "open"
        conf = {
            "ssidName": ssid_name,
            "ssidEncode": "utf-8",
            "relatedRadio": radios,
            "enable": str(enable).lower(),
            "ishidden": str(hidden).lower(),
            "fowardType": "bridge",
            "vlanId": vlan_id,
            "encryptionMode": encryption_mode,
            "upRate": 0,
            "downRate": 0,
            "wlanUpRate": 0,
            "wlanDownRate": 0,
            "qosEnable": "false",
            "wlanQosEnable": "false",
            "authEnable": "true" if auth_entity else "false",
            "bandSelectEnable": "false",
            "ppskEnable": "false",
            "usersLimit": 0,
            "xpressEnable": "false",
            "ftEnable": 0,
            "okcEnable": 0,
            "axMode": "true",
            "beMode": "true",
            "wm": "0",
            "vAuth": "0",
            "mlo": "0",
            "radiusServerAll": [],
            "isApartment": "false",
            "isGuest": str(is_guest).lower(),
            "l2iso": str(client_isolation).lower(),
            "preset": "0",
            "supportTmngt": False,
        }
        if password:
            conf["password"] = password
        if auth_entity:
            conf["authEntity"] = {k: v for k, v in auth_entity.items() if k != "id"}
        return conf

    async def save_wifi(self, group_id: int, wireless_conf: dict, ssid_id: int | None = None, whole_network: bool = False) -> dict:
        """
        Crée un SSID (ssid_id=None) ou modifie celui dont l'`id` est donné (voir list_wifi).
        wireless_conf : voir build_wireless_conf.
        """
        payload = {"groupId": group_id, "wifiGrpSsid": whole_network, "wirelessConfEntity": wireless_conf}
        if ssid_id is not None:
            payload["ssidId"] = ssid_id
        return await self.send_request("POST", self.urls("wifi"), payload=payload)

    # ============================================================
    # 4. BORNES & CLIENTS
    # ============================================================
    async def list_devices(self, group_id: int, page: int = 1, per_page: int = 20) -> dict:
        """data contient deviceList (serialNumber, productClass, onlineStatus, ...)."""
        return await self.send_request(
            "GET",
            self.urls("device_list"),
            params={"group_id": group_id, "page": page, "per_page": per_page},
        )

    async def get_device(self, sn: str) -> dict:
        """État d'une borne : onlineStatus (ON/OFF/NEVER_ONLINE), groupId, productClass, mac, ..."""
        return await self.send_request("GET", self.urls("device_info", sn=sn))

    async def get_device_logs(
        self, sn: str, log_type: str, start_time: int, end_time: int, page: int = 1, per_page: int = 10
    ) -> dict:
        """Historique d'une borne (ex. log_type="onoffline"). Temps en millisecondes. data = {"count", "list"}."""
        return await self.send_request(
            "GET",
            self.urls("device_logs", sn=sn),
            params={"log_type": log_type, "startTime": start_time, "endTime": end_time, "page": page, "per_page": per_page},
            data_key="data",
        )

    async def get_device_performance(self, sn: str) -> dict:
        """CPU / mémoire / nombre de clients (userCnt) d'une borne."""
        return await self.send_request("GET", self.urls("device_performance"), params={"sn": sn}, data_key="data")

    async def list_online_clients(self, group_id: int, page_index: int = 1, page_size: int = 20) -> dict:
        """data contient list (mac, ip, linkedDevice, ssid, flowUp/flowDown, rssi, ...) et totalCount."""
        return await self.send_request(
            "GET",
            self.urls("client_online"),
            params={"group_id": group_id, "page_index": page_index, "page_size": page_size},
        )

    async def list_clients_history(
        self,
        group_id: int,
        page_index: int = 0,
        page_size: int = 20,
        sta_type: str = "onofflineUserHistory",
        mac: str = "",
        ssid: str = "",
        sn: str = "",
    ) -> dict:
        """Historique des connexions (sta_type="onofflineUserHistory") ou en ligne ("currentUser"). data = {"count", "list"}."""
        payload = {"groupId": group_id, "pageIndex": page_index, "pageSize": page_size, "staType": sta_type}
        payload.update({k: v for k, v in {"mac": mac, "ssid": ssid, "sn": sn}.items() if v})
        return await self.send_request("POST", self.urls("client_history"), payload=payload)

    # ============================================================
    # 5. VOUCHERS (pas d'endpoint de suppression dans l'API publique)
    # ============================================================
    async def create_vouchers(
        self,
        group_id: int,
        user_group_id: int,
        profile: str,
        quantity: int = 1,
        first_name: str = "",
        last_name: str = "",
        email: str = "",
        phone: str = "",
        comment: str = "",
    ) -> dict:
        """
        Crée `quantity` vouchers (1..500) pour un forfait.
        user_group_id = champ `id` et profile = champ `authProfileId` de list_user_groups.
        data = {"count": n, "list": [{"uuid", "codeNo", "status", "expiryTime", "limitClients", ...}]}
        """
        if not 1 <= quantity <= MAX_VOUCHERS_PER_CREATE:
            return self.response(f"quantity doit être entre 1 et {MAX_VOUCHERS_PER_CREATE}", status=False)

        payload = {
            "quantity": quantity,
            "profile": profile,
            "userGroupId": user_group_id,
        }
        optional = {"firstName": first_name, "lastName": last_name, "email": email, "phone": phone, "comment": comment}
        payload.update({k: v for k, v in optional.items() if v})

        return await self.send_request(
            "POST",
            self.urls("voucher_create", group_id=group_id),
            payload=payload,
            data_key="voucherData",
        )

    async def create_custom_voucher(self, group_id: int, code: str, user_group_id: int, profile: str) -> dict:
        """Crée un voucher avec un code choisi (format xxxx-xxxx ou xxxx-xxxx-xxxx)."""
        payload = {"groupId": str(group_id), "profile": profile, "userGroupId": user_group_id}
        return await self.send_request(
            "POST",
            self.urls("voucher_custom_create", group_id=group_id, code=code),
            payload=payload,
        )

    async def list_vouchers(self, group_id: int, start: int = 0, page_size: int = 50) -> dict:
        """
        Liste paginée (start = index de départ, page_size 1..200).
        data = {"count": total, "list": [{"voucherCode", "status" (1 libre, 2 utilisé, 3 expiré), "packageName", ...}]}
        """
        if not 1 <= page_size <= MAX_VOUCHER_PAGE_SIZE:
            return self.response(f"page_size doit être entre 1 et {MAX_VOUCHER_PAGE_SIZE}", status=False)

        return await self.send_request(
            "GET",
            self.urls("voucher_list", group_id=group_id),
            params={"start": start, "pageSize": page_size},
            data_key="voucherData",
        )

    async def get_voucher(self, group_id: int, voucher_code: str) -> dict:
        """Détail d'un voucher. Code Ruijie 1038 si le voucher n'existe pas."""
        return await self.send_request(
            "GET",
            self.urls("voucher_detail", group_id=group_id, voucher_code=voucher_code),
            data_key="data",
        )


ruijie_service = RuijieService()
