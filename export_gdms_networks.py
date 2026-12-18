"""
Exporte tous les réseaux du compte GWN Cloud (GDMS) au format de migration_1.py.

    python export_gdms_networks.py                  # écrit migration_2.py
    python export_gdms_networks.py -o autre.py      # autre fichier de sortie

Lecture seule : n'appelle que network/list, ssid/list et ap/list.

Chaque réseau porte aussi ses bornes ("devices") : mac, nom, modèle, en ligne (1/0)
et nombre de clients connectés au moment de l'export.

Ordre et emails :
- les réseaux déjà présents dans migration_1.py gardent leur ordre (et la ligne vide
  entre les groupes) ainsi que leurs owner_mail_1 / owner_mail_2 (absents de l'API) ;
- les réseaux du compte absents de migration_1.py sont ajoutés à la fin, triés par networkId,
  avec owner_mail_1 / owner_mail_2 à None ;
- les réseaux de migration_1.py qui n'existent plus sur GWN sont listés en commentaire.
"""
import argparse
import ast
import asyncio
import contextlib
import io
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
sys.path.insert(0, str(BASE_DIR))

import django  # noqa: E402

django.setup()

from app.gdms.api_gdms import gdms_service  # noqa: E402

PAGE_SIZE = 100
RETRIES = 3
FIELDS = ["networkId", "name", "ssid", "ssidId", "onlineDevices", "portalEnabled",
          "wifiEnabled", "securityMode", "clientIsolationEnabled", "owner_mail_1", "owner_mail_2", "devices"]


def rows(res) -> list:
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


async def quiet(coro):
    """Masque les print internes de gdms_service."""
    with contextlib.redirect_stdout(io.StringIO()):
        return await coro


async def fetch_all(fetch) -> list:
    """Parcourt toutes les pages d'un endpoint de liste GWN."""
    items, page = [], 1
    while True:
        for attempt in range(1, RETRIES + 1):
            res = await quiet(fetch(page))
            if isinstance(res, dict) and res.get("status"):
                break
            if attempt < RETRIES:  # timeout ponctuel de GWN : on réessaie
                print(f"    réessai {attempt}/{RETRIES - 1} (page {page}) : {res}")
                await asyncio.sleep(3 * attempt)
        else:
            raise RuntimeError(f"Réponse GWN en échec (page {page}) : {res}")
        batch = rows(res)
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


def read_reference(path: Path) -> tuple[list[int | None], dict[int, dict]]:
    """
    Ordre de migration_1.py (None = ligne vide entre deux groupes) et emails par networkId.
    Lit le fichier comme du texte (ast), sans l'exécuter.
    """
    if not path.exists():
        return [], {}
    order, mails, previous_line = [], {}, None
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.List):
            for elt in node.elts:
                if not isinstance(elt, ast.Dict):
                    continue
                entry = ast.literal_eval(elt)
                if previous_line is not None and elt.lineno > previous_line + 1:
                    order.append(None)
                previous_line = elt.end_lineno
                order.append(entry["networkId"])
                mails[entry["networkId"]] = entry
            break
    return order, mails


def _py(value) -> str:
    """Littéral Python avec guillemets doubles, comme dans migration_1.py."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_py(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f'"{k}": {_py(v)}' for k, v in value.items()) + "}"
    return repr(value)  # int / None


def fmt_line(entry: dict) -> str:
    return "    {" + ", ".join(f'"{k}": {_py(entry[k])}' for k in FIELDS) + "},"


async def main(output: Path, reference: Path) -> None:
    networks = await fetch_all(lambda p: gdms_service.list_networks(page_num=p, page_size=PAGE_SIZE))
    print(f"{len(networks)} réseau(x) trouvé(s) sur le compte.")

    order, ref = read_reference(reference)
    entries: dict[int, dict] = {}
    for i, net in enumerate(networks, 1):
        nid = int(net.get("id"))
        ssids = await fetch_all(lambda p, nid=nid: gdms_service.list_network_ssids(nid, page_num=p, page_size=PAGE_SIZE))
        if len(ssids) > 1:
            print(f"  ⚠ réseau {nid} : {len(ssids)} SSID, seul le premier est exporté")
        s = ssids[0] if ssids else {}
        aps = await fetch_all(lambda p, nid=nid: gdms_service.device_list_aps(nid, page_num=p, page_size=PAGE_SIZE))
        devices = [
            {
                "mac": (ap.get("mac") or "").upper(),
                "name": ap.get("name") or "",
                "apType": ap.get("apType"),
                "status": ap.get("status"),      # 1 = en ligne, 0 = hors ligne
                "clients": ap.get("clients"),
            }
            for ap in aps
        ]
        old = ref.get(nid, {})
        entries[nid] = {
            "networkId": nid,
            "name": net.get("networkName") or net.get("name"),
            "ssid": s.get("ssidName"),
            "ssidId": s.get("id"),
            "onlineDevices": s.get("onlineDevices"),
            "portalEnabled": s.get("portalEnabled"),
            "wifiEnabled": s.get("wifiEnabled"),
            "securityMode": s.get("securityMode"),
            "clientIsolationEnabled": s.get("clientIsolationEnabled"),
            "owner_mail_1": old.get("owner_mail_1"),
            "owner_mail_2": old.get("owner_mail_2"),
            "devices": devices,
        }
        print(f"  [{i}/{len(networks)}] {nid} {entries[nid]['name']} : {len(devices)} borne(s)")

    lines = ["networks = ["]
    for nid in order:
        if nid is None:
            lines.append("")
        elif nid in entries:
            lines.append(fmt_line(entries[nid]))
    new_ids = sorted(set(entries) - set(order))
    if new_ids:
        lines += ["", "    # --- Réseaux présents sur GWN mais absents de migration_1.py ---"]
        lines += [fmt_line(entries[nid]) for nid in new_ids]
    missing = [nid for nid in order if nid is not None and nid not in entries]
    if missing:
        lines += ["", "    # --- Réseaux de migration_1.py introuvables sur GWN : " + ", ".join(map(str, missing))]
    lines.append("]")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\nÉcrit : {output}")
    print(f"  {sum(len(e['devices']) for e in entries.values())} borne(s) au total")
    print(f"  {len(entries) - len(new_ids)} réseau(x) dans l'ordre de {reference.name}")
    print(f"  {len(new_ids)} nouveau(x) ajouté(s) à la fin : {new_ids or '-'}")
    print(f"  {len(missing)} réseau(x) de {reference.name} absent(s) de GWN : {missing or '-'}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--output", default="migration_2.py")
    parser.add_argument("-r", "--reference", default="migration_1.py")
    args = parser.parse_args()
    asyncio.run(main(BASE_DIR / args.output, BASE_DIR / args.reference))
