"""
Réglages de PRODUCTION.

Reprend tout config/settings.py, puis durcit ce qui doit l'être.
Activation : DJANGO_SETTINGS_MODULE=config.production (dans le .env de prod
ou les variables d'environnement de l'hébergeur).

Variables OBLIGATOIRES (le démarrage échoue sans elles) :
    SECRET_KEY        clé longue et aléatoire, différente de celle du dev
    ALLOWED_HOSTS     domaines de l'API, séparés par des virgules (ex. api.djantowifi.com)
    DATABASE_URL      postgres://user:mdp@hote:5432/base
                      OU POSTGRES_DB / POSTGRES_USER / POSTGRES_PASSWORD (+ POSTGRES_HOST, défaut "db")

Variables conseillées :
    CORS_ALLOWED_ORIGINS   URLs du front, séparées par des virgules (ex. https://app.djantowifi.com)
    CSRF_TRUSTED_ORIGINS   idem (défaut : https://<chaque ALLOWED_HOSTS>)
    SECURE_SSL_REDIRECT    1 si Django doit lui-même rediriger HTTP -> HTTPS (défaut 0 : nginx/caddy le fait)
    SECURE_HSTS_SECONDS    durée HSTS en secondes (défaut 0 = désactivé ; 31536000 une fois le HTTPS validé)
    EMAIL_HOST_USER / EMAIL_HOST_PASSWORD / DEFAULT_FROM_EMAIL / ADMIN_EMAIL
    LOG_LEVEL              défaut INFO
"""
import os

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F401,F403
from .settings import BASE_DIR


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def env_required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Variable d'environnement obligatoire manquante en production : {name}")
    return value


# =====================================================================
# Base
# =====================================================================
# Toujours False en prod (settings.py lit DEBUG en texte : "False" y vaut True).
DEBUG = False

SECRET_KEY = env_required("SECRET_KEY")
if SECRET_KEY.startswith("django-insecure"):
    raise ImproperlyConfigured("SECRET_KEY de développement utilisée en production.")


# =====================================================================
# Hôtes autorisés
# =====================================================================
RENDER_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")
if RENDER_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_HOSTNAME)
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS est vide : indiquez le(s) domaine(s) de l'API.")
# Le healthcheck Docker appelle http://localhost:8000/health/ depuis le conteneur.
ALLOWED_HOSTS += ["localhost", "127.0.0.1"]

CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS") or [
    f"https://{host}" for host in ALLOWED_HOSTS if host not in ("localhost", "127.0.0.1")
]


# # =====================================================================
# # Base de données : PostgreSQL obligatoire (jamais SQLite en prod)
# # =====================================================================
# _database_url = os.getenv("DATABASE_URL", "").strip()
# if _database_url:
#     DATABASES = {
#         "default": dj_database_url.parse(_database_url, conn_max_age=600, conn_health_checks=True)
#     }
# elif os.getenv("POSTGRES_DB"):
#     DATABASES = {
#         "default": {
#             "ENGINE": "django.db.backends.postgresql",
#             "NAME": env_required("POSTGRES_DB"),
#             "USER": env_required("POSTGRES_USER"),
#             "PASSWORD": env_required("POSTGRES_PASSWORD"),
#             "HOST": os.getenv("POSTGRES_HOST", "db"),
#             "PORT": os.getenv("POSTGRES_PORT", "5432"),
#             "CONN_MAX_AGE": 600,
#             "CONN_HEALTH_CHECKS": True,
#         }
#     }
# else:
#     raise ImproperlyConfigured("Base de données manquante : définissez DATABASE_URL ou POSTGRES_DB/USER/PASSWORD.")

# DATABASES["default"].setdefault("OPTIONS", {})
# DATABASES["default"]["OPTIONS"]["connect_timeout"] = 10


# =====================================================================
# CORS : uniquement le(s) front(s) déclaré(s)
# =====================================================================
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS")
CORS_ALLOW_CREDENTIALS = True


# =====================================================================
# HTTPS / sécurité (derrière nginx ou caddy qui termine le TLS)
# =====================================================================
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)
SECURE_REDIRECT_EXEMPT = [r"^health/$"]  # le healthcheck interne reste en HTTP

SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True

SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = SECURE_HSTS_SECONDS > 0
SECURE_HSTS_PRELOAD = False

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"


# =====================================================================
# Fichiers statiques (WhiteNoise, voir settings.py)
# collectstatic doit tourner au démarrage (entrypoint.sh) ou au build.
# =====================================================================
STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")


# =====================================================================
# Email : aucun identifiant par défaut en prod
# =====================================================================
EMAIL_HOST = os.getenv("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER)
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", EMAIL_HOST_USER)
SERVER_EMAIL = DEFAULT_FROM_EMAIL


# =====================================================================
# Logs : sortie console (docker logs), sans les secrets
# =====================================================================
# httpx logge chaque URL en INFO, y compris client_secret et access_token GWN.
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
