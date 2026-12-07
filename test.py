"""
Test console de l'API Ruijie Cloud (app/api_extern/ruijie.py).

Identifiants lus dans .env : RUIJIE_BASE_URL, RUIJIE_APP_ID, RUIJIE_APP_SECRET.

Exemples (depuis la racine du projet) :
    python test.py                                   # tour complet en LECTURE SEULE
    python test.py --group 10475197                  # choisir le réseau (groupId BUILDING)
    python test.py --voucher wmtdh6                  # détail d'un voucher
    python test.py --create 2 --user-group 175065    # CRÉE 2 vouchers (demande confirmation)
    python test.py --custom ABCD-1234 --user-group 175065   # crée un voucher au code choisi
    python test.py --create-network ZONE_TEST        # CRÉE un réseau (projet) sous le groupe ROOT
    python test.py --create-ssid ZONE_WIFI --portal-from-ssid 13377843   # CRÉE un SSID ouvert avec le même portail voucher
    python test.py --create-profile 3heures --price 2000 --minutes 180 --tenant X --user Y   # CRÉE un forfait

Toutes les options --create* modifient réellement le compte Ruijie (confirmation demandée, sauf --yes).
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

# Charger .env AVANT d'importer le service (il lit l'environnement à l'import).
load_dotenv(Path(__file__).resolve().parent / ".env")

from app.api_extern.ruijie import ruijie_service  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def title(text):
    print("\n" + "=" * 70 + f"\n{text}\n" + "=" * 70)


def show(result, limit=1500):
    """Affiche le résultat {status, data} de RuijieService, tronqué si trop long."""
    if not result.get("status"):
        print(f"[ECHEC] code={result.get('code')} -> {result.get('data')}")
        return False
    text = json.dumps(result.get("data"), indent=2, ensure_ascii=False, default=str)
    print(text if len(text) <= limit else text[:limit] + "\n... (tronqué)")
    return True


async def find_user_group(group_id, user_group_id):
    res = await ruijie_service.list_user_groups(group_id)
    if not res["status"]:
        show(res)
        return None
    for ug in res["data"] or []:
        if ug.get("id") == user_group_id:
            return ug
    ids = [(ug.get("id"), ug.get("name")) for ug in res["data"] or []]
    print(f"[ECHEC] user group {user_group_id} introuvable. Disponibles : {ids}")
    return None


def confirm(question, assume_yes):
    if assume_yes:
        return True
    return input(f"{question} [o/N] ").strip().lower() in ("o", "oui", "y", "yes")


async def main(args):
    print(f"Serveur : {ruijie_service.BASE_URL}")

    title("1. Authentification")
    try:
        token = await ruijie_service.get_token()
    except ValueError as exc:
        print(f"[ECHEC] {exc}")
        return 1
    if not token:
        print(f"[ECHEC] Token refusé : {ruijie_service.last_auth_error}")
        print("Si c'est un refus (code 1, Login failed) : vérifier RUIJIE_BASE_URL (région du compte), RUIJIE_APP_ID, RUIJIE_APP_SECRET.")
        print("Si c'est un timeout / erreur réseau : relancer dans quelques secondes.")
        return 1
    print(f"[OK] token : {token[:6]}...")

    title("2. Compte")
    account = await ruijie_service.get_account_info()
    if account["status"]:
        d = account["data"]
        print(f"[OK] {d.get('userName')} | société : {d.get('company')} | rôle : {d.get('role')}")
    else:
        show(account)

    title("3. Réseaux (groupes BUILDING)")
    groups = await ruijie_service.list_groups(depth="BUILDING")
    if not groups["status"]:
        show(groups)
        return 1
    buildings = ruijie_service.flatten_buildings(groups["data"])
    for b in buildings:
        print(f"  - {b.get('name')} | groupId={b.get('groupId')} | timezone={b.get('timezone')}")
    if not buildings and not args.group:
        print("Aucun réseau BUILDING trouvé.")
        return 1

    group_id = args.group or buildings[0]["groupId"]
    print(f"\nRéseau utilisé pour la suite : groupId={group_id}")

    title("4. Forfaits (user groups) -> Profil")
    user_groups = await ruijie_service.list_user_groups(group_id)
    if user_groups["status"]:
        for ug in user_groups["data"] or []:
            print(
                f"  - id={ug.get('id')} | {ug.get('name')} | prix={ug.get('price')} | "
                f"durée={ug.get('timePeriod')} min | débit={ug.get('downloadRateLimit')}/{ug.get('uploadRateLimit')} Kbps | "
                f"appareils={ug.get('noOfDevice')} | profile={ug.get('authProfileId')}"
            )
    else:
        show(user_groups)

    title("5. Bornes")
    devices = await ruijie_service.list_devices(group_id)
    if devices["status"]:
        for dev in devices["data"].get("deviceList") or []:
            print(f"  - {dev.get('serialNumber')} | {dev.get('productClass')} | {dev.get('aliasName')} | {dev.get('onlineStatus')}")
            perf = await ruijie_service.get_device_performance(dev["serialNumber"])
            if perf["status"]:
                p = perf["data"] or {}
                print(f"      CPU {p.get('cpuRate')}% | RAM {p.get('memoryRate')}% | clients {p.get('userCnt')}")
    else:
        show(devices)

    title("6. Clients connectés")
    clients = await ruijie_service.list_online_clients(group_id)
    if clients["status"]:
        rows = clients["data"].get("list") or []
        print(f"{len(rows)} client(s) sur cette page")
        for c in rows:
            print(f"  - {c.get('mac')} | {c.get('ip')} | borne {c.get('deviceName')} | {c.get('band')} | rssi {c.get('rssi')}")
    else:
        show(clients)

    history = await ruijie_service.list_clients_history(group_id, page_size=1)
    if history["status"]:
        print(f"Historique : {history['data'].get('count')} connexion(s) enregistrée(s)")

    title("6b. SSID et portail captif")
    wifi = await ruijie_service.list_wifi(group_id)
    if wifi["status"]:
        for s in wifi["data"] or []:
            auth = s.get("authEntity") or {}
            portal = f"portail {auth.get('authMode')} -> {auth.get('portalUrl')}" if s.get("authEnable") == "true" else "sans portail"
            print(
                f"  - id={s.get('id')} | {s.get('ssidName')} | chiffrement={s.get('encryptionMode')} | "
                f"actif={s.get('enable')} | {portal}"
            )
    else:
        show(wifi)

    title("7. Vouchers (5 premiers)")
    vouchers = await ruijie_service.list_vouchers(group_id, start=0, page_size=5)
    first_code = None
    if vouchers["status"]:
        data = vouchers["data"] or {}
        print(f"Total : {data.get('count')}  (status 1 = libre, 2 = utilisé, 3 = expiré)")
        for v in data.get("list") or []:
            first_code = first_code or v.get("voucherCode")
            print(f"  - {v.get('voucherCode')} | status={v.get('status')} | {v.get('packageName')} | prix={v.get('packagePrice')}")
    else:
        show(vouchers)

    code = args.voucher or first_code
    if code:
        title(f"8. Détail du voucher {code}")
        show(await ruijie_service.get_voucher(group_id, code))

    # ---------------- Écritures : seulement sur demande explicite ----------------
    if args.create or args.custom:
        if not args.user_group:
            print("\n[ECHEC] --user-group est obligatoire pour créer des vouchers (voir les id à l'étape 4).")
            return 1
        ug = await find_user_group(group_id, args.user_group)
        if not ug:
            return 1

        if args.create:
            title(f"9. CRÉATION de {args.create} voucher(s) '{ug.get('name')}'")
            if confirm(f"Créer réellement {args.create} voucher(s) sur le réseau {group_id} ?", args.yes):
                show(await ruijie_service.create_vouchers(
                    group_id=group_id,
                    user_group_id=ug["id"],
                    profile=ug["authProfileId"],
                    quantity=args.create,
                    comment="test-console",
                ))
            else:
                print("Annulé.")

        if args.custom:
            title(f"10. CRÉATION du voucher personnalisé {args.custom}")
            if confirm(f"Créer réellement le voucher {args.custom} ?", args.yes):
                show(await ruijie_service.create_custom_voucher(
                    group_id=group_id,
                    code=args.custom,
                    user_group_id=ug["id"],
                    profile=ug["authProfileId"],
                ))
            else:
                print("Annulé.")

    if args.create_network:
        title(f"11. CRÉATION du réseau {args.create_network}")
        root_id = ruijie_service.find_root_group_id(groups["data"])
        if not root_id:
            print("[ECHEC] groupe ROOT introuvable.")
        elif confirm(f"Créer réellement le réseau '{args.create_network}' sous le groupe {root_id} ?", args.yes):
            show(await ruijie_service.create_group(parent_group_id=root_id, name=args.create_network))
        else:
            print("Annulé.")

    if args.create_ssid:
        title(f"12. CRÉATION du SSID {args.create_ssid} sur le réseau {group_id}")
        auth_entity = None
        if args.portal_from_ssid:
            source = next((s for s in (wifi["data"] or []) if s.get("id") == args.portal_from_ssid), None) if wifi["status"] else None
            if not source or not source.get("authEntity"):
                print(f"[ECHEC] SSID {args.portal_from_ssid} introuvable ou sans portail (voir étape 6b).")
                return 1
            auth_entity = source["authEntity"]
        conf = ruijie_service.build_wireless_conf(args.create_ssid, password=args.ssid_password, auth_entity=auth_entity)
        mode = "avec portail voucher" if auth_entity else ("protégé par mot de passe" if args.ssid_password else "OUVERT sans portail")
        if confirm(f"Créer réellement le SSID '{args.create_ssid}' ({mode}) ?", args.yes):
            show(await ruijie_service.save_wifi(group_id, conf))
        else:
            print("Annulé.")

    if args.create_profile:
        title(f"13. CRÉATION du forfait {args.create_profile}")
        if not (args.price is not None and args.minutes and args.tenant and args.user):
            print("[ECHEC] --price, --minutes, --tenant et --user sont obligatoires.")
            return 1
        if confirm(f"Créer réellement le forfait '{args.create_profile}' ({args.price}, {args.minutes} min) ?", args.yes):
            show(await ruijie_service.create_profile(
                tenant_name=args.tenant,
                user_name=args.user,
                group_id=group_id,
                name=args.create_profile,
                price=args.price,
                time_period=args.minutes,
                download_rate_limit=args.down,
                upload_rate_limit=args.up,
                no_of_device=args.devices,
            ))
        else:
            print("Annulé.")

    print("\nTerminé.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test console de l'API Ruijie Cloud")
    parser.add_argument("--group", type=int, help="groupId du réseau (BUILDING). Par défaut : le premier trouvé")
    parser.add_argument("--voucher", help="code d'un voucher à afficher en détail")
    parser.add_argument("--create", type=int, metavar="N", help="CRÉER N vouchers (1..500)")
    parser.add_argument("--custom", metavar="CODE", help="CRÉER un voucher au code choisi (xxxx-xxxx)")
    parser.add_argument("--user-group", type=int, help="id du forfait (user group) pour la création")
    parser.add_argument("--create-network", metavar="NOM", help="CRÉER un réseau (projet BUILDING) sous le groupe ROOT")
    parser.add_argument("--create-ssid", metavar="NOM", help="CRÉER un SSID sur le réseau --group")
    parser.add_argument("--ssid-password", help="mot de passe WiFi (sinon SSID ouvert)")
    parser.add_argument("--portal-from-ssid", type=int, metavar="ID", help="copier le portail captif de ce SSID (id étape 6b)")
    parser.add_argument("--create-profile", metavar="NOM", help="CRÉER un forfait (user group)")
    parser.add_argument("--price", type=int, help="prix du forfait (ex. 2000)")
    parser.add_argument("--minutes", type=int, help="durée du forfait en minutes")
    parser.add_argument("--down", type=int, default=1024, help="débit descendant kbps (défaut 1024)")
    parser.add_argument("--up", type=int, default=512, help="débit montant kbps (défaut 512)")
    parser.add_argument("--devices", type=int, default=1, help="appareils simultanés (défaut 1)")
    parser.add_argument("--tenant", help="tenantName exigé par l'URL de création de forfait")
    parser.add_argument("--user", help="userName exigé par l'URL de création de forfait")
    parser.add_argument("--yes", action="store_true", help="ne pas demander de confirmation avant création")
    sys.exit(asyncio.run(main(parser.parse_args())))
