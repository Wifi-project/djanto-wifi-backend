#!/bin/sh
# Met à jour la configuration Caddy (en-têtes de sécurité) sur le serveur.
# Usage, depuis la racine du projet (~/back) :  sh deploy/update_caddy.sh
set -e

COMPOSE="docker compose -f compose.prod.yml"

echo "--> Récupération du code (branche gdms_1)..."
git pull origin gdms_1

echo "--> Vérification du nouveau Caddyfile..."
docker run --rm -v "$(pwd)/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:latest \
    caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

# Le Caddyfile est monté comme fichier unique : après un git pull, le conteneur
# voit encore l'ancien fichier. Il faut recréer le conteneur, un simple reload ne suffit pas.
echo "--> Redémarrage de Caddy..."
$COMPOSE up -d --force-recreate --no-deps caddy

sleep 3
echo "--> En-têtes renvoyés par l'API :"
curl -sI https://api.djantowifi.com/health/
