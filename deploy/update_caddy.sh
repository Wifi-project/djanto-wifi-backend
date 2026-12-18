#!/bin/sh
# =============================================================================
#  Met à jour la configuration Caddy (en-têtes de sécurité) sur le serveur.
#  Usage, depuis la racine du projet (~/back) :  sh deploy/update_caddy.sh
# =============================================================================

# Arrête le script à la première erreur (ex. Caddyfile invalide -> rien n'est redémarré)
set -e

# Fichier compose de production (contient les services web, celery, caddy...)
COMPOSE="docker compose -f compose.prod.yml"

# 1) Récupère la dernière version du code, dont le Caddyfile
echo "--> Récupération du code (branche gdms_1)..."
git pull origin gdms_1

# 2) Vérifie la syntaxe du nouveau Caddyfile dans un conteneur jetable,
#    AVANT de toucher au Caddy en production. En cas d'erreur, set -e arrête tout.
echo "--> Vérification du nouveau Caddyfile..."
docker run --rm -v "$(pwd)/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:latest \
    caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

# 3) Recrée le conteneur Caddy pour qu'il lise le nouveau fichier.
#    Le Caddyfile est monté comme fichier unique : après un git pull, le conteneur
#    voit encore l'ancien fichier, donc un simple "caddy reload" ne suffit pas.
#    --no-deps : ne redémarre pas web/db/rabbitmq. Coupure de quelques secondes.
echo "--> Redémarrage de Caddy..."
$COMPOSE up -d --force-recreate --no-deps caddy

# 4) Laisse à Caddy le temps de démarrer, puis affiche les en-têtes de l'API.
#    On doit y voir Strict-Transport-Security, Content-Security-Policy, Permissions-Policy.
sleep 3
echo "--> En-têtes renvoyés par l'API :"
curl -sI https://api.djantowifi.com/health/
