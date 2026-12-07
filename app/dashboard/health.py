"""
Santé des réseaux à partir de GWN Cloud (GDMS) : bornes en ligne / hors ligne et
clients connectés. Données lues en direct (`ap/list`) ; le champ local
`Gdms.is_online` est mis à jour au passage.

Format `ap/list` (doc GWN) : data = {total, online, offline, result: [{status (0 hors
ligne, 1 en ligne), clients, name, mac, apType, ip, upTime, versionFirmware}]}.
"""
import asyncio

from ninja.errors import HttpError

from app.gdms.api_gdms import gdms_service
from app.gdms.models import Gdms, Network

AP_PAGE_SIZE = 100
MAX_PAGES = 10
ADMIN_CONCURRENCY = 5


def _device(ap: dict) -> dict:
    online = ap.get("status") == 1
    return {
        "mac": ap.get("mac"),
        "name": ap.get("name") or None,
        "model": ap.get("apType"),
        "ip": ap.get("ip"),
        "online": online,
        "clients": int(ap.get("clients") or 0) if online else 0,
        "uptime_seconds": int(ap["upTime"]) if online and str(ap.get("upTime") or "").isdigit() else None,
        "firmware": ap.get("versionFirmware"),
    }


async def _fetch_aps(network_id: int) -> list[dict]:
    aps, page = [], 1
    while page <= MAX_PAGES:
        response = await gdms_service.device_list_aps(network_id=network_id, page_num=page, page_size=AP_PAGE_SIZE)
        if not response or not response.get("status"):
            raise RuntimeError(str((response or {}).get("data") or "GWN Cloud injoignable"))
        data = response.get("data") or {}
        result = data.get("result") or []
        aps.extend(result)
        if page >= int(data.get("totalPage") or 1) or not result:
            break
        page += 1
    return aps


def _status(total: int, online: int) -> str:
    """ok : toutes les bornes en ligne · degraded : une partie · down : aucune · no_device."""
    if not total:
        return "no_device"
    if online == total:
        return "ok"
    return "degraded" if online else "down"


def _summary(devices: list[dict]) -> dict:
    online = sum(1 for d in devices if d["online"])
    return {
        "devices_total": len(devices),
        "devices_online": online,
        "devices_offline": len(devices) - online,
        "clients_connected": sum(d["clients"] for d in devices),
        "status": _status(len(devices), online),
    }


async def _sync_local_status(network: Network, devices: list[dict]) -> None:
    for device in devices:
        if device["mac"]:
            await Gdms.objects.filter(network=network, mac_address__iexact=device["mac"]).aupdate(
                is_online=device["online"]
            )


async def network_health(network: Network) -> dict:
    if not network.network_id:
        raise HttpError(400, "Ce réseau n'est pas encore relié à GWN Cloud.")
    try:
        aps = await _fetch_aps(network.network_id)
    except RuntimeError as exc:
        raise HttpError(502, f"Impossible de lire l'état des bornes sur GWN Cloud : {exc}")

    devices = sorted((_device(ap) for ap in aps), key=lambda d: (d["online"], d["name"] or ""))
    await _sync_local_status(network, devices)
    return {
        "network_slug": network.slug,
        "network_name": network.name,
        **_summary(devices),
        "devices": devices,
    }


async def platform_health() -> dict:
    """État de tous les réseaux reliés à GWN (appels limités à ADMIN_CONCURRENCY en parallèle)."""
    networks = [n async for n in Network.objects.filter(network_id__isnull=False).order_by("name")]
    semaphore = asyncio.Semaphore(ADMIN_CONCURRENCY)

    async def one(network: Network) -> dict:
        async with semaphore:
            base = {"slug": network.slug, "name": network.name, "admin_blocked": network.admin_blocked}
            try:
                devices = [_device(ap) for ap in await _fetch_aps(network.network_id)]
            except Exception as exc:  # un réseau en erreur ne bloque pas les autres
                return {**base, "devices_total": 0, "devices_online": 0, "devices_offline": 0,
                        "clients_connected": 0, "status": "unreachable", "error": str(exc)[:200]}
            await _sync_local_status(network, devices)
            return {**base, **_summary(devices), "error": None}

    rows = await asyncio.gather(*(one(n) for n in networks))
    order = {"down": 0, "unreachable": 1, "degraded": 2, "no_device": 3, "ok": 4}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["name"]))
    return {
        "networks_total": len(rows),
        "networks_ok": sum(r["status"] == "ok" for r in rows),
        "networks_with_issue": sum(r["status"] in ("down", "degraded", "unreachable") for r in rows),
        "devices_total": sum(r["devices_total"] for r in rows),
        "devices_online": sum(r["devices_online"] for r in rows),
        "devices_offline": sum(r["devices_offline"] for r in rows),
        "clients_connected": sum(r["clients_connected"] for r in rows),
        "networks": rows,
    }
