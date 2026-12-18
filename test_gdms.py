"""
Test console de l'API GWN Cloud / GDMS (app/gdms/api_gdms.py::gdms_service).

Identifiants lus dans .env : GWN_DOMAIN, GWN_SECRET_KEY, APP_ID, ADMIN_USER_ID,
ORGANIZATION_ID, TEMPLATE_NETWORK_ID (réseau modèle utilisé pour le clone).

Exemples (depuis la racine du projet) :
    python test_gdms.py                                  # tour complet en LECTURE SEULE
    python test_gdms.py networks                         # liste de mes réseaux
    python test_gdms.py network 12345                    # détail + portails + SSIDs d'un réseau
    python test_gdms.py create-network ZONE_TEST         # CRÉE un réseau cloné depuis TEMPLATE_NETWORK_ID
    python test_gdms.py ssids 12345                      # SSIDs d'un réseau
    python test_gdms.py all-ssids                        # SSIDs de TOUS mes réseaux
    python test_gdms.py -h                               # toutes les commandes
    python test_gdms.py <commande> -h                    # aide d'une commande

Options globales (avant la commande) :
    --yes      ne pas demander de confirmation pour les commandes qui modifient GWN
    --verbose  afficher aussi les print internes de gdms_service (payloads, réponses brutes)

Les commandes marquées [ÉCRIT] modifient réellement le compte GWN (confirmation demandée).
"""
import argparse
import asyncio
import contextlib
import io
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
# Charger .env AVANT d'importer le service : il lit l'environnement à l'import.
load_dotenv(BASE_DIR / ".env")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
sys.path.insert(0, str(BASE_DIR))

import django  # noqa: E402

django.setup()  # api_gdms utilise django.utils.timezone

from app.gdms.api_gdms import gdms_service  # noqa: E402

ARGS: argparse.Namespace | None = None


# ============================================================
# Affichage
# ============================================================
def title(text: str) -> None:
    print(f"\n{'=' * 70}\n {text}\n{'=' * 70}")


def show(label: str, res) -> None:
    """Affiche une réponse gdms_service : {"status", "data", "code"} ou valeur brute."""
    ok = res.get("status") if isinstance(res, dict) else res is not None
    print(f"\n--- {label} : {'OK' if ok else 'ÉCHEC'}")
    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))


async def call(coro):
    """Exécute un appel ; masque les print internes du service sauf avec --verbose."""
    if ARGS and ARGS.verbose:
        return await coro
    with contextlib.redirect_stdout(io.StringIO()):
        return await coro


def confirm(action: str) -> bool:
    if ARGS and ARGS.yes:
        return True
    answer = input(f"\n⚠️  {action}\n   Confirmer ? (oui/non) : ").strip().lower()
    return answer in ("o", "oui", "y", "yes")


def rows(res) -> list:
    """Extrait la liste d'éléments d'une réponse GWN (data.result, data.list ou data)."""
    if not isinstance(res, dict) or not res.get("status"):
        return []
    data = res.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("result", "list", "data"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def network_label(net: dict) -> str:
    return f"{net.get('id')} — {net.get('networkName') or net.get('name')}"


def print_ssids(network_id, res) -> None:
    items = rows(res)
    if not res.get("status"):
        show(f"SSIDs du réseau {network_id}", res)
        return
    print(f"\n  SSIDs du réseau {network_id} : {len(items)}")
    for s in items:
        # Champs renvoyés par ssid/list : ssidName, wifiEnabled, portalEnabled, securityMode, ...
        print(
            f"   - id={s.get('id')}  nom={s.get('ssidName')!r}"
            f"  actif={s.get('wifiEnabled')}  portail={s.get('portalEnabled')}"
            f"  sécurité={s.get('securityMode')}  isolation={s.get('clientIsolationEnabled')}"
            f"  connectés={s.get('onlineDevices')}"
        )


# ============================================================
# Réseaux
# ============================================================
async def cmd_token(a):
    title("Jeton d'accès GWN")
    token = await call(gdms_service.get_token(force_refresh=True))
    print("Jeton obtenu :", "OUI" if token else "NON")
    if token:
        print("Début du jeton :", f"{token[:6]}…")


async def cmd_networks(a):
    title("Mes réseaux")
    res = await call(gdms_service.list_networks(page_num=a.page, page_size=a.size))
    items = rows(res)
    if not items:
        show("list_networks", res)
        return
    print(f"{len(items)} réseau(x) :")
    for net in items:
        print("  -", network_label(net))
    if a.raw:
        show("list_networks (brut)", res)


async def cmd_network(a):
    title(f"Réseau {a.network_id}")
    show("get_network", await call(gdms_service.get_network(a.network_id)))
    show("list_portals", await call(gdms_service.list_portals(a.network_id)))
    print_ssids(a.network_id, await call(gdms_service.list_network_ssids(a.network_id, page_size=100)))


async def cmd_create_network(a):
    template = gdms_service.template_network_id
    title(f"Création du réseau {a.name!r} cloné depuis TEMPLATE_NETWORK_ID={template}")

    print("\nRéseau modèle :")
    show("get_network (modèle)", await call(gdms_service.get_network(template)))
    print_ssids(template, await call(gdms_service.list_network_ssids(template, page_size=100)))

    if not confirm(f"Créer le réseau {a.name!r} sur GWN (clone de {template}) ?"):
        print("Annulé.")
        return

    res = await call(gdms_service.create_network(a.name))
    # Succès : create_network renvoie data, soit {"id": 123} ; échec : {"status": False, "data": ...}.
    new_id = res.get("id") if isinstance(res, dict) else res
    if not new_id:
        show("create_network", res)
        return
    print(f"\n✅ Réseau créé : id = {new_id}")

    print("\nInformations du nouveau réseau :")
    show("get_network", await call(gdms_service.get_network(new_id)))
    show("list_portals", await call(gdms_service.list_portals(new_id)))
    print_ssids(new_id, await call(gdms_service.list_network_ssids(new_id, page_size=100)))
    print(f"\nPour configurer son SSID : python test_gdms.py setup-ssid {new_id} \"NOM DU WIFI\"")
    print(f"Pour le supprimer        : python test_gdms.py delete-network {new_id}")


async def cmd_update_network(a):
    title(f"Renommer le réseau {a.network_id}")
    if confirm(f"Renommer le réseau {a.network_id} en {a.name!r} ?"):
        show("update_network", await call(gdms_service.update_network(a.network_id, a.name)))


async def cmd_delete_network(a):
    title(f"Suppression du réseau {a.network_id}")
    if a.network_id == gdms_service.template_network_id:
        print("❌ Refusé : c'est le réseau modèle (TEMPLATE_NETWORK_ID).")
        return
    show("get_network", await call(gdms_service.get_network(a.network_id)))
    if confirm(f"SUPPRIMER définitivement le réseau {a.network_id} ?"):
        show("delete_nework", await call(gdms_service.delete_nework(a.network_id)))


async def cmd_portals(a):
    title(f"Portails captifs du réseau {a.network_id}")
    show("list_portals", await call(gdms_service.list_portals(a.network_id)))


# ============================================================
# SSIDs
# ============================================================
async def cmd_ssids(a):
    title(f"SSIDs du réseau {a.network_id}")
    res = await call(gdms_service.list_network_ssids(a.network_id, page_size=100))
    print_ssids(a.network_id, res)
    if a.raw:
        show("list_network_ssids (brut)", res)


async def cmd_all_ssids(a):
    title("SSIDs de tous mes réseaux")
    res = await call(gdms_service.list_networks(page_size=100))
    networks = rows(res)
    if not networks:
        show("list_networks", res)
        return
    for net in networks:
        print(f"\n▶ {network_label(net)}")
        print_ssids(net.get("id"), await call(gdms_service.list_network_ssids(net.get("id"), page_size=100)))


async def cmd_create_ssid(a):
    title(f"Création du SSID {a.name!r} sur le réseau {a.network_id}")
    if confirm(f"Créer le SSID ouvert {a.name!r} (portail captif) sur {a.network_id} ?"):
        show("create_ssid", await call(gdms_service.create_ssid(a.network_id, a.name)))


async def cmd_update_ssid(a):
    title(f"Renommer le SSID {a.ssid_id}")
    if confirm(f"Renommer le SSID {a.ssid_id} en {a.name!r} ?"):
        show("update_ssid", await call(gdms_service.update_ssid(a.network_id, a.ssid_id, new_name=a.name)))


async def cmd_block_ssid(a, block: bool = True):
    verb = "Désactiver" if block else "Réactiver"
    title(f"{verb} le SSID {a.ssid_id}")
    if confirm(f"{verb} le SSID {a.ssid_id} ({a.name!r}) du réseau {a.network_id} ?"):
        show(
            "block_unblock_ssid",
            await call(gdms_service.block_unblock_ssid(a.network_id, a.ssid_id, a.name, block=block)),
        )


async def cmd_unblock_ssid(a):
    await cmd_block_ssid(a, block=False)


async def cmd_isolation(a):
    enable = a.state == "on"
    title(f"Isolation des clients {'activée' if enable else 'désactivée'} sur le SSID {a.ssid_id}")
    if confirm(f"{'Activer' if enable else 'Désactiver'} l'isolation sur le SSID {a.ssid_id} ?"):
        show(
            "set_client_isolation",
            await call(gdms_service.set_client_isolation(a.network_id, a.ssid_id, a.name, enable=enable)),
        )


async def cmd_setup_ssid(a):
    title(f"Configuration du SSID cloné du réseau {a.network_id} : {a.name!r} + portail")
    if confirm(f"Renommer le SSID du réseau {a.network_id} en {a.name!r}, le passer en ouvert et activer le portail ?"):
        res = await call(gdms_service.setup_cloned_network_ssid(a.network_id, a.name))
        show("setup_cloned_network_ssid", res)
        print_ssids(a.network_id, await call(gdms_service.list_network_ssids(a.network_id, page_size=100)))
        if res.get("status"):
            await _print_ssid_config(res["data"]["ssid_id"])


async def _print_ssid_config(ssid_id):
    res = await call(gdms_service.get_ssid_configuration(ssid_id))
    # Réponse GWN : data = {"configuration": {...}}
    data = (res.get("data") or {}).get("configuration") if isinstance(res.get("data"), dict) else None
    if not data:
        show("get_ssid_configuration", res)
        return
    print(f"\n  Configuration du SSID {ssid_id} :")
    for key in ("ssidSsid", "ssidEnable", "ssidSecurityType", "ssidEncryption",
                "ssidPortalEnable", "ssidPortalPolicy", "ssidIsolation"):
        print(f"   {key:18} = {data.get(key)}")


async def cmd_ssid_config(a):
    title(f"Configuration du SSID {a.ssid_id}")
    await _print_ssid_config(a.ssid_id)


async def cmd_delete_ssid(a):
    title(f"Suppression du SSID {a.ssid_id}")
    if confirm(f"SUPPRIMER le SSID {a.ssid_id} ?"):
        show("delete_ssid", await call(gdms_service.delete_ssid(a.ssid_id)))


# ============================================================
# Bornes (AP)
# ============================================================
async def cmd_aps(a):
    title(f"Bornes du réseau {a.network_id}")
    show("device_list_aps", await call(gdms_service.device_list_aps(a.network_id)))


async def cmd_inventory(a):
    title(f"Inventaire (réseau {a.network_id})")
    show("list_inventory", await call(gdms_service.list_inventory(a.network_id)))


async def cmd_device_info(a):
    title(f"Infos des bornes {a.macs}")
    show("device_info", await call(gdms_service.device_info(a.network_id, a.macs)))


async def cmd_add_ap(a):
    title(f"Ajout de la borne {a.mac} au réseau {a.network_id}")
    if confirm(f"Ajouter la borne {a.mac} ({a.name!r}) au réseau {a.network_id} ?"):
        show("device_add_ap", await call(gdms_service.device_add_ap(a.network_id, a.mac, a.password, a.name)))


async def cmd_reboot(a):
    title(f"Redémarrage des bornes {a.macs}")
    if confirm(f"Redémarrer {a.macs} ?"):
        show("device_reboot_aps", await call(gdms_service.device_reboot_aps(a.network_id, a.macs)))


async def cmd_move(a):
    title(f"Déplacement des bornes {a.macs} vers {a.to}")
    if confirm(f"Déplacer {a.macs} vers le réseau {a.to} ?"):
        show("device_move_aps", await call(gdms_service.device_move_aps(a.macs, a.to)))


async def cmd_reset(a):
    title(f"Réinitialisation usine des bornes {a.macs}")
    if confirm(f"RÉINITIALISER (usine, irréversible) {a.macs} ?"):
        show("device_reset_aps", await call(gdms_service.device_reset_aps(a.macs)))


async def cmd_delete_device(a):
    title(f"Suppression des bornes {a.macs}")
    if confirm(f"SUPPRIMER {a.macs} du compte ?"):
        show("device_delete", await call(gdms_service.device_delete(a.macs)))


# ============================================================
# Clients
# ============================================================
async def cmd_clients(a):
    title(f"Clients du réseau {a.network_id}")
    show("list_clients", await call(gdms_service.list_clients(a.network_id)))


async def cmd_client(a):
    title(f"Client {a.client_id}")
    show("client_retrieve", await call(gdms_service.client_retrieve(a.network_id, a.client_id)))


async def cmd_block_client(a, enable: bool = False):
    verb = "Débloquer" if enable else "Bloquer"
    title(f"{verb} le client {a.client_id}")
    if confirm(f"{verb} le client {a.client_id} sur {a.network_id} ?"):
        show(
            "block_disblock_client",
            await call(gdms_service.block_disblock_client(a.network_id, a.client_id, enable=enable)),
        )


async def cmd_unblock_client(a):
    await cmd_block_client(a, enable=True)


async def cmd_history(a):
    title(f"Historique des clients du réseau {a.network_id}")
    show("list_clients_history", await call(gdms_service.list_clients_history(a.network_id, search=a.search)))


async def cmd_online(a):
    title(f"Invités connectés au portail (réseau {a.network_id})")
    show("get_online_guests", await call(gdms_service.get_online_guests(a.network_id)))


async def cmd_kick(a):
    title(f"Déconnexion du client {a.client_mac}")
    if confirm(f"Déconnecter {a.client_mac} de la borne {a.ap_mac} (SSID {a.ssid_name!r}) ?"):
        show("kick_guest", await call(gdms_service.kick_guest(a.ap_mac, a.client_mac, a.ssid_name)))


async def cmd_stats(a):
    title(f"Statistiques du réseau {a.network_id} (période {a.period})")
    show("get_bandwidth_statistics", await call(gdms_service.get_bandwidth_statistics(a.network_id, a.period)))
    show("get_client_statistics", await call(gdms_service.get_client_statistics(a.network_id, a.period)))


# ============================================================
# Vouchers
# ============================================================
async def cmd_groups(a):
    title(f"Groupes de vouchers du réseau {a.network_id}")
    show(
        "list_group_voucher",
        await call(gdms_service.list_group_voucher(a.network_id, page_num=1, page_size=a.size, search=a.search)),
    )


async def cmd_vouchers(a):
    title(f"Vouchers du groupe {a.group_id}")
    show(
        "list_voucher_in_group",
        await call(gdms_service.list_voucher_in_group(search=a.search, group_id=a.group_id, network_id=a.network_id)),
    )


async def cmd_create_vouchers(a):
    title(f"Création de {a.count} voucher(s) sur le réseau {a.network_id}")
    if not confirm(f"Créer le groupe {a.name!r} de {a.count} voucher(s) sur {a.network_id} ?"):
        return
    # Codes laissés vides : GWN les génère (voucherLength = 8).
    show(
        "create_vouchers",
        await call(gdms_service.create_vouchers(
            network_id=a.network_id,
            upRate=a.up,
            downRate=a.down,
            name=a.name,
            count=a.count,
            effect_duration_map={"d": 0, "h": 0, "m": a.minutes},
            codes=[],
        )),
    )


async def cmd_renew_voucher(a):
    title(f"Renouvellement du voucher {a.voucher_id}")
    if confirm(f"Renouveler le voucher {a.voucher_id} ?"):
        show("renew_voucher", await call(gdms_service.renew_voucher(a.network_id, a.voucher_id)))


async def cmd_delete_voucher(a):
    title(f"Suppression du voucher {a.voucher_id}")
    if confirm(f"SUPPRIMER le voucher {a.voucher_id} ?"):
        show("delete_voucher", await call(gdms_service.delete_voucher(a.network_id, a.voucher_id)))


async def cmd_delete_group(a):
    title(f"Suppression des groupes {a.group_ids}")
    if confirm(f"SUPPRIMER les groupes de vouchers {a.group_ids} (et leurs vouchers) ?"):
        show("delete_voucher_group", await call(gdms_service.delete_voucher_group(a.network_id, a.group_ids)))


# ============================================================
# Tour complet (lecture seule)
# ============================================================
async def cmd_tour(a):
    title("Configuration")
    print("GWN_DOMAIN          :", gdms_service.BASE_URL)
    print("APP_ID              :", gdms_service.app_id)
    print("ORGANIZATION_ID     :", gdms_service.organization_id)
    print("ADMIN_USER_ID       :", gdms_service.admin_user_id)
    print("TEMPLATE_NETWORK_ID :", gdms_service.template_network_id)
    print("GWN_SECRET_KEY      :", "définie" if gdms_service.secret_key else "MANQUANTE")

    await cmd_token(a)
    res = await call(gdms_service.list_networks(page_size=100))
    networks = rows(res)
    title(f"Mes réseaux : {len(networks)}")
    if not networks:
        show("list_networks", res)
        return
    for net in networks:
        nid = net.get("id")
        marker = "  (MODÈLE)" if nid == gdms_service.template_network_id else ""
        print(f"\n▶ {network_label(net)}{marker}")
        print_ssids(nid, await call(gdms_service.list_network_ssids(nid, page_size=100)))
        aps = rows(await call(gdms_service.device_list_aps(nid)))
        print(f"  Bornes : {len(aps)}")
        for ap in aps:
            print(f"   - mac={ap.get('mac')}  nom={ap.get('name')!r}  en ligne={ap.get('status')}  clients={ap.get('clients')}")


# ============================================================
# Arguments
# ============================================================
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Test console de gdms_service (GWN Cloud).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--yes", action="store_true", help="pas de confirmation pour les commandes [ÉCRIT]")
    p.add_argument("--verbose", action="store_true", help="afficher les print internes du service")
    sub = p.add_subparsers(dest="command")

    def add(name, func, help_text, *args):
        sp = sub.add_parser(name, help=help_text)
        for arg_name, kwargs in args:
            sp.add_argument(*([arg_name] if isinstance(arg_name, str) else arg_name), **kwargs)
        sp.set_defaults(func=func)
        return sp

    NET = ("network_id", {"type": int, "help": "id du réseau GWN"})
    SSID = ("ssid_id", {"type": int, "help": "id du SSID"})
    SSID_NAME = ("name", {"help": "nom actuel du SSID"})
    MACS = ("macs", {"nargs": "+", "help": "adresse(s) MAC des bornes"})
    RAW = (("--raw",), {"action": "store_true", "help": "afficher aussi la réponse brute"})

    # Réseaux
    add("tour", cmd_tour, "tour complet en lecture seule (par défaut)")
    add("token", cmd_token, "tester l'authentification")
    add("networks", cmd_networks, "lister mes réseaux",
        (("--page",), {"type": int, "default": 1}), (("--size",), {"type": int, "default": 100}), RAW)
    add("network", cmd_network, "détail + portails + SSIDs d'un réseau", NET)
    add("create-network", cmd_create_network, "[ÉCRIT] créer un réseau cloné depuis TEMPLATE_NETWORK_ID",
        ("name", {"help": "nom du nouveau réseau"}))
    add("update-network", cmd_update_network, "[ÉCRIT] renommer un réseau", NET, ("name", {}))
    add("delete-network", cmd_delete_network, "[ÉCRIT] supprimer un réseau", NET)
    add("portals", cmd_portals, "portails captifs d'un réseau", NET)

    # SSIDs
    add("ssids", cmd_ssids, "SSIDs d'un réseau", NET, RAW)
    add("all-ssids", cmd_all_ssids, "SSIDs de tous mes réseaux")
    add("create-ssid", cmd_create_ssid, "[ÉCRIT] créer un SSID ouvert avec portail", NET, ("name", {}))
    add("update-ssid", cmd_update_ssid, "[ÉCRIT] renommer un SSID", NET, SSID, ("name", {"help": "nouveau nom"}))
    add("block-ssid", cmd_block_ssid, "[ÉCRIT] désactiver un SSID", NET, SSID, SSID_NAME)
    add("unblock-ssid", cmd_unblock_ssid, "[ÉCRIT] réactiver un SSID", NET, SSID, SSID_NAME)
    add("isolation", cmd_isolation, "[ÉCRIT] isolation des clients d'un SSID", NET, SSID, SSID_NAME,
        ("state", {"choices": ["on", "off"]}))
    add("ssid-config", cmd_ssid_config, "configuration complète d'un SSID (portail lié, sécurité)", SSID)
    add("setup-ssid", cmd_setup_ssid, "[ÉCRIT] après un clone : renommer le SSID + ouvert + portail", NET,
        ("name", {"help": "nouveau nom du SSID"}))
    add("delete-ssid", cmd_delete_ssid, "[ÉCRIT] supprimer un SSID", SSID)

    # Bornes
    add("aps", cmd_aps, "bornes d'un réseau", NET)
    add("inventory", cmd_inventory, "inventaire des bornes", NET)
    add("device-info", cmd_device_info, "infos de bornes", NET, MACS)
    add("add-ap", cmd_add_ap, "[ÉCRIT] ajouter une borne", NET, ("mac", {}), ("password", {}), ("name", {}))
    add("reboot", cmd_reboot, "[ÉCRIT] redémarrer des bornes", NET, MACS)
    add("move", cmd_move, "[ÉCRIT] déplacer des bornes", MACS,
        (("--to",), {"type": int, "required": True, "help": "id du réseau cible"}))
    add("reset", cmd_reset, "[ÉCRIT] réinitialisation usine", MACS)
    add("delete-device", cmd_delete_device, "[ÉCRIT] supprimer des bornes du compte", MACS)

    # Clients
    add("clients", cmd_clients, "clients d'un réseau", NET)
    add("client", cmd_client, "détail d'un client", NET, ("client_id", {}))
    add("block-client", cmd_block_client, "[ÉCRIT] bloquer un client", NET, ("client_id", {}))
    add("unblock-client", cmd_unblock_client, "[ÉCRIT] débloquer un client", NET, ("client_id", {}))
    add("history", cmd_history, "historique des clients", NET, (("--search",), {"default": ""}))
    add("online", cmd_online, "invités connectés au portail", NET)
    add("kick", cmd_kick, "[ÉCRIT] déconnecter un client", ("ap_mac", {}), ("client_mac", {}), ("ssid_name", {}))
    add("stats", cmd_stats, "statistiques débit + clients", NET,
        (("--period",), {"type": int, "default": 1, "choices": [0, 1, 2, 3],
                         "help": "0 = 2 h, 1 = 1 jour, 2 = 1 semaine, 3 = 1 mois"}))

    # Vouchers
    add("groups", cmd_groups, "groupes de vouchers", NET,
        (("--search",), {"default": ""}), (("--size",), {"type": int, "default": 20}))
    add("vouchers", cmd_vouchers, "vouchers d'un groupe", NET, ("group_id", {"type": int}),
        (("--search",), {"default": ""}))
    add("create-vouchers", cmd_create_vouchers, "[ÉCRIT] créer un lot de vouchers", NET,
        (("--name",), {"default": "TEST_SCRIPT"}), (("--count",), {"type": int, "default": 2}),
        (("--minutes",), {"type": int, "default": 30}),
        (("--up",), {"type": int, "default": 0, "help": "débit montant (0 = illimité)"}),
        (("--down",), {"type": int, "default": 0, "help": "débit descendant (0 = illimité)"}))
    add("renew-voucher", cmd_renew_voucher, "[ÉCRIT] renouveler un voucher", NET, ("voucher_id", {"type": int}))
    add("delete-voucher", cmd_delete_voucher, "[ÉCRIT] supprimer un voucher", NET, ("voucher_id", {"type": int}))
    add("delete-group", cmd_delete_group, "[ÉCRIT] supprimer des groupes de vouchers", NET,
        ("group_ids", {"type": int, "nargs": "+"}))
    return p


def main() -> None:
    global ARGS
    parser = build_parser()
    ARGS = parser.parse_args()
    func = getattr(ARGS, "func", cmd_tour)
    try:
        asyncio.run(func(ARGS))
    except KeyboardInterrupt:
        print("\nInterrompu.")


if __name__ == "__main__":
    main()
