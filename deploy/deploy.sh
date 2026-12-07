#!/bin/sh
# Déploiement sur le VPS, appelé par la CI (ou à la main) :
#   IMAGE=monuser/djantowifi IMAGE_TAG=sha-abc1234 ./deploy.sh
# Rollback automatique sur le tag précédent si le healthcheck échoue.
set -eu

cd "$(dirname "$0")"
: "${IMAGE:?IMAGE manquant}"
: "${IMAGE_TAG:?IMAGE_TAG manquant}"

COMPOSE="docker compose -f docker-compose.prod.yml"
PREVIOUS_TAG="$(cat .current_tag 2>/dev/null || echo '')"

for f in .env keys/jwt-signing.pem keys/jwt-signing.pub; do
  [ -f "$f" ] || { echo "ERREUR : $f absent dans $(pwd)"; exit 1; }
done

wait_healthy() {
  cid="$($COMPOSE ps -q web)"
  for _ in $(seq 1 40); do
    status="$(docker inspect -f '{{.State.Health.Status}}' "$cid" 2>/dev/null || echo starting)"
    [ "$status" = "healthy" ] && return 0
    [ "$status" = "unhealthy" ] && return 1
    sleep 3
  done
  return 1
}

up() {
  export IMAGE IMAGE_TAG="$1"
  $COMPOSE pull web celery_worker celery_beat
  $COMPOSE up -d --remove-orphans
}

echo "--> Déploiement de $IMAGE:$IMAGE_TAG (précédent : ${PREVIOUS_TAG:-aucun})"
up "$IMAGE_TAG"

if wait_healthy; then
  echo "$IMAGE_TAG" > .current_tag
  echo "--> OK : $IMAGE:$IMAGE_TAG est en ligne"
  docker image prune -af --filter "until=168h" >/dev/null || true
  exit 0
fi

echo "!!! Healthcheck en échec, logs :"
$COMPOSE logs --tail=100 web || true

if [ -n "$PREVIOUS_TAG" ]; then
  echo "--> Rollback vers $PREVIOUS_TAG"
  up "$PREVIOUS_TAG"
  wait_healthy && echo "--> Rollback OK" || echo "!!! Rollback en échec aussi"
fi
exit 1
