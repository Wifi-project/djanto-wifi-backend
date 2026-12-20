"""
Demandes de personnalisation du portail de connexion (page où le client saisit son code).
Ce portail est hébergé par GDMS : l'équipe y reporte les réglages à la main, puis passe
la demande à « appliquée » ou « refusée » dans l'admin Django.
"""
import io
import mimetypes
import re
import secrets
from math import ceil

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from ninja.errors import HttpError
from PIL import Image, ImageOps

from app.gdms.models import HotspotCustomization, HotspotRequestStatus, Network

# Absent de la table mimetypes de Python 3.11 : sans ça le logo serait servi en octet-stream.
mimetypes.add_type("image/webp", ".webp")

COLOR = re.compile(r"#[0-9a-f]{6}")
IMAGE_MAX_BYTES = 2 * 1024 * 1024
IMAGE_MAX_PIXELS = 25_000_000   # une petite image compressée peut occuper des Go une fois décodée
IMAGE_MAX_SIDE = 1024


def _clean_text(name: str, value: str, max_length: int) -> str:
    value = value.replace("\x00", "").replace("\r\n", "\n").strip()
    if len(value) > max_length:
        raise HttpError(422, f"{name} : {max_length} caractères maximum.")
    return value


def _clean_color(name: str, value: str) -> str:
    value = value.strip().lower()
    if not COLOR.fullmatch(value):
        raise HttpError(422, f"{name} doit être au format #RRGGBB.")
    return value


def _clean_image(upload) -> ContentFile:
    """Vérifie le contenu réel de l'image et la ré-encode en WebP (supprime EXIF / GPS)."""
    if upload.size > IMAGE_MAX_BYTES:
        raise HttpError(422, "L'image ne doit pas dépasser 2 Mo.")
    try:
        with Image.open(upload, formats=["JPEG", "PNG", "WEBP"]) as source:
            if source.width * source.height > IMAGE_MAX_PIXELS:
                raise HttpError(422, "L'image a des dimensions trop grandes.")
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except HttpError:
        raise
    except Exception:  # Pillow lève des exceptions très variées sur un fichier corrompu
        raise HttpError(422, "L'image doit être un fichier JPEG, PNG ou WebP valide.")

    image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
    output = io.BytesIO()
    image.save(output, format="WEBP", quality=90)
    return ContentFile(output.getvalue(), name=f"{secrets.token_urlsafe(16)}.webp")


def _delete_unused_image(name: str) -> None:
    """Une image peut être reprise d'une demande à l'autre : on ne supprime que si plus rien ne l'utilise."""
    if name and not HotspotCustomization.objects.filter(image=name).exists():
        default_storage.delete(name)


def latest_request(network: Network) -> HotspotCustomization:
    latest = network.hotspot_customizations.first()
    if latest is None:
        raise HttpError(404, "Aucune demande de personnalisation pour ce réseau.")
    return latest


def create_request(
    network: Network, user, title: str, description: str, background_color: str, text_color: str,
    image=None, remove_image: bool = False,
) -> HotspotCustomization:
    """Crée la demande ; elle remplace celle encore en attente. Sans image, reprend la précédente."""
    demande = HotspotCustomization(
        network=network,
        requested_by=user,
        title=_clean_text("title", title, 60),
        description=_clean_text("description", description, 200),
        background_color=_clean_color("background_color", background_color),
        text_color=_clean_color("text_color", text_color),
    )
    new_image = _clean_image(image) if image else None

    with transaction.atomic():
        # Deux envois simultanés : le second attend puis remplace le premier.
        Network.objects.select_for_update().get(pk=network.pk)

        previous = network.hotspot_customizations.first()
        previous_image = previous.image.name if previous else ""
        if new_image:
            demande.image = new_image
        elif not remove_image:
            demande.image = previous_image

        network.hotspot_customizations.filter(status=HotspotRequestStatus.PENDING).delete()
        demande.save()
        transaction.on_commit(lambda: _delete_unused_image(previous_image))
    return demande


def list_requests(page_num: int, page_size: int, search: str = "", status: str | None = None) -> dict:
    requests = HotspotCustomization.objects.select_related("network", "requested_by")
    if status:
        requests = requests.filter(status=status)
    if search.strip():
        requests = requests.filter(network__name__icontains=search.strip())

    total = requests.count()
    start = (page_num - 1) * page_size
    return {
        "result": list(requests[start:start + page_size]),
        "total": total,
        "totalPage": max(ceil(total / page_size), 1),
        "currentPage": page_num,
    }
