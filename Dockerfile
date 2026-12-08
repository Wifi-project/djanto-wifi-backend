# ============ STAGE 1 : BUILDER ============
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    libffi-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --upgrade pip && \
    /opt/venv/bin/pip install -r requirements.txt


# ============ STAGE 2 : RUNTIME ============
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    APP_HOME=/app

# Libs runtime uniquement
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    libffi8 \
    && rm -rf /var/lib/apt/lists/*

# ✅ UID/GID explicites alignés sur l'utilisateur hôte (djanto = 1001)
RUN groupadd -g 1001 app && useradd -u 1001 -g app -m app \
    && mkdir -p ${APP_HOME} \
    && chown -R app:app ${APP_HOME}

WORKDIR ${APP_HOME}

# Copier le venv préparé dans le builder
COPY --chown=app:app --from=builder /opt/venv /opt/venv

# ✅ CORRECTION : On copie les fichiers JWT AVANT le reste du code.
# Cela force Docker à les inclure même si .dockerignore les exclut.
COPY jwt-signing.pem /app/jwt-signing.pem
COPY jwt-signing.pub /app/jwt-signing.pub

# Copier le code du projet
COPY --chown=app:app . .

# Rendre le script exécutable
RUN chmod +x /app/entrypoint.sh

# Donner les droits sur les clés JWT à l'utilisateur app
RUN chown app:app /app/jwt-signing.pem /app/jwt-signing.pub

# Passer en utilisateur non-root
USER app

EXPOSE 8000

# HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
#     CMD python -c "import urllib.request,sys; \
#     sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health/', timeout=3).status == 200 else 1)"

# Définir l'entrypoint et la commande par défaut
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--reload"]