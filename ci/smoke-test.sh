#!/bin/sh
# Start the built image next to TeslaMate (ci/teslamate.yml) like a user would
# (docker-compose.yml + .env) and check the web interface and the CLI.
# Expects the image tagged teslamate-private-costs:ci.
set -e
cd "$(dirname "$0")/.."
cat > .env <<ENV
WEB_PASSWORD=ci-password
DATABASE_PASS=secret
TESLAMATE_NETWORK=teslamate_default
ENV
mkdir -p data
cp config.yaml data/config.yaml                     # example config with one location
sudo chown -R root:root data 2>/dev/null || true    # like a folder created with sudo
compose="docker compose -f docker-compose.yml -f ci/smoke-test.override.yml"
$compose up -d
trap '$compose logs --tail 50; $compose down' EXIT

for i in $(seq 1 30); do
    [ "$(docker inspect --format '{{.State.Health.Status}}' teslamate-private-costs)" = healthy ] && break
    sleep 2
done
docker inspect --format 'health: {{.State.Health.Status}}' teslamate-private-costs

url=http://localhost:4001/private-charging
check() { code=$(curl -s -o /dev/null -w '%{http_code}' "$@"); echo "$code $*"; [ "$code" = "$expected" ]; }
expected=401 check "$url/"
expected=200 check -u admin:ci-password "$url/"
expected=200 check -u admin:ci-password "$url/api/geofences"
expected=200 check -u admin:ci-password "$url/sessions"

# Saving must work although ./data belongs to root.
cookies=$(mktemp)
token=$(curl -s -c "$cookies" -b "$cookies" -u admin:ci-password "$url/settings" \
        | sed -n 's/.*name="csrf_token" value="\([0-9a-f]*\)".*/\1/p' | head -1)
expected=302 check -c "$cookies" -b "$cookies" -u admin:ci-password "$url/settings" \
    --data-urlencode "csrf_token=$token" -d base_currency=CZK -d timezone=Europe/Prague -d schedule_hours=6
grep -q "SCHEDULE_HOURS: 6" data/config.yaml && echo "config saved"

$compose run --rm private-costs python importer.py --dry-run
