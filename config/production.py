"""
Réglages de PRODUCTION simplifiés.
"""
import os

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F401,F403
from .settings import BASE_DIR


def env_list(name: str, default: str = "") -> list[str]:
    """Lit une variable d'environnement séparée par des virgules, ex: "a.com,b.com"."""
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def env_required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Variable d'environnement obligatoire manquante : {name}")
    return value


# =====================================================================
# Base
# =====================================================================

DATABASES = {"default": dj_database_url.parse(
    env_required("DATABASE_URL"), conn_max_age=600, conn_health_checks=True,
)}
SECURE_REDIRECT_EXEMPT = [r"^health/$"]



SECRET_KEY = env_required("SECRET_KEY")
if SECRET_KEY.startswith("django-insecure"):
    raise ImproperlyConfigured("SECRET_KEY de développement utilisée en production.")

DEBUG = False


# =====================================================================
# Hôtes autorisés (Django refuse les requêtes si le Host n'est pas dans cette liste)
# =====================================================================
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")
# Exemple attendu en prod :
# ALLOWED_HOSTS=["api.djantowifi.com","16.16.139.79","www.djantowifi.com","localhost","127.0.0.1"]

# =====================================================================
# CORS : autorise le front à appeler l'API
# =====================================================================
# ⚠️ ICI C'ÉTAIT LE PROBLÈME : vous aviez CORS_ALLOW_ALL_ORIGINS en double (True puis False)
# et CORS_ALLOWED_ORIGINS vide. Maintenant on utilise UNIQUEMENT la liste blanche.
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS")
# Exemple attendu :
# CORS_ALLOWED_ORIGINS=https://www.djantowifi.com

CORS_ALLOW_CREDENTIALS = True  # nécessaire si le front envoie des cookies/sessions


# =====================================================================
# CSRF : autorise les requêtes d'écriture (POST/PUT/DELETE) venant du front
# =====================================================================
# CORS et CSRF sont deux mécanismes distincts : CORS laisse passer la requête,
# CSRF valide le token pour les méthodes non-GET. Il faut donc aussi autoriser le front ici.
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS") or [
    f"https://{host}" for host in ALLOWED_HOSTS if host not in ("localhost", "127.0.0.1")
]
# Si vous ne définissez pas CSRF_TRUSTED_ORIGINS, le code ci-dessus génère automatiquement
# https://<chaque ALLOWED_HOSTS>. Mais le plus sûr est de le définir explicitement :
# CSRF_TRUSTED_ORIGINS=https://www.djantowifi.com


# =====================================================================
# HTTPS / sécurité (à activer quand le HTTPS est confirmé fonctionnel)
# =====================================================================
# Ces lignes sont commentées pour éviter de bloquer le débogage.
# Une fois le CORS réglé et le HTTPS validé, décommentez-les progressivement.

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "0"))
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True

# =====================================================================
# Logs (sortie console, visible via docker logs)
# =====================================================================
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "%(asctime)s %(levelname)s %(name)s : %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "django.request": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "httpx": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "httpcore": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}